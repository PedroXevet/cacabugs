import asyncio
import time
from datetime import datetime, timedelta, timezone

from app.config import Config
from app.core.cache import Cache, CategoryTree, DedupCache, PixLimiter, PriceIndex, RuleSet
from app.core.models import (
    CategoryInfo, IncomingMessage, ProductRef, Rule, SettingsSnapshot, StoreInfo,
)
from app.core.modes import effective_mode
from app.pipeline.ai_types import AIError, AIOffer, AIResult
from app.pipeline.decision import Facts, decide
from app.pipeline.processor import Processor

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
DAY = 86400


# ------------------------------------------------------------------- modos
def test_effective_mode_flips_at_deadline():
    s = SettingsSnapshot(mode="learning", learning_ends_at=NOW)
    assert effective_mode(s, NOW - timedelta(seconds=1)) == "learning"
    assert effective_mode(s, NOW) == "hunting"
    assert effective_mode(SettingsSnapshot(mode="paused"), NOW) == "paused"
    assert effective_mode(SettingsSnapshot(mode="hunting"), NOW) == "hunting"


# ------------------------------------------------------------------ preços
def _seed(idx, pid, prices, store="amazon", start_days_ago=5):
    rows = [(pid, NOW.timestamp() - (start_days_ago - i) * DAY / 2, p, store, False) for i, p in enumerate(prices)]
    idx.load(rows)


def test_baseline_median_and_reliability():
    s = SettingsSnapshot()
    idx = PriceIndex()
    _seed(idx, "p1", [100000, 102000, 98000, 101000, 99000, 100000])
    b = idx.baseline("p1", NOW.timestamp(), s)
    assert b.value_cents == 100000 and b.reliable
    idx2 = PriceIndex()
    _seed(idx2, "p2", [100000, 101000])            # poucas amostras
    assert not idx2.baseline("p2", NOW.timestamp(), s).reliable
    assert idx2.baseline("nope", NOW.timestamp(), s) is None


def test_bug_price_does_not_poison_baseline_and_dedups_points():
    s = SettingsSnapshot()
    idx = PriceIndex()
    _seed(idx, "p1", [100000] * 6)
    ins, excl = idx.record("p1", 20000, "amazon", NOW.timestamp(), s)   # -80%
    assert ins and excl
    assert idx.baseline("p1", NOW.timestamp(), s).value_cents == 100000
    ins2, _ = idx.record("p1", 20000, "amazon", NOW.timestamp() + 60, s)  # mesmo preço, 1 min depois
    assert not ins2
    ins3, excl3 = idx.record("p1", 95000, "amazon", NOW.timestamp() + 120, s)
    assert ins3 and not excl3


def test_dedup_ttl():
    t = [0.0]
    d = DedupCache(ttl_s=10, clock=lambda: t[0])
    assert d.seen("a") is False and d.seen("a") is True
    t[0] = 11
    assert d.seen("a") is False


# ------------------------------------------------------------------- regras
CATS = CategoryTree([
    CategoryInfo(1, "casa", None, ()),
    CategoryInfo(2, "moveis", 1, ("sofa", "cama", "guarda-roupa")),
    CategoryInfo(3, "eletronicos", None, ()),
    CategoryInfo(4, "celulares", 3, ("celular", "iphone")),
])


def test_rules_keyword_category_and_expiry():
    rules = RuleSet([
        Rule(1, "block", "keyword", keyword="sofa"),
        Rule(2, "block", "category", category_id=1),                       # casa (inclui moveis)
        Rule(3, "block", "keyword", keyword="tv", expires_at=NOW - timedelta(days=1)),
    ], CATS)
    assert rules.evaluate("sofa retratil 3 lugares", None, None, NOW).block.id == 1
    assert rules.evaluate("colchao king", ProductRef("x", "k", "Colchao", None, 2), None, NOW).block.id == 2
    assert rules.evaluate("guarda-roupa 6 portas", None, None, NOW).block.id == 2   # keyword da subcategoria
    assert rules.evaluate("smart tv 50", None, None, NOW).block is None             # regra expirada
    assert rules.evaluate("notebook gamer", None, None, NOW).block is None
    assert rules.evaluate("sofas de couro", None, None, NOW).block.id == 1           # plural
    assert rules.evaluate("sofastar", None, None, NOW).block is None                 # palavra inteira


