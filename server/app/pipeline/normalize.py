"""Normalização de produtos: tokens, chave canônica e similaridade.

A chave é um conjunto ORDENADO de tokens (marca + modelo + variante), então
"Galaxy S24 256GB Samsung" e "Samsung Galaxy S24 256 GB" geram a mesma chave.
Cor e palavras de marketing ficam de fora de propósito: não fragmentam o histórico.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

from app.pipeline.regex_layer import norm

_STOP = frozenset({"de", "da", "do", "das", "dos", "com", "para", "e", "o", "a", "os", "as", "em", "um", "uma", "por"})
_UNIT = re.compile(r"(\d)\s+(gb|tb|mb|hz|khz|mah|kg|ml|mm|cm|pol|w|v|l)\b")
_POL = re.compile(r"\bpolegadas?\b")


def key_tokens(*parts: Optional[str]) -> frozenset:
    s = " ".join(p for p in parts if p)
    s = norm(s).replace("+", " plus ").replace('"', " pol ")
    s = _POL.sub("pol", s)
    s = _UNIT.sub(r"\1\2", s)
    toks = re.findall(r"[a-z0-9]+", s)
    return frozenset(t for t in toks if t not in _STOP)


def canonical_key_from_tokens(tokens: Iterable[str]) -> str:
    return "-".join(sorted(set(tokens)))[:200]


def canonical_key(*parts: Optional[str]) -> str:
    return canonical_key_from_tokens(key_tokens(*parts))


def numeric_tokens(tokens: Iterable[str]) -> frozenset:
    return frozenset(t for t in tokens if any(ch.isdigit() for ch in t))


# Palavras que mudam o produto (e o preço) de forma relevante: precisam ser idênticas.
VARIANT_WORDS = frozenset(
    {"pro", "max", "ultra", "plus", "mini", "lite", "fe", "slim", "se", "air", "ti", "super",
     "xt", "xtx", "xl", "neo", "turbo", "edge", "prime", "gt", "digital", "oled", "qled"}
)


def similarity(a: frozenset, b: frozenset) -> float:
    """Jaccard, mas só funde se tokens com número (modelo, capacidade) e palavras de
    variante (Pro, Ultra, Plus, Slim...) forem idênticos. Na dúvida, NÃO funde:
    produto duplicado só fragmenta histórico; fusão errada gera falso bug."""
    if not a or not b:
        return 0.0
    if numeric_tokens(a) != numeric_tokens(b):
        return 0.0
    if (a & VARIANT_WORDS) != (b & VARIANT_WORDS):
        return 0.0
    return len(a & b) / len(a | b)
