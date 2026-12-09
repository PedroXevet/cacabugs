"""Links: resolução de encurtador/afiliado e integração com o pipeline (sem rede)."""
import asyncio
import time
from datetime import datetime, timedelta, timezone

from app.config import Config
from app.core.cache import Cache
from app.core.models import CategoryInfo, IncomingMessage, SettingsSnapshot, StoreInfo
from app.pipeline import urls as U
from app.pipeline.ai_types import AIOffer, AIResult
from app.pipeline.processor import Processor
from app.pipeline.unshorten import Unshortener

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
DOMAINS = {
    "amazon.com.br": "amazon", "amzn.to": "amazon",
    "kabum.com.br": "kabum", "pichau.com.br": "pichau", "terabyteshop.com.br": "terabyteshop",
}


# ------------------------------------------------------------- regra de decisão
def test_needs_resolution_only_for_links_without_product_id():
    assert Unshortener.needs_resolution(None) is False
    # atalho de loja conhecida: resolve para descobrir o ASIN (vira atalho de produto)
    amazon_short = U.analyze("https://amzn.to/abc123", DOMAINS)
    assert amazon_short.is_short and Unshortener.needs_resolution(amazon_short) is True
    # link direto de produto já traz o id: não gasta requisição
    direct = U.analyze("https://amazon.com.br/dp/B0CHX1W1XY", DOMAINS)
    assert direct.external_id == "B0CHX1W1XY" and Unshortener.needs_resolution(direct) is False
    assert Unshortener.needs_resolution(U.analyze("https://bit.ly/abc123", DOMAINS)) is True
    long_redirector = U.analyze("https://go.canalpromo.link/abc/def/ghi", DOMAINS)
    assert long_redirector.store_id is None and Unshortener.needs_resolution(long_redirector) is False


def test_disabled_unshortener_never_touches_the_network():
    u = Unshortener()                       # desligado por padrão
    assert u.enabled is False

    async def go():
        assert await u.resolve("https://bit.ly/abc123") is None

    asyncio.run(go())
    assert u.stats["skipped"] == 1 and u.stats["resolved"] == 0


# ------------------------------------------------------------- pipeline (mock)
class FakeUnshortener(Unshortener):
    def __init__(self, mapping):
        super().__init__(enabled=True)
        self.mapping = mapping
        self.calls = []

    async def resolve(self, url):
        self.calls.append(url)
        return self.mapping.get(url)


class FakePersister:
    def __init__(self):
        self.bundles = []

    def submit(self, bundle):
        self.bundles.append(bundle)
        fut = asyncio.get_running_loop().create_future()
        fut.set_result(list(range(len(bundle.offers))))
        return fut


class FakeDispatcher:
    async def on_action(self, ev):
        pass


class FakeAI:
    model = "fake"

    def __init__(self, offers):
        self.offers, self.calls = offers, 0

    async def extract(self, text, urls, price_hints, categories):
        self.calls += 1
        self.last_urls = urls
        return AIResult(offers=list(self.offers), model="fake", latency_ms=1.0)


CFG = Config(database_url="x", tg_api_id=1, tg_api_hash="x", tg_session="x", ai_timeout_s=2.0)


def _build(unshortener):
    cache = Cache()
    cache.settings = SettingsSnapshot(mode="learning", learning_ends_at=NOW + timedelta(days=3))
    cache.set_stores([
        StoreInfo("amazon", ("amazon.com.br", "amzn.to")),
        StoreInfo("kabum", ("kabum.com.br",)),
    ])
    cache.set_categories([CategoryInfo(1, "eletronicos", None, ())])
    ai, pers = FakeAI([AIOffer(url_index=0, product_name="Placa de Vídeo RTX 4070",
                               brand="NVIDIA", model="RTX 4070", price_cents=349900,
                               condition="new", confidence=0.9)]), FakePersister()
    return cache, Processor(CFG, cache, ai, pers, FakeDispatcher(), unshortener=unshortener), ai, pers


def _msg(text):
    return IncomingMessage(1, -100, 1, NOW, NOW, time.perf_counter(), text)


def test_short_link_resolves_to_store_before_ai():
    fake = FakeUnshortener({"https://bit.ly/kabum4070": "https://www.kabum.com.br/produto/987654/rtx-4070"})
    cache, proc, ai, pers = _build(fake)

    async def go():
        await proc.handle(_msg("🏷️ Placa de Vídeo RTX 4070 por R$ 3.499,00 https://bit.ly/kabum4070"))

    asyncio.run(go())
    assert fake.calls == ["https://bit.ly/kabum4070"]          # só o link curto foi seguido
    assert ai.calls == 1
    offer = pers.bundles[0].offers[0]
    assert offer.store_id == "kabum"
    assert offer.price_cents == 349900


def test_store_label_prefers_stores_name_then_id_then_host():
    cache, proc, _ai, _pers = _build(FakeUnshortener({}))
    # sem nome no banco: cai para o id
    assert proc._store_label("kabum", "kabum.com.br") == "kabum"
    # com nome: é esse que sai no texto do alerta
    cache.stores["kabum"] = StoreInfo("kabum", ("kabum.com.br",), name="KaBuM!")
    assert proc._store_label("kabum", "kabum.com.br") == "KaBuM!"
    # loja desconhecida: mostra o host do link
    assert proc._store_label(None, "go.canalpromo.link") == "go.canalpromo.link"