# ------------------------------------------------------------------ decisão
S = SettingsSnapshot(mode="hunting")
PROD = ProductRef("p1", "k", "Notebook Acer Nitro", "Acer", 4, False)


def _base(idx=None):
    idx = idx or PriceIndex()
    if not len(idx):
        _seed(idx, "p1", [100000] * 6)
    return idx.baseline("p1", NOW.timestamp(), S)


def test_decide_learning_still_reports_discount():
    d = decide("learning", S, Facts(PROD, "amazon", 30000), _base(), RuleSet().evaluate("", PROD, None, NOW))
    assert d.decision == "ignored_learning" and not d.actionable and d.discount_pct == 70.0


def test_decide_bug_and_threshold_edge():
    v = RuleSet().evaluate("", PROD, None, NOW)
    d = decide("hunting", S, Facts(PROD, "amazon", 40000), _base(), v)    # exatamente -60%
    assert d.kind == "bug" and d.severity == "critical" and d.wants_pix
    d2 = decide("hunting", S, Facts(PROD, "amazon", 40001), _base(), v)
    assert d2.decision == "ignored_not_cheap"


def test_decide_guards():
    v = RuleSet().evaluate("", PROD, None, NOW)
    b = _base()
    assert decide("hunting", S, Facts(PROD, "amazon", 10000, is_accessory=True), b, v).decision == "ignored_accessory"
    assert decide("hunting", S, Facts(PROD, "amazon", 10000, condition="used"), b, v).decision == "ignored_condition"
    assert decide("hunting", S, Facts(PROD, "amazon", 10000, price_reliable=False, note="parcela"), b, v).decision == "ignored_not_cheap"
    assert decide("hunting", S, Facts(PROD, "amazon", 10000), None, v).decision == "ignored_no_baseline"
    assert decide("paused", S, Facts(PROD, "amazon", 10000), b, v).decision == "ignored_paused"
    blocked = RuleSet([Rule(9, "block", "keyword", keyword="acer")], CATS).evaluate("notebook acer nitro", PROD, None, NOW)
    d = decide("hunting", S, Facts(PROD, "amazon", 10000), b, blocked)
    assert d.decision == "ignored_blocked" and d.rule_id == 9


def test_decide_priority_rules():
    b = _base()
    prio30 = RuleSet([Rule(5, "priority", "keyword", keyword="acer", min_discount_pct=30)], CATS)
    v = prio30.evaluate("notebook acer nitro", PROD, None, NOW)
    d = decide("hunting", S, Facts(PROD, "amazon", 65000), b, v)           # -35%
    assert d.kind == "priority" and d.severity == "high" and not d.wants_pix
    assert decide("hunting", S, Facts(PROD, "amazon", 75000), b, v).decision == "ignored_not_cheap"   # -25%
    # prioridade com teto de preço funciona mesmo sem baseline confiável
    cap = RuleSet([Rule(6, "priority", "keyword", keyword="acer", max_price_cents=300000, action="notify_and_pix")], CATS)
    vc = cap.evaluate("notebook acer nitro", PROD, None, NOW)
    dc = decide("hunting", S, Facts(PROD, "amazon", 290000), None, vc)
    assert dc.kind == "priority" and dc.wants_pix
    assert decide("hunting", S, Facts(PROD, "amazon", 310000), None, vc).decision == "ignored_no_baseline"
    # bug vence prioridade
    both = decide("hunting", S, Facts(PROD, "amazon", 20000), b, v)
    assert both.kind == "bug"


