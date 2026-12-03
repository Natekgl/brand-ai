"""Parse GoHighLevel-style webhook payloads into contacts + events.

ASSUMED payload shape (to be verified against real GHL workflow "Custom Webhook" payloads in Milestone 2):
{
  "event": "email_opened" | "email_clicked" | "form_submitted" | "purchase" | ...,
  "timestamp": "2026-11-01T14:03:00Z",
  "message_id": "...",                     # GHL message/email id when present
  "contact": {"id": "...", "email": "...", "first_name": "...", "last_name": "...",
              "timezone": "...", "tags": [...], "dnd": false},
  "customData": {"kb_item_id": "...", "offer_id": "...", "topic": "...", "url": "..."}
}
Synthetic seed data uses exactly this shape so the same parser is reused for live webhooks.
"""
import hashlib
from datetime import datetime

EVENT_MAP = {
    "email_delivered": "email_delivered", "EmailDelivered": "email_delivered",
    "email_opened": "email_opened", "EmailOpened": "email_opened",
    "email_clicked": "email_clicked", "EmailClicked": "email_clicked",
    "form_submitted": "form_submitted", "FormSubmitted": "form_submitted",
    "purchase": "purchase", "OrderSubmitted": "purchase",
    "refund": "refund",
    "page_view": "page_view",
    "call_booked": "call_booked", "AppointmentBooked": "call_booked",
    "reply_inbound": "reply_inbound", "InboundMessage": "reply_inbound",
    "unsubscribed": "unsubscribed", "EmailUnsubscribed": "unsubscribed",
    "hard_bounce": "hard_bounce", "EmailBounced": "hard_bounce",
    "complaint": "complaint", "EmailComplaint": "complaint",
}


class PayloadError(ValueError):
    pass


def dedupe_key(payload: dict) -> str:
    c = payload.get("contact", {})
    cd = payload.get("customData", {}) or {}
    parts = [str(c.get("id")), str(payload.get("event")), str(payload.get("message_id") or ""),
             str(payload.get("timestamp")), str(cd.get("kb_item_id") or ""), str(cd.get("offer_id") or "")]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def parse(payload: dict) -> tuple[dict, dict]:
    """Return (contact_fields, event_fields). Raises PayloadError on malformed input."""
    ev = EVENT_MAP.get(payload.get("event", ""))
    if ev is None:
        raise PayloadError(f"unknown event: {payload.get('event')!r}")
    c = payload.get("contact") or {}
    if not c.get("id") or not c.get("email"):
        raise PayloadError("contact.id and contact.email are required")
    try:
        ts = datetime.fromisoformat(str(payload["timestamp"]).replace("Z", "+00:00"))
    except (KeyError, ValueError) as e:
        raise PayloadError(f"bad timestamp: {e}") from e
    cd = payload.get("customData") or {}
    contact = {
        "ghl_contact_id": c["id"], "email": c["email"].strip().lower(),
        "first_name": c.get("first_name"), "last_name": c.get("last_name"),
        "timezone": c.get("timezone") or "America/New_York", "dnd": bool(c.get("dnd", False)),
    }
    event = {
        "type": ev, "occurred_at": ts, "kb_item_id": cd.get("kb_item_id"), "offer_id": cd.get("offer_id"),
        "topic": cd.get("topic"), "payload": payload, "dedupe_key": dedupe_key(payload),
    }
    return contact, event
