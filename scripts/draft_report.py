#!/usr/bin/env python3
"""Build a review report of representative drafts (HTML + Markdown) for one tenant, as that tenant's login role.

  BRAND_AI_ROLE=brand_ai_growth_demo python3 scripts/draft_report.py [--n 10] [--live-only] [--out reports/drafts]

For each selected draft: the contact's profile and behaviour history, pipeline stage, the planner's reasoning
(why this product or resource), the knowledge-base facts it was given and used, why the CTA fits, QA outcome and
cost. Every draft in scope is also scanned for invented URLs, prices, testimonials and promises.

Reports land in reports/ (git-ignored): they hold draft text and contact data from a real database.
"""
import argparse
import html
import json
import re
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brand_ai import db, qa  # noqa: E402
from seed.synthetic import PERSONAS  # noqa: E402

PAGE_PRODUCTS, PAGE_CONTENT = "02 — Products & Pricing", "03 — Free Content Library"
PAGE_PROOF, PAGE_SALES, PAGE_VOICE = "04 — Testimonials & Proof", "05 — Sales Intelligence", "06 — Brand Voice & Compliance"
FAQ = {  # objection tag -> the Sales Intelligence FAQ entry (or rule) that governs the answer
    "question_beginner_suitability": "Q: Is the Business Foundations Course suitable for beginners? A: Yes. It covers "
                                     "introductory topics such as business model selection, offer creation, and customer acquisition.",
    "objection_price": "Prices: Business Foundations Course $299 one-time; Business Growth Coaching Program $2,000 one-time. "
                       "Rule: do not invent discounts, bonuses, or payment plans.",
    "question_payment_plan": "Q: Is there a payment plan? A: No payment plan has been confirmed. Refer the question to the sales team.",
    "question_guarantee": "Q: Does the coaching program guarantee business growth? A: No. Results depend on the individual "
                          "business, market, and implementation.",
    "interest_advanced_training": "Q: Is there advanced marketing training for existing customers? A: There is currently no "
                                  "confirmed advanced product. Recommend relevant free resources or flag interest for the sales team.",
}
PERSONA_ORDER = ["new_lead", "beginner_nurture", "beginner_price_objection", "owner_prospect", "owner_recent_question",
                 "foundations_customer", "coaching_client", "refunded", "cold_60d"]
RISKY = {"payment plan": "payment plan", "discount": "discount", "bonus": "bonus", "guarantee": "guarantee",
         "advanced": "advanced product/training", "testimonial": "testimonial", "% ": "percentage", "results": "results"}


def scan(body: str, offer_prices: set[float]) -> list[str]:
    visible = body.split("\n\n---\n")[0]
    flags = [f"link: {u}" for u in qa.URL_RE.findall(visible)]
    flags += [f"amount ${a:,.0f} is not a product price" for a in qa._amounts(visible) - offer_prices]
    low = visible.lower()
    flags += [f"mentions {label} (check wording)" for k, label in RISKY.items() if k in low]
    if re.search(r"[\"“][^\"”]{20,}[\"”]\s*(?:—|-|said)", visible):
        flags.append("possible quote/testimonial")
    return flags


def load(conn, live_only: bool):
    where = "where exists (select 1 from app.ai_decisions a where a.contact_id=d.contact_id and a.slot_date=d.slot_date " \
            "and a.model <> 'stub')" if live_only else ""
    drafts = db.fetchall(conn, f"""
        select d.*, c.persona, c.lifecycle_stage, c.first_name, c.email, c.created_at contact_created,
               c.in_sales_conversation, s.interests, s.owned_offer_ids, s.opted_into, s.engagement_score
          from app.drafts d join app.contacts c on c.id = d.contact_id join app.contact_state s on s.contact_id = c.id
          {where} order by d.slot_date, d.created_at""")
    for d in drafts:
        decs = db.fetchall(conn, """select step, model, output, candidates, cost_usd, usage from app.ai_decisions
                                     where contact_id=%s and slot_date=%s order by created_at""",
                           (d["contact_id"], d["slot_date"]))
        d["plan"] = next((x for x in reversed(decs) if x["step"] == "planner" and "rejected" not in x["output"]), None)
        d["models"] = sorted({x["model"] for x in decs})
        d["cost"] = float(sum(x["cost_usd"] or 0 for x in decs))
        d["calls"] = Counter(x["step"] for x in decs)
        d["events"] = db.fetchall(conn, """select type, occurred_at, kb_item_id, offer_id, topic from app.events
                                            where contact_id=%s and occurred_at <= %s::date + 1 order by occurred_at""",
                                  (d["contact_id"], d["slot_date"]))
    return drafts


