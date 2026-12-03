"""Human review queue. In v1 every draft needs an explicit human decision; there is no auto-approval."""
from . import config, db


class ReviewError(ValueError):
    pass


def pending(conn, limit=100):
    return db.fetchall(conn, """select d.id, d.slot_date, d.email_type, d.angle, d.subject, d.preheader, d.body_text,
                                       d.qa_status, d.qa_result, d.used_offer_id, d.used_kb_item_ids,
                                       c.first_name, c.email, c.persona
                                  from app.drafts d join app.contacts c on c.id = d.contact_id
                                 where d.approval_state = 'pending'
                                 order by d.qa_status desc, d.slot_date, c.email limit %s""", (limit,))


def decide(conn, draft_id, decision: str, reviewer: str, note: str | None = None,
           subject: str | None = None, body: str | None = None) -> str:
    if decision == "approved":
        d = db.fetchone(conn, "select qa_status, claims from app.drafts where id=%s", (draft_id,))
        if d is None:
            raise ReviewError("draft not found")
        if body is not None:
            # an edited body must still carry every disclaimer the claims need + the unsubscribe line
            disc = {r["claim_type"]: r["text"] for r in db.fetchall(conn, "select claim_type, text from app.disclaimers")}
            for c in d["claims"]:
                if disc.get(c["claim_type"]) and disc[c["claim_type"]] not in body:
                    raise ReviewError(f"edited body removed the {c['claim_type']} disclaimer")
            if config.UNSUBSCRIBE_PLACEHOLDER not in body:
                raise ReviewError("edited body removed the unsubscribe line")
        if d["qa_status"] == "failed" and not note:
            raise ReviewError("approving a QA-failed draft requires a note explaining why")
    return db.fetchone(conn, "select app.review_draft(%s,%s,%s,%s,%s,%s) as r",
                       (draft_id, decision, reviewer, note, subject, body))["r"]
