import asyncio
from datetime import datetime, timedelta, timezone

from app.core.cache import Cache, CategoryTree
from app.core.models import CategoryInfo, Rule, SettingsSnapshot, StoreInfo
from app.pipeline.ai_types import AIError
from app.telegram.refs import parse_ref
from app.voice.rules_parser import (
    VoiceContext, VoiceService, describe_plan, plan_changes,
)

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
CATS = CategoryTree([
    CategoryInfo(1, "casa", None, ()),
    CategoryInfo(2, "moveis", 1, ("sofa", "cama")),
    CategoryInfo(3, "eletronicos", None, ()),
    CategoryInfo(4, "celulares", 3, ("celular",)),
])


def ctx(active=()):
    return VoiceContext(CATS, {"amazon", "mercadolivre"}, 30.0, list(active))


def add(rt, mt, value, **kw):
    return {"op": "add", "rule_type": rt, "match_type": mt, "value": value, **kw}


# ------------------------------------------------------------------ plano
def test_user_example_becomes_block_and_priority_rules():
    acts = [
        add("block", "keyword", "sofá"), add("block", "keyword", "Cama"), add("block", "category", "moveis"),
        add("priority", "keyword", "notebook gamer"),
        add("priority", "category", "celulares", min_discount_pct=None),
    ]
    p = plan_changes(acts, ctx(), NOW)
    kinds = [(r.rule_type, r.match_type, r.keyword, r.category_id, r.min_discount_pct) for r in p.add]
    assert ("block", "keyword", "sofa", None, None) in kinds
    assert ("block", "keyword", "cama", None, None) in kinds
    assert ("block", "category", None, 2, None) in kinds
    assert ("priority", "keyword", "notebook gamer", None, 30.0) in kinds      # "muito barato" -> padrão
    assert ("priority", "category", None, 4, 30.0) in kinds
    assert not p.deactivate and not p.requires_confirmation


def test_priority_numbers_are_clamped_and_converted():
    p = plan_changes([add("priority", "keyword", "tv", min_discount_pct=150, max_price_brl=1999.9,
                          action="notify_and_pix", expires_in_hours=24)], ctx(), NOW)
    r = p.add[0]
    assert r.min_discount_pct == 95.0 and r.max_price_cents == 199990 and r.action == "notify_and_pix"
    assert r.expires_at == NOW + timedelta(hours=24)


def test_invalid_inputs_are_filtered_with_notes():
    p = plan_changes([
        add("block", "keyword", "; drop table"),          # caracteres inválidos
        add("block", "store", "casas bahia"),             # loja inexistente
        add("block", "category", "brinquedos"),           # slug inexistente -> vira palavra
        add("maybe", "keyword", "x"),                     # tipo inválido
        {"op": "explode"},
        "lixo",
    ], ctx(), NOW)
    assert [(r.match_type, r.keyword) for r in p.add] == [("keyword", "brinquedos")]
    assert len(p.notes) >= 4


def test_duplicates_replacements_and_opposites():
    existing = [
        Rule(10, "block", "keyword", keyword="sofa"),
        Rule(11, "priority", "keyword", keyword="celular", min_discount_pct=50),
        Rule(12, "priority", "keyword", keyword="tv", min_discount_pct=40),
    ]
    p = plan_changes([
        add("block", "keyword", "sofá"),                                  # já bloqueado: ignora
        add("priority", "keyword", "celular", min_discount_pct=35),       # substitui a #11
        add("block", "keyword", "tv"),                                    # oposta da #12
        add("block", "keyword", "tv"),                                    # duplicada no mesmo comando
    ], ctx(existing), NOW)
    assert sorted(p.deactivate) == [11, 12]
    assert [(r.rule_type, r.keyword, r.min_discount_pct) for r in p.add] == [
        ("priority", "celular", 35.0), ("block", "tv", None)]
    assert any("já estava bloqueado" in n for n in p.notes)


def test_remove_by_value_by_id_and_missing():
    existing = [Rule(10, "block", "keyword", keyword="sofa"), Rule(11, "block", "category", category_id=2)]
    p = plan_changes([{"op": "remove", "match_type": "keyword", "value": "sofá"},
                      {"op": "remove", "rule_id": 11},
                      {"op": "remove", "rule_id": 999},
                      {"op": "remove", "match_type": "keyword", "value": "geladeira"}], ctx(existing), NOW)
    assert sorted(p.deactivate) == [10, 11] and len(p.notes) == 2


def test_clear_is_destructive_and_needs_confirmation():
    existing = [Rule(i, "block", "keyword", keyword=f"k{i}") for i in range(1, 4)]
    p = plan_changes([{"op": "clear", "rule_type": "block"}], ctx(existing), NOW)
    assert p.destructive and p.requires_confirmation and sorted(p.deactivate) == [1, 2, 3]


def test_describe_plan_is_built_from_the_real_plan():
    existing = [Rule(10, "block", "keyword", keyword="geladeira")]
    p = plan_changes([add("block", "keyword", "sofa"),
                      add("priority", "category", "celulares", min_discount_pct=40, max_price_brl=2000),
                      {"op": "remove", "rule_id": 10}], ctx(existing), NOW)
    text = describe_plan(p, ctx(existing))
    assert '"sofa"' in text and "categoria celulares" in text and "40%" in text and "R$ 2.000,00" in text
    assert "Removi" in text and "geladeira" in text


