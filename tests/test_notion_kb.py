"""Notion knowledge base import: parse the saved snapshot (offline) and load it into a tenant."""
import copy
from datetime import timedelta

import pytest

from brand_ai import db, engine, notion_kb, qa
from brand_ai.llm import StubLLM
from seed.synthetic import ANCHOR

SNAP = notion_kb.load_snapshot(notion_kb.DEMO_FIXTURE)


def test_parse_offers_resources_and_guardrails():
    p = notion_kb.parse(SNAP)
    assert p["business"] == "Growth Academy"
    assert {o["id"]: o["price"] for o in p["offers"]} == {
        "business_foundations_course": 299.0, "business_growth_coaching_program": 2000.0}
    assert all(o["cta_url"] == "" for o in p["offers"])          # the KB has no URLs: none invented
    assert {k["id"]: k["kind"] for k in p["kb"]} == {
        "the_online_business_starter_guide": "lead_magnet",
        "five_mistakes_that_stop_businesses_from_scaling": "free_content",
        "the_customer_retention_checklist": "lead_magnet"}
    assert all(k["url"] is None for k in p["kb"])
    assert p["testimonials"] == []                               # "No verified testimonials are available."
    g = p["voice_guide"]
    for must in ["Never include a link", "Do not invent discounts, bonuses, or payment plans",
                 "No payment plan has been confirmed", "No verified testimonials are available",
                 "Friendly, confident, and conversational", "No guaranteed earnings or business outcomes",
                 "— The Growth Academy team"]:
        assert must in g
    assert not qa.URL_RE.search(g)


def test_parse_fails_loudly_on_unexpected_layout():
    broken = copy.deepcopy(SNAP)
    broken["pages"] = [pg for pg in broken["pages"] if not pg["title"].startswith("02")]
    with pytest.raises(ValueError, match="02"):
        notion_kb.parse(broken)
    no_products = copy.deepcopy(SNAP)
    for pg in no_products["pages"]:
        if pg["title"].startswith("02"):
            pg["blocks"] = [b for b in pg["blocks"] if "PRODUCT" not in b["text"]]
    with pytest.raises(ValueError, match="PRODUCT"):
        notion_kb.parse(no_products)


def test_load_retires_stale_imports_is_idempotent_and_tenant_scoped(seeded_a, conn_b):
    # seeded_a already holds the demo KB (the seed loads it through the importer)
    for kid, source in [("stale_notion_item", "notion"), ("old_sample_item", "sample"), ("hand_written", "manual")]:
        db.execute(seeded_a, """insert into app.kb_items (id, kind, title, body, verified, source)
                                values (%s, 'free_content', 't', 'b', true, %s)""", (kid, source))
    db.execute(seeded_a, """insert into app.offers (id, name, price, who_for, cta_url, verified)
                            values ('old_offer', 'Old', 1, 'x', '', true)""")
    r1 = notion_kb.load(seeded_a, notion_kb.parse(SNAP))
    r2 = notion_kb.load(seeded_a, notion_kb.parse(SNAP))
    assert r1["retired"] == {"offers": 1, "kb_items": 2} and r2["retired"] == {"offers": 0, "kb_items": 0}
    assert {o["id"] for o in db.fetchall(seeded_a, "select id from app.offers where active and verified")} == {
        "business_foundations_course", "business_growth_coaching_program"}
    live = {x["id"] for x in db.fetchall(seeded_a, "select id from app.kb_items where verified")}
    assert live == {k["id"] for k in notion_kb.parse(SNAP)["kb"]} | {notion_kb.VOICE_ID, "hand_written"}
    assert db.fetchone(seeded_a, "select count(*) n from app.kb_items")["n"] == 7     # retired, not deleted
    assert db.fetchone(conn_b, "select count(*) n from app.kb_items")["n"] == 0      # other tenant untouched


def test_keep_other_leaves_existing_knowledge(seeded_a):
    db.execute(seeded_a, """insert into app.kb_items (id, kind, title, body, verified, source)
                            values ('old_sample_item', 'free_content', 't', 'b', true, 'sample')""")
    r = notion_kb.load(seeded_a, notion_kb.parse(SNAP), replace=False)
    assert r["retired"] == {"offers": 0, "kb_items": 0}
    assert db.fetchone(seeded_a, "select verified from app.kb_items where id='old_sample_item'")["verified"]


def test_no_disclaimers_or_testimonials_are_invented(seeded_a):
    assert db.fetchone(seeded_a, "select count(*) n from app.disclaimers")["n"] == 0
    assert db.fetchone(seeded_a, "select count(*) n from app.kb_items where kind='testimonial'")["n"] == 0
    assert db.fetchone(seeded_a, "select count(*) n from app.offers where cta_url <> ''")["n"] == 0
    assert db.fetchone(seeded_a, "select count(*) n from app.offers where eligibility_rules <> '{}'")["n"] == 0


def test_drafts_from_notion_knowledge_have_no_links_and_pass_qa(seeded_a):
    llm = StubLLM()
    for d in range(7):
        engine.run_daily(seeded_a, ANCHOR + timedelta(days=d), llm)
    drafts = db.fetchall(seeded_a, "select * from app.drafts")
    assert drafts
    notion_ids = {k["id"] for k in notion_kb.parse(SNAP)["kb"]}
    notion_offers = {"business_foundations_course", "business_growth_coaching_program"}
    for dr in drafts:
        assert set(dr["used_kb_item_ids"]) <= notion_ids
        assert dr["used_offer_id"] in notion_offers | {None}
        assert not qa.URL_RE.search(dr["body_text"].split("---")[0])
    assert all(dr["qa_status"] == "passed" for dr in drafts)