def test_pix_limiter():
    s = SettingsSnapshot(pix_max_amount_cents=100000, pix_daily_order_limit=3)
    store = StoreInfo("amazon", ("amazon.com.br",), pix_enabled=True, max_unpaid_per_hour=1, max_unpaid_per_day=2)
    lim = PixLimiter()
    now = NOW.timestamp()
    assert lim.allow(None, 100, s, now)[0] is False
    assert lim.allow(StoreInfo("x", (), pix_enabled=False), 100, s, now)[0] is False
    assert lim.allow(store, 200000, s, now) == (False, "valor acima do teto máximo")
    assert lim.allow(store, 50000, s, now)[0] is True
    lim.reserve("amazon", now - 600)
    assert "hora" in lim.allow(store, 50000, s, now)[1]
    # outra loja: limite por hora folgado, mas só 2 por dia
    store2 = StoreInfo("kabum", ("kabum.com.br",), pix_enabled=True, max_unpaid_per_hour=5, max_unpaid_per_day=2)
    lim.reserve("kabum", now - 7200)
    lim.reserve("kabum", now - 5000)
    assert "diário" in lim.allow(store2, 50000, s, now)[1]
    # limite global (3 pedidos/24h): amazon(1) + kabum(2) = 3
    store3 = StoreInfo("shopee", ("shopee.com.br",), pix_enabled=True, max_unpaid_per_hour=5, max_unpaid_per_day=5)
    assert "total" in lim.allow(store3, 50000, s, now)[1]


# --------------------------------------------------------------- processador
class FakePersister:
    def __init__(self):
        self.bundles = []

    def submit(self, bundle):
        self.bundles.append(bundle)
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(list(range(100 + len(self.bundles) * 10, 100 + len(self.bundles) * 10 + len(bundle.offers))))
        return fut


class FakeDispatcher:
    def __init__(self):
        self.events = []

    async def on_action(self, ev):
        ev.resolved_offer_id = await ev.offer_id()
        self.events.append(ev)


class FakeAI:
    def __init__(self, offers=None, fail=False):
        self.model = "fake"
        self.offers = offers or []
        self.fail = fail
        self.calls = 0

    async def extract(self, text, urls, price_hints, categories):
        self.calls += 1
        if self.fail:
            raise AIError("boom")
        return AIResult(offers=list(self.offers), model="fake", latency_ms=1.0)


CFG = Config(database_url="x", tg_api_id=1, tg_api_hash="x", tg_session="x", ai_timeout_s=2.0)
STORES = [
    StoreInfo("amazon", ("amazon.com.br", "amzn.to"), pix_enabled=True, max_unpaid_per_hour=2, max_unpaid_per_day=5),
    StoreInfo("kabum", ("kabum.com.br",), pix_enabled=False),
]
_msg_id = [0]


def make_cache(settings):
    c = Cache(dedup_ttl_s=600)
    c.settings = settings
    c.set_stores(STORES)
    c.set_categories([CategoryInfo(1, "casa", None, ()), CategoryInfo(2, "moveis", 1, ("sofa", "cama")),
                      CategoryInfo(3, "eletronicos", None, ()), CategoryInfo(4, "celulares", 3, ("celular",))])
    return c


def msg(text, at=NOW):
    _msg_id[0] += 1
    return IncomingMessage(1, -1001, _msg_id[0], at, at, time.perf_counter(), text)


def ai_offer(name="Samsung Galaxy S24 256GB", price=349900, **kw):
    d = dict(url_index=0, product_name=name, brand="Samsung", model="Galaxy S24", variant="256GB",
             category_slug="celulares", price_cents=price, condition="new", price_reliable=True, confidence=0.95)
    d.update(kw)
    return AIOffer(**d)


def run(coro):
    return asyncio.run(coro)


def build(settings, ai=None):
    cache = make_cache(settings)
    p = FakePersister()
    d = FakeDispatcher()
    proc = Processor(CFG, cache, ai, p, d)
    return cache, proc, p, d


LINK = "https://www.amazon.com.br/dp/B0CHX1W1XY"


