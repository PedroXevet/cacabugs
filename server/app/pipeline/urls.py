"""Análise de links: loja, URL canônica, hash e id externo (ASIN, MLB, SKU...).

Regras:
- Link de loja conhecida: `store_id` vem do mapa de domínios (tabela `stores`),
  `external_id` é extraído do path quando existe um id estável e a URL canônica
  descarta slug de marketing, afiliado e tracking.
- Encurtador/redirecionador: quando o destino real vem embutido na própria URL
  (ex.: `awin1.com/cread.php?...&ued=<destino>`), ele é desembrulhado aqui, sem
  rede. Quando não vem (bit.ly, tidd.ly...), o link continua candidato e o
  destino só é conhecido seguindo os redirecionamentos HTTP (ver `unshorten.py`).
- Host desconhecido: segue como candidato (canais usam redirecionador próprio).
- Rede social/Telegram/página inicial: descartado.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

# Encurtadores, encurtadores "só loja" e redes de afiliado comuns em grupos de promoção.
# Estes hosts nunca revelam o produto no path: o destino vem por redirecionamento HTTP
# (ou embutido na query — ver `_EMBEDDED_DEST_HOSTS`).
SHORT_HOSTS = frozenset(
    {
        # atalhos oficiais de loja
        "amzn.to", "amzn.com", "a.co", "meli.la", "shope.ee", "shp.ee", "s.shopee.com.br",
        "s.click.aliexpress.com", "ali.pub",
        # encurtadores genéricos
        "bit.ly", "bit.do", "tidd.ly", "cutt.ly", "cutt.us", "tinyurl.com", "tiny.cc",
        "is.gd", "v.gd", "rb.gy", "rebrand.ly", "t.ly", "shorturl.at", "s.id",
        "clck.ru", "goo.gl", "migre.me", "encurtador.com.br", "encurta.net", "encurt.li",
        "abre.ai",
        # redes de afiliado que redirecionam para a loja
        "awin1.com", "prf.hn", "linksynergy.com", "click.linksynergy.com",
        "viglink.com", "redirect.viglink.com", "redirectingat.com", "go.redirectingat.com",
        "lomadee.com", "track.lomadee.com", "links.lomadee.com", "admitad.com",
        "ad.admitad.com", "anrdoezrs.net", "dpbolvw.net", "jdoqocy.com", "kqzyfj.com",
        "tkqlhce.com", "sjv.io", "pxf.io",
    }
)

# Redes de afiliado cujo destino vem EMBUTIDO na URL (parâmetro), sem precisar de HTTP.
# Ex.: https://www.awin1.com/cread.php?awinmid=1&awinaffid=2&ued=<url-da-loja>
_EMBEDDED_DEST_HOSTS = frozenset(
    {
        "awin1.com", "prf.hn", "linksynergy.com", "click.linksynergy.com",
        "viglink.com", "redirect.viglink.com", "redirectingat.com", "go.redirectingat.com",
        "lomadee.com", "track.lomadee.com", "links.lomadee.com", "admitad.com",
        "ad.admitad.com", "anrdoezrs.net", "dpbolvw.net", "jdoqocy.com", "kqzyfj.com",
        "tkqlhce.com", "sjv.io", "pxf.io",
    }
)
# Nomes de parâmetro usados por essas redes para carregar o destino final
# (Awin `ued`/`p`, Linksynergy `murl`, Admitad `ulp`, VigLink `u`, Lomadee `url`...).
_DEST_PARAMS = frozenset(
    {
        "ued", "p", "url", "u", "to", "target", "redirect", "redirect_url", "dest",
        "destination", "destination_url", "dl", "link", "href", "goto", "goto_url",
        "out", "redir", "murl", "deeplink", "ulp", "rurl",
    }
)
# Algumas redes colocam o destino no próprio path: ".../destination:https%3A%2F%2F..."
_DEST_IN_PATH_RE = re.compile(r"destination:(https?%3A%2F%2F[^/?#\s&]+[^\s?#&]*)", re.I)
_DEST_IN_PATH_PLAIN_RE = re.compile(r"destination:(https?://[^\s?#&]+)", re.I)
_MAX_UNWRAP = 3                       # profundidade máxima de desembrulho (evita laço)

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

# Um padrão por loja; o id estável fica no grupo 1 (exceto mercadolivre/shopee, tratados abaixo).
# Só entram aqui lojas cujo id aparece de forma estável na URL. Sem padrão, a loja continua
# sendo reconhecida (canônica + hash da URL) — o que se perde é só o atalho por id externo.
_EXT_PATTERNS = {
    # marketplaces
    "amazon": re.compile(r"/(?:dp|gp/product|gp/aw/d)/([A-Z0-9]{10})(?:[/?]|$)"),
    "mercadolivre": re.compile(r"\b(MLB)-?(\d{6,})", re.I),
    "shopee": re.compile(r"-i\.(\d+)\.(\d+)|/product/(\d+)/(\d+)"),
    "aliexpress": re.compile(r"/(?:item|i)/(\d+)\.html", re.I),
    "magalu": re.compile(r"/p/([a-z0-9]{5,})(?:/|$)", re.I),
    "americanas": re.compile(r"/([a-z0-9][a-z0-9\-]{5,})/p(?:/|$)", re.I),
    "submarino": re.compile(r"/([a-z0-9][a-z0-9\-]{5,})/p(?:/|$)", re.I),
    # hardware / games
    "kabum": re.compile(r"/produto/(\d+)"),
    "terabyteshop": re.compile(r"/produto/(\d+)"),
    "pichau": re.compile(r"^/([a-z0-9][a-z0-9\-]{8,})(?:/|$)", re.I),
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
    """Domínio mais específico vence (`produto.mercadolivre.com.br` > `mercadolivre.com.br`)."""
    best = None
    for domain in domain_map:
        if host_matches(host, domain) and (best is None or len(domain) > len(best)):
            best = domain
    return domain_map[best] if best is not None else None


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


def _embedded_destination(url: str) -> Optional[str]:
    """Destino final embutido na URL (sem rede). Devolve None quando não há."""
    try:
        p = urlsplit(url)
    except ValueError:
        return None
    for name, value in parse_qsl(p.query, keep_blank_values=False):
        if name.lower() in _DEST_PARAMS:
            v = value.strip()
            if v.lower().startswith(("http://", "https://")):
                return v
    # destino no path, ainda URL-encoded (prf.hn/Partnerize) ou já legível
    raw = p.path + "?" + p.query
    m = _DEST_IN_PATH_RE.search(raw)
    if m:
        v = unquote(m.group(1)).strip()
        if v.lower().startswith(("http://", "https://")):
            return v
    m = _DEST_IN_PATH_PLAIN_RE.search(unquote(raw))
    if m:
        v = m.group(1).strip()
        if v.lower().startswith(("http://", "https://")):
            return v
    return None


def analyze(
    url: str,
    domain_map: Mapping,
    short_hosts: Iterable[str] = SHORT_HOSTS,
    _depth: int = 0,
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

    # Rede de afiliado com destino embutido: resolve para a URL real da loja (sem HTTP).
    if _depth < _MAX_UNWRAP and any(host_matches(host, d) for d in _EMBEDDED_DEST_HOSTS):
        dest = _embedded_destination(url)
        if dest and dest.lower() != url.lower():
            inner = analyze(dest, domain_map, shorts, _depth + 1)
            if inner is not None:
                return UrlInfo(
                    url=url, canonical=inner.canonical, url_hash=inner.url_hash,
                    host=inner.host, store_id=inner.store_id,
                    external_id=inner.external_id, is_short=False,
                )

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
