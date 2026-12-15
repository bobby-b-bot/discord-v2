"""
Shared pytest fixtures.

DB-backed fixtures use a real Postgres via DATABASE_URL (set in CI by the
Postgres service in .github/workflows/ci.yml, or locally via .env) and are
skipped when it isn't set, or fail when REQUIRE_DB is set. Everything else
runs without a database.
"""

import json
import os

import pytest
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool, PoolTimeout

from redditbot import db as redditbot_db

# ─────────────────────────────────────────────
#  Defaults file
# ─────────────────────────────────────────────
# Tests use this neutral file instead of the packaged defaults.json, so a bot
# built on the template can change its defaults.json without breaking tests.
# test_defaults.py checks the packaged file itself.
TEST_DEFAULTS = {
    "subreddits":    ["test"],
    "trigger_words": ["help me", "anyone know", "how do I", "confused about"],
    "responses":     ["Test response one", "Test response two"],
    "blocked_users": [],
}


@pytest.fixture(scope="session")
def _test_defaults_file(tmp_path_factory):
    file = tmp_path_factory.mktemp("defaults") / "defaults.json"
    file.write_text(json.dumps(TEST_DEFAULTS), encoding="utf-8")
    return file


@pytest.fixture(autouse=True)
def neutral_defaults(_test_defaults_file, monkeypatch):
    monkeypatch.setenv("BOT_DEFAULTS_FILE", str(_test_defaults_file))


# ─────────────────────────────────────────────
#  Database fixtures
# ─────────────────────────────────────────────
@pytest.fixture(scope="session")
def db_pool():
    """
    Session-wide connection pool. Skips if DATABASE_URL is not set,
    unless REQUIRE_DB is set (as in CI), in which case it fails instead.
    """
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        if os.environ.get("REQUIRE_DB"):
            pytest.fail("REQUIRE_DB is set but DATABASE_URL is not — DB tests cannot run")
        pytest.skip("DATABASE_URL not set — skipping DB tests")

    pool = ConnectionPool(dsn, min_size=1, max_size=3, kwargs={"row_factory": dict_row}, open=True)
    try:
        pool.wait(timeout=5)  # fail fast instead of a 30 s timeout in every DB test
    except PoolTimeout:
        pool.close()
        pytest.fail(
            "DATABASE_URL is set but Postgres is not reachable — is the test database "
            "running? (e.g. `docker start reddit-bot-test`)"
        )
    yield pool
    pool.close()


def _reset_tables(pool) -> None:
    with pool.connection() as conn:
        conn.execute(redditbot_db._DDL)
        conn.execute("TRUNCATE TABLE replied_comments, bot_config")


@pytest.fixture
def patched_db_pool(db_pool, monkeypatch):
    """Point redditbot.db at the test pool (no db.init()), with empty tables."""
    monkeypatch.setattr(redditbot_db, "_pool", db_pool)
    _reset_tables(db_pool)
    yield db_pool


@pytest.fixture
def db_conn(patched_db_pool):
    """A raw connection for inserting fixture rows directly."""
    with patched_db_pool.connection() as conn:
        yield conn


# ─────────────────────────────────────────────
#  Web UI fixtures
# ─────────────────────────────────────────────
@pytest.fixture
def flask_app(monkeypatch):
    """The Flask app in test mode, with auth disabled unless a test enables it."""
    from redditbot import web_ui
    monkeypatch.setattr(web_ui, "_UI_USERNAME", "admin")
    monkeypatch.setattr(web_ui, "_UI_PASSWORD", "")
    web_ui.app.config["TESTING"] = True
    web_ui.app.config.pop("BRANDING", None)  # re-read BRAND_* per test
    yield web_ui.app
    web_ui.app.config.pop("BRANDING", None)


@pytest.fixture
def app_client(flask_app):
    """Flask test client with no database behind it."""
    with flask_app.test_client() as c:
        yield c


@pytest.fixture
def client(flask_app, patched_db_pool):
    """Flask test client backed by the (clean) test database."""
    with flask_app.test_client() as c:
        yield c
