"""Builds each contact's persistent behavioural state (agent memory) from the event history."""
import math
from collections import defaultdict
from datetime import datetime

from psycopg.types.json import Jsonb

from . import db

WEIGHTS = {"email_opened": 1.0, "email_clicked": 3.0, "form_submitted": 4.0, "page_view": 2.0, "purchase": 5.0,
           "call_booked": 4.0, "reply_inbound": 3.0}
HALF_LIFE_DAYS = 30.0
SUPPRESSION = {"unsubscribed": "unsubscribed", "hard_bounce": "hard_bounce", "complaint": "complaint"}


def build_state(events: list[dict], kb_topics: dict[str, list[str]], as_of: datetime) -> dict:
    interests = defaultdict(float)
    owned, opted = set(), set()
    delivered_by_topic, opened_by_topic = defaultdict(int), defaultdict(int)
    last_open = last_reply = None
    suppressed = None
    eng = 0.0
    for e in sorted(events, key=lambda x: x["occurred_at"]):
        t, at = e["type"], e["occurred_at"]
        if at > as_of:
            continue
        topics = [e["topic"]] if e.get("topic") else kb_topics.get(e.get("kb_item_id") or "", [])
        age = (as_of - at).total_seconds() / 86400
        decay = math.pow(0.5, age / HALF_LIFE_DAYS)
        for tp in topics:
            interests[tp] += WEIGHTS.get(t, 0) * decay
        if t == "purchase" and e.get("offer_id"):
            owned.add(e["offer_id"])
        elif t == "refund" and e.get("offer_id"):
            owned.discard(e["offer_id"])
        elif t == "form_submitted" and e.get("kb_item_id"):
            opted.add(e["kb_item_id"])
        elif t == "email_opened":
            last_open = max(last_open, at) if last_open else at
            if age <= 30:
                eng += 1
        elif t == "email_clicked" and age <= 30:
            eng += 3
        elif t == "reply_inbound":
            last_reply = max(last_reply, at) if last_reply else at
        if t in SUPPRESSION:
            suppressed = SUPPRESSION[t]
        if age <= 60:
            for tp in topics:
                if t == "email_delivered":
                    delivered_by_topic[tp] += 1
                elif t in ("email_opened", "email_clicked"):
                    opened_by_topic[tp] += 1
    ignored = sorted(tp for tp, n in delivered_by_topic.items() if n >= 3 and opened_by_topic[tp] == 0)
    return {
        "interests": {k: round(v, 3) for k, v in sorted(interests.items(), key=lambda kv: -kv[1]) if v > 0.01},
        "owned_offer_ids": sorted(owned), "opted_into": sorted(opted), "ignored_topics": ignored,
        "engagement_score": round(eng, 2), "last_open_at": last_open, "last_reply_at": last_reply,
        "suppressed_reason": suppressed,
    }


def rebuild_all(conn, as_of: datetime) -> int:
    kb_topics = {r["id"]: r["topics"] for r in db.fetchall(conn, "select id, topics from app.kb_items")}
    events = db.fetchall(conn, "select contact_id, type, occurred_at, kb_item_id, offer_id, topic from app.events "
                               "where occurred_at <= %s", (as_of,))
    by_contact = defaultdict(list)
    for e in events:
        by_contact[e["contact_id"]].append(e)
    contacts = db.fetchall(conn, "select id from app.contacts")
    with db.tx(conn):
        for c in contacts:
            s = build_state(by_contact.get(c["id"], []), kb_topics, as_of)
            db.execute(conn, """
                update app.contact_state set interests=%s, owned_offer_ids=%s, opted_into=%s, ignored_topics=%s,
                       engagement_score=%s, last_reply_at=%s, updated_at=now() where contact_id=%s""",
                       (Jsonb(s["interests"]), s["owned_offer_ids"], s["opted_into"], s["ignored_topics"],
                        s["engagement_score"], s["last_reply_at"], c["id"]))
            db.execute(conn, """
                update app.contacts set last_open_at=%s,
                       suppressed_reason=coalesce(suppressed_reason, %s::text),
                       dnd = dnd or (%s::text is not null)
                 where id=%s""", (s["last_open_at"], s["suppressed_reason"], s["suppressed_reason"], c["id"]))
    return len(contacts)
