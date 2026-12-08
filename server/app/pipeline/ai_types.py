"""Tipos da camada de IA (sem dependências externas, para testar o pipeline com fakes)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol


class AIError(Exception):
    pass


@dataclass
class AIOffer:
    url_index: Optional[int]
    product_name: str
    brand: Optional[str] = None
    model: Optional[str] = None
    variant: Optional[str] = None
    category_slug: Optional[str] = None
    price_cents: Optional[int] = None
    original_price_cents: Optional[int] = None
    condition: str = "unknown"
    is_accessory: bool = False
    price_reliable: bool = True
    price_note: Optional[str] = None
    coupon: Optional[str] = None
    confidence: float = 0.0


@dataclass
class AIResult:
    offers: list = field(default_factory=list)
    model: str = ""
    latency_ms: float = 0.0
    raw: Optional[dict] = None


class AIProvider(Protocol):
    model: str

    async def extract(
        self, text: str, urls: list, price_hints: list, categories: list
    ) -> AIResult: ...

    async def complete_json(self, system: str, user: str, max_tokens: int = 1200) -> dict: ...