def test_learning_flow_creates_product_alias_then_uses_fast_path():
    settings = SettingsSnapshot(mode="learning", learning_ends_at=NOW + timedelta(days=7))
    ai = FakeAI([ai_offer()])
    cache, proc, pers, _ = build(settings, ai)

    async def go():
        await proc.handle(msg(f"Galaxy S24 256GB por R$ 3.499,00 {LINK}"))
        b1 = pers.bundles[0]
        assert ai.calls == 1 and len(b1.new_products) == 1 and len(b1.new_aliases) == 2
        o1 = b1.offers[0]
        assert o1.decision == "ignored_learning" and o1.learning_phase and o1.price_point is not None
        assert o1.price_point.learning_phase is True
        # mesmo produto, preço diferente: atalho, SEM IA
        await proc.handle(msg(f"Galaxy S24 agora R$ 3.399,00 {LINK}"))
        assert ai.calls == 1 and len(pers.bundles) == 2
        assert pers.bundles[1].offers[0].product_id == o1.product_id
        assert proc.metrics.counters["fast_path"] == 1
        # repost idêntico: dedup
        await proc.handle(msg(f"Galaxy S24 agora R$ 3.399,00 {LINK}"))
        assert len(pers.bundles) == 2 and proc.metrics.counters["duplicates"] == 1

    run(go())


def _hunting_cache(extra_rules=(), ai=None, pix_store=True):
    settings = SettingsSnapshot(mode="hunting", pix_max_amount_cents=500_000)
    cache, proc, pers, disp = build(settings, ai)
    if not pix_store:
        cache.set_stores([StoreInfo("amazon", ("amazon.com.br", "amzn.to"), pix_enabled=False)])
    ref = ProductRef("p-s24", "256gb-galaxy-s24-samsung", "Samsung Galaxy S24 256GB", "Samsung", 4, False)
    cache.products.add(ref)
    from app.pipeline import urls as U
    info = U.analyze(LINK, cache.domain_map)
    cache.products.set_alias_ext("amazon", info.external_id, ref.id)
    cache.products.set_alias_url(info.url_hash, ref.id)
    cache.prices.load([("p-s24", NOW.timestamp() - (6 - i) * DAY / 2, 350000, "amazon", False) for i in range(6)])
    if extra_rules:
        cache.set_rules(extra_rules)
    return cache, proc, pers, disp


def test_hunting_bug_confirmed_by_ai_generates_alert_and_pix():
    ai = FakeAI([ai_offer(price=120000)])
    cache, proc, pers, disp = _hunting_cache(ai=ai)

    async def go():
        await proc.handle(msg(f"BUG! Galaxy S24 256GB por R$ 1.200,00 corre {LINK}"))
        await asyncio.sleep(0)       # deixa o dispatcher rodar
        await asyncio.sleep(0)
        o = pers.bundles[0].offers[0]
        assert ai.calls == 1                       # candidato SEMPRE confirmado pela IA
        assert o.decision == "alert_and_pix" and o.discount_pct > 60
        assert len(disp.events) == 1 and disp.events[0].kind == "bug" and disp.events[0].severity == "critical"
        assert disp.events[0].wants_pix and disp.events[0].resolved_offer_id is not None
        assert o.price_point.exclude_from_baseline is True      # bug não entra na média

    run(go())


def test_hunting_ai_rejects_price_no_alert():
    ai = FakeAI([ai_offer(price=1000, price_reliable=False, price_note="valor da parcela")])
    cache, proc, pers, disp = _hunting_cache(ai=ai)

    async def go():
        await proc.handle(msg(f"Galaxy S24 R$ 10,00 {LINK}"))
        await asyncio.sleep(0)
        assert pers.bundles[0].offers[0].decision == "ignored_not_cheap"
        assert not disp.events and pers.bundles[0].offers[0].price_point is None

    run(go())


