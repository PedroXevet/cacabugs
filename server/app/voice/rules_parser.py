"""Voz -> regras dinâmicas.

  fala ─▶ transcrição ─▶ IA devolve AÇÕES em JSON ─▶ plan_changes() VALIDA tudo em Python
        ─▶ grava em filter_rules (uma transação) ─▶ recarrega o cache ─▶ confirmação

A IA só sugere; quem decide o que entra no banco é plan_changes(): slugs e lojas inexistentes,
palavras estranhas, números absurdos e duplicatas são filtrados ou corrigidos. A confirmação
mostrada ao usuário é gerada a partir do plano REAL (nunca do texto livre da IA).
"""
from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional, Protocol

from app.core.cache import CategoryTree
from app.core.models import Rule
from app.pipeline.ai_types import AIError
from app.pipeline.regex_layer import fmt_brl, norm

log = logging.getLogger(__name__)

MAX_ACTIONS = 30
_KW_OK = re.compile(r"[a-z0-9][a-z0-9 \-]{1,39}")

SYSTEM = """Você converte comandos de voz (em português do Brasil) sobre filtros de ofertas em AÇÕES estruturadas.
Responda APENAS com JSON no formato:
{"actions": [...], "reply": "texto curto", "confidence": 0.0-1.0, "needs_confirmation": false}

Ações possíveis:
- {"op":"add","rule_type":"block","match_type":"keyword|category|store","value":"..."}
    parar de avisar sobre isso.
- {"op":"add","rule_type":"priority","match_type":"keyword|category|store","value":"...",
   "min_discount_pct":número|null,"max_price_brl":número|null,"action":"notify|notify_and_pix","expires_in_hours":número|null}
    avisar na hora quando aparecer.
- {"op":"remove","match_type":"keyword|category|store","value":"...","rule_type":"block|priority|null"}
  ou {"op":"remove","rule_id":N}   (use as REGRAS ATIVAS; "pode voltar a mandar X" = remove)
- {"op":"clear","rule_type":"block|priority|null"}   somente se o usuário pedir explicitamente para limpar tudo.

Regras:
- match_type "category": value é um slug da lista CATEGORIAS (o mais específico que cobre o pedido; "móveis" -> "moveis").
- match_type "keyword": palavra que aparece no nome do produto, minúscula, sem acento, no singular ("sofá" -> "sofa").
  Uma ação por palavra. Expressão de produto ("notebook gamer") é uma única keyword.
- "muito barato", "me avisa na hora" etc. SEM número: min_discount_pct = null (o sistema usa o padrão).
  Com número ("com 40% de desconto", "até 2 mil reais") preencha min_discount_pct / max_price_brl.
- Compra/Pix automático explícito -> action "notify_and_pix"; caso contrário "notify".
- Se o pedido for ambíguo ou não for sobre filtros: actions = [] e, em reply, uma pergunta curta.
- reply: confirmação curta, 1 frase."""


# ===================================================================== plano
@dataclass
class NewRule:
    rule_type: str
    match_type: str
    keyword: Optional[str] = None
    category_id: Optional[int] = None
    store_id: Optional[str] = None
    min_discount_pct: Optional[float] = None
    max_price_cents: Optional[int] = None
    action: str = "notify"
    expires_at: Optional[datetime] = None
    note: Optional[str] = None


@dataclass
class Plan:
    add: list = field(default_factory=list)            # [NewRule]
    deactivate: list = field(default_factory=list)     # [rule_id]
    notes: list = field(default_factory=list)          # avisos para o usuário
    destructive: bool = False                          # "limpar tudo"

    @property
    def empty(self) -> bool:
        return not self.add and not self.deactivate

    @property
    def requires_confirmation(self) -> bool:
        return self.destructive or len(self.deactivate) > 5


@dataclass
class VoiceContext:
    categories: CategoryTree
    store_ids: set
    vague_pct: float
    active: list                                       # [Rule]


def _num(v) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(str(v).replace(",", "."))
    except ValueError:
        return None


def _same_target(r: Rule, mt: str, kw, cid, sid) -> bool:
    if r.match_type != mt:
        return False
    if mt == "keyword":
        return r.keyword == kw
    if mt == "category":
        return r.category_id == cid
    return r.store_id == sid


