"""Pure unit tests: QA checks, payload parsing, holdout assignment, offer eligibility, state building."""
from datetime import datetime, timedelta, timezone

import pytest

from brand_ai import ghl_parser, ingest, qa, retrieval, state

OFFER = {"id": "client_accelerator", "name": "Client Accelerator", "price": 497.0, "cta_url": "https://example.com/acc",
         "who_for": "x", "topics": []}
CONTENT = {"id": "c1", "title": "T", "url": "https://example.com/c1", "body": "Cut cost per lead from $42 to $17.",
           "topics": ["ads"]}
CTX = {"candidates": {"offers": [OFFER], "content": [CONTENT], "testimonials": []},
       "brief": {"owned_offers": []}, "disclaimers": {"income_claim": "INCOME DISCLAIMER",
                                                      "testimonial": "TESTI DISCLAIMER", "results_claim": "RES"},
       "prior_subjects": ["Old subject"]}
MATS = {"content": CONTENT, "offer": OFFER, "testimonials": []}
FILLER = " ".join(["word"] * 80)


def writer(body, claims=(), subject="New subject", cta="https://example.com/acc", used=("c1",), offer="client_accelerator"):
    return {"subject": subject, "preheader": "p", "body_text": body, "claims": list(claims), "cta_url": cta,
            "used_kb_item_ids": list(used), "used_offer_id": offer}


def run(w, plan=None):
    final = qa.assemble(w["body_text"], qa.required_claim_types(w["claims"], [], w["body_text"], MATS["offer"]),
                        CTX["disclaimers"])
    return qa.check(writer=w, final_body=final, plan=plan or {"testimonial_ids": []}, ctx=CTX, materials=MATS)


def test_clean_email_passes():
    assert run(writer(f"{FILLER} It's $497. https://example.com/acc")) == []


@pytest.mark.parametrize("body,claims,issue", [
    (f"{FILLER} Only $397 today.", [], "not in offer or source"),
    (f"{FILLER} see https://bad.example.net/x", [], "link not allowed"),
    (f"{FILLER} This is risk-free.", [], "banned phrase"),
    (f"{FILLER} Hi [First Name]", [], "placeholder"),
    (f"{FILLER} Clients improved 300% fast.", [], "no claims were declared"),
    ("too short", [], "length"),
])
def test_bad_emails_fail(body, claims, issue):
    assert any(issue in i for i in run(writer(body, claims)))


def test_amounts_from_source_material_are_allowed_but_must_be_flagged():
    body = f"{FILLER} One client cut cost per lead from $42 to $17."
    assert any("no claims" in i for i in run(writer(body)))
    assert run(writer(body, [{"text": "cut", "claim_type": "results_claim"}])) == []


def test_disclaimers_are_appended_by_code():
    final = qa.assemble("Body", ["income_claim", "testimonial"], CTX["disclaimers"])
    assert "INCOME DISCLAIMER" in final and "TESTI DISCLAIMER" in final and "{{unsubscribe_link}}" in final


def test_repeated_subject_and_owned_offer_fail():
    ctx_owned = {**CTX, "brief": {"owned_offers": ["client_accelerator"]}}
    w = writer(f"{FILLER} $497", subject="old SUBJECT")
    final = qa.assemble(w["body_text"], [], CTX["disclaimers"])
    issues = qa.check(writer=w, final_body=final, plan={"testimonial_ids": []}, ctx=ctx_owned, materials=MATS)
    assert any("repeats" in i for i in issues) and any("already-owned" in i for i in issues)


def test_parser_maps_events_and_dedupes():
    p = {"event": "EmailOpened", "timestamp": "2026-11-01T10:00:00Z", "message_id": "m1",
         "contact": {"id": "g1", "email": " A@Example.test "}, "customData": {"kb_item_id": "x"}}
    c, e = ghl_parser.parse(p)
    assert e["type"] == "email_opened" and c["email"] == "a@example.test"
    assert ghl_parser.dedupe_key(p) == ghl_parser.dedupe_key(dict(p))
    with pytest.raises(ghl_parser.PayloadError):
        ghl_parser.parse({**p, "event": "Nope"})
    with pytest.raises(ghl_parser.PayloadError):
        ghl_parser.parse({**p, "contact": {"id": "g1"}})


def test_holdout_assignment_is_stable_and_about_20_percent():
    ids = [f"contact_{i}" for i in range(10000)]
    share = sum(ingest.is_holdout(i) for i in ids) / len(ids)
    assert 0.18 <= share <= 0.22
    assert [ingest.is_holdout(i) for i in ids[:100]] == [ingest.is_holdout(i) for i in ids[:100]]
    a_share = sum(ingest.slot_group(i) == "A" for i in ids) / len(ids)
    assert 0.47 <= a_share <= 0.53


