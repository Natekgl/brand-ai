"""Database access. Connections are autocommit; writes use short explicit transactions.

Rule: never hold a transaction open across an external call (Claude API, email provider).
Read what you need, leave the transaction, call out, then open a new short transaction to write.
"""
import os
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import config


ADMIN_ROLES = {"postgres", "service_role", "supabase_admin", "authenticator", "supabase_auth_admin",
               "supabase_storage_admin", "dashboard_user", "brand_ai_owner"}


class UnsafeConnection(RuntimeError):
    pass


def connect(role: str | None = None) -> psycopg.Connection:
    """Connect as a tenant's own login role. Refuses admin logins: the app must never run as one.

    The password, if any, comes from BRAND_AI_PW_<ROLE> (e.g. BRAND_AI_PW_BRAND_AI_GROWTH_DEMO), never from code.
    prepare_threshold=None keeps psycopg compatible with transaction-mode poolers (Supabase Supavisor port 6543).
    """
    role = role or config.DEFAULT_ROLE
    if role.split(".")[0] in ADMIN_ROLES:
        raise UnsafeConnection(f"refusing to connect as admin role {role!r}; use the tenant's login role")
    kw = {}
    pw = os.environ.get("BRAND_AI_PW_" + role.split(".")[0].upper())
    if pw:
        kw["password"] = pw
    conn = psycopg.connect(config.DSN_TEMPLATE.format(role=role), autocommit=True, row_factory=dict_row,
                           prepare_threshold=None, **kw)
    r = fetchone(conn, "select session_user::text su, rolsuper, rolbypassrls from pg_roles where rolname = session_user")
    if r is None or r["rolsuper"] or r["rolbypassrls"] or r["su"] in ADMIN_ROLES:
        conn.close()
        raise UnsafeConnection(f"login {r and r['su']!r} is an admin or bypasses row-level security; refusing")
    return conn


def fetchall(conn, sql, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchall()


def fetchone(conn, sql, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchone()


def execute(conn, sql, params=None):
    with conn.cursor() as cur:
        cur.execute(sql, params or ())


@contextmanager
def tx(conn):
    with conn.transaction():
        yield conn


def controls(conn) -> dict:
    row = fetchone(conn, "select * from app.controls")
    if row is None:  # no controls row => everything off
        return {"ai_enabled": False, "send_enabled": False, "crm_write_enabled": False, "emergency_stop": True,
                "max_daily_drafts": 0}
    return row


def audit(conn, actor, action, entity, entity_id=None, detail=None):
    execute(conn, "insert into app.audit_log (actor, action, entity, entity_id, detail) values (%s,%s,%s,%s,%s)",
            (actor, action, entity, entity_id, Jsonb(detail or {})))
