"""Cross-tenant access tests: tenant identity comes from the login role, not from anything the client can set."""
import psycopg
import pytest

from brand_ai import db, review
from conftest import ROLE_A, ROLE_UNMAPPED, TENANT_A, TENANT_B, set_controls


def count(conn, table):
    return db.fetchone(conn, f"select count(*) n from app.{table}")["n"]


def test_tenant_b_sees_none_of_tenant_a(seeded_a, conn_b):
    assert count(seeded_a, "contacts") == 50
    for t in ["contacts", "events", "offers", "kb_items", "disclaimers", "contact_state", "drafts", "audit_log"]:
        assert count(conn_b, t) == 0, t
    assert [str(r["id"]) for r in db.fetchall(conn_b, "select id from app.tenants")] == [TENANT_B]


def test_cannot_write_into_other_tenant(seeded_a, conn_b):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):   # RLS WITH CHECK violation
        db.execute(conn_b, "insert into app.contacts (tenant_id, ghl_contact_id, email, slot_group) "
                           "values (%s, 'x', 'x@example.test', 'A')", (TENANT_A,))


def test_cannot_move_rows_to_other_tenant(seeded_a):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(seeded_a, "update app.contacts set tenant_id = %s", (TENANT_B,))


def test_session_settings_cannot_change_tenant(seeded_a, conn_b):
    for setting in ["app.tenant_id", "request.jwt.claims", "app.current_tenant"]:
        db.execute(conn_b, "select set_config(%s, %s, false)", (setting, TENANT_A))
    db.execute(conn_b, "select set_config('request.jwt.claims', %s, false)", (f'{{"tenant_id":"{TENANT_A}"}}',))
    assert str(db.fetchone(conn_b, "select app.current_tenant_id() t")["t"]) == TENANT_B
    assert count(conn_b, "contacts") == 0


def test_cannot_switch_role_to_other_tenant(conn_b):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(conn_b, f"set role {ROLE_A}")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(conn_b, f"set session authorization {ROLE_A}")


def test_unmapped_role_sees_nothing_and_cannot_write(seeded_a, fresh):
    c = db.connect(ROLE_UNMAPPED)
    fresh.append(c)
    assert db.fetchone(c, "select app.current_tenant_id() t")["t"] is None
    assert count(c, "contacts") == 0 and count(c, "controls") == 0
    with pytest.raises((psycopg.errors.NotNullViolation, psycopg.errors.InsufficientPrivilege)):
        db.execute(c, "insert into app.contacts (ghl_contact_id, email, slot_group) values ('x','x@example.test','A')")


def test_app_role_privilege_limits(seeded_a):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(seeded_a, "update app.controls set send_enabled = true")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(seeded_a, "select * from app_private.tenant_principals")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(seeded_a, "insert into app_private.tenant_principals values ('brand_ai_test_a', %s)", (TENANT_B,))
    d = db.fetchone(seeded_a, "select id from app.contacts limit 1")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(seeded_a, "insert into app.exposures (contact_id, send_id, kb_item_id, exposed_at) "
                             "values (%s, gen_random_uuid(), 'x', now())", (d["id"],))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(seeded_a, "update app.sends set status = 'sent'")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute(seeded_a, "select app._mark_sent(gen_random_uuid(), 'x')")


def test_no_role_bypasses_rls(su):
    rows = db.fetchall(su, """select rolname from pg_roles where rolbypassrls and rolname like 'brand_ai%%'""")
    assert rows == []
    forced = db.fetchall(su, """select relname from pg_class c join pg_namespace n on n.oid = c.relnamespace
                                where n.nspname = 'app' and c.relkind = 'r'
                                  and not (c.relrowsecurity and c.relforcerowsecurity)""")
    assert forced == []


def test_guarded_functions_cannot_reach_other_tenant(seeded_a, conn_b, su):
    from datetime import timedelta
    from brand_ai import engine
    from brand_ai.llm import StubLLM
    from seed.synthetic import ANCHOR
    engine.run_daily(seeded_a, ANCHOR, StubLLM())
    draft_a = db.fetchone(seeded_a, "select id from app.drafts limit 1")["id"]
    review.decide(seeded_a, draft_a, "approved", "Tester", note="ok")
    set_controls(su, TENANT_B, send_enabled=True)
    with pytest.raises(psycopg.errors.RaiseException, match="draft not found"):
        db.fetchone(conn_b, "select app.review_draft(%s,'rejected','Mallory')", (draft_a,))
    r = db.fetchone(conn_b, "select * from app.reserve_send(%s)", (draft_a,))
    assert r["decision"] == "blocked:not_found"
    assert db.fetchone(conn_b, "select count(*) n from app.contact_cadence(%s)", (ANCHOR + timedelta(days=1),))["n"] == 0
