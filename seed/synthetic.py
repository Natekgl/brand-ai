"""50 realistic synthetic contacts across 8 personas, ~90 days of GHL-shaped events each.
Deterministic (seeded) so tests are reproducible. Emails use the reserved .test TLD: undeliverable by design.
"""
import random
from datetime import datetime, timedelta, timezone

from .sample_knowledge import KB

PERSONAS = [  # (name, count)
    ("new_lead", 10), ("engaged_nonbuyer", 12), ("buyer_core", 8), ("refunded", 3),
    ("cold_60d", 6), ("unsubscribed", 4), ("bounced", 3), ("mid_sales", 4),
]
FIRST = ["Ava", "Ben", "Chloe", "Diego", "Emma", "Femi", "Grace", "Hiro", "Isla", "Jon", "Kemi", "Leo", "Maya",
         "Noah", "Olu", "Priya", "Quinn", "Rosa", "Sam", "Tara", "Uma", "Vik", "Wren", "Xia", "Yusuf", "Zoe"]
TZS = ["America/New_York", "America/Chicago", "America/Los_Angeles", "Europe/London"]
FREE = [k for k in KB if k[1] in ("free_content", "sop")]
MAGNETS = [k for k in KB if k[1] == "lead_magnet"]

# Monday 2026-11-30 09:00 UTC: the simulation starts here.
ANCHOR = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def generate(anchor: datetime = ANCHOR, seed: int = 42):
    rnd = random.Random(seed)
    out = []  # list of (payload, contact_extra)
    i = 0
    for persona, n in PERSONAS:
        for _ in range(n):
            i += 1
            gid = f"ghl_{i:03d}"
            contact = {"id": gid, "email": f"contact{i:03d}@example.test", "first_name": FIRST[i % len(FIRST)],
                       "last_name": f"Synthetic{i:03d}", "timezone": TZS[i % len(TZS)], "dnd": False}
            age_days = 10 if persona == "new_lead" else 90
            created = anchor - timedelta(days=age_days)
            extra = {"persona": persona, "consent_status": "opted_in", "created_at": created,
                     "lifecycle_stage": "lead", "in_sales_conversation": False}
            if persona == "buyer_core":
                extra["lifecycle_stage"] = "customer"
            if persona == "mid_sales" and i % 2 == 0:
                extra["in_sales_conversation"] = True
                extra["lifecycle_stage"] = "in_conversation"
            events = []

            def ev(kind, when, **cd):
                events.append({"event": kind, "timestamp": _iso(when),
                               "message_id": f"msg_{gid}_{len(events)}", "contact": contact, "customData": cd})

            # every contact opted in through a lead magnet when created
            mg = rnd.choice(MAGNETS)
            ev("form_submitted", created + timedelta(hours=1), kb_item_id=mg[0], topic=mg[5][0])
            favourite = rnd.choice(["lead_gen", "ads", "sales_calls", "offer_design", "hiring"])
            open_p, click_p = {"new_lead": (.7, .35), "engaged_nonbuyer": (.85, .45), "buyer_core": (.6, .25),
                               "refunded": (.45, .1), "cold_60d": (.5, .15), "unsubscribed": (.3, .05),
                               "bounced": (.0, .0), "mid_sales": (.8, .4)}[persona]
            day = 2
            while day < age_days:
                when = created + timedelta(days=day, hours=rnd.randint(0, 8))
                pool = [k for k in FREE if favourite in k[5]] or FREE
                item = rnd.choice(pool if rnd.random() < .7 else FREE)
                ev("email_delivered", when, kb_item_id=item[0], topic=item[5][0])
                opens_allowed = not (persona == "cold_60d" and when > anchor - timedelta(days=60))
                if opens_allowed and rnd.random() < open_p:
                    ev("email_opened", when + timedelta(hours=2), kb_item_id=item[0], topic=item[5][0])
                    if rnd.random() < click_p:
                        ev("email_clicked", when + timedelta(hours=2, minutes=5), kb_item_id=item[0],
                           topic=item[5][0], url=item[3])
                day += 3
            # make sure "active" personas have a recent open (within 21 days)
            if persona in ("new_lead", "engaged_nonbuyer", "buyer_core", "refunded", "mid_sales"):
                ev("email_opened", anchor - timedelta(days=3), kb_item_id=FREE[0][0], topic=favourite)
            if persona == "engaged_nonbuyer":
                ev("page_view", anchor - timedelta(days=5), offer_id="client_accelerator", topic="lead_gen",
                   url="https://example.com/accelerator")
            if persona == "buyer_core":
                ev("purchase", anchor - timedelta(days=40), offer_id="client_accelerator", topic="lead_gen")
            if persona == "refunded":
                ev("purchase", anchor - timedelta(days=50), offer_id="client_accelerator", topic="lead_gen")
                ev("refund", anchor - timedelta(days=45), offer_id="client_accelerator")
            if persona == "unsubscribed":
                ev("unsubscribed", anchor - timedelta(days=20))
            if persona == "bounced":
                ev("hard_bounce", anchor - timedelta(days=30))
            if persona == "mid_sales" and i % 2 == 1:
                # replied yesterday -> paused for 72h, then resumes mid-week
                ev("reply_inbound", anchor - timedelta(days=1), topic="sales_calls")
            for e in events:
                out.append((e, extra))
    return out
