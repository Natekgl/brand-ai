"""Database access. Connections are autocommit; writes use short explicit transactions.

Rule: never hold a transaction open across an external call (Claude API, email provider).
Read what you need, leave the transaction, call out, then open a new short transaction to write.
"""
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from . import config


def connect(role: str | None = None) -> psycopg.Connection:
    dsn = config.DSN_TEMPLATE.format(role=role or config.DEFAULT_ROLE)
    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row)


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
