"""Tests for database helper logic that need no real DB."""

import pytest

from redditbot import db


class TestPoolGuard:
    @pytest.mark.parametrize("fn", [db.load_bot_data, db.ping, db.load_replied_ids])
    def test_raises_when_pool_not_init(self, fn, monkeypatch):
        monkeypatch.setattr(db, "_pool", None)
        with pytest.raises(RuntimeError, match="not initialised"):
            fn()


class TestInit:
    def test_requires_database_url(self, monkeypatch):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        with pytest.raises(RuntimeError, match="DATABASE_URL"):
            db.init()

