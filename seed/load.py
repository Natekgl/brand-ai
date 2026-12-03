"""Load sample verified knowledge + 50 synthetic contacts into a tenant (runs as that tenant's role)."""
from psycopg.types.json import Jsonb

from brand_ai import db, ingest

from . import sample_knowledge as K
from . import synthetic


def load_knowledge(conn):
    with db.tx(conn):
        for o in K.OFFERS:
            db.execute(conn, """insert into app.offers (id, name, price, who_for, offer_stack, eligibility_rules, topics,
                                     cta_url, verified, verified_at) values (%s,%s,%s,%s,%s,%s,%s,%s,true,now())
                                on conflict (tenant_id, id) do update set price=excluded.price, name=excluded.name""",
                       (o["id"], o["name"], o["price"], o["who_for"], Jsonb(o["offer_stack"]),
                        Jsonb(o["eligibility_rules"]), o["topics"], o["cta_url"]))
        for (kid, kind, title, url, body, topics, offer_ids) in K.KB:
            db.execute(conn, """insert into app.kb_items (id, kind, title, url, body, topics, offer_ids, verified, source)
                                values (%s,%s,%s,%s,%s,%s,%s,true,'sample') on conflict (tenant_id, id) do nothing""",
                       (kid, kind, title, url, body, topics, offer_ids))
        db.execute(conn, """insert into app.kb_items (id, kind, title, body, verified, source)
                            values ('voice_guide','voice','Voice guide',%s,true,'sample')
                            on conflict (tenant_id, id) do update set body=excluded.body""", (K.VOICE_GUIDE,))
        for t, text in K.DISCLAIMERS.items():
            db.execute(conn, """insert into app.disclaimers (claim_type, text) values (%s,%s)
                                on conflict (tenant_id, claim_type) do update set text=excluded.text""", (t, text))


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
