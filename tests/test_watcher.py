"""Tests for BotDataWatcher hot-reload (DB mocked)."""

from unittest.mock import patch

import pytest

from discordbot import config
from discordbot.watcher import BotDataWatcher

DATA = (["help me"], ["Sure!"], ["SpamBot", "123456"])


@pytest.fixture
def fake_db(monkeypatch):
    monkeypatch.setattr(config, "DB_POLL_INTERVAL", 0)
    with patch("discordbot.watcher.db", autospec=True) as mock_db:
        mock_db.load_bot_data.return_value = DATA
        mock_db.get_config_updated_at.return_value = {"responses": 1.0}
        yield mock_db


def test_loads_on_init(fake_db):
    w = BotDataWatcher()
    assert w.trigger_words == ["help me"]
    assert w.responses == ["Sure!"]


def test_blocked_users_case_insensitive(fake_db):
    w = BotDataWatcher()
    assert w.is_blocked("spambot")
    assert w.is_blocked("SPAMBOT")
    assert not w.is_blocked("alice")


def test_blocked_by_username_or_id(fake_db):
    w = BotDataWatcher()
    assert w.is_blocked(None, "123456")       # no username, blocked ID
    assert w.is_blocked("alice", "123456")    # either one is enough
    assert not w.is_blocked(None, "999")
    assert not w.is_blocked(None, None)


def test_no_reload_when_unchanged(fake_db):
    w = BotDataWatcher()
    assert w.check_reload() is False
    assert fake_db.load_bot_data.call_count == 1


def test_reloads_when_timestamps_change(fake_db):
    w = BotDataWatcher()
    fake_db.get_config_updated_at.return_value = {"responses": 2.0}
    fake_db.load_bot_data.return_value = (["hello"], *DATA[1:])
    assert w.check_reload() is True
    assert w.trigger_words == ["hello"]


def test_respects_poll_interval(fake_db, monkeypatch):
    monkeypatch.setattr(config, "DB_POLL_INTERVAL", 3600)
    w = BotDataWatcher()
    fake_db.get_config_updated_at.return_value = {"responses": 2.0}
    assert w.check_reload() is False


def test_poll_failure_keeps_config(fake_db):
    w = BotDataWatcher()
    fake_db.get_config_updated_at.side_effect = Exception("DB down")
    assert w.check_reload() is False
    assert w.responses == ["Sure!"]


def test_reload_failure_keeps_config(fake_db):
    w = BotDataWatcher()
    fake_db.get_config_updated_at.return_value = {"responses": 2.0}
    fake_db.load_bot_data.side_effect = ValueError("bad config")
    assert w.check_reload() is False
    assert w.responses == ["Sure!"]


def test_initial_load_failure_raises(fake_db):
    fake_db.load_bot_data.side_effect = ValueError("bad config")
    with pytest.raises(ValueError):
        BotDataWatcher()
