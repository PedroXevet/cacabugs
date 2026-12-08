"""Cache em RAM (lógica pura, sem I/O). É descartável: o banco é a fonte de verdade.

  PriceIndex   histórico recente por produto -> baseline (mediana/média) em µs
  ProductIndex chave canônica, aliases (ASIN/MLB/url_hash) e busca por similaridade
  DedupCache   o mesmo link+preço em vários grupos conta uma vez (TTL)
  RuleSet      bloqueios e prioridades por voz, compilados
  PixLimiter   trava anti-bloqueio por loja (janela móvel)
"""
from __future__ import annotations

import re
import statistics
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Iterable, Optional

from app.core.models import (
    CategoryInfo, ProductRef, Rule, SettingsSnapshot, SourceRef, StoreInfo,
)
from app.pipeline.normalize import similarity
from app.pipeline.regex_layer import norm
from app.pipeline.urls import SHORT_HOSTS


# ====================================================================== preços
@dataclass(frozen=True)
class Baseline:
    value_cents: int
    sample_count: int
    distinct_days: int
    reliable: bool


class PriceIndex:
    """Mesma semântica de product_price_stats / flag_baseline_outliers() do SQL."""

    def __init__(self, max_samples: int = 200, point_interval_s: float = 6 * 3600) -> None:
        self.max_samples = max_samples
        self.point_interval_s = point_interval_s
        self._samples: dict = {}   # pid -> [(ts, price, store_id, excluded)]
        self._last: dict = {}      # (pid, store_id) -> (price, ts)

    def load(self, rows: Iterable) -> None:
        """rows: (product_id, ts_epoch, price_cents, store_id, excluded), ts crescente."""
        for pid, ts, price, store, excl in rows:
            self._append(pid, ts, price, store, excl)

    def _append(self, pid: str, ts: float, price: int, store: Optional[str], excluded: bool) -> None:
        lst = self._samples.setdefault(pid, [])
        lst.append((ts, price, store, excluded))
        if len(lst) > self.max_samples:
            del lst[: len(lst) - self.max_samples]
        self._last[(pid, store)] = (price, ts)

    def __len__(self) -> int:
        return len(self._samples)

    def baseline(self, pid: str, now_ts: float, s: SettingsSnapshot) -> Optional[Baseline]:
        lst = self._samples.get(pid)
        if not lst:
            return None
        cutoff = now_ts - s.baseline_window_days * 86400
        vals, days = [], set()
        for ts, price, _store, excluded in lst:
            if ts >= cutoff and not excluded:
                vals.append(price)
                days.add(int(ts // 86400))
        if not vals:
            return None
        value = statistics.median(vals) if s.baseline_method == "median" else statistics.fmean(vals)
        reliable = len(vals) >= s.min_samples and len(days) >= s.min_distinct_days
        return Baseline(int(round(value)), len(vals), len(days), reliable)

    def record(
        self, pid: str, price: int, store_id: Optional[str], ts: float, s: SettingsSnapshot
    ) -> tuple:
        """Registra a observação. Devolve (inserir_ponto_no_historico, fora_do_baseline).

        - ponto repetido (mesmo preço, mesma loja) dentro do intervalo não vira linha nova;
        - preço já >= bug_threshold abaixo da baseline confiável entra no histórico
          (gráfico) mas fica FORA da baseline, para bugs não derrubarem a média.
        """
        b = self.baseline(pid, ts, s)
        excluded = bool(
            b and b.reliable and price <= b.value_cents * (1 - s.bug_threshold_pct / 100.0)
        )
        last = self._last.get((pid, store_id))
        if last is not None and last[0] == price and ts - last[1] < self.point_interval_s:
            return False, excluded
        self._append(pid, ts, price, store_id, excluded)
        return True, excluded


# ==================================================================== produtos
class ProductIndex:
    def __init__(self) -> None:
        self.by_key: dict = {}
        self.by_id: dict = {}
        self._by_brand: dict = defaultdict(list)    # brand_norm -> [(ProductRef, tokens)]
        self.alias_ext: dict = {}                   # (store_id, external_id) -> product_id
        self.alias_url: dict = {}                   # url_hash -> product_id

    def __len__(self) -> int:
        return len(self.by_id)

    def add(self, ref: ProductRef) -> None:
        self.by_key[ref.key] = ref
        self.by_id[ref.id] = ref
        if ref.brand:
            self._by_brand[norm(ref.brand)].append((ref, frozenset(ref.key.split("-"))))

    def get_by_key(self, key: str) -> Optional[ProductRef]:
        return self.by_key.get(key)

    def find_similar(self, brand: Optional[str], tokens: frozenset, min_sim: float = 0.8) -> Optional[ProductRef]:
        if not brand:
            return None
        best, best_sim = None, 0.0
        for ref, toks in self._by_brand.get(norm(brand), ()):
            sim = similarity(tokens, toks)
            if sim >= min_sim and sim > best_sim:
                best, best_sim = ref, sim
        return best

    def lookup_alias(
        self, store_id: Optional[str], external_id: Optional[str], url_hash: Optional[str]
    ) -> Optional[ProductRef]:
        pid = None
        if store_id and external_id:
            pid = self.alias_ext.get((store_id, external_id))
        if pid is None and url_hash:
            pid = self.alias_url.get(url_hash)
        return self.by_id.get(pid) if pid else None

    def set_alias_ext(self, store_id: str, external_id: str, pid: str) -> bool:
        if self.alias_ext.get((store_id, external_id)) == pid:
            return False
        self.alias_ext[(store_id, external_id)] = pid
        return True

    def set_alias_url(self, url_hash: str, pid: str) -> bool:
        if self.alias_url.get(url_hash) == pid:
            return False
        self.alias_url[url_hash] = pid
        return True


# ======================================================================= dedup
class DedupCache:
    def __init__(self, ttl_s: float = 600, max_items: int = 50_000, clock: Callable = time.monotonic) -> None:
        self.ttl = ttl_s
        self.max_items = max_items
        self._clock = clock
        self._d: dict = {}

    def seen(self, key: str) -> bool:
        """True se já vimos esta chave dentro do TTL; senão registra e devolve False."""
        now = self._clock()
        exp = self._d.get(key)
        if exp is not None and exp > now:
            return True
        self._d[key] = now + self.ttl
        if len(self._d) > self.max_items:
            self._purge(now)
        return False

    def _purge(self, now: float) -> None:
        self._d = {k: v for k, v in self._d.items() if v > now}
        if len(self._d) > self.max_items:
            for k in list(self._d)[: len(self._d) // 4]:
                del self._d[k]


# ===================================================================== regras
class CategoryTree:
    def __init__(self, cats: Iterable = ()) -> None:
        self.by_id: dict = {c.id: c for c in cats}
        self.by_slug: dict = {c.slug: c for c in self.by_id.values()}
        self._children: dict = defaultdict(list)
        for c in self.by_id.values():
            if c.parent_id is not None:
                self._children[c.parent_id].append(c.id)

    def slugs(self) -> list:
        return sorted(self.by_slug)

    def id_for_slug(self, slug: Optional[str]) -> Optional[int]:
        c = self.by_slug.get((slug or "").strip().lower())
        return c.id if c else None

    def subtree_ids(self, cid: int) -> set:
        out, stack = set(), [cid]
        while stack:
            x = stack.pop()
            if x in out:
                continue
            out.add(x)
            stack.extend(self._children.get(x, ()))
        return out

    def subtree_keywords(self, cid: int) -> list:
        kws: list = []
        for x in self.subtree_ids(cid):
            c = self.by_id.get(x)
            if c:
                kws.extend(norm(k) for k in c.keywords if k)
        return kws


def _kw_regex(keywords: Iterable) -> Optional["re.Pattern"]:
    kws = sorted({norm(k) for k in keywords if k and k.strip()}, key=len, reverse=True)
    if not kws:
        return None
    body = "|".join(re.escape(k) for k in kws)
    return re.compile(rf"(?<![a-z0-9])(?:{body})(?:s|es)?(?![a-z0-9])")


@dataclass(frozen=True)
class RuleVerdict:
    block: Optional[Rule] = None
    priorities: tuple = ()


@dataclass
class _Compiled:
    rule: Rule
    kw_re: Optional["re.Pattern"] = None
    cat_ids: frozenset = field(default_factory=frozenset)


class RuleSet:
    def __init__(self, rules: Iterable = (), categories: Optional[CategoryTree] = None) -> None:
        cats = categories or CategoryTree()
        self._block: list = []
        self._prio: list = []
        for r in rules:
            c = _Compiled(r)
            if r.match_type == "keyword" and r.keyword:
                c.kw_re = _kw_regex([r.keyword])
                if c.kw_re is None:
                    continue
            elif r.match_type == "category" and r.category_id is not None:
                c.cat_ids = frozenset(cats.subtree_ids(r.category_id))
                c.kw_re = _kw_regex(cats.subtree_keywords(r.category_id))
            (self._block if r.rule_type == "block" else self._prio).append(c)

    def __len__(self) -> int:
        return len(self._block) + len(self._prio)

    @staticmethod
    def _matches(c: _Compiled, subject: str, product: Optional[ProductRef], store_id: Optional[str]) -> bool:
        r = c.rule
        if r.match_type == "keyword":
            return bool(c.kw_re and c.kw_re.search(subject))
        if r.match_type == "category":
            if product and product.category_id in c.cat_ids:
                return True
            return bool(c.kw_re and c.kw_re.search(subject))
        if r.match_type == "product":
            return bool(product and product.id == r.product_id)
        if r.match_type == "store":
            return bool(store_id and store_id == r.store_id)
        return False

    def evaluate(
        self, subject_norm: str, product: Optional[ProductRef], store_id: Optional[str], now: datetime
    ) -> RuleVerdict:
        def alive(c: _Compiled) -> bool:
            return c.rule.expires_at is None or c.rule.expires_at > now

        for c in self._block:
            if alive(c) and self._matches(c, subject_norm, product, store_id):
                return RuleVerdict(block=c.rule)
        prios = tuple(
            c.rule for c in self._prio if alive(c) and self._matches(c, subject_norm, product, store_id)
        )
        return RuleVerdict(priorities=prios)


# ================================================================= limite Pix
class PixLimiter:
    """Contadores por loja em janela móvel. Espelha check_pix_limits() do SQL.

    A Fase 3 chama reserve() ao enfileirar um Pix e carrega o estado do banco no boot.
    """

    def __init__(self) -> None:
        self._events: dict = defaultdict(deque)   # store_id -> deque[ts] (pedidos não pagos)

    def load(self, store_id: str, timestamps: Iterable) -> None:
        self._events[store_id].extend(sorted(timestamps))

    def reserve(self, store_id: str, ts: float) -> None:
        self._events[store_id].append(ts)

    def release(self, store_id: str, ts: float) -> None:
        try:
            self._events[store_id].remove(ts)
        except ValueError:
            pass

    def _count(self, store_id: Optional[str], since: float) -> int:
        stores = [store_id] if store_id else list(self._events)
        return sum(1 for sid in stores for t in self._events.get(sid, ()) if t >= since)

    def allow(
        self, store: Optional[StoreInfo], amount_cents: int, s: SettingsSnapshot, now_ts: float
    ) -> tuple:
        if store is None or not store.pix_enabled:
            return False, "Pix desabilitado para esta loja"
        if not s.pix_enabled:
            return False, "Pix automático desligado nas configurações"
        if amount_cents > s.pix_max_amount_cents:
            return False, "valor acima do teto máximo"
        if self._count(store.id, now_ts - 3600) >= store.max_unpaid_per_hour:
            return False, "limite de Pix não pagos por hora (loja) atingido"
        if self._count(store.id, now_ts - 86400) >= store.max_unpaid_per_day:
            return False, "limite diário de Pix não pagos (loja) atingido"
        if self._count(None, now_ts - 86400) >= s.pix_daily_order_limit:
            return False, "limite diário total de pedidos atingido"
        return True, "ok"


# ===================================================================== agregado
class Cache:
    def __init__(self, dedup_ttl_s: float = 600, price_point_interval_s: float = 6 * 3600,
                 extra_shorteners: Iterable = ()) -> None:
        self.settings = SettingsSnapshot()
        self.stores: dict = {}
        self.domain_map: dict = {}
        self.categories = CategoryTree()
        self._raw_rules: list = []
        self.rules = RuleSet()
        self.products = ProductIndex()
        self.prices = PriceIndex(point_interval_s=price_point_interval_s)
        self.dedup = DedupCache(ttl_s=dedup_ttl_s)
        self.pix = PixLimiter()
        self.sources: dict = {}                    # chat_id -> SourceRef
        self._source_counters: dict = {}           # source_id -> [mensagens, última_data]
        self.shorteners = set(SHORT_HOSTS) | {h.lower() for h in extra_shorteners}

    def bump_source(self, source_id: int, at: datetime) -> None:
        c = self._source_counters.get(source_id)
        if c is None:
            self._source_counters[source_id] = [1, at]
        else:
            c[0] += 1
            c[1] = at

    def drain_source_counters(self) -> list:
        """[(source_id, n_mensagens, ultima_data)] e zera (gravado em lote a cada 30s)."""
        items = [(sid, n, at) for sid, (n, at) in self._source_counters.items()]
        self._source_counters = {}
        return items

    def set_stores(self, stores: Iterable) -> None:
        self.stores = {s.id: s for s in stores}
        self.domain_map = {
            d.lower(): s.id for s in self.stores.values() if s.is_active for d in s.domains
        }

    def set_categories(self, cats: Iterable) -> None:
        self.categories = CategoryTree(cats)
        self.rules = RuleSet(self._raw_rules, self.categories)

    def set_rules(self, rules: Iterable) -> None:
        self._raw_rules = list(rules)
        self.rules = RuleSet(self._raw_rules, self.categories)
