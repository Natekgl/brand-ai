"""Command line entry points (n8n calls these via Execute Command, or you run them by hand).

  python -m brand_ai.cli seed                          # load sample knowledge + 50 synthetic contacts
  python -m brand_ai.cli import-notion [--offline] [--dry-run] [--keep-other]   # Notion KB -> verified knowledge
  python -m brand_ai.cli run-daily [--as-of ISO] [--live] [--limit N]
  python -m brand_ai.cli review list
  python -m brand_ai.cli review approve|reject DRAFT_ID --reviewer NAME [--note TEXT]
  python -m brand_ai.cli serve-review [--port 8765]    # local review page (127.0.0.1 only)
  python -m brand_ai.cli costs                         # spend per step / per draft so far

Tenant = the database login role (BRAND_AI_ROLE, default brand_ai_demo). No command here sends email
or writes to GoHighLevel.
"""
import argparse
import json
from datetime import datetime, timezone

from . import db, engine, review


def main(argv=None):
    ap = argparse.ArgumentParser(prog="brand_ai")
    ap.add_argument("--role", default=None, help="tenant login role (default from BRAND_AI_ROLE)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("seed")
    n = sub.add_parser("import-notion", help="import the Notion knowledge base (replaces other knowledge)")
    n.add_argument("--root", default=None, help="Notion root page id (default: $NOTION_KB_ROOT, else the demo KB)")
    n.add_argument("--offline", action="store_true", help="parse the saved snapshot instead of fetching")
    n.add_argument("--snapshot", default=None, help="snapshot file for --offline (default kb/snapshots/<root>.json)")
    n.add_argument("--dry-run", action="store_true", help="fetch + parse + save snapshot, write nothing to the DB")
    n.add_argument("--keep-other", action="store_true", help="do not retire sample / removed knowledge")
    r = sub.add_parser("run-daily")
    r.add_argument("--as-of", default=None)
    r.add_argument("--live", action="store_true", help="use the Claude API (needs ANTHROPIC_API_KEY)")
    r.add_argument("--limit", type=int, default=None)
    r.add_argument("--sample", action="store_true",
                   help="only the stratified test sample (1-2 contacts per persona, see seed.synthetic.TEST_SAMPLE)")
    r.add_argument("--max-usd", type=float, default=None,
                   help="hard cap on live Claude spend, counting all live spend already recorded for this tenant")
    rv = sub.add_parser("review")
    rv.add_argument("action", choices=["list", "approve", "reject"])
    rv.add_argument("draft_id", nargs="?")
    rv.add_argument("--reviewer")
    rv.add_argument("--note")
    s = sub.add_parser("serve-review")
    s.add_argument("--port", type=int, default=8765)
    sub.add_parser("costs")
    a = ap.parse_args(argv)
    if a.cmd == "run-daily" and a.live and a.max_usd is None:
        ap.error("--live needs --max-usd (a hard cap on Claude API spend)")
    if a.cmd == "import-notion":
        return _import_notion(a)
    conn = db.connect(a.role)

    if a.cmd == "seed":
        from seed import load
        env = (db.fetchone(conn, "select env from app.tenants") or {}).get("env")
        if env not in ("demo", "test"):
            ap.error(f"seed loads synthetic contacts and is only for demo/test tenants (this tenant: {env!r})")
        print(json.dumps(load.load_all(conn)))
    elif a.cmd == "run-daily":
        as_of = datetime.fromisoformat(a.as_of) if a.as_of else datetime.now(timezone.utc)
        if as_of.tzinfo is None:
            as_of = as_of.replace(tzinfo=timezone.utc)
        if a.live:
            from .llm import AnthropicLLM, BudgetLLM
            llm = AnthropicLLM()
            if a.max_usd is not None:
                before = float(db.fetchone(conn, "select coalesce(sum(cost_usd), 0) s from app.ai_decisions "
                                                 "where model <> 'stub'")["s"])
                llm = BudgetLLM(llm, a.max_usd, spent_before=before)
        else:
            from .llm import StubLLM
            llm = StubLLM()
        only = None
        if a.sample:
            from seed.synthetic import TEST_SAMPLE
            only = engine.sample_contacts(conn, TEST_SAMPLE)
        print(json.dumps(engine.run_daily(conn, as_of, llm, a.limit, only), default=str))
    elif a.cmd == "review":
        if a.action == "list":
            for d in review.pending(conn):
                print(f"{d['id']}  {d['slot_date']}  {d['email_type']:5}  qa={d['qa_status']:6}  "
                      f"{d['email']:28}  {d['subject']}")
        else:
            if not a.draft_id or not a.reviewer:
                ap.error("draft_id and --reviewer are required")
            print(review.decide(conn, a.draft_id, "approved" if a.action == "approve" else "rejected",
                                a.reviewer, a.note))
    elif a.cmd == "serve-review":
        from .review_server import serve
        serve(a.role, a.port)
    elif a.cmd == "costs":
        for row in db.fetchall(conn, """select step, model, count(*) calls, round(sum(cost_usd), 4) usd,
                                               sum((usage->>'input_tokens')::int) in_tok,
                                               sum((usage->>'output_tokens')::int) out_tok
                                          from app.ai_decisions group by 1, 2 order by 1"""):
            print(row)
        print(db.fetchone(conn, """select count(*) drafts, round((select coalesce(sum(cost_usd),0) from app.ai_decisions)
                                          / nullif(count(*), 0), 5) usd_per_draft from app.drafts"""))


def _import_notion(a):
    from . import notion_kb
    root = a.root or notion_kb.DEFAULT_ROOT
    if a.offline:
        snap = notion_kb.load_snapshot(a.snapshot or notion_kb.snapshot_path(root))
    else:
        snap = notion_kb.fetch(root)
        print(f"saved {notion_kb.save_snapshot(snap)}")
    parsed = notion_kb.parse(snap)
    if a.dry_run:
        print(json.dumps({k: parsed[k] for k in ("business", "offers", "kb", "testimonials")}, indent=2))
        print(parsed["voice_guide"])
        return
    print(json.dumps(notion_kb.load(db.connect(a.role), parsed, replace=not a.keep_other)))


if __name__ == "__main__":
    main()
