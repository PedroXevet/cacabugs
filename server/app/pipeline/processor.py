"""Orquestrador do pipeline (uma mensagem do Telegram -> ofertas decididas).

Caminho quente (tudo na RAM, sem I/O de banco):

  mensagem ─▶ regex (µs) ─▶ links de loja + preço? ─▶ dedup ─▶ atalho (alias)?
                                                        │            │
                                         sim, produto conhecido      não / candidato a alerta
                                                        │            │
                                     decide na RAM (negativos       IA (Gemini/GPT) normaliza o produto
                                     encerram aqui, sem IA)         e CONFIRMA o preço ─▶ decide
                                                        └──────┬─────┘
                                               grava preço na RAM ─▶ alerta/Pix (se for o caso)
                                                               └─▶ fila de persistência (assíncrona)

Regra de ouro: o atalho só decide NEGATIVOS. Todo candidato a alerta/Pix passa pela IA
antes (o preço do regex pode ser parcela, cupom ou acessório).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Optional, Protocol
from uuid import uuid4

from app.config import Config
from app.core.cache import Cache
from app.core.metrics import Metrics
from app.core.models import (
    ActionEvent, IncomingMessage, MessageBundle, NewAlias, NewProduct, OfferRecord,
    PricePoint, ProductRef,
)
from app.core.modes import effective_mode
from app.pipeline import urls as urlmod
from app.pipeline.ai_types import AIError, AIOffer, AIProvider, AIResult
from app.pipeline.decision import Decision, Facts, decide
from app.pipeline.normalize import canonical_key_from_tokens, key_tokens
from app.pipeline.regex_layer import RegexResult, extract, fmt_brl, norm
from app.pipeline.unshorten import Unshortener

log = logging.getLogger(__name__)
_CONDITIONS = ("new", "used", "refurbished", "unknown")


class Persister(Protocol):
    def submit(self, bundle: MessageBundle) -> "asyncio.Future": ...


class Dispatcher(Protocol):
    async def on_action(self, ev: ActionEvent) -> None: ...


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _title(text: str) -> str:
    for line in text.splitlines():
        line = re.sub(r"https?://\S+", "", line).strip(" -–•*_|:")
        if len(line) >= 4:
            return line[:160]
    return text[:160]


def _offer_id_getter(fut: "asyncio.Future", idx: int):
    async def get() -> Optional[int]:
        ids = await fut
        return ids[idx] if idx < len(ids) else None

    return get


class Processor:
    def __init__(
        self,
        cfg: Config,
        cache: Cache,
        ai: Optional[AIProvider],
        persister: Persister,
        dispatcher: Dispatcher,
        metrics: Optional[Metrics] = None,
        unshortener: Optional[Unshortener] = None,
    ) -> None:
        self.cfg = cfg
        self.cache = cache
        self.ai = ai
        self.persister = persister
        self.dispatcher = dispatcher
        self.metrics = metrics or Metrics()
        self.unshortener = unshortener or Unshortener()
        self._ai_sem = asyncio.Semaphore(max(1, cfg.ai_concurrency))
        self._bg: set = set()

    # ------------------------------------------------------------ entrada
    async def handle(self, m: IncomingMessage) -> None:
        try:
            await self._handle(m)
        except Exception:
            self.metrics.inc("errors")
            log.exception("falha ao processar msg %s/%s", m.chat_id, m.message_id)

    async def _handle(self, m: IncomingMessage) -> None:
        c = self.cache
        mode = effective_mode(c.settings, m.received_at)
        if mode == "paused":
            self.metrics.inc("dropped_paused")
            return
        self.metrics.inc("messages")

        rx = extract(m.text, m.extra_urls, m.struck_texts)          # camada 1
        t_regex = _utcnow()
        infos = await self._store_urls(rx)
        bundle = MessageBundle(
            source_id=m.source_id, tg_message_id=m.message_id, tg_sent_at=m.sent_at,
            received_at=m.received_at, body=m.text[:4000], has_media=m.has_media,
            urls=[i.url for i in infos] or rx.urls[:10], regex_hits=list(rx.keywords),
            regex_price_cents=rx.price_cents,
        )
        reason = None
        if not infos:
            reason = "no_link"
        elif rx.price_cents is None and not rx.mentioned_prices:
            reason = "no_price"
        if reason:
            self._note_drop(reason, m, rx)
            if self.cfg.store_all_raw:
                self.persister.submit(bundle)
            return

        fresh = [i for i in infos if not c.dedup.seen(f"{i.url_hash}|{rx.price_cents or 0}")]
        if not fresh:
            self.metrics.inc("duplicates")
            return

        pending: list = []
        handled = False
        fast = self._try_fast(rx, fresh)
        if fast is not None:
            facts, info = fast
            dec, _ = self._evaluate(mode, facts, m.received_at)
            if not dec.actionable:                                   # negativo: decide sem IA
                self._finalize(m, rx, mode, facts, info, bundle, pending, t_regex=t_regex)
                self.metrics.inc("fast_path")
                handled = True

        ai_failed = False
        if not handled:
            ai_failed = await self._ai_flow(m, rx, fresh, mode, bundle, pending, fast, t_regex)

        bundle.process_status = "processed" if bundle.offers else ("error" if ai_failed else "skipped")
        self.metrics.observe("decide_ms", (time.perf_counter() - m.received_perf) * 1000.0)
        self._submit_and_dispatch(bundle, pending)

    # ----------------------------------------------------------- helpers
    async def _store_urls(self, rx: RegexResult) -> list:
        out, seen = [], set()
        for u in rx.urls:
            info = urlmod.analyze(u, self.cache.domain_map, self.cache.shorteners)
            if info is not None and self.unshortener.needs_resolution(info):
                # encurtador sem destino legível: só o HTTP revela a loja (quando ligado)
                final = await self.unshortener.resolve(info.url)
                if final:
                    resolved = urlmod.analyze(final, self.cache.domain_map, self.cache.shorteners)
                    if resolved is not None:
                        info = resolved
            if info is not None and info.url_hash not in seen:
                seen.add(info.url_hash)
                out.append(info)
        out.sort(key=lambda i: i.store_id is None)      # loja conhecida primeiro (sort estável)
        return out

    def _note_drop(self, reason: str, m: IncomingMessage, rx: RegexResult) -> None:
        """Nada é descartado em silêncio: conta por motivo e mostra as primeiras amostras."""
        key = f"drop_{reason}"
        self.metrics.inc(key)
        n = self.metrics.counters[key]
        if n <= 10 or n % 50 == 0:
            log.info(
                "descartada [%s #%d] fonte=%s links=%s preços=%s | %r", reason, n, m.source_id,
                [u[:70] for u in rx.urls[:3]], rx.mentioned_prices[:3], m.text[:160].replace("\n", " ⏎ "),
            )

    def _try_fast(self, rx: RegexResult, infos: list):
        if len(infos) != 1 or rx.price_cents is None or rx.ambiguous:
            return None
        info = infos[0]
        ref = self.cache.products.lookup_alias(info.store_id, info.external_id, info.url_hash)
        if ref is None:
            return None
        facts = Facts(
            product=ref, store_id=info.store_id, price_cents=rx.price_cents,
            original_price_cents=rx.original_price_cents,
            condition=rx.condition_hint or "unknown", is_accessory=ref.is_accessory,
            title=ref.name, coupon=rx.coupon,
        )
        return facts, info

    def _evaluate(self, mode: str, facts: Facts, now: datetime) -> tuple:
        c = self.cache
        prod = facts.product
        baseline = c.prices.baseline(prod.id, now.timestamp(), c.settings) if prod else None
        subject = norm(" ".join(x for x in ((prod.name if prod else ""), facts.title) if x))
        verdict = c.rules.evaluate(subject, prod, facts.store_id, now)
        return decide(mode, c.settings, facts, baseline, verdict), baseline

    def _apply_pix_gate(self, dec: Decision, facts: Facts, now: datetime) -> None:
        if not dec.actionable:
            return
        if not dec.wants_pix:
            dec.decision = "alert_only"
            return
        ok, why = self.cache.pix.allow(
            self.cache.stores.get(facts.store_id), facts.price_cents, self.cache.settings, now.timestamp()
        )
        if ok:
            dec.decision = "alert_and_pix"
        else:
            dec.decision = "pix_blocked_by_limit"
            dec.reason += f" | Pix não gerado: {why}"

    async def _call_ai(self, text: str, infos: list, rx: RegexResult) -> AIResult:
        if self.ai is None:
            raise AIError("nenhum provedor de IA configurado")
        async with self._ai_sem:
            t0 = time.perf_counter()
            try:
                res = await asyncio.wait_for(
                    self.ai.extract(text, [i.url for i in infos], rx.all_prices, self.cache.categories.slugs()),
                    timeout=self.cfg.ai_timeout_s,
                )
            except asyncio.TimeoutError as e:
                raise AIError("timeout") from e
            self.metrics.observe("ai_ms", (time.perf_counter() - t0) * 1000.0)
            return res

    # ------------------------------------------------------- caminho com IA
    async def _ai_flow(self, m, rx, infos, mode, bundle, pending, fast, t_regex) -> bool:
        """Devolve True se a IA falhou."""
        try:
            res = await self._call_ai(m.text, infos, rx)
        except Exception as e:
            self.metrics.inc("ai_errors")
            log.warning("IA indisponível (%s)", e)
            if fast is not None:   # candidato a alerta sem confirmação: avisa, mas NUNCA gera Pix
                facts, info = fast
                self._finalize(m, rx, mode, facts, info, bundle, pending, t_regex=t_regex, degraded=True)
            elif len(infos) == 1 and rx.price_cents is not None:
                facts = Facts(
                    product=None, store_id=infos[0].store_id, price_cents=rx.price_cents,
                    original_price_cents=rx.original_price_cents,
                    condition=rx.condition_hint or "unknown", title=_title(m.text),
                    coupon=rx.coupon, note="IA indisponível",
                )
                self._finalize(m, rx, mode, facts, infos[0], bundle, pending, t_regex=t_regex)
            return True

        t_ai = _utcnow()
        self.metrics.inc("ai_calls")
        made = 0
        offers = list(res.offers)
        for i, o in enumerate(offers):
            idx = o.url_index if (o.url_index is not None and 0 <= o.url_index < len(infos)) else None
            explicit = idx is not None
            if idx is None:
                if len(infos) == 1 or len(offers) == 1:      # uma oferta só: vale o melhor link
                    idx, explicit = 0, True
                elif len(offers) == len(infos):              # palpite posicional (não grava atalho)
                    idx = i
            if idx is None or o.price_cents is None or not o.product_name:
                continue
            info = infos[idx]
            ref = self._resolve_product(o, info, bundle, explicit=explicit)
            cond = o.condition if o.condition in _CONDITIONS else "unknown"
            if rx.condition_hint and cond in ("new", "unknown"):
                cond = rx.condition_hint            # regex é mais conservador com "usado"
            facts = Facts(
                product=ref, store_id=info.store_id, price_cents=o.price_cents,
                original_price_cents=o.original_price_cents, condition=cond,
                is_accessory=o.is_accessory, title=o.product_name, coupon=o.coupon or rx.coupon,
                price_reliable=o.price_reliable, note=o.price_note,
            )
            self._finalize(m, rx, mode, facts, info, bundle, pending,
                           t_regex=t_regex, t_ai=t_ai, ai_offer=o, ai_res=res)
            made += 1
        if made == 0:
            self.metrics.inc("ai_no_offer")
            log.info(
                "IA não devolveu oferta aproveitável (ofertas=%d, links=%d) | %r", len(offers), len(infos),
                [(o.product_name[:30], o.price_cents, o.url_index, o.price_reliable) for o in offers[:3]],
            )
        return False

    def _resolve_product(self, o: AIOffer, info, bundle: MessageBundle, explicit: bool) -> Optional[ProductRef]:
        c = self.cache
        toks = key_tokens(o.brand, o.model, o.variant) or key_tokens(o.product_name)
        if not toks:
            return None
        key = canonical_key_from_tokens(toks)
        ref = c.products.get_by_key(key) or c.products.find_similar(o.brand, toks)
        if ref is None:
            ref = ProductRef(
                id=str(uuid4()), key=key, name=o.product_name.strip()[:160],
                brand=o.brand, category_id=c.categories.id_for_slug(o.category_slug),
                is_accessory=bool(o.is_accessory),
            )
            c.products.add(ref)
            bundle.new_products.append(NewProduct(
                id=ref.id, canonical_key=key, canonical_name=ref.name, brand=o.brand, model=o.model,
                category_id=ref.category_id, attributes={"variant": o.variant} if o.variant else {},
                is_accessory=ref.is_accessory,
            ))
            self.metrics.inc("new_products")
        if explicit and o.price_reliable and o.confidence >= self.cfg.alias_min_confidence:
            self._learn_alias(info, ref, bundle)
        return ref

    def _learn_alias(self, info, ref: ProductRef, bundle: MessageBundle) -> None:
        c = self.cache
        if info.store_id and info.external_id and c.products.set_alias_ext(info.store_id, info.external_id, ref.id):
            bundle.new_aliases.append(NewAlias("ext", ref.id, store_id=info.store_id, external_id=info.external_id))
        if c.products.set_alias_url(info.url_hash, ref.id):
            bundle.new_aliases.append(NewAlias("url", ref.id, store_id=info.store_id, url_hash=info.url_hash))

    # ------------------------------------------------------------ decisão
    def _finalize(self, m, rx, mode, facts: Facts, info, bundle, pending, *, t_regex,
                  t_ai=None, ai_offer: Optional[AIOffer] = None, ai_res: Optional[AIResult] = None,
                  degraded: bool = False) -> None:
        c = self.cache
        now = m.received_at

        dec, _baseline = self._evaluate(mode, facts, now)      # ANTES de gravar o novo preço
        if degraded and dec.actionable:
            dec.wants_pix = False
            dec.reason += " | sem confirmação da IA (Pix suprimido)"
        self._apply_pix_gate(dec, facts, now)

        prod = facts.product
        point: Optional[PricePoint] = None
        if (prod is not None and facts.price_reliable and not facts.is_accessory
                and not prod.is_accessory and facts.condition in ("new", "unknown")):
            inserted, excluded = c.prices.record(prod.id, facts.price_cents, facts.store_id, now.timestamp(), c.settings)
            if inserted:
                point = PricePoint(prod.id, facts.store_id, facts.price_cents, now, mode == "learning", excluded)

        ai_json = None
        if ai_offer is not None:
            ai_json = asdict(ai_offer)
            ai_json["latency_ms"] = round(ai_res.latency_ms, 1) if ai_res else None

        bundle.offers.append(OfferRecord(
            source_id=m.source_id, store_id=facts.store_id,
            product_id=prod.id if prod else None, url=info.url, url_hash=info.url_hash,
            title_raw=(facts.title or "")[:300] or None, price_cents=facts.price_cents,
            original_price_cents=facts.original_price_cents,
            item_condition=facts.condition if facts.condition in _CONDITIONS else "unknown",
            is_accessory=facts.is_accessory or bool(prod and prod.is_accessory),
            coupon=facts.coupon, keywords=list(rx.keywords), ai_json=ai_json,
            ai_model=ai_res.model if ai_res else None,
            ai_confidence=ai_offer.confidence if ai_offer else None,
            learning_phase=(mode == "learning"), baseline_cents=dec.baseline_cents,
            discount_pct=dec.discount_pct, decision=dec.decision,
            decision_reason=dec.reason[:500] or None, matched_rule_id=dec.rule_id,
            tg_sent_at=m.sent_at, received_at=m.received_at, regex_done_at=t_regex,
            ai_done_at=t_ai, decided_at=_utcnow(), price_point=point,
        ))
        if dec.actionable:
            pending.append((len(bundle.offers) - 1, self._action_event(facts, dec, info)))

    def _store_label(self, store_id: Optional[str], host: str) -> str:
        """Nome de exibição da loja: `stores.name` > store_id > host do link."""
        st = self.cache.stores.get(store_id) if store_id else None
        if st is not None and st.name:
            return st.name
        return store_id or host

    def _action_event(self, facts: Facts, dec: Decision, info) -> ActionEvent:
        name = facts.product.name if facts.product else facts.title
        price = fmt_brl(facts.price_cents)
        store = self._store_label(facts.store_id, info.host)
        sev = dec.severity or "high"
        if sev == "critical" and not self.cache.settings.critical_alerts_enabled:
            sev = "high"
        if dec.kind == "bug":
            title = f"🚨 BUG -{(dec.discount_pct or 0):.0f}%: {name}"[:200]
        else:
            title = f"⭐ {name}: {price}"[:200]
        base = f" (média {fmt_brl(dec.baseline_cents)})" if dec.baseline_cents else ""
        body = f"{price} em {store}{base}\n{info.url}"
        return ActionEvent(
            kind=dec.kind or "priority", severity=sev, decision=dec.decision,
            wants_pix=dec.decision == "alert_and_pix", title=title, body=body,
            payload={
                "url": info.url, "store_id": facts.store_id, "product": name,
                "price_cents": facts.price_cents, "baseline_cents": dec.baseline_cents,
                "discount_pct": dec.discount_pct, "rule_id": dec.rule_id, "reason": dec.reason,
            },
        )

    # ------------------------------------------------------- saída
    def _submit_and_dispatch(self, bundle: MessageBundle, pending: list) -> None:
        fut = self.persister.submit(bundle)
        for idx, ev in pending:
            ev.offer_id = _offer_id_getter(fut, idx)
            task = asyncio.create_task(self._dispatch(ev))
            self._bg.add(task)
            task.add_done_callback(self._bg.discard)
        self.metrics.inc("offers", len(bundle.offers))
        if pending:
            self.metrics.inc("alerts", len(pending))

    async def _dispatch(self, ev: ActionEvent) -> None:
        try:
            await self.dispatcher.on_action(ev)
        except Exception:
            log.exception("falha ao despachar alerta")
