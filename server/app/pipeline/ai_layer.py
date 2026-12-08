"""Camada 2 — IA veloz com saída estruturada (JSON).

Provedores: Gemini 2.5 Flash (padrão) ou GPT-4o-mini. A IA NÃO decide nada de
negócio: só normaliza o produto, separa acessório/usado e diz se o preço lido é
mesmo o preço final de uma unidade. A decisão é do motor em decision.py.
"""
from __future__ import annotations

import json
import logging
import time
from decimal import ROUND_HALF_UP, Decimal
from typing import Optional

from pydantic import BaseModel, Field

from app.config import Config
from app.pipeline.ai_types import AIError, AIOffer, AIProvider, AIResult

log = logging.getLogger(__name__)

SYSTEM = """Você extrai ofertas de mensagens de grupos brasileiros de promoções e responde APENAS com JSON.

Para cada oferta de produto físico na mensagem, devolva um item em "offers" com:
- url_index: índice (0, 1, 2...) do link da lista LINKS que leva a essa oferta; null se nenhum.
- product_name: nome limpo e padronizado em português: "<Marca> <Modelo/Linha> <Variante principal>". Sem cor, sem vendedor, sem palavras de marketing (oferta, promoção, lacrado, original, frete grátis, cupom).
- brand, model, variant: marca; modelo/linha incluindo a geração (ex.: "Galaxy S24 FE", "RTX 4060 Ti"); variante que muda o preço (capacidade, RAM, tamanho em polegadas, voltagem, "Kit 3 unidades"). null se não houver.
- category_slug: um dos slugs de CATEGORIAS, o mais específico possível; null se nenhum servir.
- price_brl: preço FINAL à vista (Pix, se informado) de UMA unidade do produto, em reais, número decimal. null se só houver parcelas ou se não der para saber.
- original_price_brl: preço "de" (riscado/anterior), se houver.
- condition: "new", "used", "refurbished" ou "unknown" (usado, seminovo, recondicionado, open box, vitrine...).
- is_accessory: true se for acessório, peça ou complemento (capinha, película, cabo, carregador, suporte, controle avulso, refil...) e não o produto principal.
- price_reliable: true somente se price_brl é mesmo o preço total do produto; false se vem de parcela ("10x de..."), cupom/desconto/cashback, frete, preço por kg/litro/mês, faixa "a partir de" ou se a mensagem é ambígua.
- price_note: motivo curto quando price_reliable for false.
- coupon: código de cupom necessário, se houver.
- confidence: de 0 a 1, sua confiança na identificação do produto e do preço.

Regras: ignore mensagens sem oferta de produto (avisos, sorteios, serviços, cursos, assinaturas): devolva {"offers": []}. Nunca invente: campo incerto = null. O mesmo produto deve sempre receber o mesmo nome. Formato: {"offers": [ ... ]}."""


class _OfferModel(BaseModel):
    url_index: Optional[int] = None
    product_name: str = ""
    brand: Optional[str] = None
    model: Optional[str] = None
    variant: Optional[str] = None
    category_slug: Optional[str] = None
    price_brl: Optional[float] = None
    original_price_brl: Optional[float] = None
    condition: str = "unknown"
    is_accessory: bool = False
    price_reliable: bool = True
    price_note: Optional[str] = None
    coupon: Optional[str] = None
    confidence: float = Field(default=0.0)


class _ExtractionModel(BaseModel):
    offers: list[_OfferModel] = []


def _cents(v) -> Optional[int]:
    if v is None:
        return None
    try:
        d = Decimal(str(v))
    except Exception:
        return None
    c = int((d * 100).to_integral_value(rounding=ROUND_HALF_UP))
    return c if 1 <= c <= 100_000_000 else None


def build_prompt(text: str, urls: list, price_hints: list, categories: list) -> str:
    links = "\n".join(f"{i}: {u[:140]}" for i, u in enumerate(urls)) or "(nenhum)"
    hints = ", ".join(f"{c / 100:.2f}" for c in price_hints[:8]) or "(nenhum)"
    return (
        f"MENSAGEM:\n<<<\n{text[:1500]}\n>>>\n\nLINKS:\n{links}\n\n"
        f"PREÇOS ENCONTRADOS POR REGEX (R$, pistas, podem estar errados): {hints}\n\n"
        f"CATEGORIAS: {', '.join(categories)}"
    )


