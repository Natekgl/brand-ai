"""The live isolation check (scripts/verify_isolation.py) passes against the local database, and the app refuses
admin logins."""
import importlib.util

import pytest

from brand_ai import db, engine
from brand_ai.llm import StubLLM
from conftest import ROLE_A, ROLE_B, ROLE_UNMAPPED, ROOT
from seed.synthetic import ANCHOR

spec = importlib.util.spec_from_file_location("verify_isolation", ROOT / "scripts" / "verify_isolation.py")
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)


def test_live_isolation_check_passes_locally(seeded_a):
    engine.run_daily(seeded_a, ANCHOR, StubLLM())
    rep = verify.run(ROLE_A, ROLE_B, ROLE_UNMAPPED)
    failed = [r for r in rep.results if not r["passed"]]
    assert not failed, failed
    assert len(rep.results) >= 30
    # running it twice is fine (canary is upserted) and it leaves tenant A unchanged
    before = db.fetchone(seeded_a, "select count(*) n from app.events")["n"]
    assert verify.run(ROLE_A, ROLE_B).passed
    assert db.fetchone(seeded_a, "select count(*) n from app.events")["n"] == before


@pytest.mark.parametrize("role", ["postgres", "service_role", "supabase_admin", "postgres.abcdefgh"])
def test_app_refuses_admin_logins(role):
    with pytest.raises(db.UnsafeConnection):
        db.connect(role)
