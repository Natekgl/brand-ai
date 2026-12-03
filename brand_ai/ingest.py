"""Idempotent ingestion of GHL-shaped payloads (synthetic now, live webhooks later)."""
import hashlib

from psycopg.types.json import Jsonb

from . import db, ghl_parser

HOLDOUT_SALT = "brand-ai-holdout-v1"   # changing this re-randomises the experiment: don't.
HOLDOUT_PCT = 20


def slot_group(ghl_contact_id: str) -> str:
    return "A" if int(hashlib.sha256(ghl_contact_id.encode()).hexdigest(), 16) % 2 == 0 else "B"


def is_holdout(ghl_contact_id: str, pct: int = HOLDOUT_PCT) -> bool:
    h = int(hashlib.sha256(f"{HOLDOUT_SALT}:{ghl_contact_id}".encode()).hexdigest(), 16)
    return h % 100 < pct


def upsert_contact(conn, c: dict, extra: dict | None = None) -> str:
    extra = extra or {}
    hold = extra.get("holdout", is_holdout(c["ghl_contact_id"]))
    row = db.fetchone(conn, """
        insert into app.contacts (ghl_contact_id, email, first_name, last_name, timezone, dnd, slot_group,
                                  holdout, experiment_arm, consent_status, lifecycle_stage, persona,
                                  in_sales_conversation, pause_until, created_at)
        values (%(ghl_contact_id)s, %(email)s, %(first_name)s, %(last_name)s, %(timezone)s, %(dnd)s, %(slot)s,
                %(holdout)s, %(arm)s, %(consent)s, %(stage)s, %(persona)s, %(isc)s, %(pause_until)s,
                coalesce(%(created_at)s, now()))
        on conflict (tenant_id, ghl_contact_id) do update
           set email = excluded.email, first_name = excluded.first_name, last_name = excluded.last_name,
               timezone = excluded.timezone, dnd = app.contacts.dnd or excluded.dnd
        returning id""", {
        **c, "slot": slot_group(c["ghl_contact_id"]), "holdout": hold, "arm": "holdout" if hold else "agent",
        "consent": extra.get("consent_status", "unknown"), "stage": extra.get("lifecycle_stage"),
        "persona": extra.get("persona"), "isc": extra.get("in_sales_conversation", False),
        "pause_until": extra.get("pause_until"), "created_at": extra.get("created_at"),
    })
    db.execute(conn, "insert into app.contact_state (contact_id) values (%s) on conflict do nothing", (row["id"],))
    return row["id"]


def ingest_payload(conn, payload: dict, contact_extra: dict | None = None) -> bool:
    """Returns True if a new event was stored, False if it was a duplicate."""
    contact, event = ghl_parser.parse(payload)
    with db.tx(conn):
        cid = upsert_contact(conn, contact, contact_extra)
        row = db.fetchone(conn, """
            insert into app.events (contact_id, type, occurred_at, kb_item_id, offer_id, topic, payload, dedupe_key)
            values (%s,%s,%s,%s,%s,%s,%s,%s)
            on conflict (tenant_id, dedupe_key) do nothing returning id""",
            (cid, event["type"], event["occurred_at"], event["kb_item_id"], event["offer_id"], event["topic"],
             Jsonb(event["payload"]), event["dedupe_key"]))
    return row is not None
