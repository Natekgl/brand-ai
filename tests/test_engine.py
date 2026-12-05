"""Central decision engine on 50 synthetic contacts (offline StubLLM): a full simulated week, dry run."""
import re
from datetime import timedelta

import pytest

from brand_ai import db, engine
from brand_ai.llm import StubLLM
from conftest import TENANT_A, set_controls
from seed import load
from seed.synthetic import ANCHOR

from seed.synthetic import ACTIVE_FULL as ACTIVE


@pytest.fixture
def week(seeded_a):
    llm = StubLLM()
    runs = [engine.run_daily(seeded_a, ANCHOR + timedelta(days=d), llm) for d in range(7)]
    return seeded_a, runs


def per_contact(conn):
    return db.fetchall(conn, """select c.id, c.persona, c.holdout, c.in_sales_conversation,
                                       count(d.id) n from app.contacts c left join app.drafts d on d.contact_id = c.id
                                group by c.id""")


def test_week_counts_per_persona(week):
    conn, runs = week
    assert all(r["status"] == "ok" and r["errors"] == 0 for r in runs)
    for c in per_contact(conn):
        if c["holdout"] or c["persona"] in ("unsubscribed", "bounced") or c["in_sales_conversation"]:
            expected = 0
        elif c["persona"] in ACTIVE:
            expected = 3
        elif c["persona"] == "cold_60d":
            expected = 1
        elif c["persona"] == "owner_recent_question":
            expected = 2            # replied Sunday -> paused until Wednesday
        elif c["persona"] == "coaching_client":
            expected = 2            # owns both offers: two unread resources, then nothing left to send
        assert c["n"] == expected, (c["persona"], c["n"], expected)


def test_holdout_is_about_20_percent_and_never_drafted(week):
    conn, _ = week
    rows = per_contact(conn)
    h = [r for r in rows if r["holdout"]]
    assert 4 <= len(h) <= 16                        # 20% of 50 with sampling noise
    assert all(r["n"] == 0 for r in h)


def test_no_owned_offer_pitched_and_pitch_rule(week):
    conn, _ = week
    rows = db.fetchall(conn, """select d.contact_id, d.slot_date, d.email_type, d.used_offer_id, s.owned_offer_ids
                                  from app.drafts d join app.contact_state s using (contact_id) order by 1, 2""")
    assert any(r["email_type"] == "pitch" for r in rows)
    by = {}
    for r in rows:
        assert r["used_offer_id"] not in r["owned_offer_ids"]
        by.setdefault(r["contact_id"], []).append(r["email_type"])
    for seq in by.values():
        for i, t in enumerate(seq):
            if t == "pitch":
                assert seq[max(0, i - 2):i] == ["value", "value"]


def test_prices_links_and_disclaimers(week):
    conn, _ = week
    offers = {r["id"]: float(r["price"]) for r in db.fetchall(conn, "select id, price from app.offers")}
    disc = {r["claim_type"]: r["text"] for r in db.fetchall(conn, "select claim_type, text from app.disclaimers")}
    drafts = db.fetchall(conn, "select * from app.drafts")
    assert len(drafts) > 0
    for d in drafts:
        assert d["qa_status"] == "passed", d["qa_result"]
        if d["used_offer_id"] and offers[d["used_offer_id"]] > 0:
            assert f"${offers[d['used_offer_id']]:,.0f}" in d["body_text"]
        for c in d["claims"]:
            assert disc[c["claim_type"]] in d["body_text"]
        assert "{{unsubscribe_link}}" in d["body_text"]
        assert not re.findall(r"https?://\S+", d["body_text"])   # the KB has no URLs, so no email may link


def test_dry_run_writes_nothing_outbound_and_audits_everything(week):
    conn, _ = week
    n = db.fetchone(conn, "select count(*) n from app.drafts")["n"]
    assert db.fetchone(conn, "select count(*) n from app.drafts where approval_state <> 'pending'")["n"] == 0
    assert db.fetchone(conn, "select count(*) n from app.sends")["n"] == 0
    assert db.fetchone(conn, "select count(*) n from app.exposures")["n"] == 0   # exposures only after real sends
    assert db.fetchone(conn, "select count(*) n from app.audit_log where action='draft_created'")["n"] == n
    per = db.fetchall(conn, """select d.id, count(a.id) filter (where a.step='planner') p,
                                      count(a.id) filter (where a.step='writer') w, count(a.id) filter (where a.step='qa') q
                                 from app.drafts d join app.ai_decisions a
                                   on a.contact_id = d.contact_id and a.slot_date = d.slot_date group by d.id""")
    assert len(per) == n and all(r["p"] >= 1 and r["w"] >= 1 and r["q"] >= 1 for r in per)


def test_no_content_repeated_for_a_contact_within_the_week(week):
    conn, _ = week
    for r in db.fetchall(conn, """select contact_id, array_agg(k) ks from app.drafts, unnest(used_kb_item_ids) k
                                  group by contact_id"""):
        assert len(r["ks"]) == len(set(r["ks"]))


def test_rerun_same_day_creates_no_duplicates(seeded_a):
    llm = StubLLM()
    first = engine.run_daily(seeded_a, ANCHOR, llm)
    second = engine.run_daily(seeded_a, ANCHOR, llm)
    assert first["drafted"] > 0 and second["drafted"] == 0


def test_event_replay_is_idempotent(seeded_a):
    assert load.load_contacts(seeded_a)["events_new"] == 0


@pytest.mark.parametrize("fault,issue", [("hallucinated_price", "not in offer or source"),
                                         ("unknown_url", "link not allowed"), ("qa_fail", "reviewer:")])
def test_bad_output_is_flagged_not_hidden(seeded_a, fault, issue):
    llm = StubLLM(faults={fault})
    for d in range(5):    # pitches appear by the 3rd email
        engine.run_daily(seeded_a, ANCHOR + timedelta(days=d), llm)
    failed = db.fetchall(seeded_a, "select qa_result from app.drafts where qa_status='failed'")
    assert failed and all(any(issue in i for i in f["qa_result"]["issues"]) for f in failed)
    assert all(f["qa_result"]["attempts"] == 2 for f in failed)   # one rewrite attempt, then human review


def test_invalid_plan_ids_never_become_drafts(seeded_a):
    r = engine.run_daily(seeded_a, ANCHOR, StubLLM(faults={"bad_id"}))
    assert r["drafted"] == 0 and r["skipped"] == r["eligible"] > 0
    assert db.fetchone(seeded_a, "select count(*) n from app.ai_decisions where output ? 'rejected'")["n"] > 0


@pytest.mark.parametrize("flags", [{"ai_enabled": False}, {"emergency_stop": True}])
def test_controls_block_drafting(seeded_a, su, flags):
    set_controls(su, TENANT_A, **flags)
    llm = StubLLM()
    r = engine.run_daily(seeded_a, ANCHOR, llm)
    assert r["status"] == "blocked" and llm.calls["plan"] == 0
    assert db.fetchone(seeded_a, "select count(*) n from app.drafts")["n"] == 0


def test_drafting_works_with_sending_and_crm_writes_off(seeded_a):
    ctl = db.controls(seeded_a)
    assert not ctl["send_enabled"] and not ctl["crm_write_enabled"] and ctl["ai_enabled"]
    assert engine.run_daily(seeded_a, ANCHOR, StubLLM())["drafted"] > 0


def test_cost_is_logged_per_decision(week):
    conn, _ = week
    assert db.fetchone(conn, "select count(*) n from app.ai_decisions where cost_usd is null")["n"] == 0