def pick(drafts, n):
    chosen, used = [], set()
    by_persona = {}
    for d in drafts:
        by_persona.setdefault(d["persona"], []).append(d)
    for p in PERSONA_ORDER:                                  # one per persona, preferring a pitch when available
        opts = by_persona.get(p, [])
        if opts and len(chosen) < n:
            best = next((x for x in opts if x["email_type"] == "pitch"), opts[0])
            chosen.append(best), used.add(best["id"])
    while len(chosen) < n:                                   # fill up: least-represented persona, balance types
        rest = [d for d in drafts if d["id"] not in used and all(c["contact_id"] != d["contact_id"] for c in chosen)]
        if not rest:
            break
        pitches = sum(c["email_type"] == "pitch" for c in chosen)
        want = "pitch" if pitches < len(chosen) / 2 else "value"
        d = min(rest, key=lambda x: (sum(c["persona"] == x["persona"] for c in chosen), x["email_type"] != want))
        chosen.append(d), used.add(d["id"])
    return chosen


def history(d):
    cnt = Counter(e["type"] for e in d["events"])
    notable = [e for e in d["events"] if e["type"] in ("form_submitted", "page_view", "purchase", "refund",
                                                     "reply_inbound", "unsubscribed", "hard_bounce")]
    lines = [f"{e['occurred_at']:%Y-%m-%d} {e['type']}"
             + "".join(f" {k}={e[k]}" for k in ("kb_item_id", "offer_id", "topic") if e[k]) for e in notable]
    return cnt, lines


def kb_used(d, kb, offers):
    out = []
    for k in d["used_kb_item_ids"]:
        it = kb.get(k)
        if it:
            out.append((PAGE_CONTENT, f"{it['title']} ({it['kind']}): {it['body']}"))
    if d["used_offer_id"] and d["used_offer_id"] in offers:
        o = offers[d["used_offer_id"]]
        out.append((PAGE_PRODUCTS, f"{o['name']}: ${float(o['price']):,.0f} one-time; for {o['who_for']} "
                                   f"Includes: {', '.join(map(str, o['offer_stack']))}"))
    for t in sorted({e["topic"] for e in d["events"] if e["type"] == "reply_inbound" and e["topic"] in FAQ}):
        out.append((PAGE_SALES, FAQ[t]))
    out.append((PAGE_VOICE, "Brand voice, email rules and compliance (always applied); no links exist yet."))
    out.append((PAGE_PROOF, "No verified testimonials: none may be used."))
    return out


def esc(x):
    return html.escape(str(x))


