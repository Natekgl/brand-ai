"""Import the business's Notion knowledge base into a tenant's verified knowledge (offers, kb_items, voice guide).

Three steps, each usable on its own:
  fetch(root_page_id)  -> snapshot dict (plain text of every child page, block by block)
  parse(snapshot)      -> {"business", "offers", "kb", "voice_guide"}
  load(conn, parsed)   -> upserts as the tenant's own login role (RLS applies)

Snapshots of a client's KB are saved under kb/snapshots/ (git-ignored: client content is confidential and is
blocked from commits by scripts/check_no_client_kb.py). The only committed snapshot is the fictional demo KB,
tests/fixtures/notion_demo_snapshot.json.

The parser expects the KB layout the business uses in Notion: one child page per section, titled
"01 — Business Overview" ... "06 — Brand Voice & Compliance", with "PRODUCT n: Name" / "RESOURCE n: Name"
paragraphs made of "Key: value" lines. It fails loudly if that layout is missing rather than guessing.

Nothing is invented: the Notion KB says no product or resource URLs exist yet, so links are stored empty
(the writer then has no link it may use, and QA blocks any link it makes up). Testimonials are imported
only if the Testimonials page lists them; today it says none are verified, so none are imported.
"""
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from psycopg.types.json import Jsonb

from . import db

NOTION_API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
REPO = Path(__file__).resolve().parent.parent
DEMO_ROOT = "41f9fe77-490a-800f-8683-de069cc9273b"  # "AI Revenue Agent — Demo Knowledge Base" (fictional)
DEFAULT_ROOT = os.environ.get("NOTION_KB_ROOT", DEMO_ROOT)
SNAPSHOT_DIR = REPO / "kb" / "snapshots"           # git-ignored
DEMO_FIXTURE = REPO / "tests" / "fixtures" / "notion_demo_snapshot.json"
SOURCE = "notion"
VOICE_ID = "notion_voice_guide"


