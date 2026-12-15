"""Tests for database helper logic that need no real DB."""

import pytest

from discordbot import db


class TestPoolGuard:
    @pytest.mark.parametrize("fn", [db.load_bot_data, db.ping, lambda: db.has_replied("1:1")])
    def test_raises_when_pool_not_init(self, fn, monkeypatch):
        monkeypatch.setattr(db, "_pool", None)
        with pytest.raises(RuntimeError, match="not initialised"):
            fn()


class TestInit:
    def test_requires_database_url(self, monkeypatch):
        monkeypatch.delenv("DATABASE_URL", raising=False)
        with pytest.raises(RuntimeError, match="DATABASE_URL"):
            db.init()


def test_save_reply_rejects_unknown_source():
    # Checked before the DB is touched
    with pytest.raises(ValueError, match="source must be one of"):
        db.save_reply("1:1", chat_id=1, source="dm")
