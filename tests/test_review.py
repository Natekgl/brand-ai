"""Human review queue: approval only through review_draft, by a named reviewer; no auto-approval exists."""
import psycopg
import pytest

from brand_ai import db, engine, review
from brand_ai.llm import StubLLM
from seed.synthetic import ANCHOR


@pytest.fixture
def drafted(seeded_a):
    engine.run_daily(seeded_a, ANCHOR, StubLLM())
    return seeded_a


def one(conn, where="true"):
    return db.fetchone(conn, f"select * from app.drafts where {where} order by created_at limit 1")


def test_engine_cannot_approve(drafted):
    d = one(drafted)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(drafted, "update app.drafts set approval_state='approved', reviewer='bot', reviewed_at=now() where id=%s",
                   (d["id"],))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(drafted, """insert into app.drafts (contact_id, slot_date, email_type, subject, body_text, qa_status,
                                approval_state, reviewer, reviewed_at)
                               values (%s, current_date, 'value', 's', 'b', 'passed', 'approved', 'bot', now())""",
                   (d["contact_id"],))


def test_no_auto_state_exists(su, drafted):
    d = one(drafted)
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute(su, "update app.drafts set approval_state='auto' where id=%s", (d["id"],))
    with pytest.raises(psycopg.errors.CheckViolation):   # even a superuser can't approve without a reviewer
        db.execute(su, "update app.drafts set approval_state='approved' where id=%s", (d["id"],))


def test_reviewer_required_and_decision_final(drafted):
    d = one(drafted)
    with pytest.raises(psycopg.errors.RaiseException, match="reviewer is required"):
        review.decide(drafted, d["id"], "approved", "  ")
    assert review.decide(drafted, d["id"], "approved", "Nathan") == "approved"
    row = one(drafted, f"id='{d['id']}'")
    assert row["reviewer"] == "Nathan" and row["reviewed_at"] is not None
    with pytest.raises(psycopg.errors.RaiseException, match="already approved"):
        review.decide(drafted, d["id"], "rejected", "Nathan")


def test_decisions_feed_contact_memory(drafted):
    d = one(drafted)
    review.decide(drafted, d["id"], "rejected", "Nathan", note="too generic, mention their ads work")
    mem = db.fetchone(drafted, "select memory from app.contact_state where contact_id=%s", (d["contact_id"],))["memory"]
    assert mem["reviews"][-1]["decision"] == "rejected"
    assert "ads" in mem["reviews"][-1]["note"]
    assert db.fetchone(drafted, "select count(*) n from app.audit_log where action='review_rejected'")["n"] == 1


def test_qa_failed_draft_needs_a_note_to_approve(seeded_a):
    engine.run_daily(seeded_a, ANCHOR, StubLLM(faults={"qa_fail"}))
    d = one(seeded_a, "qa_status='failed'")
    with pytest.raises(review.ReviewError, match="requires a note"):
        review.decide(seeded_a, d["id"], "approved", "Nathan")
    assert review.decide(seeded_a, d["id"], "approved", "Nathan", note="checked manually") == "approved"


def test_edit_cannot_strip_disclaimer_or_unsubscribe(drafted, su):
    # The Growth Academy KB has no approved proof, so the engine never drafts a claim. Test the guard with a
    # test-only disclaimer and a draft that carries a claim (test tenant data, not knowledge-base content).
    seeded_a = drafted
    from brand_ai import qa
    db.execute(seeded_a, "insert into app.disclaimers (claim_type, text) values ('results_claim', 'TEST DISCLAIMER')")
    base = one(seeded_a)
    body = qa.assemble(base["body_text"].split("\n\n---\n")[0], ["results_claim"], {"results_claim": "TEST DISCLAIMER"})
    from psycopg.types.json import Jsonb
    db.execute(su, """update app.drafts set body_text=%s, claims=%s where id=%s""",   # setup as admin
               (body, Jsonb([{"text": "x", "claim_type": "results_claim"}]), base["id"]))
    d = one(seeded_a, "jsonb_array_length(claims) > 0")
    assert d is not None
    stripped = d["body_text"].split("\n\n---\n")[0] + "\n\n---\nUnsubscribe: {{unsubscribe_link}}"
    with pytest.raises(review.ReviewError, match="disclaimer"):
        review.decide(seeded_a, d["id"], "approved", "Nathan", body=stripped)
    with pytest.raises(review.ReviewError, match="unsubscribe"):
        review.decide(seeded_a, d["id"], "approved", "Nathan", body=d["body_text"].replace("{{unsubscribe_link}}", ""))
    edited = d["body_text"].replace("Hi ", "Hey ", 1)
    assert review.decide(seeded_a, d["id"], "approved", "Nathan", body=edited) == "approved"
    assert one(seeded_a, f"id='{d['id']}'")["edited"] is True