class _Planner:
    def __init__(self, ctx: VoiceContext, now: datetime) -> None:
        self.ctx, self.now = ctx, now
        self.plan = Plan()
        self.dead: set = set()
        self.planned: set = set()

    def live(self) -> list:
        return [r for r in self.ctx.active if r.id not in self.dead]

    def kill(self, r: Rule) -> None:
        if r.id not in self.dead:
            self.dead.add(r.id)
            self.plan.deactivate.append(r.id)

    def target(self, raw: dict):
        mt = str(raw.get("match_type", "")).strip().lower()
        val = str(raw.get("value", "") or "").strip()
        if mt == "category":
            slug = norm(val).replace(" ", "-")
            cid = self.ctx.categories.id_for_slug(slug)
            if cid is not None:
                return "category", None, cid, None
            self.plan.notes.append(f'categoria "{val}" não existe; usei como palavra')
            mt = "keyword"
        if mt == "keyword":
            kw = re.sub(r"\s+", " ", norm(val))
            if not _KW_OK.fullmatch(kw):
                self.plan.notes.append(f'palavra inválida ignorada: "{val}"')
                return None
            return "keyword", kw, None, None
        if mt == "store":
            for cand in (val.lower(), re.sub(r"[^a-z0-9]", "", norm(val))):
                if cand in self.ctx.store_ids:
                    return "store", None, None, cand
            self.plan.notes.append(f'loja "{val}" não encontrada')
            return None
        self.plan.notes.append(f'tipo de filtro desconhecido: "{mt}"')
        return None

    # ----------------------------------------------------------------- add
    def add(self, raw: dict) -> None:
        rt = str(raw.get("rule_type", "")).strip().lower()
        if rt not in ("block", "priority"):
            self.plan.notes.append("regra sem tipo (block/priority) ignorada")
            return
        tgt = self.target(raw)
        if tgt is None:
            return
        mt, kw, cid, sid = tgt
        label = self.label(mt, kw, cid, sid)

        min_disc = max_cents = None
        action = "notify"
        if rt == "priority":
            d = _num(raw.get("min_discount_pct"))
            if d is not None:
                min_disc = round(max(1.0, min(95.0, d)), 2)
            p = _num(raw.get("max_price_brl"))
            if p is not None and p > 0:
                max_cents = int((Decimal(str(p)) * 100).to_integral_value(rounding=ROUND_HALF_UP))
            if str(raw.get("action", "")).lower() == "notify_and_pix":
                action = "notify_and_pix"
            if min_disc is None and max_cents is None:
                min_disc = round(self.ctx.vague_pct, 2)
                self.plan.notes.append(f"sem número para {label}: usei {min_disc:g}% de desconto")

        expires = None
        hrs = _num(raw.get("expires_in_hours"))
        if hrs is not None and 0 < hrs <= 24 * 365:
            expires = self.now + timedelta(hours=hrs)

        for r in self.live():
            if not _same_target(r, mt, kw, cid, sid):
                continue
            if r.rule_type == rt:
                if rt == "block":
                    self.plan.notes.append(f"{label} já estava bloqueado")
                    return
                self.kill(r)                       # prioridade igual: substitui pela nova
            else:
                self.kill(r)                       # regra oposta no mesmo alvo
                self.plan.notes.append(f"troquei a regra anterior de {label}")

        key = (rt, mt, kw, cid, sid)
        if key in self.planned or len(self.plan.add) >= MAX_ACTIONS:
            return
        self.planned.add(key)
        self.plan.add.append(NewRule(rt, mt, kw, cid, sid, min_disc, max_cents, action, expires))

    # -------------------------------------------------------------- remove
    def remove(self, raw: dict) -> None:
        rid = raw.get("rule_id")
        if rid is not None:
            try:
                rid = int(rid)
            except (TypeError, ValueError):
                self.plan.notes.append("rule_id inválido ignorado")
                return
            hit = next((r for r in self.live() if r.id == rid), None)
            if hit is None:
                self.plan.notes.append(f"regra #{rid} não está ativa")
            else:
                self.kill(hit)
            return
        tgt = self.target(raw)
        if tgt is None:
            return
        mt, kw, cid, sid = tgt
        rt = str(raw.get("rule_type") or "").strip().lower()
        hits = [r for r in self.live()
                if _same_target(r, mt, kw, cid, sid) and (rt not in ("block", "priority") or r.rule_type == rt)]
        if not hits:
            self.plan.notes.append(f"não achei regra ativa para {self.label(mt, kw, cid, sid)}")
        for r in hits:
            self.kill(r)

    def clear(self, raw: dict) -> None:
        rt = str(raw.get("rule_type") or "").strip().lower()
        for r in self.live():
            if rt not in ("block", "priority") or r.rule_type == rt:
                self.kill(r)
        self.plan.destructive = True

    def label(self, mt, kw, cid, sid) -> str:
        return target_label(self.ctx.categories, mt, kw, cid, sid)


