# Brand AI: Slice 1 (central decision engine, dry run)

An AI agent that writes every contact a personal email based on what they've opened, clicked, opted into
and bought, using only verified knowledge. **Slice 1 never sends email and never writes to GoHighLevel.**
Every draft waits for a named human reviewer.

## What's here
| Path | What it does |
|---|---|
| `db/migrations/001_schema.sql` | Schema: tenants, controls, contacts, memory (contact_state), events, offers, kb_items, disclaimers, runs, ai_decisions, drafts, sends, exposures, audit_log |
| `db/migrations/002_security.sql` | Row-level security (FORCE RLS on every table), least-privilege grants |
| `db/migrations/003_functions.sql` | Cadence rules, human review, duplicate-safe send state machine |
| `db/local_tenants.sql` | Local/test tenants and their login roles (demo: AI on, send OFF, CRM writes OFF) |
| `brand_ai/` | Engine: ingest → state (memory) → eligibility → retrieval → planner → writer → QA → draft |
| `prompts/` | Planner, writer and QA prompts |
| `brand_ai/notion_kb.py` | Notion knowledge base import: fetch → `kb/notion_snapshot.json` → parse → offers, content, voice guide |
| `kb/notion_snapshot.json` | Latest Notion KB snapshot (Growth Academy demo), reviewable in git, used by tests |
| `seed/` | Sample verified knowledge (placeholder business) + 50 synthetic contacts in 8 personas |
| `tests/` | 72 acceptance and unit tests |
| `n8n/slice1_daily_drafts.json` | Schedule → run engine → summary (import into n8n) |

## Safety design
- **Tenant identity is trusted:** it comes from the database login role (`session_user` → tenant mapping that only
  the migration owner can change). Session settings and JWT-looking values are ignored. No app role has BYPASSRLS.
  Never connect the engine or n8n with Supabase's `service_role` key.
- **Four separate controls:** `ai_enabled`, `send_enabled`, `crm_write_enabled`, `emergency_stop` (overrides all).
  The app role can only *read* them. Drafting works while sending and CRM writes are off.
- **No auto-approval:** the app role has no privilege on the approval columns. The only path is `app.review_draft()`
  with a named reviewer. Edits can't strip disclaimers or the unsubscribe line.
- **Short transactions:** reads, then the Claude/provider call with no transaction open, then one short write
  transaction. This is tested by checking `pg_stat_activity` during a provider call.
- **Duplicate-safe sending:** `reserve_send` → provider → `record_send_result`. Timeouts become `unknown` and are
  only resolved by reconciliation (tracking token lookup), never by blind retry.
- **Exposures** (content a person actually received) are written only when a send is confirmed.
- **Disclaimers are appended by code** from the claims the writer declares. QA blocks unlisted figures, invented prices,
  unknown links, banned pressure phrases and repeated subjects.

## Run locally
```bash
scripts/local_pg.sh                                   # throwaway Postgres on /tmp:54329
PGHOST=/tmp PGPORT=54329 db/bootstrap_local.sh        # fresh schema + tenants
pip install -r requirements.txt
python3 -m brand_ai.cli seed                          # sample knowledge + 50 synthetic contacts (demo tenant)
python3 -m brand_ai.cli import-notion                 # Notion KB replaces the sample knowledge (--offline, --dry-run, --keep-other)
python3 -m brand_ai.cli run-daily --as-of 2026-11-30T09:00:00+00:00          # offline stub writer
ANTHROPIC_API_KEY=... python3 -m brand_ai.cli run-daily --live --limit 10     # real Claude (Haiku 5.5 plans, Sonnet 5.5 writes)
python3 -m brand_ai.cli serve-review                  # http://127.0.0.1:8765
python3 -m brand_ai.cli costs
python3 -m pytest tests -q
```

## Known limits of Slice 1
- Retrieval uses Postgres full-text search + interest tags. pgvector embeddings are not built yet.
- The Notion KB has no product or resource URLs, so imported offers and content have no links and the voice guide
  tells the writer to name the item and use its call-to-action wording instead. It lists no verified testimonials, so
  none are imported. It states no offer prerequisites, so imported offers have no eligibility rules beyond "not already owned".
- The synthetic contacts' interests and events still use the sample topics (ads, lead_gen, ...), so with Notion
  knowledge loaded they match content poorly. Real GHL events will carry real topics.
- The GHL webhook payload shape in `ghl_parser.py` is an assumption until checked against real webhooks.
- The live Claude path (`--live`) is written but has **not** been run yet (no API key in this environment).
- The QA claim rule is deliberately conservative (any % or $ figure must be declared as a claim).
- The reviewer name is typed in by the reviewer. Real reviewer login comes with the hosted review UI.
