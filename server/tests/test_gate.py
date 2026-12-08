"""Regressão: canais de oferta (links escondidos, redirecionadores próprios, só parcela)."""
import asyncio
import time
from datetime import datetime, timedelta, timezone

from app.config import Config
from app.core.cache import Cache
from app.core.models import CategoryInfo, IncomingMessage, SettingsSnapshot, StoreInfo
from app.pipeline import urls as U
from app.pipeline.ai_types import AIOffer, AIResult
from app.pipeline.processor import Processor
from app.telegram.entities import collect_links_and_strikes

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
DOMAINS = {"amazon.com.br": "amazon", "amzn.to": "amazon", "mercadolivre.com": "mercadolivre"}


# ----------------------------------------------------------------- entidades
class Ent:                                   # MessageEntityTextUrl
    def __init__(self, url): self.url = url


class Strike: pass
Strike.__name__ = "MessageEntityStrike"


class Btn:
    def __init__(self, url=None): self.url = url


class Row:
    def __init__(self, *b): self.buttons = list(b)


class Markup:
    def __init__(self, *rows): self.rows = list(rows)


class Msg:
    def __init__(self, entities=(), markup=None, media=None, boom=False):
        self.entities, self.reply_markup, self.media, self._boom = list(entities), markup, media, boom

    def get_entities_text(self):
        if self._boom:
            raise RuntimeError("offsets quebrados")
        return [(Strike(), "R$ 199,00")]


def test_links_come_from_text_entities_buttons_and_preview():
    class WP: url = "https://amzn.to/preview1"
    class Media: webpage = WP()
    m = Msg([Ent("https://amzn.to/a1b2c3")], Markup(Row(Btn("https://meli.la/xyz789"), Btn(None))), Media())
    urls, struck = collect_links_and_strikes(m)
    assert urls == ["https://amzn.to/a1b2c3", "https://meli.la/xyz789", "https://amzn.to/preview1"]
    assert struck == ["R$ 199,00"]


def test_a_failure_reading_strikes_never_loses_the_links():
    urls, struck = collect_links_and_strikes(Msg([Ent("https://amzn.to/a1b2c3")], boom=True))
    assert urls == ["https://amzn.to/a1b2c3"] and struck == []


# --------------------------------------------------------------------- links
def test_unknown_redirector_is_a_candidate_but_social_links_are_not():
    i = U.analyze("https://go.canalpromo.link/abc123?utm_source=tg&u=https%3A%2F%2Fwww.amazon.com.br%2Fdp%2FB0CHX1W1XY", DOMAINS)
    assert i is not None and i.store_id is None and "utm_source" not in i.canonical and "u=" in i.canonical
    assert U.analyze("https://go.canalpromo.link/abc123", DOMAINS).is_short
    assert U.analyze("https://go.canalpromo.link", DOMAINS) is None            # só a página inicial
    for bad in ("https://t.me/SamuelF3lipePromo", "https://www.youtube.com/watch?v=1",
                "https://chat.whatsapp.com/Abc", "https://instagram.com/x"):
        assert U.analyze(bad, DOMAINS) is None


def test_same_redirector_different_targets_do_not_collide():
    a = U.analyze("https://go.canalpromo.link/r?id=1", DOMAINS)
    b = U.analyze("https://go.canalpromo.link/r?id=2", DOMAINS)
    assert a.url_hash != b.url_hash


# ------------------------------------------------------------------ processor
class FakePersister:
    def __init__(self): self.bundles = []

    def submit(self, bundle):
        self.bundles.append(bundle)
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(list(range(len(bundle.offers))))
        return fut


class FakeDispatcher:
    async def on_action(self, ev): pass


class FakeAI:
    model = "fake"

    def __init__(self, offers): self.offers, self.calls = offers, 0

    async def extract(self, text, urls, price_hints, categories):
        self.calls += 1
        self.last = (text, urls, price_hints)
        return AIResult(offers=list(self.offers), model="fake", latency_ms=1.0)


CFG = Config(database_url="x", tg_api_id=1, tg_api_hash="x", tg_session="x", ai_timeout_s=2.0)


def build(offers):
    cache = Cache()
    cache.settings = SettingsSnapshot(mode="learning", learning_ends_at=NOW + timedelta(days=3))
    cache.set_stores([StoreInfo("amazon", ("amazon.com.br", "amzn.to"))])
    cache.set_categories([CategoryInfo(1, "eletronicos", None, ())])
    ai, pers = FakeAI(offers), FakePersister()
    return cache, Processor(CFG, cache, ai, pers, FakeDispatcher()), ai, pers


def offer(price=19990, idx=0, name="JBL Tune 510BT"):
    return AIOffer(url_index=idx, product_name=name, brand="JBL", model="Tune 510BT",
                   price_cents=price, condition="new", confidence=0.9)


def msg(text, extra=()):
    return IncomingMessage(1, -100, int(time.time() * 1000) % 10**9, NOW, NOW, time.perf_counter(), text, list(extra))


def run(c): return asyncio.run(c)


def test_channel_redirector_with_price_reaches_the_ai():
    cache, proc, ai, pers = build([offer()])
    run(proc.handle(msg("🔥 Fone JBL Tune por R$ 199,90\n👉 https://go.canalpromo.link/abc123")))
    assert ai.calls == 1 and len(pers.bundles[0].offers) == 1
    o = pers.bundles[0].offers[0]
    assert o.store_id is None and o.price_cents == 19990        # sem Pix (loja desconhecida), mas coleta preço


def test_hidden_button_link_with_text_price_is_not_dropped():
    cache, proc, ai, pers = build([offer()])
    run(proc.handle(msg("Fone JBL Tune por R$ 199,90 (clique no botão)", extra=["https://amzn.to/a1b2c3"])))
    assert ai.calls == 1 and pers.bundles[0].offers[0].store_id == "amazon"


def test_installment_only_message_goes_to_ai_which_decides():
    cache, proc, ai, pers = build([offer(price=99900, name="Smart TV 50")])
    run(proc.handle(msg("Smart TV 50 em 10x de R$ 99,90 https://amzn.to/tv5050")))
    assert ai.calls == 1 and pers.bundles[0].offers[0].price_cents == 99900


def test_single_offer_without_url_index_uses_the_best_link():
    cache, proc, ai, pers = build([offer(idx=None)])
    run(proc.handle(msg("Fone JBL por R$ 199,90 https://go.canalpromo.link/r1 e https://amzn.to/a1b2c3")))
    o = pers.bundles[0].offers[0]
    assert o.store_id == "amazon" and o.url.endswith("a1b2c3")  # loja conhecida vem primeiro


def test_drops_are_counted_by_reason_and_logged():
    cache, proc, ai, pers = build([offer()])
    run(proc.handle(msg("Entre no grupo https://t.me/SamuelF3lipePromo e ganhe R$ 50")))   # só link social
    run(proc.handle(msg("Promoção imperdível! https://amzn.to/zzz999")))                    # sem nenhum valor
    c = proc.metrics.counters
    assert c["drop_no_link"] == 1 and c["drop_no_price"] == 1 and ai.calls == 0 and not pers.bundles
