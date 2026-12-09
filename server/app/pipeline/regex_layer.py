"""Camada 1 — extração por regex (microssegundos, sem I/O).

Extrai de uma mensagem: links, preço principal, preço antigo, palavras-chave
(bug, erro, corre, cupom...), cupom e dica de condição (usado/recondicionado).

Princípio: na dúvida, marcar `ambiguous=True`. Mensagem ambígua nunca usa o
caminho rápido; vai para a IA decidir qual preço vale.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable, Optional


# ------------------------------------------------------------- normalização
def strip_accents(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def norm(s: str) -> str:
    """minúsculas, sem acentos, espaços colapsados."""
    return re.sub(r"\s+", " ", strip_accents(s).lower()).strip()


def fmt_brl(cents: int) -> str:
    s = f"{cents / 100:,.2f}"
    return "R$ " + s.replace(",", "X").replace(".", ",").replace("X", ".")


# --------------------------------------------------------------------- URLs
_URL_RE = re.compile(r"https?://[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+", re.I)
# Link "cru" (sem esquema), como os canais costumam colar. Só os hosts que sabemos tratar.
_BARE_RE = re.compile(
    r"(?<![\w/@.\-])("
    r"(?:amzn\.to|amzn\.com|a\.co|meli\.la|shope\.ee|shp\.ee|s\.shopee\.com\.br|"
    r"bit\.ly|tidd\.ly|cutt\.ly|cutt\.us|tinyurl\.com|tiny\.cc|is\.gd|v\.gd|rb\.gy|"
    r"rebrand\.ly|t\.ly|shorturl\.at|s\.id|clck\.ru|goo\.gl|migre\.me|encurtador\.com\.br|"
    r"encurta\.net|encurt\.li|abre\.ai|prf\.hn|awin1\.com)/[A-Za-z0-9_\-.]{3,}"
    r"|(?:www\.)?(?:amazon\.com\.br|mercadolivre\.com(?:\.br)?|shopee\.com\.br|"
    r"kabum\.com(?:\.br)?|terabyteshop\.com(?:\.br)?|pichau\.com(?:\.br)?|"
    r"magazineluiza\.com\.br|magalu\.com|americanas\.com\.br|aliexpress\.com|"
    r"pt\.aliexpress\.com)/[A-Za-z0-9_\-./]{3,}"
    r")",
    re.I,
)
_URL_TRAIL = ".,;:!?)]}'*"


def extract_urls(text: str, extra: Iterable[str] = ()) -> list:
    out: list = []
    seen: set = set()

    def add(u: str) -> None:
        u = u.rstrip(_URL_TRAIL)
        if len(u) < 12:
            return
        k = u.lower()
        if k not in seen:
            seen.add(k)
            out.append(u)

    for m in _URL_RE.finditer(text):
        add(m.group(0))
    for m in _BARE_RE.finditer(text):
        add("https://" + m.group(1))
    for u in extra:
        if u:
            add(u.strip())
    return out


# ------------------------------------------------------------------- preços
_PRICE_RS = re.compile(
    r"R\$\s*(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)", re.I
)
_PRICE_BARE = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})*,\d{2})(?!\d)")

_IGNORE_BEFORE = re.compile(
    r"(?:desconto|cupom|cashback|frete|acima|abaixo|minimo|maximo|economize|economia|"
    r"credito|bonus|reembolso|ganhe|volta)\s*(?:de|em|ate|:|-)?\s*$"
)
_IGNORE_AFTER = re.compile(r"^\s*(?:de\s+)?(?:off\b|desconto|cashback|de volta|no frete)")
_INSTALL_BEFORE = re.compile(r"(?:\b\d{1,2}\s*x|parcelas?|parcelad[oa]s?)\s*(?:de)?\s*$")
_INSTALL_AFTER = re.compile(r"^\s*(?:/\s*mes|por mes|mensais|ao mes)")
_ORIG_BEFORE = re.compile(r"\b(?:de|era|antes)\s*[:\-]?\s*$")
_NOT_ORIG = re.compile(r"(?:preco|valor|total|custo|ate|partir|parcela|parcelas|cada|unidade)\s+de\s*$")
_PRIMARY_BEFORE = re.compile(
    r"\b(?:por|apenas|somente|so|ficou|ficando|custa|agora|pix|a vista|preco)\s*[:\-]?\s*$"
)
_PRIMARY_AFTER = re.compile(r"^\s*(?:no pix|via pix|a vista)")


def to_cents(raw: str) -> Optional[int]:
    s = raw.strip()
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        d = Decimal(s)
    except Exception:
        return None
    cents = int((d * 100).to_integral_value(rounding=ROUND_HALF_UP))
    return cents if 1 <= cents <= 100_000_000 else None   # R$ 0,01 .. R$ 1.000.000


@dataclass(frozen=True)
class PriceHit:
    cents: int
    kind: str   # primary | normal | original | installment | ignore


def _classify(text: str, m: "re.Match") -> str:
    before = norm(text[max(0, m.start() - 32): m.start()])
    after = norm(text[m.end(): m.end() + 28])
    if _IGNORE_BEFORE.search(before) or _IGNORE_AFTER.search(after):
        return "ignore"
    if _INSTALL_BEFORE.search(before) or _INSTALL_AFTER.search(after):
        return "installment"
    if _ORIG_BEFORE.search(before) and not _NOT_ORIG.search(before):
        return "original"
    if _PRIMARY_BEFORE.search(before) or _PRIMARY_AFTER.search(after):
        return "primary"
    return "normal"


def find_prices(text: str, struck: Iterable[str] = ()) -> list:
    struck_cents: set = set()
    for t in struck:
        for m in _PRICE_RS.finditer(t):
            c = to_cents(m.group(1))
            if c:
                struck_cents.add(c)

    matches = list(_PRICE_RS.finditer(text))
    if not matches:   # sem "R$": aceita 1.299,90 solto (vírgula decimal obrigatória)
        matches = list(_PRICE_BARE.finditer(text))

    hits = []
    for m in matches:
        c = to_cents(m.group(1))
        if c is None:
            continue
        kind = _classify(text, m)
        if c in struck_cents and kind in ("normal", "primary"):
            kind = "original"
        hits.append(PriceHit(c, kind))
    return hits


# ------------------------------------------------------- palavras-chave etc.
KEYWORDS = (
    "promobug", "bugou", "bugado", "bug", "erro de precificacao", "erro de preco",
    "preco errado", "erro", "corre", "corra", "correr", "cupom", "relampago",
    "tombou", "despencou", "baixou", "menor preco", "queima", "liquida",
)
BUG_WORDS = frozenset(
    {"promobug", "bugou", "bugado", "bug", "erro de precificacao", "erro de preco",
     "preco errado", "erro"}
)
_KW_RE = re.compile(
    r"(?<![a-z0-9])("
    + "|".join(re.escape(k) for k in sorted(KEYWORDS, key=len, reverse=True))
    + r")(?![a-z0-9])"
)
_COUPON_RE = re.compile(r"(?i:cupom)(?:\s+de\s+desconto)?\s*[:\-–]?\s*([A-Z0-9]{4,20})\b")
_USED_RE = re.compile(r"\b(?:usad[oa]s?|seminov[oa]s?|segunda mao)\b")
_REFURB_RE = re.compile(
    r"\b(?:recondicionad[oa]s?|reembalad[oa]s?|renovad[oa]s?|open ?box|vitrine|mostruario|outlet)\b"
)


@dataclass
class RegexResult:
    urls: list = field(default_factory=list)
    price_cents: Optional[int] = None
    original_price_cents: Optional[int] = None
    all_prices: list = field(default_factory=list)
    mentioned_prices: list = field(default_factory=list)   # QUALQUER valor em R$ (parcela, cupom...)
    ambiguous: bool = False
    keywords: list = field(default_factory=list)
    bug_language: bool = False
    coupon: Optional[str] = None
    condition_hint: Optional[str] = None      # used | refurbished | None

    @property
    def has_signal(self) -> bool:
        return bool(self.urls) and (self.price_cents is not None or bool(self.mentioned_prices))


def extract(text: str, extra_urls: Iterable[str] = (), struck_texts: Iterable[str] = ()) -> RegexResult:
    urls = extract_urls(text, extra_urls)
    hits = find_prices(text, struck_texts)

    primary = [h.cents for h in hits if h.kind == "primary"]
    normal = [h.cents for h in hits if h.kind == "normal"]
    originals = [h.cents for h in hits if h.kind == "original"]
    pool = sorted(set(primary or normal))
    forced_ambiguous = False
    if not pool and originals:       # só existe um "de R$ X": é o preço da oferta; a IA confirma
        pool, originals, forced_ambiguous = sorted(set(originals)), [], True

    price = pool[0] if pool else None
    ambiguous = len(pool) > 1 or forced_ambiguous
    original = max(originals) if originals else None
    if original is not None and (price is None or original <= price):
        original = None

    nt = norm(text)
    kws = list(dict.fromkeys(_KW_RE.findall(nt)))
    cm = _COUPON_RE.search(text)

    cond = None
    if _USED_RE.search(nt):
        cond = "used"
    elif _REFURB_RE.search(nt):
        cond = "refurbished"

    return RegexResult(
        urls=urls,
        price_cents=price,
        original_price_cents=original,
        all_prices=sorted({h.cents for h in hits if h.kind in ("primary", "normal", "original")}),
        mentioned_prices=sorted({h.cents for h in hits}),
        ambiguous=ambiguous,
        keywords=kws,
        bug_language=any(k in BUG_WORDS for k in kws),
        coupon=cm.group(1) if cm else None,
        condition_hint=cond,
    )
