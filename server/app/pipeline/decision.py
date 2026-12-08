"""Motor de decisão (puro). Ordem de avaliação:

  1. paused                      -> ignored_paused
  2. preço não confiável (IA)    -> ignored_not_cheap
  3. learning                    -> ignored_learning   (baseline/desconto ainda são calculados
                                                        e gravados: dá para ver o que SERIA pego)
  4. acessório                   -> ignored_accessory
  5. usado/recondicionado        -> ignored_condition
  6. regra de bloqueio           -> ignored_blocked
  7. regra de prioridade / bug   -> alerta
  8. sem baseline confiável      -> ignored_no_baseline
  9. senão                       -> ignored_not_cheap
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from app.core.cache import Baseline, RuleVerdict
from app.core.models import ProductRef, Rule, SettingsSnapshot

ALERT_DECISIONS = ("alert_only", "alert_and_pix", "pix_blocked_by_limit")


@dataclass
class Facts:
    product: Optional[ProductRef]
    store_id: Optional[str]
    price_cents: int
    original_price_cents: Optional[int] = None
    condition: str = "unknown"          # new | used | refurbished | unknown
    is_accessory: bool = False
    title: str = ""
    coupon: Optional[str] = None
    price_reliable: bool = True
    note: Optional[str] = None


@dataclass
class Decision:
    decision: str
    reason: str
    baseline_cents: Optional[int] = None
    discount_pct: Optional[float] = None
    rule_id: Optional[int] = None
    kind: Optional[str] = None          # bug | priority
    severity: Optional[str] = None      # critical | high
    wants_pix: bool = False

    @property
    def actionable(self) -> bool:
        return self.kind is not None


def discount_pct(baseline_cents: int, price_cents: int) -> float:
    return (baseline_cents - price_cents) / baseline_cents * 100.0


def _priority_satisfied(rule: Rule, price: int, disc: Optional[float], base_ok: bool, s: SettingsSnapshot) -> bool:
    """Todos os critérios preenchidos da regra precisam bater (AND).
    Sem critério próprio, vale o piso global bug_threshold_pct."""
    has_criterion = False
    if rule.min_discount_pct is not None:
        has_criterion = True
        if not base_ok or disc is None or disc < rule.min_discount_pct:
            return False
    if rule.max_price_cents is not None:
        has_criterion = True
        if price > rule.max_price_cents:
            return False
    if not has_criterion:
        return base_ok and disc is not None and disc >= s.bug_threshold_pct
    return True


def decide(mode: str, s: SettingsSnapshot, facts: Facts, baseline: Optional[Baseline], verdict: RuleVerdict) -> Decision:
    base_ok = bool(baseline and baseline.reliable)
    disc = discount_pct(baseline.value_cents, facts.price_cents) if baseline else None
    d = Decision(
        decision="ignored_not_cheap", reason="",
        baseline_cents=baseline.value_cents if baseline else None,
        discount_pct=round(disc, 2) if disc is not None else None,
    )

    if mode == "paused":
        d.decision, d.reason = "ignored_paused", "sistema pausado"
        return d
    if not facts.price_reliable:
        d.reason = f"IA: preço não confiável ({facts.note or 'sem detalhe'})"
        return d
    if mode == "learning":
        d.decision, d.reason = "ignored_learning", "modo aprendizado: apenas coleta"
        return d
    if facts.is_accessory or (facts.product and facts.product.is_accessory):
        d.decision, d.reason = "ignored_accessory", "acessório/peça"
        return d
    if facts.condition in ("used", "refurbished"):
        d.decision, d.reason = "ignored_condition", f"condição: {facts.condition}"
        return d
    if verdict.block is not None:
        d.decision, d.rule_id = "ignored_blocked", verdict.block.id
        d.reason = f"bloqueado por regra #{verdict.block.id}"
        return d

    is_bug = base_ok and disc is not None and disc >= s.bug_threshold_pct
    prio = None
    for r in sorted(verdict.priorities, key=lambda x: (x.action != "notify_and_pix", x.id)):
        if _priority_satisfied(r, facts.price_cents, disc, base_ok, s):
            prio = r
            break

    if is_bug:
        d.kind, d.severity, d.wants_pix = "bug", "critical", True
        d.decision, d.rule_id = "alert_only", prio.id if prio else None
        d.reason = f"{disc:.0f}% abaixo da baseline (limite {s.bug_threshold_pct:.0f}%)"
        return d
    if prio is not None:
        d.kind, d.severity = "priority", "high"
        d.wants_pix = prio.action == "notify_and_pix"
        d.decision, d.rule_id = "alert_only", prio.id
        d.reason = f"prioridade (regra #{prio.id})"
        return d

    if not base_ok:
        d.decision = "ignored_no_baseline"
        d.reason = "sem baseline confiável para este produto" if facts.product else "produto não identificado"
        return d
    d.reason = f"desconto {disc:.0f}% < limite {s.bug_threshold_pct:.0f}%"
    return d
