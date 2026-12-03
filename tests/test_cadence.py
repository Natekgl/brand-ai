"""Cadence across contact states: active, reduced-frequency, paused, suppressed, holdout, and mid-week transitions.
Drafting is simulated directly (minimal draft rows) so these tests isolate the eligibility rules."""
from datetime import timedelta

from brand_ai import db, ingest
from seed.synthetic import ANCHOR   # Monday 09:00 UTC

N = 0


def mk(conn, *, slot=None, holdout=False, last_open_days=2, consent="opted_in", **fields):
    """Create a contact (UTC timezone) and force its slot group / state fields."""
    global N
    N += 1
    cid = ingest.upsert_contact(conn, {"ghl_contact_id": f"cad_{N}", "email": f"cad{N}@example.test",
                                       "first_name": "T", "last_name": str(N), "timezone": "UTC", "dnd": False},
                                {"holdout": holdout, "consent_status": consent,
                                 "created_at": ANCHOR - timedelta(days=90)})
    db.execute(conn, "update app.contacts set slot_group=%s, last_open_at=%s where id=%s",
               (slot or "A", None if last_open_days is None else ANCHOR - timedelta(days=last_open_days), cid))
    for k, v in fields.items():
        tbl = "contact_state" if k == "last_reply_at" else "contacts"
        key = "contact_id" if tbl == "contact_state" else "id"
        db.execute(conn, f"update app.{tbl} set {k}=%s where {key}=%s", (v, cid))
    return cid


def simulate(conn, days=7, start=ANCHOR, hooks=None):
    """Run the selector once per day and create a minimal draft for every eligible contact."""
    hooks = hooks or {}
    for d in range(days):
        as_of = start + timedelta(days=d)
        if d in hooks:
            hooks[d]()
        for r in db.fetchall(conn, "select * from app.contact_cadence(%s) where eligible", (as_of,)):
            db.execute(conn, """insert into app.drafts (contact_id, slot_date, email_type, subject, body_text, qa_status)
                                values (%s,%s,'value','s','b','passed')""", (r["contact_id"], r["local_date"]))


def dates(conn, cid):
    return [r["slot_date"] for r in db.fetchall(conn, "select slot_date from app.drafts where contact_id=%s "
                                                      "and approval_state <> 'rejected' order by 1", (cid,))]


def test_active_gets_exactly_3_per_week_on_slot_days(conn_a):
    a, b = mk(conn_a, slot="A"), mk(conn_a, slot="B")
    simulate(conn_a, days=14)
    da, dbb = dates(conn_a, a), dates(conn_a, b)
    assert [d.isoweekday() for d in da] == [1, 3, 5, 1, 3, 5]
    assert [d.isoweekday() for d in dbb] == [2, 4, 6, 2, 4, 6]
    for ds in (da, dbb):
        assert all((y - x).days >= 2 for x, y in zip(ds, ds[1:]))           # >= 48h apart (rule: >= 40h)
        assert all(sum(1 for z in ds if 0 <= (z - x).days < 7) <= 3 for x in ds)  # never > 3 in any 7 days


def test_reduced_frequency_gets_1_per_week(conn_a):
    c = mk(conn_a, last_open_days=30)
    simulate(conn_a, days=14)
    ds = dates(conn_a, c)
    assert len(ds) == 2 and (ds[1] - ds[0]).days >= 7
    state = db.fetchone(conn_a, "select cadence_state from app.contact_cadence(%s) where contact_id=%s", (ANCHOR, c))
    assert state["cadence_state"] == "reduced"


def test_reduced_contact_reactivates_after_opening(conn_a):
    c = mk(conn_a, last_open_days=30)
    simulate(conn_a, days=7, hooks={3: lambda: db.execute(conn_a, "update app.contacts set last_open_at=%s where id=%s",
                                                         (ANCHOR + timedelta(days=2, hours=12), c))})
    ds = dates(conn_a, c)
    assert [d.isoweekday() for d in ds] == [1, 5]   # reduced on Mon, active again by Fri


def test_paused_until_date_then_resumes(conn_a):
    c = mk(conn_a, pause_until=ANCHOR + timedelta(days=2, hours=1))   # paused Mon-Wed 09:00
    simulate(conn_a, days=7)
    assert [d.isoweekday() for d in dates(conn_a, c)] == [5]


def test_recent_reply_pauses_72h_then_resumes(conn_a):
    c = mk(conn_a, last_reply_at=ANCHOR - timedelta(days=1))   # replied Sunday 09:00
    simulate(conn_a, days=7)
    assert [d.isoweekday() for d in dates(conn_a, c)] == [3, 5]   # Mon blocked, Wed (exactly 72h) allowed


def test_in_sales_conversation_gets_nothing(conn_a):
    c = mk(conn_a, in_sales_conversation=True)
    simulate(conn_a, days=7)
    assert dates(conn_a, c) == []


def test_suppressed_states_get_nothing_ever(conn_a):
    cs = [mk(conn_a, suppressed_reason="unsubscribed"), mk(conn_a, suppressed_reason="hard_bounce"),
          mk(conn_a, suppressed_reason="complaint"), mk(conn_a, dnd=True), mk(conn_a, consent="unknown"),
          mk(conn_a, consent="opted_out")]
    simulate(conn_a, days=14)
    for c in cs:
        assert dates(conn_a, c) == []
        assert db.fetchone(conn_a, "select cadence_state from app.contact_cadence(%s) where contact_id=%s",
                           (ANCHOR, c))["cadence_state"] == "suppressed"


def test_holdout_gets_no_ai_email(conn_a):
    c = mk(conn_a, holdout=True)
    simulate(conn_a, days=7)
    assert dates(conn_a, c) == []


def test_suppressed_mid_week_stops_immediately(conn_a):
    c = mk(conn_a)
    simulate(conn_a, days=7, hooks={2: lambda: db.execute(
        conn_a, "update app.contacts set suppressed_reason='unsubscribed' where id=%s", (c,))})
    assert [d.isoweekday() for d in dates(conn_a, c)] == [1]


def test_rejected_draft_frees_the_slot(conn_a):
    from brand_ai import review
    c = mk(conn_a)
    simulate(conn_a, days=1)
    d = db.fetchone(conn_a, "select id from app.drafts where contact_id=%s", (c,))["id"]
    review.decide(conn_a, d, "rejected", "Tester", note="off-topic")
    r = db.fetchone(conn_a, "select eligible from app.contact_cadence(%s) where contact_id=%s", (ANCHOR, c))
    assert r["eligible"] is True


def test_contact_timezone_decides_the_slot_day(conn_a):
    c = mk(conn_a, slot="A", timezone="Pacific/Auckland")   # Monday 09:00 UTC is Monday 22:00 in Auckland
    r = db.fetchone(conn_a, "select local_date from app.contact_cadence(%s) where contact_id=%s",
                    (ANCHOR + timedelta(hours=3), c))
    assert r["local_date"].isoweekday() == 2   # Tuesday local -> not an A-slot day
