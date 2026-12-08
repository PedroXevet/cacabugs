from app.pipeline import urls as U
from app.pipeline.normalize import canonical_key, key_tokens, similarity
from app.pipeline.regex_layer import extract, fmt_brl, to_cents

DOMAINS = {
    "amazon.com.br": "amazon", "amzn.to": "amazon",
    "mercadolivre.com.br": "mercadolivre", "meli.la": "mercadolivre",
    "shopee.com.br": "shopee", "kabum.com.br": "kabum", "magazineluiza.com.br": "magalu",
}


# ------------------------------------------------------------------ preços
def test_to_cents_formats():
    assert to_cents("1.299,90") == 129990
    assert to_cents("99,90") == 9990
    assert to_cents("1299") == 129900
    assert to_cents("1.299") == 129900
    assert to_cents("99.90") == 9990
    assert to_cents("0,01") == 1
    assert to_cents("0") is None


def test_simple_price():
    r = extract("Notebook Acer R$ 2.999,90 https://amzn.to/abc123")
    assert r.price_cents == 299990 and not r.ambiguous and r.has_signal


def test_de_por_original_price():
    r = extract("De R$ 1.999,00 por R$ 999,00 🔥 https://amzn.to/abc123")
    assert r.price_cents == 99900 and r.original_price_cents == 199900 and not r.ambiguous


def test_installment_is_not_the_price():
    r = extract("Smart TV 50 por R$ 1.899 (10x de R$ 189,90 sem juros) https://amzn.to/xyz789")
    assert r.price_cents == 189900 and not r.ambiguous


def test_only_installment_has_no_price_but_still_goes_to_ai():
    r = extract("TV em 12x de R$ 150,00 https://amzn.to/xyz789")
    assert r.price_cents is None                      # parcela nunca vira preço do produto
    assert r.mentioned_prices == [15000] and r.has_signal   # mas a IA recebe a mensagem para decidir


def test_sole_de_price_is_the_offer_price_but_ambiguous():
    r = extract("Whey Protein 900g de R$ 89,90 https://amzn.to/xyz789")
    assert r.price_cents == 8990 and r.ambiguous      # sem fast path: a IA confirma


def test_coupon_discount_and_free_shipping_are_ignored():
    r = extract("Fone R$ 199,90 + cupom R$ 20 OFF, frete grátis acima de R$ 99 https://amzn.to/aaa111")
    assert r.price_cents == 19990 and not r.ambiguous


def test_two_real_prices_are_ambiguous():
    r = extract("Mouse R$ 59,90 ou Teclado R$ 89,90 https://amzn.to/aaa111")
    assert r.ambiguous and r.price_cents == 5990


def test_pix_price_wins_over_card_price():
    r = extract("Console R$ 2.499 no Pix (R$ 2.699 no cartão) https://amzn.to/aaa111")
    assert r.price_cents == 249900 and not r.ambiguous


def test_struck_text_is_original_price():
    r = extract("Cadeira R$ 1.200 R$ 599 https://amzn.to/aaa111", struck_texts=["R$ 1.200"])
    assert r.original_price_cents == 120000 and r.price_cents == 59900


def test_bare_price_without_rs():
    r = extract("Tênis por 249,90 https://amzn.to/aaa111")
    assert r.price_cents == 24990


def test_keywords_coupon_condition():
    r = extract("🚨 BUG corre! Cupom: PROMO10 notebook usado R$ 100 https://amzn.to/aaa111")
    assert "bug" in r.keywords and "corre" in r.keywords and r.bug_language
    assert r.coupon == "PROMO10"
    assert r.condition_hint == "used"
    assert extract("celular recondicionado R$ 900 https://amzn.to/aaa111").condition_hint == "refurbished"


def test_urls_bare_and_entities():
    r = extract("Veja amzn.to/AbC123 agora R$ 10", extra_urls=["https://www.amazon.com.br/dp/B0CHX1W1XY?tag=x"])
    assert "https://amzn.to/AbC123" in r.urls and any("B0CHX1W1XY" in u for u in r.urls)
    r2 = extract("Link: https://amzn.to/abc123. Corre!")
    assert r2.urls == ["https://amzn.to/abc123"]


def test_fmt_brl():
    assert fmt_brl(129990) == "R$ 1.299,90"
    assert fmt_brl(5) == "R$ 0,05"


# ------------------------------------------------------------------- links
def test_amazon_ext_id_and_canonical():
    i = U.analyze("https://www.amazon.com.br/Notebook-Acer/dp/B0CHX1W1XY/ref=sr_1_1?tag=abc&th=1", DOMAINS)
    assert i.store_id == "amazon" and i.external_id == "B0CHX1W1XY"
    assert i.canonical == "https://amazon.com.br/dp/B0CHX1W1XY"
    j = U.analyze("https://amazon.com.br/Notebook-Acer/dp/B0CHX1W1XY?tag=outro", DOMAINS)
    assert i.url_hash == j.url_hash


def test_mercadolivre_and_others():
    i = U.analyze("https://produto.mercadolivre.com.br/MLB-3456789012-notebook-gamer-_JM", DOMAINS)
    assert i.store_id == "mercadolivre" and i.external_id == "MLB3456789012"
    s = U.analyze("https://shopee.com.br/Fone-Bluetooth-i.123456.7890123", DOMAINS)
    assert s.external_id == "123456.7890123"
    k = U.analyze("https://www.kabum.com.br/produto/123456/placa-de-video", DOMAINS)
    assert k.external_id == "123456"
    m = U.analyze("https://www.magazineluiza.com.br/notebook-x/p/237445500/in/note/", DOMAINS)
    assert m.external_id == "237445500"


def test_short_and_ignored_links():
    s = U.analyze("https://amzn.to/3xYzAbC", DOMAINS)
    assert s.store_id == "amazon" and s.is_short and s.external_id is None
    b = U.analyze("https://bit.ly/abc123", DOMAINS)
    assert b.store_id is None and b.is_short
    assert U.analyze("https://t.me/canal", DOMAINS) is None
    assert U.analyze("https://youtube.com/watch?v=1", DOMAINS) is None


# ------------------------------------------------------------ normalização
def test_canonical_key_is_order_and_unit_insensitive():
    a = canonical_key("Samsung", "Galaxy S24", "256 GB")
    b = canonical_key("samsung", "galaxy s24", "256gb")
    c = canonical_key(None, "256GB Samsung Galaxy S24")
    assert a == b == c


def test_plus_and_variant_do_not_merge():
    assert canonical_key("Samsung", "Galaxy S24+") != canonical_key("Samsung", "Galaxy S24")
    assert canonical_key("Apple", "iPhone 15", "128GB") != canonical_key("Apple", "iPhone 15", "256GB")


def test_similarity_rules():
    a = key_tokens("Samsung", "Galaxy S24 FE Smartphone", "256GB")
    b = key_tokens("Samsung", "Galaxy S24 FE", "256GB")
    assert similarity(a, b) >= 0.8
    # "5G" tem número: é tratado como variante diferente (mais seguro que fundir)
    assert similarity(key_tokens("Samsung", "Galaxy S24 FE 5G", "256GB"), b) == 0.0
    ultra = key_tokens("Samsung", "Galaxy S24 Ultra", "256GB")
    s24 = key_tokens("Samsung", "Galaxy S24", "256GB")
    assert similarity(ultra, s24) == 0.0   # Ultra != base, mesmo com Jaccard alto
    assert similarity(key_tokens("Samsung", "Galaxy S24", "128GB"), s24) == 0.0
