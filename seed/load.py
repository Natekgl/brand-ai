"""Load the demo knowledge base (Growth Academy, from the committed demo Notion snapshot) + 50 synthetic contacts
into a tenant. Runs as that tenant's own login role, so RLS applies.

No disclaimers are loaded: the Notion KB provides no approved disclaimer text and no verified proof, so any email
that makes an income, result or testimonial claim fails QA ("unknown claim_type") instead of being sent with
invented legal copy.
"""
from brand_ai import ingest, notion_kb

from . import synthetic


def load_knowledge(conn) -> dict:
    return notion_kb.load(conn, notion_kb.parse(notion_kb.load_snapshot(notion_kb.DEMO_FIXTURE)))


def load_contacts(conn, anchor=synthetic.ANCHOR) -> dict:
    new = dup = 0
    for payload, extra in synthetic.generate(anchor):
        if ingest.ingest_payload(conn, payload, extra):
            new += 1
        else:
            dup += 1
    return {"events_new": new, "events_duplicate": dup}


def load_all(conn) -> dict:
    load_knowledge(conn)
    return load_contacts(conn)
