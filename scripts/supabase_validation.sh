#!/usr/bin/env bash
# End-to-end validation against the real Supabase project, using ONLY restricted tenant logins.
# Never sends email, never touches GoHighLevel. Live Claude spend is hard-capped (default $2, cumulative).
#
# Needs (environment variables, never committed):
#   BRAND_AI_DSN_TEMPLATE   e.g. host=aws-0-<region>.pooler.supabase.com port=5432 dbname=postgres user={role}.<project-ref> sslmode=require
#   BRAND_AI_PW_BRAND_AI_GROWTH_DEMO, BRAND_AI_PW_BRAND_AI_ISOLATION_PROBE, BRAND_AI_PW_BRAND_AI_UNMAPPED_PROBE
#   ANTHROPIC_API_KEY       (only for step 4)
# Usage: scripts/supabase_validation.sh [isolation|import|seed|live|report|all]
set -euo pipefail
cd "$(dirname "$0")/.."
export BRAND_AI_ROLE=brand_ai_growth_demo
BUDGET=${BRAND_AI_TEST_BUDGET_USD:-2}
step=${1:-all}
mkdir -p reports

if [[ $step == isolation || $step == all ]]; then
  echo "== 1. tenant isolation (negative tests, all writes rolled back)"
  BRAND_AI_ROLE_A=brand_ai_growth_demo BRAND_AI_ROLE_B=brand_ai_isolation_probe \
  BRAND_AI_ROLE_UNMAPPED=brand_ai_unmapped_probe python3 scripts/verify_isolation.py --json reports/isolation.json
fi
if [[ $step == seed || $step == all ]]; then
  echo "== 2. demo knowledge (from the committed demo snapshot) + 50 synthetic Growth Academy contacts"
  python3 -m brand_ai.cli seed
fi
if [[ $step == import || $step == all ]]; then
  echo "== 3. live Notion import (snapshot saved to kb/snapshots/, git-ignored)"
  python3 -m brand_ai.cli import-notion
fi
if [[ $step == live || $step == all ]]; then
  echo "== 4. live Claude drafting: stratified sample, simulated week, cap \$${BUDGET} total"
  for d in 2026-11-30 2026-12-01 2026-12-02 2026-12-03 2026-12-04 2026-12-05; do
    python3 -m brand_ai.cli run-daily --live --sample --max-usd "$BUDGET" --as-of "${d}T09:00:00+00:00" | tee -a reports/live_runs.jsonl
    if tail -1 reports/live_runs.jsonl | grep -q stopped_by_budget; then echo "budget reached, stopping"; break; fi
  done
  python3 -m brand_ai.cli costs
fi
if [[ $step == report || $step == all ]]; then
  echo "== 5. review report of 10 representative live drafts"
  python3 scripts/draft_report.py --live-only --n 10 --out reports/live_drafts
fi
