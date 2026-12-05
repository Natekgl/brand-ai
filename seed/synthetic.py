"""50 synthetic Growth Academy contacts across 12 personas, ~90 days of GHL-shaped events each.

Built only from the demo Notion knowledge base (tests/fixtures/notion_demo_snapshot.json):
  products   business_foundations_course ($299, beginners), business_growth_coaching_program ($2,000, owners)
  resources  the_online_business_starter_guide (beginners), five_mistakes_that_stop_businesses_from_scaling
             (owners), the_customer_retention_checklist (owners and previous customers)
  journey    free resource -> beginner content -> Foundations Course -> apply for Coaching -> keep learning
  objections from the Sales Intelligence FAQ: beginner suitability, price, payment plan, guarantee, advanced training

Objections arrive as inbound replies tagged with a topic (as a GHL tag or AI classifier would), never as free text.
Deterministic (seeded) so tests are reproducible. Emails use the reserved .test TLD: undeliverable by design.
"""
import random
from datetime import datetime, timedelta, timezone

FOUNDATIONS = "business_foundations_course"
COACHING = "business_growth_coaching_program"
STARTER_GUIDE = "the_online_business_starter_guide"
FIVE_MISTAKES = "five_mistakes_that_stop_businesses_from_scaling"
RETENTION = "the_customer_retention_checklist"

# Topic slugs exactly as the importer derives them from the Notion KB.
BEGINNER_TOPICS = ["choosing_a_business_model", "identifying_customers", "validating_an_offer", "offer_creation",
                   "basic_marketing", "customer_acquisition_fundamentals"]
OWNER_TOPICS = ["customer_acquisition", "pricing", "operations", "sales_follow_up", "retention",
                "marketing_strategy", "sales_training"]
CUSTOMER_TOPICS = ["repeat_purchases", "customer_communication", "customer_lifetime_value"]

# Objection / question tags, one per FAQ entry in "05 — Sales Intelligence".
OBJ_BEGINNER = "question_beginner_suitability"
OBJ_PRICE = "objection_price"
OBJ_PAYMENT_PLAN = "question_payment_plan"
OBJ_GUARANTEE = "question_guarantee"
OBJ_ADVANCED = "interest_advanced_training"

# persona: (count, pipeline stage, description)
PERSONAS = {
    "new_lead":             (8, "new_lead",        "Downloaded the Starter Guide in the last 10 days; no purchase"),
    "beginner_nurture":     (8, "engaged_lead",    "Beginner reading beginner content; has looked at the Foundations Course"),
    "beginner_price_objection": (3, "engaged_lead", "Beginner who visited the Foundations page repeatedly and asked about price or a payment plan"),
    "owner_prospect":       (8, "engaged_lead",    "Existing business owner, came in through the Retention Checklist; reads growth topics"),
    "owner_recent_question": (3, "engaged_lead",   "Owner who replied yesterday asking whether coaching guarantees growth (72h pause)"),
    "foundations_customer": (6, "customer",        "Bought the Foundations Course 30-60 days ago"),
    "coaching_applicant":   (3, "in_conversation", "Submitted the coaching application; in a sales conversation (agent stays out)"),
    "coaching_client":      (3, "customer",        "Bought the Foundations Course, then the Coaching Program"),
    "refunded":             (2, "lead",            "Bought the Foundations Course, then refunded it"),
    "cold_60d":             (3, "lead",            "No opens in the last 60 days"),
    "unsubscribed":         (2, "lead",            "Unsubscribed 20 days ago"),
    "bounced":              (1, "lead",            "Hard bounce 30 days ago"),
}
ACTIVE_FULL = {"new_lead", "beginner_nurture", "beginner_price_objection", "owner_prospect", "foundations_customer",
               "refunded"}   # 3 drafts in the first simulated week

# Stratified sample for paid live-model tests: every persona, extra for the ones with sub-variants. Personas the
# engine must never draft for (applicant in sales, unsubscribed, bounced) are included to prove they are skipped.
TEST_SAMPLE = {"new_lead": 1, "beginner_nurture": 2, "beginner_price_objection": 1, "owner_prospect": 2,
               "owner_recent_question": 1, "foundations_customer": 2, "coaching_client": 1, "refunded": 1,
               "cold_60d": 1, "coaching_applicant": 1, "unsubscribed": 1, "bounced": 1}

FIRST = ["Ava", "Ben", "Chloe", "Diego", "Emma", "Femi", "Grace", "Hiro", "Isla", "Jon", "Kemi", "Leo", "Maya",
         "Noah", "Olu", "Priya", "Quinn", "Rosa", "Sam", "Tara", "Uma", "Vik", "Wren", "Xia", "Yusuf", "Zoe"]
TZS = ["America/New_York", "America/Chicago", "America/Los_Angeles", "Europe/London"]