# Eligibility rule mechanics (synthetic offers; the Growth Academy KB itself states no prerequisites).
RULE_OFFERS = [
    {"id": "starter", "eligibility_rules": {"excludes_owned_any": ["premium"], "min_engagement": 2}},
    {"id": "premium", "eligibility_rules": {"requires_owned_any": ["core", "group"], "excludes_owned_any": ["premium"]}},
    {"id": "core", "eligibility_rules": {}},
]


@pytest.mark.parametrize("owned,eng,offer_id,ok", [
    (set(), 5, "premium", False), ({"group"}, 5, "premium", True),
    ({"premium"}, 5, "starter", False), (set(), 1, "starter", False),
    ({"core"}, 5, "core", False), (set(), 0, "core", True)])
def test_offer_eligibility(owned, eng, offer_id, ok):
    o = next(x for x in RULE_OFFERS if x["id"] == offer_id)
    assert retrieval.offer_allowed(o, owned, eng)[0] is ok


def test_state_refund_removes_ownership_and_ignored_topics():
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    ev = [{"type": "purchase", "occurred_at": now - timedelta(days=10), "offer_id": "o1", "topic": None, "kb_item_id": None},
          {"type": "refund", "occurred_at": now - timedelta(days=5), "offer_id": "o1", "topic": None, "kb_item_id": None}]
    ev += [{"type": "email_delivered", "occurred_at": now - timedelta(days=d), "topic": "hiring", "kb_item_id": None,
            "offer_id": None} for d in (3, 6, 9)]
    s = state.build_state(ev, {}, now)
    assert s["owned_offer_ids"] == [] and s["ignored_topics"] == ["hiring"]


def test_advice_percentages_from_content_are_not_claims_but_result_figures_are():
    mats = {"content": {"id": "c2", "kind": "free_content", "title": "T", "url": "https://example.com/c2",
                        "body": "Spend 70% of the call on diagnosis.", "topics": []}, "offer": None, "testimonials": []}
    ctx = {**CTX, "candidates": {**CTX["candidates"], "content": [mats["content"]]}}
    w = writer(f"{FILLER} Spend 70% of the call on diagnosis.", cta=None, used=("c2",), offer=None)
    final = qa.assemble(w["body_text"], [], CTX["disclaimers"])
    assert qa.check(writer=w, final_body=final, plan={"testimonial_ids": []}, ctx=ctx, materials=mats) == []
    w2 = writer(f"{FILLER} Spend 70% of the call on diagnosis. Clients close 40% more.", cta=None, used=("c2",), offer=None)
    issues = qa.check(writer=w2, final_body=final, plan={"testimonial_ids": []}, ctx=ctx, materials=mats)
    assert any("no claims" in i for i in issues)


def test_surveillance_phrasing_is_blocked():
    assert any("banned phrase" in i for i in run(writer(f"{FILLER} You've come back to our video three times. $497")))


def test_money_in_a_testimonial_always_gets_the_income_disclaimer():
    claims = [{"text": "Dev grew from $8,000 to $21,000 per month", "claim_type": "testimonial"}]
    assert qa.required_claim_types(claims, ["t_dev"], "Dev grew from $8,000 to $21,000 per month.", OFFER) == \
        ["income_claim", "testimonial"]
    # the offer's own price / audience figures are not income claims
    assert qa.required_claim_types([], [], "It costs $497.", OFFER) == []


def test_budget_cap_stops_before_a_call_that_could_cross_it():
    from brand_ai.llm import BudgetExhausted, BudgetLLM

    class Priced:
        def plan(self, ctx):
            return "p", {"cost_usd": 0.01}

        def write(self, ctx, plan, materials, feedback=None):
            return "w", {"cost_usd": 0.10}

        def review(self, ctx, final_email, materials):
            return "r", {"cost_usd": 0.01}

    b = BudgetLLM(Priced(), max_usd=0.50, spent_before=0.20)
    b.plan({}), b.write({}, None, {}), b.review({}, {}, {})   # total 0.32
    b.write({}, None, {})                                    # 0.32 + reserve 0.15 <= 0.50 -> runs, total 0.42
    with pytest.raises(BudgetExhausted):
        b.write({}, None, {})                                # 0.42 + 0.15 > 0.50 -> refused before calling
    assert round(b.total, 2) == 0.42 and b.calls == 4
