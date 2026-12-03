"""Duplicate-safe send worker (outbox pattern).

Flow per draft, with NO transaction open during the provider call:
  1. reserve_send()         short DB transaction: re-checks controls, approval, consent, cadence; status=sending
  2. provider.send()        external call, outside any transaction
  3. record_send_result()   short DB transaction: sent | unknown (timeout/ambiguous) | rejected (definitive 4xx)
An 'unknown' send is never retried blindly: reconcile() asks the provider whether the tracking token was delivered.

Slice 1 ships only FakeProvider (tests) and a GHL provider that refuses to send.
"""
from dataclasses import dataclass

from . import config, db


class ProviderTimeout(Exception):
    """No definitive answer: the provider may or may not have accepted the message."""


class ProviderRejected(Exception):
    """Definitive refusal before acceptance (e.g. validation error)."""


@dataclass
class OutgoingEmail:
    to: str
    subject: str
    body: str
    tracking_token: str


class SendingDisabledProvider:
    """Placeholder for the real GHL Conversations API provider (Milestone 3). Refuses everything."""
    name = "ghl_disabled"

    def send(self, email: OutgoingEmail) -> str:
        raise RuntimeError("Sending is not implemented/enabled in Slice 1")

    def find_by_tracking_token(self, token: str):
        return None


class FakeProvider:
    """In-memory provider for tests. mode: ok | timeout_after_accept | timeout_before_accept | reject."""
    name = "fake"

    def __init__(self, mode="ok", on_send=None):
        self.mode = mode
        self.delivered: dict[str, str] = {}   # tracking_token -> provider_message_id
        self.attempts = 0
        self.on_send = on_send

    def send(self, email: OutgoingEmail) -> str:
        self.attempts += 1
        if self.on_send:
            self.on_send(email)
        if self.mode == "reject":
            raise ProviderRejected("invalid recipient")
        if self.mode == "timeout_before_accept":
            raise ProviderTimeout("read timeout")
        mid = f"fake_{len(self.delivered) + 1}"
        self.delivered[email.tracking_token] = mid
        if self.mode == "timeout_after_accept":
            raise ProviderTimeout("read timeout (but accepted)")
        return mid

    def find_by_tracking_token(self, token: str):
        return self.delivered.get(token)


def send_draft(conn, draft_id, provider) -> dict:
    res = db.fetchone(conn, "select * from app.reserve_send(%s, %s)", (draft_id, provider.name))
    if not res["decision"] in ("reserved", "retry"):
        return {"result": res["decision"]}
    # reserve_send committed (autocommit connection). Nothing is held open from here on.
    d = db.fetchone(conn, """select d.subject, d.body_text, c.email from app.drafts d
                               join app.contacts c on c.id = d.contact_id where d.id = %s""", (draft_id,))
    email = OutgoingEmail(to=d["email"], subject=d["subject"],
                          body=d["body_text"].replace(config.TRACKING_PLACEHOLDER, res["tracking_token"]),
                          tracking_token=res["tracking_token"])
    try:
        mid = provider.send(email)
        outcome, err = "sent", None
    except ProviderTimeout as e:
        mid, outcome, err = None, "unknown", str(e)
    except ProviderRejected as e:
        mid, outcome, err = None, "rejected", str(e)
    status = db.fetchone(conn, "select app.record_send_result(%s, %s, %s, %s) as s",
                         (res["send_id"], outcome, mid, err))["s"]
    return {"result": status, "send_id": res["send_id"]}


def reconcile(conn, provider, min_age="15 minutes") -> list[dict]:
    out = []
    for s in db.fetchall(conn, "select id, tracking_token from app.sends where status = 'unknown'"):
        mid = provider.find_by_tracking_token(s["tracking_token"])
        r = db.fetchone(conn, "select app.reconcile_send(%s, %s, %s, %s::interval) as r",
                        (s["id"], mid is not None, mid, min_age))["r"]
        out.append({"send_id": s["id"], "result": r})
    return out
