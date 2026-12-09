"""Tipos compartilhados. Sem dependências externas (testável em isolamento)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Awaitable, Callable, Optional


# --------------------------------------------------------------------- config
@dataclass(frozen=True)
class SettingsSnapshot:
    """Retrato de app_settings (+ fim do aprendizado) mantido na RAM."""

    mode: str = "paused"                      # paused | learning | hunting
    learning_session_id: Optional[int] = None
    learning_ends_at: Optional[datetime] = None
    bug_threshold_pct: float = 60.0
    baseline_method: str = "median"           # median | mean
    baseline_window_days: int = 30
    min_samples: int = 5
    min_distinct_days: int = 2
    vague_cheap_discount_pct: float = 30.0
    pix_enabled: bool = True
    pix_max_amount_cents: int = 50_000
    pix_daily_order_limit: int = 10
    critical_alerts_enabled: bool = True


@dataclass(frozen=True)
class StoreInfo:
    id: str
    domains: tuple
    pix_enabled: bool = False
    max_unpaid_per_hour: int = 2
    max_unpaid_per_day: int = 5
    is_active: bool = True
    name: Optional[str] = None                 # rótulo bonito para o alerta ("KaBuM!")


@dataclass(frozen=True)
class CategoryInfo:
    id: int
    slug: str
    parent_id: Optional[int]
    keywords: tuple = ()


@dataclass(frozen=True)
class ProductRef:
    id: str
    key: str
    name: str
    brand: Optional[str] = None
    category_id: Optional[int] = None
    is_accessory: bool = False


@dataclass(frozen=True)
class Rule:
    id: int
    rule_type: str                            # block | priority
    match_type: str                           # category | keyword | product | store
    keyword: Optional[str] = None
    category_id: Optional[int] = None
    product_id: Optional[str] = None
    store_id: Optional[str] = None
    min_discount_pct: Optional[float] = None
    max_price_cents: Optional[int] = None
    action: str = "notify"                    # notify | notify_and_pix
    expires_at: Optional[datetime] = None


@dataclass
class SourceRef:
    id: int
    chat_id: int
    title: Optional[str] = None


# ------------------------------------------------------------------- entrada
@dataclass
class IncomingMessage:
    source_id: int
    chat_id: int
    message_id: int
    sent_at: datetime
    received_at: datetime
    received_perf: float
    text: str
    extra_urls: list = field(default_factory=list)     # links de entidades/botões
    struck_texts: list = field(default_factory=list)   # trechos riscados (preço antigo)
    has_media: bool = False


# -------------------------------------------------------------- persistência
@dataclass
class PricePoint:
    product_id: str
    store_id: Optional[str]
    price_cents: int
    observed_at: datetime
    learning_phase: bool
    exclude_from_baseline: bool


@dataclass
class NewProduct:
    id: str
    canonical_key: str
    canonical_name: str
    brand: Optional[str]
    model: Optional[str]
    category_id: Optional[int]
    attributes: dict
    is_accessory: bool


@dataclass
class NewAlias:
    kind: str                                 # ext | url
    product_id: str
    store_id: Optional[str] = None
    external_id: Optional[str] = None
    url_hash: Optional[str] = None


@dataclass
class OfferRecord:
    source_id: int
    store_id: Optional[str]
    product_id: Optional[str]
    url: Optional[str]
    url_hash: Optional[str]
    title_raw: Optional[str]
    price_cents: int
    original_price_cents: Optional[int]
    item_condition: str
    is_accessory: bool
    coupon: Optional[str]
    keywords: list
    ai_json: Optional[dict]
    ai_model: Optional[str]
    ai_confidence: Optional[float]
    learning_phase: bool
    baseline_cents: Optional[int]
    discount_pct: Optional[float]
    decision: str
    decision_reason: Optional[str]
    matched_rule_id: Optional[int]
    tg_sent_at: Optional[datetime]
    received_at: Optional[datetime]
    regex_done_at: Optional[datetime]
    ai_done_at: Optional[datetime]
    decided_at: Optional[datetime]
    price_point: Optional[PricePoint] = None


@dataclass
class MessageBundle:
    """Tudo que uma mensagem gera; gravado numa única transação."""

    source_id: int
    tg_message_id: int
    tg_sent_at: datetime
    received_at: datetime
    body: str
    has_media: bool
    urls: list
    regex_hits: list
    regex_price_cents: Optional[int]
    process_status: str = "skipped"           # pending | processed | skipped | error
    offers: list = field(default_factory=list)
    new_products: list = field(default_factory=list)
    new_aliases: list = field(default_factory=list)


@dataclass
class ActionEvent:
    """Disparado na hora (RAM) quando uma oferta merece alerta/Pix."""

    kind: str                                 # bug | priority
    severity: str                             # critical | high | normal
    decision: str                             # alert_only | alert_and_pix | pix_blocked_by_limit
    wants_pix: bool
    title: str
    body: str
    payload: dict
    # resolve para o id da oferta quando a gravação no banco terminar
    offer_id: Optional[Callable[[], Awaitable[Optional[int]]]] = None