def test_hunting_ai_down_alerts_without_pix():
    cache, proc, pers, disp = _hunting_cache(ai=FakeAI(fail=True))

    async def go():
        await proc.handle(msg(f"BUG Galaxy S24 R$ 900,00 {LINK}"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert pers.bundles[0].offers[0].decision == "alert_only"
        assert len(disp.events) == 1 and disp.events[0].wants_pix is False
        assert "Pix suprimido" in pers.bundles[0].offers[0].decision_reason

    run(go())


def test_pix_blocked_when_store_pix_disabled_but_alert_still_fires():
    ai = FakeAI([ai_offer(price=120000)])
    cache, proc, pers, disp = _hunting_cache(ai=ai, pix_store=False)

    async def go():
        await proc.handle(msg(f"Galaxy S24 R$ 1.200,00 {LINK}"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert pers.bundles[0].offers[0].decision == "pix_blocked_by_limit"
        assert len(disp.events) == 1 and not disp.events[0].wants_pix

    run(go())


def test_blocked_rule_ends_in_fast_path_without_ai():
    ai = FakeAI([ai_offer(price=120000)])
    cache, proc, pers, disp = _hunting_cache(extra_rules=[Rule(1, "block", "keyword", keyword="galaxy")], ai=ai)

    async def go():
        await proc.handle(msg(f"Galaxy S24 R$ 1.200,00 {LINK}"))
        await asyncio.sleep(0)
        assert ai.calls == 0 and pers.bundles[0].offers[0].decision == "ignored_blocked"
        assert not disp.events

    run(go())


def test_used_hint_is_ignored_and_not_in_history():
    ai = FakeAI([ai_offer(price=120000)])
    cache, proc, pers, disp = _hunting_cache(ai=ai)

    async def go():
        await proc.handle(msg(f"Galaxy S24 usado R$ 1.200,00 {LINK}"))
        await asyncio.sleep(0)
        o = pers.bundles[0].offers[0]
        assert o.decision == "ignored_condition" and o.price_point is None and not disp.events

    run(go())


def test_paused_drops_everything_and_non_store_links_are_skipped():
    cache, proc, pers, _ = build(SettingsSnapshot(mode="paused"), FakeAI())

    async def go():
        await proc.handle(msg(f"Galaxy S24 R$ 1.200,00 {LINK}"))
        assert not pers.bundles
        cache.settings = SettingsSnapshot(mode="learning", learning_ends_at=NOW + timedelta(days=1))
        await proc.handle(msg("Entre no grupo https://t.me/canal e ganhe R$ 50"))
        assert not pers.bundles                      # sem link de loja: nem grava (STORE_ALL_RAW=false)

    run(go())


def test_learning_ends_by_clock_without_db_roundtrip():
    """Passou do prazo: a mensagem já é tratada como 'hunting' mesmo com o banco ainda dizendo 'learning'."""
    settings = SettingsSnapshot(mode="learning", learning_ends_at=NOW - timedelta(minutes=1),
                                pix_max_amount_cents=500_000)
    ai = FakeAI([ai_offer(price=120000)])
    cache, proc, pers, disp = _hunting_cache(ai=ai)
    cache.settings = settings

    async def go():
        await proc.handle(msg(f"Galaxy S24 R$ 1.200,00 {LINK}"))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert pers.bundles[0].offers[0].decision == "alert_and_pix"

    run(go())


def test_multi_offer_message_maps_urls_by_index():
    other = "https://www.amazon.com.br/dp/B0ABCDEFGH"
    ai = FakeAI([
        ai_offer(name="Samsung Galaxy S24 256GB", price=349900, url_index=0),
        ai_offer(name="Apple iPhone 15 128GB", price=499900, url_index=1, brand="Apple", model="iPhone 15", variant="128GB"),
    ])
    cache, proc, pers, _ = build(SettingsSnapshot(mode="learning", learning_ends_at=NOW + timedelta(days=3)), ai)

    async def go():
        await proc.handle(msg(f"Ofertas: S24 R$ 3.499 {LINK} e iPhone R$ 4.999 {other}"))
        b = pers.bundles[0]
        assert len(b.offers) == 2 and len(b.new_products) == 2
        assert b.offers[0].url.endswith("B0CHX1W1XY") and b.offers[1].url.endswith("B0ABCDEFGH")

    run(go())