def target_label(cats: CategoryTree, mt: str, kw=None, cid=None, sid=None) -> str:
    if mt == "keyword":
        return f'"{kw}"'
    if mt == "category":
        c = cats.by_id.get(cid)
        return "categoria " + (c.slug.replace("-", " ") if c else str(cid))
    if mt == "store":
        return f"loja {sid}"
    return mt


def plan_changes(actions, ctx: VoiceContext, now: Optional[datetime] = None) -> Plan:
    pl = _Planner(ctx, now or datetime.now(timezone.utc))
    if not isinstance(actions, list):
        return pl.plan
    for raw in actions[:MAX_ACTIONS]:
        if not isinstance(raw, dict):
            continue
        op = str(raw.get("op", "")).strip().lower()
        if op == "add":
            pl.add(raw)
        elif op == "remove":
            pl.remove(raw)
        elif op == "clear":
            pl.clear(raw)
        else:
            pl.plan.notes.append(f"ação desconhecida ignorada: {op or '(vazia)'}")
    return pl.plan


# ============================================================== textos / prompt
def describe_rule(r: Rule, cats: CategoryTree) -> str:
    base = f"{r.rule_type} {target_label(cats, r.match_type, r.keyword, r.category_id, r.store_id)}"
    extra = []
    if r.min_discount_pct is not None:
        extra.append(f"min {r.min_discount_pct:g}%")
    if r.max_price_cents is not None:
        extra.append(f"até {fmt_brl(r.max_price_cents)}")
    if r.action == "notify_and_pix":
        extra.append("com Pix")
    return base + (" (" + ", ".join(extra) + ")" if extra else "")


def describe_plan(plan: Plan, ctx: VoiceContext) -> str:
    cats = ctx.categories
    blocks = [target_label(cats, n.match_type, n.keyword, n.category_id, n.store_id)
              for n in plan.add if n.rule_type == "block"]
    prios = []
    for n in plan.add:
        if n.rule_type != "priority":
            continue
        crit = []
        if n.min_discount_pct is not None:
            crit.append(f"desconto ≥ {n.min_discount_pct:g}%")
        if n.max_price_cents is not None:
            crit.append(f"até {fmt_brl(n.max_price_cents)}")
        if n.action == "notify_and_pix":
            crit.append("com Pix automático")
        prios.append(target_label(cats, n.match_type, n.keyword, n.category_id, n.store_id)
                     + (f" ({', '.join(crit)})" if crit else ""))
    removed = [describe_rule(r, cats) for r in ctx.active if r.id in set(plan.deactivate)
               and not any(_same_label(r, n) for n in plan.add)]
    parts = []
    if blocks:
        parts.append("Não vou mais te avisar sobre: " + ", ".join(blocks) + ".")
    if prios:
        parts.append("Vou te avisar na hora sobre: " + "; ".join(prios) + ".")
    if removed:
        parts.append("Removi: " + ", ".join(removed) + ".")
    if plan.notes:
        parts.append("Obs.: " + "; ".join(plan.notes) + ".")
    return " ".join(parts) or "Nada mudou nos filtros."


def _same_label(r: Rule, n: NewRule) -> bool:
    return _same_target(r, n.match_type, n.keyword, n.category_id, n.store_id)


def build_user_prompt(text: str, ctx: VoiceContext) -> str:
    rules = "\n".join(f"#{r.id} {describe_rule(r, ctx.categories)}" for r in ctx.active[:60]) or "(nenhuma)"
    return (
        f'FALA: "{text}"\n\nREGRAS ATIVAS:\n{rules}\n\n'
        f"CATEGORIAS (slugs): {', '.join(ctx.categories.slugs())}\n"
        f"LOJAS: {', '.join(sorted(ctx.store_ids))}"
    )


# ================================================================== serviço
@dataclass
class VoiceResult:
    instruction_id: Optional[int]
    transcript: str
    reply: str
    status: str                        # applied | pending_confirmation | rejected | failed
    rules_created: int = 0
    rules_deactivated: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


class VoiceStoreProtocol(Protocol):
    async def active_rules(self) -> list: ...

    async def save(self, *, transcript: str, stt_model: Optional[str], ai_model: Optional[str],
                   interpretation: Optional[dict], reply: str, status: str,
                   plan: Optional[Plan] = None, instruction_id: Optional[int] = None) -> tuple: ...

    async def get(self, instruction_id: int) -> Optional[dict]: ...


