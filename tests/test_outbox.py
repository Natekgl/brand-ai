"""Duplicate-safe send state machine, exercised ONLY with an in-memory FakeProvider (nothing leaves the machine)."""
import threading

import psycopg
import pytest

from brand_ai import db, engine, outbox, review
from brand_ai.llm import StubLLM
from conftest import TENANT_A, TEST_DB, set_controls
from seed.synthetic import ANCHOR


@pytest.fixture
def approved(seeded_a, su):
    """An approved draft in tenant A, with sending enabled for test tenant A only."""
    engine.run_daily(seeded_a, ANCHOR, StubLLM())
    d = db.fetchone(seeded_a, "select * from app.drafts where cardinality(used_kb_item_ids) > 0 order by created_at limit 1")
    review.decide(seeded_a, d["id"], "approved", "Nathan")
    set_controls(su, TENANT_A, send_enabled=True)
    return seeded_a, d


def sends(conn):
    return db.fetchall(conn, "select * from app.sends")


def exposures(conn):
    return db.fetchone(conn, "select count(*) n from app.exposures")["n"]


def test_demo_defaults_block_sending(seeded_a):
    engine.run_daily(seeded_a, ANCHOR, StubLLM())
    d = db.fetchone(seeded_a, "select id from app.drafts limit 1")
    review.decide(seeded_a, d["id"], "approved", "Nathan")
    p = outbox.FakeProvider()
    assert outbox.send_draft(seeded_a, d["id"], p)["result"] == "blocked:controls"
    assert p.attempts == 0 and sends(seeded_a) == []


def test_emergency_stop_overrides_send_enabled(approved, su):
    conn, d = approved
    set_controls(su, TENANT_A, emergency_stop=True)
    p = outbox.FakeProvider()
    assert outbox.send_draft(conn, d["id"], p)["result"] == "blocked:controls" and p.attempts == 0


def test_unapproved_draft_is_blocked(approved):
    conn, _ = approved
    other = db.fetchone(conn, "select id from app.drafts where approval_state='pending' limit 1")
    p = outbox.FakeProvider()
    assert outbox.send_draft(conn, other["id"], p)["result"] == "blocked:not_approved" and p.attempts == 0


def test_permissions_rechecked_at_send_time(approved):
    conn, d = approved
    db.execute(conn, "update app.contacts set suppressed_reason='unsubscribed' where id=%s", (d["contact_id"],))
    p = outbox.FakeProvider()
    assert outbox.send_draft(conn, d["id"], p)["result"] == "blocked:contact_not_sendable" and p.attempts == 0


def test_success_records_exposures_only_after_send(approved):
    conn, d = approved
    assert exposures(conn) == 0
    p = outbox.FakeProvider()
    assert outbox.send_draft(conn, d["id"], p)["result"] == "sent"
    expected = len(d["used_kb_item_ids"]) + (1 if d["used_offer_id"] else 0)
    assert exposures(conn) == expected
    # second attempt is a no-op: same idempotency key
    assert outbox.send_draft(conn, d["id"], p)["result"] == "exists:sent"
    assert p.attempts == 1 and len(p.delivered) == 1 and exposures(conn) == expected


def test_timeout_after_accept_never_duplicates(approved):
    conn, d = approved
    p = outbox.FakeProvider(mode="timeout_after_accept")
    assert outbox.send_draft(conn, d["id"], p)["result"] == "unknown"
    assert exposures(conn) == 0
    p.mode = "ok"
    assert outbox.send_draft(conn, d["id"], p)["result"] == "exists:unknown"   # no blind retry
    assert p.attempts == 1
    assert [r["result"] for r in outbox.reconcile(conn, p, min_age="0 seconds")] == ["sent"]
    assert len(p.delivered) == 1 and sends(conn)[0]["status"] == "sent" and exposures(conn) > 0


def test_timeout_before_accept_retries_exactly_once_after_reconcile(approved):
    conn, d = approved
    p = outbox.FakeProvider(mode="timeout_before_accept")
    assert outbox.send_draft(conn, d["id"], p)["result"] == "unknown"
    assert [r["result"] for r in outbox.reconcile(conn, p, min_age="1 hour")] == ["too_early"]
    assert [r["result"] for r in outbox.reconcile(conn, p, min_age="0 seconds")] == ["retryable"]
    p.mode = "ok"
    assert outbox.send_draft(conn, d["id"], p)["result"] == "sent"
    s = sends(conn)
    assert len(s) == 1 and s[0]["attempts"] == 2 and len(p.delivered) == 1


def test_definitive_rejection_retries_then_fails(approved):
    conn, d = approved
    p = outbox.FakeProvider(mode="reject")
    results = [outbox.send_draft(conn, d["id"], p)["result"] for _ in range(4)]
    assert results == ["retryable", "retryable", "failed", "exists:failed"]
    assert p.attempts == 3 and exposures(conn) == 0


def test_no_transaction_open_during_provider_call(approved, su):
    conn, d = approved
    seen = {}

    def check(_email):
        seen["states"] = [r["state"] for r in db.fetchall(
            su, "select state from pg_stat_activity where datname=%s and usename='brand_ai_test_a'", (TEST_DB,))]
        seen["status"] = db.fetchone(su, "select status from app.sends")["status"]   # committed + visible

    p = outbox.FakeProvider(on_send=check)
    assert outbox.send_draft(conn, d["id"], p)["result"] == "sent"
    assert seen["status"] == "sending"
    assert "idle in transaction" not in seen["states"] and seen["states"]


def test_concurrent_reservations_only_one_wins(approved, fresh):
    conn, d = approved
    results, barrier = [], threading.Barrier(4)

    def go():
        c = db.connect("brand_ai_test_a")
        fresh.append(c)
        barrier.wait()
        results.append(db.fetchone(c, "select decision from app.reserve_send(%s)", (d["id"],))["decision"])

    ts = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(results).count("reserved") == 1 and len(sends(conn)) == 1


def test_weekly_cap_enforced_at_send_time(seeded_a, su):
    """Even if three approved drafts exist in quick succession, the send gate re-checks the cadence."""
    from datetime import timedelta
    for day in range(5):
        engine.run_daily(seeded_a, ANCHOR + timedelta(days=day), StubLLM())
    c = db.fetchone(seeded_a, "select contact_id from app.drafts group by 1 having count(*) = 3 limit 1")["contact_id"]
    ds = db.fetchall(seeded_a, "select id from app.drafts where contact_id=%s order by slot_date", (c,))
    for x in ds:
        review.decide(seeded_a, x["id"], "approved", "Nathan")
    set_controls(su, TENANT_A, send_enabled=True)
    p = outbox.FakeProvider()
    res = [outbox.send_draft(seeded_a, x["id"], p)["result"] for x in ds]
    assert res[0] == "sent" and res[1] == "blocked:min_gap"   # same wall-clock -> < 40h apart
    assert p.attempts == 1


def test_real_provider_is_disabled():
    with pytest.raises(RuntimeError):
        outbox.SendingDisabledProvider().send(outbox.OutgoingEmail("a@example.test", "s", "b", "t"))