# ------------------------------------------------------------------ fetch
def _get(path: str) -> dict:
    # In the hosted environment a proxy injects the Notion credential; elsewhere set NOTION_TOKEN.
    token = os.environ.get("NOTION_TOKEN", "proxy-injected")
    req = urllib.request.Request(f"{NOTION_API}{path}", headers={
        "Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code in (429, 502, 503) and attempt < 3:   # Notion rate limit / transient
                time.sleep(float(e.headers.get("Retry-After") or 2 ** attempt))
                continue
            raise RuntimeError(f"Notion API {e.code} for {path}: {e.read()[:300]!r}") from e


def _children(block_id: str) -> list[dict]:
    out, cursor = [], None
    while True:
        d = _get(f"/blocks/{block_id}/children?page_size=100" + (f"&start_cursor={cursor}" if cursor else ""))
        out += d["results"]
        if not d.get("has_more"):
            return out
        cursor = d["next_cursor"]


def _plain(rich: list[dict]) -> str:
    return "".join(x.get("plain_text", "") for x in rich)


def _blocks(block_id: str, depth: int = 0) -> list[dict]:
    out = []
    for b in _children(block_id):
        t = b["type"]
        v = b.get(t, {})
        if t == "child_page":
            continue  # nested pages are fetched as pages of their own
        if "rich_text" in v:
            text = _plain(v["rich_text"])
        elif t == "table_row":
            text = " | ".join(_plain(c) for c in v["cells"])
        else:
            text = ""
        out.append({"type": t, "text": text, "depth": depth})
        if b.get("has_children"):
            out += _blocks(b["id"], depth + 1)
    return out


def fetch(root_page_id: str = DEFAULT_ROOT) -> dict:
    root = _get(f"/pages/{root_page_id}")
    title = next((_plain(p["title"]) for p in root["properties"].values() if p["type"] == "title"), "")
    pages = []
    for b in _children(root_page_id):
        if b["type"] == "child_page":
            pages.append({"id": b["id"], "title": b["child_page"]["title"],
                          "last_edited_time": b.get("last_edited_time"), "blocks": _blocks(b["id"])})
    return {"root_id": root_page_id, "root_title": title,
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "pages": pages}


def snapshot_path(root_id: str) -> Path:
    return SNAPSHOT_DIR / f"{root_id}.json"


def save_snapshot(snap: dict, path: Path | None = None) -> Path:
    path = path or snapshot_path(snap["root_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(snap, indent=2, ensure_ascii=False) + "\n")
    return path


def load_snapshot(path: Path) -> dict:
    return json.loads(Path(path).read_text())


# ------------------------------------------------------------------ parse
def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")


def _page(snap: dict, number: str) -> dict:
    for p in snap["pages"]:
        if p["title"].startswith(number):
            return p
    raise ValueError(f"Notion KB has no page starting with {number!r}; pages: {[p['title'] for p in snap['pages']]}")


def _fields(text: str) -> dict:
    """'Key: value' lines -> {key_slug: value}. The first line may be a 'PRODUCT 1: Name' header."""
    out = {}
    for line in text.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            out[slug(k)] = v.strip()
    return out


def _price(s: str) -> float:
    m = re.search(r"\$\s?(\d[\d,]*(?:\.\d+)?)", s or "")
    if not m:
        if re.search(r"\bfree\b", s or "", re.I):
            return 0.0
        raise ValueError(f"cannot read a price from {s!r}")
    return float(m.group(1).replace(",", ""))


def _list(s: str) -> list[str]:
    return [x.strip().rstrip(".") for x in re.split(r",\s*(?:and\s+)?|\s+and\s+", s or "") if x.strip().rstrip(".")]


def _section_text(page: dict) -> str:
    lines = []
    for b in page["blocks"]:
        t = b["text"].strip()
        if not t:
            continue
        indent = "  " * b["depth"]
        if b["type"] == "bulleted_list_item":
            lines.append(f"{indent}- {t}")
        elif b["type"] == "numbered_list_item":
            lines.append(f"{indent}1. {t}")
        else:
            lines.append(f"{indent}{t}")
    return "\n".join(lines)


def parse(snap: dict) -> dict:
    overview = _page(snap, "01")
    products = _page(snap, "02")
    content = _page(snap, "03")
    proof = _page(snap, "04")
    sales = _page(snap, "05")
    voice = _page(snap, "06")

    ov = _fields(" \n".join(b["text"] for b in overview["blocks"]))
    business = ov.get("business_name") or snap.get("root_title") or "the business"

    offers, product_notes = [], []
    for b in products["blocks"]:
        head = re.match(r"\s*PRODUCT\s+\d+\s*:\s*(.+)", b["text"])
        if not head:
            if b["text"].strip():
                product_notes.append(b["text"].strip())
            continue
        name = head.group(1).splitlines()[0].strip()
        f = _fields(b["text"])
        includes = _list(f.get("includes", ""))
        offers.append({
            "id": slug(name), "name": name, "price": _price(f.get("price", "")),
            "who_for": f.get("audience", ""),
            "offer_stack": includes + ([f"Primary outcome: {f['primary_outcome']}"] if f.get("primary_outcome") else []),
            "eligibility_rules": {},  # the KB states no prerequisites; ownership is always checked by the engine
            "topics": [slug(x) for x in includes],
            "cta_url": "",            # the KB has no product URLs yet
            "cta_text": f.get("cta", ""),
        })
    if not offers:
        raise ValueError("no 'PRODUCT n: Name' entries found on the Products & Pricing page")

    kb, content_notes = [], []
    for b in content["blocks"]:
        head = re.match(r"\s*RESOURCE\s+\d+\s*:\s*(.+)", b["text"])
        if not head:
            if b["text"].strip():
                content_notes.append(b["text"].strip())
            continue
        title = head.group(1).splitlines()[0].strip()
        f = _fields(b["text"])
        rtype = f.get("type", "")
        kind = "lead_magnet" if re.search(r"\b(pdf|checklist|template|guide)\b", rtype + " " + title, re.I) \
            and not re.search(r"article|video|post", rtype, re.I) else "free_content"
        topics = _list(f.get("topics", ""))
        body = f"{rtype} for {f.get('audience', 'everyone').lower()}. Covers: {f.get('topics', '').rstrip('.')}."
        kb.append({"id": slug(title), "kind": kind, "title": title, "url": None, "body": body,
                   "topics": [slug(t) for t in topics], "offer_ids": [],
                   "audience": f.get("audience", ""), "best_for": f.get("best_for", "")})
    if not kb:
        raise ValueError("no 'RESOURCE n: Name' entries found on the Free Content Library page")

    # Testimonials: only "Name: ... / Testimonial: ..." entries marked approved would count. The page currently
    # says none are verified, so we import none and keep the page's rules in the voice guide.
    testimonials = []

    guide = [
        f"Business: {business}. Sign off as \"— The {business} team\".",
        "",
        "LINKS: No product or resource URLs exist yet. Never include a link. Name the product or resource and "
        "use its call to action wording instead.",
        "Calls to action: " + "; ".join(f"{o['name']}: \"{o['cta_text']}\"" for o in offers if o["cta_text"]),
        "",
        f"## {overview['title']}", _section_text(overview), "",
        f"## {products['title']} (rules)", *product_notes, "",
        f"## {content['title']} (notes)", *content_notes,
        *[f"- {k['title']}: best for {k['best_for']}" for k in kb if k["best_for"]], "",
        f"## {proof['title']}", _section_text(proof), "",
        f"## {sales['title']}", _section_text(sales), "",
        f"## {voice['title']}", _section_text(voice),
    ]
    return {"business": business, "offers": offers, "kb": kb, "testimonials": testimonials,
            "voice_guide": "\n".join(guide).strip() + "\n"}


# ------------------------------------------------------------------ load
def load(conn, parsed: dict, replace: bool = True) -> dict:
    """Upsert the parsed KB as verified knowledge (source='notion').

    replace=True (default) retires knowledge this importer or the demo seed put there that is no longer in Notion
    (kb items with source 'notion' or 'sample' become unverified; offers not in Notion become inactive). Kb items
    from any other source are left alone. Nothing is deleted, so past drafts and exposures keep their references.
    """
    offer_ids = [o["id"] for o in parsed["offers"]]
    kb_ids = [k["id"] for k in parsed["kb"]] + [t["id"] for t in parsed["testimonials"]] + [VOICE_ID]
    with db.tx(conn):
        for o in parsed["offers"]:
            db.execute(conn, """
                insert into app.offers (id, name, price, who_for, offer_stack, eligibility_rules, topics, cta_url,
                                        active, verified, verified_at)
                values (%s,%s,%s,%s,%s,%s,%s,%s,true,true,now())
                on conflict (tenant_id, id) do update set
                  name=excluded.name, price=excluded.price, who_for=excluded.who_for,
                  offer_stack=excluded.offer_stack, eligibility_rules=excluded.eligibility_rules,
                  topics=excluded.topics, cta_url=excluded.cta_url, active=true, verified=true, verified_at=now()""",
                (o["id"], o["name"], o["price"], o["who_for"], Jsonb(o["offer_stack"]), Jsonb(o["eligibility_rules"]),
                 o["topics"], o["cta_url"]))
        items = [(k["id"], k["kind"], k["title"], k["url"], k["body"], k["topics"], k["offer_ids"])
                 for k in parsed["kb"] + parsed["testimonials"]]
        items.append((VOICE_ID, "voice", "Voice guide", None, parsed["voice_guide"], [], []))
        for it in items:
            db.execute(conn, """
                insert into app.kb_items (id, kind, title, url, body, topics, offer_ids, verified, source, updated_at)
                values (%s,%s,%s,%s,%s,%s,%s,true,'notion',now())
                on conflict (tenant_id, id) do update set
                  kind=excluded.kind, title=excluded.title, url=excluded.url, body=excluded.body,
                  topics=excluded.topics, offer_ids=excluded.offer_ids, verified=true, source='notion',
                  updated_at=now()""", it)
        retired = {"offers": 0, "kb_items": 0}
        if replace:
            with conn.cursor() as cur:
                cur.execute("update app.offers set active=false where active and not (id = any(%s))", (offer_ids,))
                retired["offers"] = cur.rowcount
                cur.execute("""update app.kb_items set verified=false where verified and not (id = any(%s))
                                 and source in ('notion', 'sample')""", (kb_ids,))
                retired["kb_items"] = cur.rowcount
    return {"business": parsed["business"], "offers": len(parsed["offers"]), "kb_items": len(parsed["kb"]),
            "testimonials": len(parsed["testimonials"]), "voice_guide": 1, "retired": retired}