class VoiceService:
    def __init__(self, ai, store: VoiceStoreProtocol, cache, stt=None) -> None:
        self.ai, self.store, self.cache, self.stt = ai, store, cache, stt

    async def _context(self) -> VoiceContext:
        c = self.cache
        return VoiceContext(
            categories=c.categories, store_ids=set(c.stores),
            vague_pct=c.settings.vague_cheap_discount_pct, active=await self.store.active_rules(),
        )

    async def _reload_rules(self) -> None:
        self.cache.set_rules(await self.store.active_rules())

    async def handle_audio(self, audio: bytes, mime: str) -> VoiceResult:
        if self.stt is None:
            raise RuntimeError("transcrição não configurada")
        text = await self.stt.transcribe(audio, mime)
        return await self.handle_text(text, stt_model=self.stt.name)

    async def handle_text(self, text: str, stt_model: Optional[str] = None) -> VoiceResult:
        text = (text or "").strip()[:1000]
        if len(text) < 3:
            return VoiceResult(None, text, "Não consegui ouvir nada. Pode repetir?", "rejected")
        ctx = await self._context()
        ai_model = getattr(self.ai, "model", None)
        try:
            data = await self.ai.complete_json(SYSTEM, build_user_prompt(text, ctx))
        except AIError as e:
            log.warning("IA falhou ao interpretar voz: %s", e)
            reply = "Não consegui interpretar agora. Tente de novo em instantes."
            iid, _, _ = await self.store.save(transcript=text, stt_model=stt_model, ai_model=ai_model,
                                              interpretation=None, reply=reply, status="failed")
            return VoiceResult(iid, text, reply, "failed")
        if not isinstance(data, dict):
            data = {}

        plan = plan_changes(data.get("actions"), ctx)
        conf = _num(data.get("confidence"))
        if plan.empty:
            ai_reply = data.get("reply") if isinstance(data.get("reply"), str) else ""
            reply = ai_reply.strip() or "Não entendi o que mudar nos filtros. Pode explicar de outro jeito?"
            if plan.notes:
                reply += " (" + "; ".join(plan.notes) + ")"
            iid, _, _ = await self.store.save(transcript=text, stt_model=stt_model, ai_model=ai_model,
                                              interpretation=data, reply=reply, status="rejected")
            return VoiceResult(iid, text, reply, "rejected")

        reply = describe_plan(plan, ctx)
        if plan.requires_confirmation or bool(data.get("needs_confirmation")) or (conf is not None and conf < 0.6):
            reply += " Confirma?"
            iid, _, _ = await self.store.save(transcript=text, stt_model=stt_model, ai_model=ai_model,
                                              interpretation=data, reply=reply, status="pending_confirmation")
            return VoiceResult(iid, text, reply, "pending_confirmation")

        iid, created, deact = await self.store.save(transcript=text, stt_model=stt_model, ai_model=ai_model,
                                                    interpretation=data, reply=reply, status="applied", plan=plan)
        await self._reload_rules()
        return VoiceResult(iid, text, reply, "applied", created, deact)

    async def confirm(self, instruction_id: int) -> VoiceResult:
        row = await self.store.get(instruction_id)
        if row is None or row["status"] != "pending_confirmation":
            return VoiceResult(instruction_id, "", "Essa instrução não está aguardando confirmação.", "rejected")
        ctx = await self._context()
        data = row.get("ai_interpretation") or {}
        plan = plan_changes(data.get("actions"), ctx)      # replanejado sobre o estado ATUAL
        reply = describe_plan(plan, ctx)
        if plan.empty:
            await self.store.save(transcript=row["transcript"], stt_model=row.get("stt_model"),
                                  ai_model=row.get("ai_model"), interpretation=data,
                                  reply=reply, status="rejected", instruction_id=instruction_id)
            return VoiceResult(instruction_id, row["transcript"], reply, "rejected")
        _, created, deact = await self.store.save(
            transcript=row["transcript"], stt_model=row.get("stt_model"), ai_model=row.get("ai_model"),
            interpretation=data, reply=reply, status="applied", plan=plan, instruction_id=instruction_id)
        await self._reload_rules()
        return VoiceResult(instruction_id, row["transcript"], reply, "applied", created, deact)

    async def reject(self, instruction_id: int) -> VoiceResult:
        row = await self.store.get(instruction_id)
        if row is None or row["status"] != "pending_confirmation":
            return VoiceResult(instruction_id, "", "Essa instrução não está aguardando confirmação.", "rejected")
        reply = "Ok, não mudei nada."
        await self.store.save(transcript=row["transcript"], stt_model=row.get("stt_model"),
                              ai_model=row.get("ai_model"), interpretation=row.get("ai_interpretation"),
                              reply=reply, status="rejected", instruction_id=instruction_id)
        return VoiceResult(instruction_id, row["transcript"], reply, "rejected")