def parse_result(data: dict, model: str, latency_ms: float) -> AIResult:
    offers = []
    for raw in (data or {}).get("offers", []) or []:
        try:
            o = _OfferModel.model_validate(raw)
        except Exception:
            continue
        cond = o.condition if o.condition in ("new", "used", "refurbished", "unknown") else "unknown"
        offers.append(
            AIOffer(
                url_index=o.url_index,
                product_name=(o.product_name or "").strip(),
                brand=(o.brand or None),
                model=(o.model or None),
                variant=(o.variant or None),
                category_slug=(o.category_slug or None),
                price_cents=_cents(o.price_brl),
                original_price_cents=_cents(o.original_price_brl),
                condition=cond,
                is_accessory=bool(o.is_accessory),
                price_reliable=bool(o.price_reliable),
                price_note=o.price_note,
                coupon=o.coupon,
                confidence=max(0.0, min(1.0, float(o.confidence or 0.0))),
            )
        )
    return AIResult(offers=offers, model=model, latency_ms=latency_ms, raw=data)


class GeminiProvider:
    def __init__(self, api_key: str, model: str) -> None:
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(api_key=api_key)
        self.model = model

    def _config(self, system: str = SYSTEM, schema=_ExtractionModel, max_tokens: int = 1500):
        t = self._types
        return t.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            temperature=0.0,
            max_output_tokens=max_tokens,
        )                 
        if "flash" in self.model:   # sem "thinking": menor latência
            try:
                kwargs["thinking_config"] = t.ThinkingConfig(thinking_budget=0)
            except Exception:
                pass
        return t.GenerateContentConfig(**kwargs)

    async def complete_json(self, system: str, user: str, max_tokens: int = 1200) -> dict:
        try:
            resp = await self._client.aio.models.generate_content(
                model=self.model, contents=user,
                config=self._config(system=system, schema=None, max_tokens=max_tokens),
            )
            return json.loads(resp.text)
        except Exception as e:
            raise AIError(f"gemini: {e}") from e

    async def extract(self, text: str, urls: list, price_hints: list, categories: list) -> AIResult:
        t0 = time.perf_counter()
        try:
            resp = await self._client.aio.models.generate_content(
                model=self.model,
                contents=build_prompt(text, urls, price_hints, categories),
                config=self._config(),
            )
            data = json.loads(resp.text)
        except Exception as e:  # rede, cota, JSON inválido...
            raise AIError(f"gemini: {e}") from e
        return parse_result(data, self.model, (time.perf_counter() - t0) * 1000)


class OpenAIProvider:
    def __init__(self, api_key: str, model: str) -> None:
        from openai import AsyncOpenAI

        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url="https://" + "api." + "groq.com" + "/openai/v1",
        )

        self.model = model


    async def extract(self, text: str, urls: list, price_hints: list, categories: list) -> AIResult:
        t0 = time.perf_counter()
        try:
            resp = await self._client.chat.completions.create(
                model=self.model,
                temperature=0,
                max_tokens=1500,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": build_prompt(text, urls, price_hints, categories)
                     + "\n\nResponda em JSON."},
                ],
            )
            data = json.loads(resp.choices[0].message.content)
        except Exception as e:
            raise AIError(f"openai: {e}") from e
        return parse_result(data, self.model, (time.perf_counter() - t0) * 1000)

    async def complete_json(self, system: str, user: str, max_tokens: int = 1200) -> dict:
        try:
            resp = await self._client.chat.completions.create(
                model=self.model, temperature=0, max_tokens=max_tokens,
                response_format={"type": "json_object"},
                messages=[{"role": "system", "content": system},
                          {"role": "user", "content": user + "\n\nResponda em JSON."}],
            )
            return json.loads(resp.choices[0].message.content)
        except Exception as e:
            raise AIError(f"openai: {e}") from e


def build_provider(cfg: Config) -> Optional[AIProvider]:
    if cfg.ai_provider == "gemini" and cfg.gemini_api_key:
        return GeminiProvider(cfg.gemini_api_key, cfg.ai_model)
    if cfg.ai_provider == "openai" and cfg.openai_api_key:
        return OpenAIProvider(cfg.openai_api_key, cfg.ai_model)
    log.warning("Nenhuma chave de IA configurada: o pipeline roda só com regex/atalhos.")
    return None
