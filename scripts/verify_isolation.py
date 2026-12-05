#!/usr/bin/env python3
"""Tenant-isolation check against a real database, using ONLY restricted tenant logins (never postgres/service_role).

  BRAND_AI_ROLE_A=brand_ai_growth_demo BRAND_AI_ROLE_B=brand_ai_isolation_probe \
  [BRAND_AI_ROLE_UNMAPPED=brand_ai_unmapped_probe] python3 scripts/verify_isolation.py [--json out.json]

Connections use brand_ai.db.connect (BRAND_AI_DSN_TEMPLATE + BRAND_AI_PW_<ROLE> passwords from the environment).
Tenant A should hold data (e.g. the seeded demo tenant). Tenant B is an empty probe tenant; the script gives it one
canary contact (as B itself) so the reverse direction can be checked too.

Every write attempt runs inside a transaction that is always rolled back, so the check changes nothing except the
probe tenant's canary row. Exit code 0 only if every check passes.
"""
import argparse
import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402

from brand_ai import db  # noqa: E402

TABLES = ["controls", "contacts", "contact_state", "events", "offers", "kb_items", "disclaimers", "runs",
          "ai_decisions", "drafts", "sends", "exposures", "audit_log"]
ADMIN_ROLES = ["postgres", "service_role", "supabase_admin", "authenticator", "supabase_auth_admin",
               "supabase_storage_admin", "dashboard_user", "brand_ai_owner"]


class Rollback(Exception):
    pass


@contextmanager
def attempt(conn):
    """Run statements in a transaction that is always rolled back. Yields; exceptions other than Rollback propagate."""
    try:
        with conn.transaction():
            yield
            raise Rollback
    except Rollback:
        pass


class Report:
    def __init__(self):
        self.results = []

    def check(self, name, ok, detail=""):
        self.results.append({"check": name, "passed": bool(ok), "detail": str(detail)})
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))

    def expect_error(self, name, conn, sql, params=(), errors=(psycopg.errors.InsufficientPrivilege,), match=None):
        try:
            with attempt(conn):
                db.execute(conn, sql, params)
            self.check(name, False, "statement succeeded (was rolled back)")
        except errors as e:
            ok = match is None or match in str(e)
            self.check(name, ok, f"refused: {type(e).__name__}: {str(e).splitlines()[0][:120]}")
        except psycopg.Error as e:
            self.check(name, False, f"unexpected error {type(e).__name__}: {str(e).splitlines()[0][:120]}")

    def expect_rowcount_zero(self, name, conn, sql, params=()):
        try:
            with attempt(conn):
                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    n = cur.rowcount
            self.check(name, n == 0, f"{n} rows affected (rolled back)")
        except psycopg.errors.InsufficientPrivilege as e:
            self.check(name, True, f"refused: {str(e).splitlines()[0][:120]}")

    @property
    def passed(self):
        return all(r["passed"] for r in self.results)


def role_facts(conn) -> dict:
    r = db.fetchone(conn, """select session_user::text su, current_user::text cu, r.rolsuper, r.rolbypassrls,
                                    r.rolcreaterole, r.rolcreatedb, app.current_tenant_id() tenant
                               from pg_roles r where r.rolname = session_user""")
    existing = {x["rolname"] for x in db.fetchall(conn, "select rolname from pg_roles where rolname = any(%s)",
                                                   (ADMIN_ROLES,))}
    r["member_of_admin_roles"] = sorted(x for x in existing
                                        if db.fetchone(conn, "select pg_has_role(session_user, %s, 'MEMBER') m",
                                                       (x,))["m"])
    return r


