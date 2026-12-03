"""Profile brief + verified candidate retrieval. Runs BEFORE the planner, which may only choose from these."""
from datetime import datetime, timedelta

from . import db

CONTENT_KINDS = ("free_content", "sop", "lead_magnet", "transcript")
RECENT_OFFER_DAYS = 14
EXPOSURE_LOOKBACK_DAYS = 120


def offer_allowed(offer: dict, owned: set[str], engagement: float) -> tuple[bool, str]:
    rules = offer.get("eligibility_rules") or {}
    if offer["id"] in owned:
        return False, "already_owned"
    if owned & set(rules.get("excludes_owned_any", [])):
        return False, "excluded_by_ownership"
    req = set(rules.get("requires_owned_any", []))
    if req and not (owned & req):
        return False, "missing_prerequisite"
    if engagement < float(rules.get("min_engagement", 0)):
        return False, "engagement_too_low"
    return True, "ok"


def build_context(conn, contact_id, as_of: datetime, cadence_state: str, local_date) -> dict:
    c = db.fetchone(conn, """select c.*, s.interests, s.owned_offer_ids, s.opted_into, s.ignored_topics,
                                    s.engagement_score, s.memory
                               from app.contacts c join app.contact_state s on s.contact_id = c.id
                              where c.id = %s""", (contact_id,))
    owned = set(c["owned_offer_ids"])
    interests: dict = c["interests"] or {}
    ignored = set(c["ignored_topics"])

    sent_items = {r["kb_item_id"] for r in db.fetchall(conn,
        "select kb_item_id from app.exposures where contact_id=%s and kb_item_id is not null and exposed_at > %s",
        (contact_id, as_of - timedelta(days=EXPOSURE_LOOKBACK_DAYS)))}
    recent_offer_exposures = {r["offer_id"] for r in db.fetchall(conn,
        "select offer_id from app.exposures where contact_id=%s and offer_id is not null and exposed_at > %s",
        (contact_id, as_of - timedelta(days=RECENT_OFFER_DAYS)))}
    # Live (unsent) drafts reserve content softly so we don't draft the same thing twice; they are NOT exposures.
    live = db.fetchall(conn, """select slot_date, email_type, subject, angle, used_kb_item_ids, used_offer_id, approval_state
                                  from app.drafts where contact_id=%s and approval_state in ('pending','approved')
                                 order by slot_date desc""", (contact_id,))
    reserved_items = {k for d in live for k in d["used_kb_item_ids"]}
    reserved_offers = {d["used_offer_id"] for d in live if d["used_offer_id"]
                       and (local_date - d["slot_date"]).days < RECENT_OFFER_DAYS}
    prior_subjects = [r["subject"] for r in db.fetchall(conn,
        "select subject from app.drafts where contact_id=%s", (contact_id,))]

    offers = db.fetchall(conn, "select * from app.offers where active and verified order by price")
    cand_offers = []
    for o in offers:
        ok, _ = offer_allowed(o, owned, float(c["engagement_score"]))
        if ok and o["id"] not in recent_offer_exposures and o["id"] not in reserved_offers:
            cand_offers.append({"id": o["id"], "name": o["name"], "price": float(o["price"]), "who_for": o["who_for"],
                                "offer_stack": o["offer_stack"], "topics": o["topics"], "cta_url": o["cta_url"]})

    top_topics = [t for t, _ in sorted(interests.items(), key=lambda kv: -kv[1])][:3]
    query = " | ".join(t.replace("_", " ") for t in top_topics) or "growth"
    items = db.fetchall(conn, """
        select id, kind, title, url, body, topics, offer_ids,
               ts_rank(tsv, to_tsquery('english', %s)) as rank
          from app.kb_items where verified and kind = any(%s)""",
        (" | ".join(w for t in top_topics for w in t.split("_")) or "growth", list(CONTENT_KINDS)))

    def score(it):
        s = sum(interests.get(t, 0) for t in it["topics"]) + 2 * float(it["rank"] or 0)
        if set(it["topics"]) & ignored:
            s -= 5
        return s
    content = [it for it in items if it["id"] not in sent_items and it["id"] not in reserved_items
               and it["id"] not in set(c["opted_into"])]
    content.sort(key=score, reverse=True)
    content = content[:6]

    testimonials = db.fetchall(conn, "select id, title, body, topics, offer_ids from app.kb_items "
                                     "where verified and kind='testimonial'")
    cand_offer_ids = {o["id"] for o in cand_offers}
    testimonials = [t for t in testimonials if t["id"] not in sent_items and t["id"] not in reserved_items
                    and (set(t["offer_ids"]) & cand_offer_ids or set(t["topics"]) & set(top_topics))][:3]

    disclaimers = {r["claim_type"]: r["text"] for r in db.fetchall(conn, "select claim_type, text from app.disclaimers")}
    voice = db.fetchone(conn, "select body from app.kb_items where kind='voice' and verified order by updated_at desc limit 1")

    recent_events = db.fetchall(conn, """select type, occurred_at::date as day, kb_item_id, offer_id, topic
                                           from app.events where contact_id=%s and occurred_at <= %s
                                            and type <> 'email_delivered'
                                          order by occurred_at desc limit 12""", (contact_id, as_of))
    # pitch rule: at least 2 value emails before each pitch
    last_two = [d["email_type"] for d in live[:2]]
    pitch_allowed = len(last_two) == 2 and all(t == "value" for t in last_two) and bool(cand_offers)
    allowed_types = ["value", "pitch"] if pitch_allowed else ["value"]

    brief = {
        "first_name": c["first_name"], "lifecycle_stage": c["lifecycle_stage"], "cadence_state": cadence_state,
        "days_on_list": (as_of - c["created_at"]).days, "top_interests": top_topics,
        "owned_offers": sorted(owned), "opted_into": sorted(c["opted_into"]), "ignored_topics": sorted(ignored),
        "engagement_score_30d": float(c["engagement_score"]),
        "recent_activity": [{k: (str(v) if v is not None else None) for k, v in e.items()} for e in recent_events],
        "recent_emails": [{"date": str(d["slot_date"]), "type": d["email_type"], "subject": d["subject"],
                           "angle": d["angle"]} for d in live[:5]],
        "reviewer_feedback": (c["memory"] or {}).get("reviews", [])[-5:],
    }
    return {
        "contact": c, "brief": brief, "query": query, "allowed_types": allowed_types,
        "candidates": {
            "offers": cand_offers,
            "content": [{"id": i["id"], "kind": i["kind"], "title": i["title"], "url": i["url"], "body": i["body"],
                         "topics": i["topics"]} for i in content],
            "testimonials": [{"id": t["id"], "title": t["title"], "body": t["body"], "offer_ids": t["offer_ids"]}
                             for t in testimonials],
        },
        "disclaimers": disclaimers, "voice_guide": voice["body"] if voice else "", "prior_subjects": prior_subjects,
    }