# Monday 2026-11-30 09:00 UTC: the simulation starts here.
ANCHOR = datetime(2026, 11, 30, 9, 0, tzinfo=timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def generate(anchor: datetime = ANCHOR, seed: int = 42):
    rnd = random.Random(seed)
    out = []  # list of (payload, contact_extra)
    i = 0
    for persona, (n, stage, _desc) in PERSONAS.items():
        for k in range(n):
            i += 1
            gid = f"ghl_{i:03d}"
            contact = {"id": gid, "email": f"contact{i:03d}@example.test", "first_name": FIRST[i % len(FIRST)],
                       "last_name": f"Synthetic{i:03d}", "timezone": TZS[i % len(TZS)], "dnd": False}
            age_days = 10 if persona == "new_lead" else rnd.randint(60, 90)
            created = anchor - timedelta(days=age_days)
            extra = {"persona": persona, "consent_status": "opted_in", "created_at": created,
                     "lifecycle_stage": stage, "in_sales_conversation": persona == "coaching_applicant"}
            events = []

            def ev(kind, when, **cd):
                events.append({"event": kind, "timestamp": _iso(when), "message_id": f"msg_{gid}_{len(events)}",
                               "contact": contact, "customData": {k: v for k, v in cd.items() if v is not None}})

            owner = persona.startswith("owner") or persona in ("coaching_applicant",)
            customer = persona in ("foundations_customer", "coaching_client")
            topics = OWNER_TOPICS if owner else BEGINNER_TOPICS
            if customer:
                topics = BEGINNER_TOPICS[3:] + CUSTOMER_TOPICS + OWNER_TOPICS[:2]

            # how they joined the list: a free resource (journey step 1)
            magnet = RETENTION if owner else STARTER_GUIDE
            ev("form_submitted", created + timedelta(hours=1), kb_item_id=magnet,
               topic=(OWNER_TOPICS[4] if owner else BEGINNER_TOPICS[0]))

            # broadcast newsletters every ~4 days, tagged by topic (journey step 2)
            favourite = rnd.choice(topics)
            open_p, click_p = {"new_lead": (.7, .35), "beginner_nurture": (.8, .4),
                               "beginner_price_objection": (.85, .45), "owner_prospect": (.8, .4),
                               "owner_recent_question": (.85, .45), "foundations_customer": (.65, .25),
                               "coaching_applicant": (.9, .5), "coaching_client": (.6, .2), "refunded": (.45, .1),
                               "cold_60d": (.5, .15), "unsubscribed": (.3, .05), "bounced": (0, 0)}[persona]
            day = 2
            while day < age_days:
                when = created + timedelta(days=day, hours=rnd.randint(0, 8))
                topic = favourite if rnd.random() < .6 else rnd.choice(topics)
                ev("email_delivered", when, topic=topic)
                opens_allowed = not (persona == "cold_60d" and when > anchor - timedelta(days=60))
                if opens_allowed and rnd.random() < open_p:
                    ev("email_opened", when + timedelta(hours=2), topic=topic)
                    if rnd.random() < click_p:
                        ev("email_clicked", when + timedelta(hours=2, minutes=5), topic=topic)
                day += 4
            if persona not in ("cold_60d", "unsubscribed", "bounced"):
                ev("email_opened", anchor - timedelta(days=3), topic=favourite)   # recent open (active cadence)

            # buying signals, purchases and objections (journey steps 3-5)
            if persona in ("beginner_nurture", "beginner_price_objection", "refunded"):
                for d in ([12, 7, 4] if persona == "beginner_price_objection" else [rnd.randint(5, 15)]):
                    ev("page_view", anchor - timedelta(days=d), offer_id=FOUNDATIONS, topic="offer_creation")
            if persona == "beginner_nurture" and k % 3 == 0:
                ev("reply_inbound", anchor - timedelta(days=9), topic=OBJ_BEGINNER)
            if persona == "beginner_price_objection":
                ev("reply_inbound", anchor - timedelta(days=4), topic=OBJ_PAYMENT_PLAN if k % 2 else OBJ_PRICE)
            if persona in ("owner_prospect", "owner_recent_question", "coaching_applicant"):
                ev("page_view", anchor - timedelta(days=rnd.randint(4, 14)), offer_id=COACHING, topic="sales_training")
            if persona == "owner_recent_question":
                ev("reply_inbound", anchor - timedelta(days=1), topic=OBJ_GUARANTEE)
            if persona == "coaching_applicant":
                ev("form_submitted", anchor - timedelta(days=2), offer_id=COACHING, topic="marketing_strategy")
            if customer or persona == "refunded":
                bought = anchor - timedelta(days=rnd.randint(30, 60) if persona != "refunded" else 50)
                ev("purchase", bought, offer_id=FOUNDATIONS, topic="offer_creation")
                if persona == "refunded":
                    ev("refund", bought + timedelta(days=5), offer_id=FOUNDATIONS)
            if persona == "foundations_customer" and k % 2 == 0:
                ev("reply_inbound", anchor - timedelta(days=6), topic=OBJ_ADVANCED)
            if persona == "coaching_client":
                ev("purchase", anchor - timedelta(days=20), offer_id=COACHING, topic="marketing_strategy")
            if persona == "unsubscribed":
                ev("unsubscribed", anchor - timedelta(days=20))
            if persona == "bounced":
                ev("hard_bounce", anchor - timedelta(days=30))
            for e in events:
                out.append((e, extra))
    return out