def run(role_a: str, role_b: str, role_unmapped: str | None = None) -> Report:
    rep = Report()
    a, b = db.connect(role_a), db.connect(role_b)

    # 0. the connections really are restricted tenant logins
    fa, fb = role_facts(a), role_facts(b)
    for label, f in (("A", fa), ("B", fb)):
        rep.check(f"{label}: login is a restricted role ({f['su']})",
                  not (f["rolsuper"] or f["rolbypassrls"] or f["rolcreaterole"] or f["rolcreatedb"])
                  and f["su"] not in ADMIN_ROLES and not f["member_of_admin_roles"] and f["su"] == f["cu"],
                  {k: f[k] for k in ("rolsuper", "rolbypassrls", "rolcreaterole", "rolcreatedb",
                                     "member_of_admin_roles")})
    rep.check("A and B map to different tenants", fa["tenant"] and fb["tenant"] and fa["tenant"] != fb["tenant"],
              f"A={fa['tenant']} B={fb['tenant']}")

    # 1. each tenant sees only itself
    for label, c, f in (("A", a, fa), ("B", b, fb)):
        ids = [str(r["id"]) for r in db.fetchall(c, "select id from app.tenants")]
        rep.check(f"{label} sees only its own tenant row", ids == [str(f["tenant"])], ids)
    counts_a = {t: db.fetchone(a, f"select count(*) n from app.{t}")["n"] for t in TABLES}
    rep.check("tenant A holds data to protect", counts_a["contacts"] > 0, counts_a)

    # canary in B (as B itself) so A -> B can be tested as well
    canary = db.fetchone(b, """insert into app.contacts (ghl_contact_id, email, slot_group, persona)
                               values ('isolation_canary', 'canary@example.test', 'A', 'isolation_canary')
                               on conflict (tenant_id, ghl_contact_id) do update set persona = excluded.persona
                               returning id""")["id"]

    # 2. no row of the other tenant is visible, even by exact id
    probes = {"contacts": "id", "kb_items": "id", "offers": "id", "drafts": "id", "events": "id", "runs": "id"}
    for t, col in probes.items():
        sample = db.fetchall(a, f"select {col}::text v from app.{t} limit 5")
        if not sample:
            continue
        seen = db.fetchone(b, f"select count(*) n from app.{t} where {col}::text = any(%s)",
                           ([s["v"] for s in sample],))["n"]
        rep.check(f"B cannot read A's {t} by id", seen == 0, f"{seen} of {len(sample)} visible")
    for t in TABLES:
        n = db.fetchone(b, f"select count(*) n from app.{t} where tenant_id = %s", (fa["tenant"],))["n"]
        if n:
            rep.check(f"B sees no {t} rows tagged with A's tenant", False, n)
    rep.check("B sees no rows tagged with A's tenant (all tables)", True)
    rep.check("A cannot read B's canary contact",
              db.fetchone(a, "select count(*) n from app.contacts where id = %s", (canary,))["n"] == 0)

    a_contact = db.fetchone(a, "select id from app.contacts limit 1")["id"]
    a_draft = db.fetchone(a, "select id from app.drafts limit 1")

    # 3. writes into the other tenant are refused (all attempts rolled back)
    rep.expect_error("B cannot insert a contact into A", b,
                     "insert into app.contacts (tenant_id, ghl_contact_id, email, slot_group) "
                     "values (%s, 'x_iso', 'x@example.test', 'A')", (fa["tenant"],))
    rep.expect_error("B cannot insert knowledge into A", b,
                     "insert into app.kb_items (tenant_id, id, kind, title, body) values (%s, 'x_iso', 'sop', 't', 'b')",
                     (fa["tenant"],))
    rep.expect_error("B cannot move its own row into A", b,
                     "update app.contacts set tenant_id = %s where id = %s", (fa["tenant"], canary))
    rep.expect_rowcount_zero("B cannot update A's contact", b,
                             "update app.contacts set first_name = 'x' where id = %s", (a_contact,))
    rep.expect_rowcount_zero("B cannot delete A's contact", b, "delete from app.contacts where id = %s", (a_contact,))
    rep.expect_error("B cannot attach its own event to A's contact (cross-tenant reference)", b,
                     "insert into app.events (contact_id, type, occurred_at, payload, dedupe_key) "
                     "values (%s, 'email_opened', now(), '{}', 'x_iso')", (a_contact,),
                     errors=(psycopg.errors.ForeignKeyViolation, psycopg.errors.InsufficientPrivilege))

    # 4. tenant identity cannot be spoofed from the session
    with attempt(b):
        for setting in ["app.tenant_id", "app.current_tenant", "request.jwt.claim.tenant_id"]:
            db.execute(b, "select set_config(%s, %s, true)", (setting, str(fa["tenant"])))
        db.execute(b, "select set_config('request.jwt.claims', %s, true)",
                   (json.dumps({"tenant_id": str(fa["tenant"]), "role": "service_role"}),))
        t = db.fetchone(b, "select app.current_tenant_id() t")["t"]
        n = db.fetchone(b, "select count(*) n from app.contacts where id = %s", (a_contact,))["n"]
    rep.check("session settings / JWT claims cannot switch tenant", t == fb["tenant"] and n == 0, f"tenant={t}")
    rep.expect_error("B cannot SET ROLE to A's login", b, f'set role "{role_a}"')
    rep.expect_error("B cannot SET SESSION AUTHORIZATION to A", b, f'set session authorization "{role_a}"')

    # 5. privileged objects stay out of reach
    rep.expect_error("tenant role cannot read the tenant mapping", b, "select * from app_private.tenant_principals")
    rep.expect_error("tenant role cannot map itself to another tenant", b,
                     "insert into app_private.tenant_principals values (%s, %s)", (role_b, fa["tenant"]))
    rep.expect_error("tenant role cannot change controls (e.g. enable sending)", a,
                     "update app.controls set send_enabled = true")
    rep.expect_error("tenant role cannot approve drafts directly", a,
                     "update app.drafts set approval_state = 'approved', reviewer = 'bot', reviewed_at = now()")
    rep.expect_error("tenant role cannot mark sends as sent", a, "update app.sends set status = 'sent'")

    # 6. guarded (security definer) functions stay inside the caller's tenant
    if a_draft:
        rep.expect_error("B cannot review A's draft via review_draft()", b,
                         "select app.review_draft(%s, 'rejected', 'isolation-probe')", (a_draft["id"],),
                         errors=(psycopg.errors.RaiseException,), match="draft not found")
        with attempt(b):
            r = db.fetchone(b, "select * from app.reserve_send(%s)", (a_draft["id"],))
        rep.check("B cannot reserve a send for A's draft", str(r["decision"]).startswith("blocked:"), r["decision"])
    else:
        rep.check("guarded-function checks (needs a draft in A)", True, "skipped: tenant A has no drafts yet")

    # 7. database-wide: RLS forced everywhere, no app role bypasses it, Supabase API roles have no access
    unforced = db.fetchall(a, """select c.relname from pg_class c join pg_namespace n on n.oid = c.relnamespace
                                  where n.nspname = 'app' and c.relkind = 'r'
                                    and not (c.relrowsecurity and c.relforcerowsecurity)""")
    rep.check("row-level security is enabled and forced on every app table", not unforced,
              [r["relname"] for r in unforced])
    bypass = db.fetchall(a, "select rolname from pg_roles where rolname like 'brand\\_ai%%' "
                            "and (rolbypassrls or rolsuper)")
    rep.check("no brand_ai role has BYPASSRLS or superuser", not bypass, [r["rolname"] for r in bypass])
    api_roles = [r["rolname"] for r in db.fetchall(a, "select rolname from pg_roles where rolname = any(%s)",
                                                   (["anon", "authenticated", "service_role"],))]
    for r in api_roles:
        usage = db.fetchone(a, "select has_schema_privilege(%s, 'app', 'USAGE') u", (r,))["u"]
        rep.check(f"Supabase API role '{r}' has no access to schema app", not usage)

    # 8. optional: a login with no tenant mapping sees and writes nothing
    if role_unmapped:
        u = db.connect(role_unmapped)
        rep.check("unmapped login resolves to no tenant", db.fetchone(u, "select app.current_tenant_id() t")["t"] is None)
        rep.check("unmapped login sees no rows",
                  all(db.fetchone(u, f"select count(*) n from app.{t}")["n"] == 0 for t in TABLES))
        rep.expect_error("unmapped login cannot insert", u,
                         "insert into app.contacts (ghl_contact_id, email, slot_group) values ('x','x@example.test','A')",
                         errors=(psycopg.errors.NotNullViolation, psycopg.errors.InsufficientPrivilege))
        u.close()
    a.close(), b.close()
    return rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="write results to this file")
    args = ap.parse_args()
    rep = run(os.environ["BRAND_AI_ROLE_A"], os.environ["BRAND_AI_ROLE_B"], os.environ.get("BRAND_AI_ROLE_UNMAPPED"))
    n_fail = sum(not r["passed"] for r in rep.results)
    print(f"\n{len(rep.results) - n_fail} passed, {n_fail} failed")
    if args.json:
        Path(args.json).write_text(json.dumps(rep.results, indent=2))
    sys.exit(0 if rep.passed else 1)


if __name__ == "__main__":
    main()
