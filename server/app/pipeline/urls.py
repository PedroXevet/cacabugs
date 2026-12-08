"""Análise de links: loja, URL canônica, hash e id externo (ASIN, MLB...)."""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit

# Encurtadores comuns em grupos de promoção (não revelam o produto no link).
SHORT_HOSTS = frozenset(
    {
        "amzn.to", "amzn.com", "a.co", "meli.la", "shope.ee", "s.shopee.com.br",
        "bit.ly", "tidd.ly", "cutt.ly", "tinyurl.com", "is.gd",
    }
)

# Links que nunca são oferta (grupos, redes sociais). Qualquer OUTRO host é aceito: canais de
# promoção usam redirecionadores/encurtadores próprios antes de cair na loja.
IGNORE_HOSTS = frozenset(
    {
        "t.me", "telegram.me", "telegram.org", "telegra.ph", "youtube.com", "youtu.be",
        "instagram.com", "facebook.com", "fb.com", "fb.me", "twitter.com", "x.com", "threads.net",
        "tiktok.com", "kwai.com", "wa.me", "whatsapp.com", "discord.gg", "discord.com",
        "linkedin.com", "pinterest.com",
    }
)
_TRACKING_PARAM = re.compile(r"^(utm_|fbclid$|gclid$|igshid$|mc_cid$|mc_eid$)")

_EXT_PATTERNS = {
    "amazon": re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:[/?]|$)"),
    "mercadolivre": re.compile(r"\b(MLB)-?(\d{6,})"),
    "shopee": re.compile(r"-i\.(\d+)\.(\d+)|/product/(\d+)/(\d+)"),
    "kabum": re.compile(r"/produto/(\d+)"),
    "magalu": re.compile(r"/p/([a-z0-9]{5,})(?:/|$)", re.I),
}


@dataclass(frozen=True)
class UrlInfo:
    url: str
    canonical: str
    url_hash: str
    host: str
    store_id: Optional[str]
    external_id: Optional[str]
    is_short: bool


def host_matches(host: str, domain: str) -> bool:
    return host == domain or host.endswith("." + domain)


def store_for_host(host: str, domain_map: Mapping) -> Optional[str]:
    for domain, store_id in domain_map.items():
        if host_matches(host, domain):
            return store_id
    return None


def is_ignored_host(host: str) -> bool:
    return any(host_matches(host, d) for d in IGNORE_HOSTS)


def _clean_query(query: str) -> str:
    pairs = [kv for kv in parse_qsl(query, keep_blank_values=True) if not _TRACKING_PARAM.match(kv[0].lower())]
    return urlencode(sorted(pairs))


def extract_external_id(store_id: Optional[str], path: str) -> Optional[str]:
    pat = _EXT_PATTERNS.get(store_id or "")
    if not pat:
        return None
    m = pat.search(path)
    if not m:
        return None
    if store_id == "mercadolivre":
        return f"MLB{m.group(2)}"
    if store_id == "shopee":
        a, b, c, d = m.groups()
        return f"{a}.{b}" if a else f"{c}.{d}"
    return m.group(1).upper() if store_id == "amazon" else m.group(1)


def analyze(
    url: str,
    domain_map: Mapping,
    short_hosts: Iterable[str] = SHORT_HOSTS,
) -> Optional[UrlInfo]:
    """Devolve None só para links que nunca são oferta (t.me, YouTube, redes sociais) ou página inicial.
    Host desconhecido vira candidato com store_id=None (redirecionador do canal)."""
    try:
        p = urlsplit(url)
    except ValueError:
        return None
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if not host:
        return None
    shorts = short_hosts if isinstance(short_hosts, (set, frozenset)) else set(short_hosts)
    if is_ignored_host(host):
        return None
    store = store_for_host(host, domain_map)
    is_short = host in shorts
    path = (p.path or "").rstrip("/")
    if store is None and not is_short:
        query = _clean_query(p.query)           # redirecionador: o parâmetro costuma ser o destino
        if not path and not query:
            return None
        canonical = f"https://{host}{path}" + (f"?{query}" if query else "")
        return UrlInfo(
            url=url, canonical=canonical, url_hash=hashlib.md5(canonical.encode("utf-8")).hexdigest(),
            host=host, store_id=None, external_id=None,
            is_short=len(path) <= 24 and path.count("/") <= 1,
        )
    ext = extract_external_id(store, p.path or "")
    if store == "amazon" and ext:
        canonical = f"https://{host}/dp/{ext}"   # ignora slug e /ref=... do caminho
    else:
        canonical = f"https://{host}{path}"      # sem query/fragmento: tira afiliado e tracking
    return UrlInfo(
        url=url,
        canonical=canonical,
        url_hash=hashlib.md5(canonical.encode("utf-8")).hexdigest(),
        host=host,
        store_id=store,
        external_id=ext,
        is_short=is_short,
    )
