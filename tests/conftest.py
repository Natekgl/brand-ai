import os
import subprocess
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

TEST_DB = "brand_ai_test"
os.environ["BRAND_AI_DSN_TEMPLATE"] = f"host=/tmp port=54329 dbname={TEST_DB} user={{role}}"
ROOT = Path(__file__).resolve().parent.parent

TENANT_A = "00000000-0000-0000-0000-00000000a001"
TENANT_B = "00000000-0000-0000-0000-00000000b001"
ROLE_A, ROLE_B, ROLE_UNMAPPED = "brand_ai_test_a", "brand_ai_test_b", "brand_ai_unmapped"

from brand_ai import db  # noqa: E402  (after env is set)


def bootstrap():
    env = {**os.environ, "PGHOST": "/tmp", "PGPORT": "54329"}
    subprocess.run([str(ROOT / "db/bootstrap_local.sh"), TEST_DB], env=env, check=True, capture_output=True)


@pytest.fixture
def fresh():
    bootstrap()
    conns = []
    yield conns
    for c in conns:
        c.close()


@pytest.fixture
def su(fresh):
    c = psycopg.connect(f"host=/tmp port=54329 dbname={TEST_DB} user=postgres", autocommit=True, row_factory=dict_row)
    fresh.append(c)
    return c


@pytest.fixture
def conn_a(fresh):
    c = db.connect(ROLE_A)
    fresh.append(c)
    return c


@pytest.fixture
def conn_b(fresh):
    c = db.connect(ROLE_B)
    fresh.append(c)
    return c


@pytest.fixture
def seeded_a(conn_a):
    from seed import load
    load.load_all(conn_a)
    return conn_a


def set_controls(su, tenant, **kw):
    sets = ", ".join(f"{k} = %({k})s" for k in kw)
    with su.cursor() as cur:
        cur.execute(f"update app.controls set {sets}, updated_by='test' where tenant_id = %(t)s", {**kw, "t": tenant})
