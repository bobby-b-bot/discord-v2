"""Tests for the entry point: credential check, startup order, logging setup."""

import logging
from unittest.mock import MagicMock, call, patch

import pytest

from redditbot import __main__ as entry
from redditbot import config


@pytest.fixture
def creds(monkeypatch):
    for name in ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_USERNAME", "REDDIT_PASSWORD"):
        monkeypatch.setattr(config, name, "x")


@pytest.fixture
def parts():
    """Mock everything main() starts, recording the order of calls on one parent mock."""
    parent = MagicMock()
    with patch.object(entry, "setup_logging"), \
         patch.object(entry.db, "init", parent.db_init), \
         patch.object(entry.threading, "Thread", parent.Thread), \
         patch.object(entry.bot, "run", parent.bot_run):
        yield parent


class TestMain:
    def test_exits_when_credentials_missing(self, parts, monkeypatch, caplog):
        monkeypatch.setattr(config, "REDDIT_PASSWORD", "")
        with pytest.raises(SystemExit) as exc:
            entry.main()
        assert exc.value.code == 1
        assert "REDDIT_PASSWORD" in caplog.text
        parts.db_init.assert_not_called()
        parts.bot_run.assert_not_called()

    def test_exits_when_defaults_file_invalid(self, parts, creds, monkeypatch, tmp_path, caplog):
        bad = tmp_path / "defaults.json"
        bad.write_text('{"subreddits": []}', encoding="utf-8")
        monkeypatch.setenv("BOT_DEFAULTS_FILE", str(bad))
        with pytest.raises(SystemExit) as exc:
            entry.main()
        assert exc.value.code == 1
        assert str(bad) in caplog.text and "subreddits" in caplog.text
        parts.db_init.assert_not_called()
        parts.bot_run.assert_not_called()

    def test_startup_order(self, parts, creds):
        entry.main()
        names = [c[0] for c in parts.mock_calls]
        assert names == ["db_init", "Thread", "Thread().start", "bot_run"]

    def test_web_ui_runs_in_daemon_thread(self, parts, creds):
        entry.main()
        assert parts.Thread.call_args == call(target=entry.web_ui.start, name="WebUI", daemon=True)


class TestSetupLogging:
    def _handlers(self, basic_config):
        return basic_config.call_args.kwargs["handlers"]

    def test_stdout_only_by_default(self, monkeypatch):
        monkeypatch.setattr(config, "LOG_FILE", "")
        with patch.object(entry.logging, "basicConfig") as basic_config:
            entry.setup_logging()
        handlers = self._handlers(basic_config)
        assert len(handlers) == 1
        assert type(handlers[0]) is logging.StreamHandler

    def test_log_file_creates_directory(self, monkeypatch, tmp_path):
        log_file = tmp_path / "logs" / "nested" / "bot.log"
        monkeypatch.setattr(config, "LOG_FILE", str(log_file))
        with patch.object(entry.logging, "basicConfig") as basic_config:
            entry.setup_logging()
        file_handlers = [h for h in self._handlers(basic_config) if isinstance(h, logging.FileHandler)]
        try:
            assert len(file_handlers) == 1
            assert file_handlers[0].baseFilename == str(log_file)
            assert log_file.parent.is_dir()
        finally:
            for h in file_handlers:
                h.close()

    def test_timestamps_in_configured_timezone(self, monkeypatch):
        monkeypatch.setattr(config, "LOG_FILE", "")
        monkeypatch.setattr(config, "TIMEZONE", "America/Sao_Paulo")
        with patch.object(entry.logging, "basicConfig") as basic_config:
            entry.setup_logging()
        formatter = self._handlers(basic_config)[0].formatter
        # 2026-07-01 15:00:00.250 UTC is 12:00 in São Paulo (UTC-3)
        record = logging.LogRecord("redditbot", logging.INFO, __file__, 1, "hello", None, None)
        record.created, record.msecs = 1782918000.25, 250.0
        assert formatter.format(record) == \
            "2026-07-01 12:00:00,250 -0300  [INFO]  redditbot: hello"

    def test_timestamps_default_to_utc(self):
        formatter = entry.ZoneFormatter(entry.LOG_FORMAT, "UTC")
        record = logging.LogRecord("redditbot", logging.INFO, __file__, 1, "hi", None, None)
        record.created, record.msecs = 1782918000.25, 250.0
        assert formatter.formatTime(record) == "2026-07-01 15:00:00,250 +0000"

    def test_uses_configured_level(self, monkeypatch):
        monkeypatch.setattr(config, "LOG_FILE", "")
        monkeypatch.setattr(config, "LOG_LEVEL", "DEBUG")
        with patch.object(entry.logging, "basicConfig") as basic_config:
            entry.setup_logging()
        assert basic_config.call_args.kwargs["level"] == "DEBUG"