def render(chosen, all_drafts, kb, offers, meta):
    prices = {float(o["price"]) for o in offers.values()}
    flagged = [(d, scan(d["body_text"], prices)) for d in all_drafts]
    n_flag = sum(1 for _, f in flagged if any(x.startswith(("link", "amount")) for x in f))
    qa_pass = sum(d["qa_status"] == "passed" for d in all_drafts)
    total_cost = sum(d["cost"] for d in all_drafts)
    md = [f"# Brand AI draft review — {meta['tenant']}", "",
          f"Generated {meta['generated']}. Drafts in scope: {len(all_drafts)} "
          f"({Counter(d['email_type'] for d in all_drafts)}); QA passed {qa_pass}/{len(all_drafts)}; "
          f"recorded model spend ${total_cost:.4f}; models: {', '.join(sorted({m for d in all_drafts for m in d['models']}))}.",
          f"Fabrication scan: {n_flag} drafts with a link or a non-product amount.", ""]
    cards = []
    for i, d in enumerate(chosen, 1):
        cnt, lines = history(d)
        plan = (d["plan"] or {}).get("output", {})
        pdesc = PERSONAS.get(d["persona"], (0, "", ""))[2]
        flags = scan(d["body_text"], prices)
        cand = (d["plan"] or {}).get("candidates") or {}
        considered = [c["title"] for c in cand.get("content", [])] + [o["name"] for o in cand.get("offers", [])]
        sources = kb_used(d, kb, offers)
        body = d["body_text"].split("\n<!-- ref:")[0]
        md += [f"## {i}. {d['first_name']} — {d['persona']} — {d['email_type']} email ({d['slot_date']})", "",
               f"**Pipeline stage:** {d['lifecycle_stage']}" + (" (in sales conversation)" if d["in_sales_conversation"] else ""),
               f"**Profile:** {pdesc}. On list since {d['contact_created']:%Y-%m-%d}. Owns: {d['owned_offer_ids'] or 'nothing'}. "
               f"Opted into: {d['opted_into'] or 'nothing'}. Engagement (30d): {d['engagement_score']}. "
               f"Top interests: {', '.join(list((d['interests'] or {}).keys())[:4])}.",
               f"**Behaviour (90d):** {dict(cnt)}", "", "Key events:", *[f"- {x}" for x in lines], "",
               f"**Why this {'product' if d['used_offer_id'] else 'resource'}:** {plan.get('rationale', 'n/a')}",
               f"**Angle:** {plan.get('angle', 'n/a')}",
               f"**Why this CTA fits:** {plan.get('cta_rationale', 'n/a')}",
               f"**Candidates the agent could choose from:** {', '.join(considered) or 'none'}", "",
               "**Knowledge base used:**", *[f"- *{p}*: {t}" for p, t in sources], "",
               f"**QA:** {d['qa_status']} after {d['calls'].get('writer', 0)} writing attempt(s)"
               + (f"; issues: {d['qa_result'].get('issues')}" if d['qa_result'].get('issues') else "")
               + f". Cost ${d['cost']:.4f}. Scan flags: {flags or 'none'}", "",
               f"**Subject:** {d['subject']}", "", "```", body, "```", ""]
        cards.append(f"""
<section class="card"><h2>{i}. {esc(d['first_name'])} <span class="tag">{esc(d['persona'])}</span>
<span class="tag {esc(d['email_type'])}">{esc(d['email_type'])}</span><span class="date">{esc(d['slot_date'])}</span></h2>
<div class="grid"><div>
<h3>Contact</h3><dl>
<dt>Pipeline stage</dt><dd>{esc(d['lifecycle_stage'])}{' (in sales conversation)' if d['in_sales_conversation'] else ''}</dd>
<dt>Profile</dt><dd>{esc(pdesc)}</dd>
<dt>On list since</dt><dd>{d['contact_created']:%Y-%m-%d}</dd>
<dt>Owns</dt><dd>{esc(', '.join(d['owned_offer_ids']) or 'nothing')}</dd>
<dt>Opted into</dt><dd>{esc(', '.join(d['opted_into']) or 'nothing')}</dd>
<dt>Engagement (30d)</dt><dd>{esc(d['engagement_score'])}</dd>
<dt>Top interests</dt><dd>{esc(', '.join(list((d['interests'] or {}).keys())[:4]))}</dd>
<dt>Behaviour (90d)</dt><dd>{esc(', '.join(f'{k}: {v}' for k, v in cnt.items()))}</dd></dl>
<h3>Key events</h3><ul class="ev">{''.join(f'<li>{esc(x)}</li>' for x in lines)}</ul>
</div><div>
<h3>Why this {'product' if d['used_offer_id'] else 'resource'}</h3><p>{esc(plan.get('rationale', 'n/a'))}</p>
<h3>Why this CTA fits</h3><p>{esc(plan.get('cta_rationale', 'n/a'))}</p>
<h3>Angle</h3><p>{esc(plan.get('angle', 'n/a'))}</p>
<h3>Knowledge base used</h3><ul>{''.join(f'<li><b>{esc(p)}</b>: {esc(t)}</li>' for p, t in sources)}</ul>
<h3>Could have chosen</h3><p>{esc(', '.join(considered) or 'none')}</p>
<p class="meta">QA <b>{esc(d['qa_status'])}</b> · {d['calls'].get('writer', 0)} writing attempt(s) · ${d['cost']:.4f}
· scan: {esc('; '.join(flags) or 'clean')}</p>
</div></div>
<div class="email"><div class="subj">{esc(d['subject'])}</div><pre>{esc(body)}</pre></div></section>""")
    css = """body{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#1d1d1f}
h1{font-size:1.6rem}.sum{background:#f5f5f7;padding:1rem;border-radius:8px}.card{border:1px solid #ddd;border-radius:10px;
padding:1rem 1.25rem;margin:1.5rem 0}.card h2{font-size:1.15rem;margin:.2rem 0 .8rem}.tag{font-size:.75rem;background:#eef;
border-radius:4px;padding:2px 6px;margin-left:6px;font-weight:500}.tag.pitch{background:#fde8d8}.tag.value{background:#e2f4e6}
.date{float:right;color:#777;font-size:.85rem}.grid{display:grid;grid-template-columns:1fr 1.3fr;gap:1.5rem}
h3{font-size:.8rem;text-transform:uppercase;letter-spacing:.04em;color:#666;margin:.9rem 0 .2rem}dl{display:grid;
grid-template-columns:9rem 1fr;gap:.15rem .6rem;margin:0}dt{color:#666}dd{margin:0}ul{margin:.2rem 0;padding-left:1.1rem}
.ev{font:12px/1.4 ui-monospace,monospace}.meta{color:#555;font-size:.85rem;margin-top:.8rem}.email{background:#fafafa;
border:1px solid #e5e5e5;border-radius:8px;margin-top:1rem}.subj{font-weight:600;padding:.6rem .9rem;border-bottom:1px solid #e5e5e5}
pre{white-space:pre-wrap;font:14px/1.5 system-ui,sans-serif;margin:0;padding:.9rem}
@media(max-width:800px){.grid{grid-template-columns:1fr}}"""
    page = f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Brand AI draft review</title><style>{css}</style></head><body>