# ---------------------------------------------------------------- serviço
class FakeAI:
    model = "fake"

    def __init__(self, data=None, fail=False):
        self.data, self.fail = data, fail

    async def complete_json(self, system, user, max_tokens=1200):
        if self.fail:
            raise AIError("boom")
        return self.data


class FakeStore:
    def __init__(self, rules=()):
        self.rules, self.rows, self.next_id, self.next_rule = list(rules), {}, 1, 100

    async def active_rules(self):
        return list(self.rules)

    async def save(self, *, transcript, stt_model, ai_model, interpretation, reply, status,
                   plan=None, instruction_id=None):
        iid = instruction_id or self.next_id
        if instruction_id is None:
            self.next_id += 1
        created = deact = 0
        if plan is not None and status == "applied":
            dead = set(plan.deactivate)
            deact = len([r for r in self.rules if r.id in dead])
            self.rules = [r for r in self.rules if r.id not in dead]
            for n in plan.add:
                self.rules.append(Rule(self.next_rule, n.rule_type, n.match_type, n.keyword, n.category_id,
                                       None, n.store_id, n.min_discount_pct, n.max_price_cents, n.action, n.expires_at))
                self.next_rule += 1
                created += 1
        self.rows[iid] = dict(id=iid, transcript=transcript, stt_model=stt_model, ai_model=ai_model,
                              ai_interpretation=interpretation, reply=reply, status=status)
        return iid, created, deact

    async def get(self, iid):
        return self.rows.get(iid)


def service(data=None, fail=False, rules=()):
    cache = Cache()
    cache.settings = SettingsSnapshot(vague_cheap_discount_pct=30.0)
    cache.set_stores([StoreInfo("amazon", ("amazon.com.br",)), StoreInfo("mercadolivre", ("mercadolivre.com.br",))])
    cache.set_categories([CategoryInfo(1, "casa", None, ()), CategoryInfo(2, "moveis", 1, ("sofa", "cama")),
                          CategoryInfo(3, "eletronicos", None, ()), CategoryInfo(4, "celulares", 3, ("celular",))])
    store = FakeStore(rules)
    return VoiceService(FakeAI(data, fail), store, cache), store, cache


def run(c):
    return asyncio.run(c)


def test_service_applies_and_reloads_cache():
    data = {"actions": [add("block", "keyword", "sofá"), add("block", "category", "moveis")],
            "reply": "ok", "confidence": 0.95}
    svc, store, cache = service(data)
    res = run(svc.handle_text("não me manda mais sofá nem móveis"))
    assert res.status == "applied" and res.rules_created == 2
    assert len(store.rules) == 2 and len(cache.rules) == 2        # cache recarregado na hora
    assert "sofa" in res.reply


def test_service_low_confidence_waits_for_confirmation_then_applies():
    data = {"actions": [add("block", "keyword", "tv")], "confidence": 0.4}
    svc, store, cache = service(data)
    res = run(svc.handle_text("acho que não quero tv"))
    assert res.status == "pending_confirmation" and res.reply.endswith("Confirma?") and not store.rules
    done = run(svc.confirm(res.instruction_id))
    assert done.status == "applied" and len(store.rules) == 1
    assert run(svc.confirm(res.instruction_id)).status == "rejected"      # só confirma uma vez


def test_service_reject_and_unclear_and_failures():
    svc, store, _ = service({"actions": [add("block", "keyword", "tv")], "confidence": 0.3})
    res = run(svc.handle_text("tv talvez"))
    assert run(svc.reject(res.instruction_id)).status == "rejected" and not store.rules

    svc2, _, _ = service({"actions": [], "reply": "Você quer bloquear ou ser avisado?"})
    r2 = run(svc2.handle_text("sobre celulares"))
    assert r2.status == "rejected" and "bloquear ou ser avisado" in r2.reply

    svc3, _, _ = service(fail=True)
    assert run(svc3.handle_text("bloqueia sofá")).status == "failed"
    assert run(svc3.handle_text("  ")).status == "rejected"


def test_service_clear_all_requires_confirmation():
    rules = [Rule(i, "block", "keyword", keyword=f"k{i}") for i in range(1, 4)]
    svc, store, _ = service({"actions": [{"op": "clear"}], "confidence": 0.99}, rules=rules)
    res = run(svc.handle_text("limpa todos os filtros"))
    assert res.status == "pending_confirmation" and len(store.rules) == 3
    run(svc.confirm(res.instruction_id))
    assert store.rules == []


# ------------------------------------------------------------------- refs
def test_parse_ref_variants():
    assert parse_ref("@ofertas_br").value == "ofertas_br"
    assert parse_ref("https://t.me/promocoes123").kind == "username"
    assert parse_ref("t.me/s/canalx_bom").value == "canalx_bom"
    assert parse_ref("https://t.me/ofertas_br/1234").value == "ofertas_br"
    inv = parse_ref("https://t.me/+AbCdEfGhIjK")
    assert inv.kind == "invite" and inv.value == "AbCdEfGhIjK"
    assert parse_ref("https://t.me/joinchat/AAAAAEabcdef").kind == "invite"
    for bad in ("", "   ", "https://t.me/c/123/45", "oi", "ab", "https://google.com/x y"):
        assert parse_ref(bad).kind == "invalid", bad
