"""Fixtures for the web tests. Each test gets ledgerguard_test freshly loaded
with schema.sql and seed.sql, and a TestClient whose app connects to it with
the test login (LG_TEST_DB_*), never to ledgerguard."""
import os
from decimal import Decimal

# app.main builds an app at import time, which needs a secret key
os.environ.setdefault("LG_SECRET_KEY", "test-secret-key-for-the-web-tests-only")

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from tests.conftest import ROOT, SCHEMA, TEST_DB, connect, run_sql_file, server_config

SEED = ROOT / "db" / "seed.sql"


@pytest.fixture
def demo_db():
    run_sql_file(SCHEMA)
    run_sql_file(SEED)
    yield TEST_DB


@pytest.fixture
def root_conn(demo_db):
    """A direct connection for test set-up, such as disabling a user."""
    conn = connect()
    yield conn
    conn.close()


@pytest.fixture
def client(demo_db):
    cfg = server_config()
    settings = Settings(db_host=cfg["host"], db_port=cfg["port"], db_name=TEST_DB,
                        db_user=cfg["user"], db_password=cfg["password"],
                        secret_key="test-secret-key-for-the-web-tests-only",
                        max_transfer=Decimal("100000"))
    # follow_redirects=False so tests can check each 303 and where it points
    with TestClient(create_app(settings), follow_redirects=False) as c:
        yield c