<h1>Brand AI draft review — {esc(meta['tenant'])}</h1>
<div class="sum">{esc(md[2])}<br>{esc(md[3])}<br>Nothing was sent; no CRM data was changed. All contacts are synthetic.</div>
{''.join(cards)}</body></html>"""
    return page, "\n".join(md)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--live-only", action="store_true", help="only drafts written by the real Claude API")
    ap.add_argument("--out", default="reports/drafts")
    ap.add_argument("--role", default=None)
    a = ap.parse_args()
    conn = db.connect(a.role)
    tenant = db.fetchone(conn, "select name from app.tenants")["name"]
    drafts = load(conn, a.live_only)
    if not drafts:
        sys.exit("no drafts in scope")
    kb = {r["id"]: r for r in db.fetchall(conn, "select * from app.kb_items")}
    offers = {r["id"]: r for r in db.fetchall(conn, "select * from app.offers")}
    meta = {"tenant": tenant, "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}
    page, md = render(pick(drafts, a.n), drafts, kb, offers, meta)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".html").write_text(page)
    out.with_suffix(".md").write_text(md)
    print(json.dumps({"html": str(out.with_suffix(".html")), "md": str(out.with_suffix(".md")),
                      "drafts_in_scope": len(drafts)}))


if __name__ == "__main__":
    main()
