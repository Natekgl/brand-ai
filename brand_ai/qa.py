"""Deterministic QA + final email assembly. Disclaimers are appended by code, never left to the model."""
import re

from . import config

URL_RE = re.compile(r"https?://[^\s)>\]\"']+")
MONEY_RE = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s?(k)?", re.I)
PCT_RE = re.compile(r"\b\d+(?:\.\d+)?\s?%")
BANNED = ["guaranteed results", "guarantee you", "get rich", "act now", "risk-free", "risk free", "100% guaranteed",
          "last chance", "only a few spots", "limited time", "we noticed you opened", "we saw you opened",
          "i hope this finds you well", "you clicked", "you opened", "you grabbed", "you downloaded",
          "you've come back", "you have come back", "you visited", "we noticed you"]
PLACEHOLDER_RE = re.compile(r"\[(first name|name|link|insert[^\]]*)\]|\{\{(?!unsubscribe_link|tracking_token)[^}]*\}\}", re.I)


def _amounts(text: str) -> set[float]:
    out = set()
    for num, k in MONEY_RE.findall(text or ""):
        v = float(num.replace(",", ""))
        out.add(v * 1000 if k else v)
    return out


def _offer_amounts(offer: dict | None) -> set[float]:
    if not offer:
        return set()
    text = " ".join([offer.get("name", ""), offer.get("who_for", ""), " ".join(map(str, offer.get("offer_stack", [])))])
    return _amounts(text) | {float(offer["price"])}


def required_claim_types(writer_claims: list[dict], used_testimonials: list[str], body: str = "",
                         offer: dict | None = None) -> list[str]:
    """Which disclaimers the email needs. Enforced by code, not left to the model:
    a testimonial always needs the testimonial disclaimer, and any money figure that is not the offer's
    price / audience description always needs the income disclaimer."""
    types = {c["claim_type"] for c in writer_claims}
    if used_testimonials:
        types.add("testimonial")
    if any(MONEY_RE.search(c["text"]) for c in writer_claims) or (_amounts(body) - _offer_amounts(offer)):
        types.add("income_claim")
    return sorted(types)


def assemble(body_text: str, claim_types: list[str], disclaimers: dict) -> str:
    parts = [body_text.rstrip()]
    notes = [disclaimers[t] for t in claim_types if t in disclaimers]
    if notes:
        parts.append("\n".join(notes))
    parts.append(f"Don't want these emails? Unsubscribe: {config.UNSUBSCRIBE_PLACEHOLDER}")
    return "\n\n---\n".join(parts) + f"\n<!-- ref:{config.TRACKING_PLACEHOLDER} -->"


def check(*, writer: dict, final_body: str, plan: dict, ctx: dict, materials: dict) -> list[str]:
    """Return a list of issues (empty = pass)."""
    issues = []
    body = writer["body_text"]
    cand = ctx["candidates"]
    offer = materials.get("offer")
    owned = set(ctx["brief"]["owned_offers"])

    # ids: everything used must be from the plan's selection
    chosen_ids = {x["id"] for x in [materials.get("content")] + materials.get("testimonials", []) if x}
    extra = set(writer["used_kb_item_ids"]) - chosen_ids
    if extra:
        issues.append(f"used kb ids not in plan selection: {sorted(extra)}")
    if writer["used_offer_id"] != (offer["id"] if offer else None):
        issues.append(f"used_offer_id {writer['used_offer_id']!r} does not match plan")
    if offer:
        if offer["id"] in owned:
            issues.append(f"pitches already-owned offer {offer['id']}")
        if offer["id"] not in {o["id"] for o in cand["offers"]}:
            issues.append(f"offer {offer['id']} not an eligible candidate")

    # unknown claim types
    for c in writer["claims"]:
        if c["claim_type"] not in ctx["disclaimers"]:
            issues.append(f"unknown claim_type {c['claim_type']!r}")

    # links
    allowed = {u for u in [offer["cta_url"] if offer else None] if u}
    allowed |= {x.get("url") for x in [materials.get("content")] + materials.get("testimonials", []) if x and x.get("url")}
    for u in URL_RE.findall(body):
        if u.rstrip(".,;:!") not in allowed:
            issues.append(f"link not allowed: {u}")
    if writer.get("cta_url") and writer["cta_url"] not in allowed:
        issues.append(f"cta_url not allowed: {writer['cta_url']}")

    # money: every $ figure must be the offer price or appear in the source material
    source_text = " ".join(x.get("body", "") for x in [materials.get("content")] + materials.get("testimonials", []) if x)
    # verified offer copy (audience, stack) is legitimate source text but describes who it's for, not a result
    offer_text = " ".join([offer["name"], offer.get("who_for", ""), " ".join(map(str, offer.get("offer_stack", [])))]) \
        if offer else ""
    allowed_amounts = _amounts(source_text) | _amounts(offer_text) | ({float(offer["price"])} if offer else set())
    for a in _amounts(body):
        if a not in allowed_amounts:
            issues.append(f"price/amount ${a:,.2f} not in offer or source material")
    non_result = _amounts(offer_text) | ({float(offer["price"])} if offer else set())
    content_body = (materials.get("content") or {}).get("body", "") if (materials.get("content") or {}).get("kind") != "testimonial" else ""
    testimonial_text = " ".join(t.get("body", "") for t in materials.get("testimonials", []))
    advice_pcts = set(PCT_RE.findall(content_body)) - set(PCT_RE.findall(testimonial_text))
    if offer and float(offer["price"]) == 0 and _amounts(body) - _amounts(source_text) - _amounts(offer_text):
        issues.append("free offer described with a price")

    # unflagged claims: money or % figures (other than price / audience description) but no claims declared
    unflagged_pcts = [p for p in PCT_RE.findall(body) if p not in advice_pcts]
    if (_amounts(body) - non_result or unflagged_pcts) and not writer["claims"]:
        issues.append("body contains result/income figures but no claims were declared")

    # disclaimers present in the final body for every required claim type
    for t in required_claim_types(writer["claims"], plan.get("testimonial_ids", []), body, offer):
        if t in ctx["disclaimers"] and ctx["disclaimers"][t] not in final_body:
            issues.append(f"missing disclaimer for {t}")

    low = body.lower()
    for b in BANNED:
        if b in low:
            issues.append(f"banned phrase: {b!r}")
    if PLACEHOLDER_RE.search(body):
        issues.append("unfilled placeholder in body")
    words = len(body.split())
    if not 60 <= words <= 320:
        issues.append(f"length {words} words outside 60-320")
    subj = writer["subject"].strip()
    if not subj or len(subj) > 80:
        issues.append("subject empty or longer than 80 chars")
    if subj.lower() in {s.lower() for s in ctx["prior_subjects"]}:
        issues.append("subject repeats a previous email")
    return issues
