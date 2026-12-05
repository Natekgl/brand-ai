"""Runtime configuration. Everything comes from environment variables; nothing secret lives in code."""
import os

# Each tenant connects with its OWN login role (tenant identity = session_user -> tenant mapping in the DB).
# Never point this at the Supabase service_role / postgres superuser.
DSN_TEMPLATE = os.environ.get(
    "BRAND_AI_DSN_TEMPLATE", "host=/tmp port=54329 dbname=brand_ai user={role}"
)
DEFAULT_ROLE = os.environ.get("BRAND_AI_ROLE", "brand_ai_demo")

PLANNER_MODEL = os.environ.get("BRAND_AI_PLANNER_MODEL", "claude-haiku-5-5")
WRITER_MODEL = os.environ.get("BRAND_AI_WRITER_MODEL", "claude-sonnet-5-5")
QA_MODEL = os.environ.get("BRAND_AI_QA_MODEL", "claude-haiku-5-5")

PLANNER_EFFORT = os.environ.get("BRAND_AI_PLANNER_EFFORT", "low")
WRITER_EFFORT = os.environ.get("BRAND_AI_WRITER_EFFORT", "medium")
QA_EFFORT = os.environ.get("BRAND_AI_QA_EFFORT", "low")

# USD per 1M tokens (Anthropic first-party list prices, cached 2026-11). Cache read = 0.1x input, 5-min write = 1.25x.
PRICES = {
    "claude-haiku-5-5": {"in": 0.10, "out": 0.50},
    "claude-sonnet-5-5": {"in": 2.00, "out": 10.00},
    "claude-sonnet-5": {"in": 2.00, "out": 10.00},
    "claude-opus-5-5": {"in": 4.00, "out": 20.00},
    "stub": {"in": 0.0, "out": 0.0},
}

ANTHROPIC_BASE_URL = os.environ.get("BRAND_AI_ANTHROPIC_BASE_URL", "https://api.anthropic.com")

UNSUBSCRIBE_PLACEHOLDER = "{{unsubscribe_link}}"
TRACKING_PLACEHOLDER = "{{tracking_token}}"
