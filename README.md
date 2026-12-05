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
| `db/migrations/004_tenant_scoped_fks.sql` | Every cross-table reference includes `tenant_id` (no cross-tenant references) |
| `db/supabase/` | Admin-only setup for Supabase: group roles, tenants, restricted tenant logins (passwords entered by the admin, never in git) |
| `db/local_tenants.sql` | Local/test tenants and their login roles (demo: AI on, send OFF, CRM writes OFF) |
| `brand_ai/` | Engine: ingest → state (memory) → eligibility → retrieval → planner → writer → QA → draft |
| `prompts/` | Planner, writer and QA prompts |
| `brand_ai/notion_kb.py` | Notion knowledge base import: fetch → snapshot (`kb/snapshots/`, git-ignored) → parse → offers, content, voice guide |
| `tests/fixtures/notion_demo_snapshot.json` | The only committed KB snapshot: the fictional Growth Academy demo KB |
| `seed/` | Demo knowledge (from the demo snapshot) + 50 synthetic Growth Academy contacts in 12 personas |
| `scripts/verify_isolation.py` | Tenant-isolation check for a real database, using only tenant logins (35 checks incl. negative tests) |
| `scripts/supabase_validation.sh` | Isolation check → seed → Notion import → capped live Claude run → review report |
| `scripts/draft_report.py` | Review report of representative drafts: profile, history, stage, reasoning, KB used, CTA rationale |
| `scripts/check_no_client_kb.py` | Blocks commits of client KB snapshots, live-run reports and credentials (pre-commit hook + CI) |
| `tests/` | 88 acceptance and unit tests |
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
git config core.hooksPath .githooks                  # once per clone: block client KB content and secrets
python3 -m brand_ai.cli seed                          # demo KB + 50 synthetic contacts (demo/test tenants only)
python3 -m brand_ai.cli import-notion                 # Notion KB replaces the sample knowledge (--offline, --dry-run, --keep-other)
python3 -m brand_ai.cli run-daily --as-of 2026-11-30T09:00:00+00:00          # offline stub writer
python3 -m brand_ai.cli run-daily --live --sample --max-usd 2   # real Claude, stratified sample, hard spend cap
python3 -m brand_ai.cli serve-review                  # http://127.0.0.1:8765
python3 -m brand_ai.cli costs
python3 -m pytest tests -q
```

## Confidential data
Client knowledge-base snapshots go to `kb/snapshots/` and live-run reports to `reports/`; both are git-ignored.
`scripts/check_no_client_kb.py` runs as a pre-commit hook (`git config core.hooksPath .githooks`) and in CI. It fails
on any tracked file under `kb/` or `reports/`, on any Notion snapshot that is not the approved demo fixture
(`tests/fixtures/`, `"demo_fixture": true`, allow-listed root id), and on anything that looks like an API key, JWT or
database password.

## Supabase
1. As project admin, in the SQL editor: `db/supabase/00_before_migrations.sql`, then `db/migrations/001` to `004`, then
   `db/supabase/10_tenants.sql` with the three passwords typed into the editor (not saved to git).
2. Everything else connects as a tenant login: `BRAND_AI_DSN_TEMPLATE="host=<pooler-host> port=5432 dbname=postgres
   user={role}.<project-ref> sslmode=require"` and the password in `BRAND_AI_PW_<ROLE>`. `brand_ai.db.connect` refuses
   `postgres`, `service_role` and any login that is a superuser or bypasses RLS.
3. `scripts/supabase_validation.sh all` runs the isolation check, seeds the demo tenant, imports Notion, drafts with
   live Claude for a stratified sample over a simulated week (cumulative cap `$BRAND_AI_TEST_BUDGET_USD`, default $2) and
   writes the review report.

## Known limits of Slice 1
- Retrieval uses Postgres full-text search + interest tags. pgvector embeddings are not built yet.
- The Notion KB has no product or resource URLs, so imported offers and content have no links and the voice guide
  tells the writer to name the item and use its call-to-action wording instead. It lists no verified testimonials, so
  none are imported. It states no offer prerequisites, so imported offers have no eligibility rules beyond "not already owned".
- The Growth Academy KB has 3 resources. At 3 emails a week an active contact runs out of unsent content in about a
  week (contacts who own both products after 2 emails). Ongoing nurture needs more content in Notion.
- The KB has no approved disclaimer text, so none is loaded: any email that makes an income, result or testimonial
  claim fails QA instead of going out with invented legal copy.
- Objections arrive as tagged inbound replies (`objection_price`, `question_payment_plan`, ...). How real GHL replies get
  tagged (GHL tags or a classifier) is still to be decided.
- The GHL webhook payload shape in `ghl_parser.py` is an assumption until checked against real webhooks.
- The live Claude path (`--live`) is written but has **not** been run yet (no API key in this environment).
- The QA claim rule is deliberately conservative (any % or $ figure must be declared as a claim).
- The reviewer name is typed in by the reviewer. Real reviewer login comes with the hosted review UI.
