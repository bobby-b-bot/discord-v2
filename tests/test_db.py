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


class TestConnectKwargs:
    def test_password_passed_separately(self, monkeypatch):
        # Characters that would break a URL, or be read as escapes in one
        monkeypatch.setenv("DATABASE_PASSWORD", "p%zz@/:#$word")
        assert db._connect_kwargs()["password"] == "p%zz@/:#$word"

    @pytest.mark.parametrize("value", [None, ""])
    def test_unset_leaves_the_url_password(self, monkeypatch, value):
        if value is None:
            monkeypatch.delenv("DATABASE_PASSWORD", raising=False)
        else:
            monkeypatch.setenv("DATABASE_PASSWORD", value)   # Compose's unset ${VAR}
        assert "password" not in db._connect_kwargs()


def test_save_reply_rejects_unknown_source():
    # Checked before the DB is touched
    with pytest.raises(ValueError, match="source must be one of"):
        db.save_reply("1:1", chat_id=1, source="dm")
