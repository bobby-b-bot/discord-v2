"""
redditbot.__main__
──────────────────
Package entry point. Invoked by:
  python -m redditbot
  reddit-bot          (if installed via pip / pyproject.toml scripts)
  python main.py      (repo root convenience wrapper)

Bot runs in the main thread; Web UI runs in a background daemon thread.
"""

import logging
import sys
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from redditbot import bot, config, db, defaults, web_ui

log = logging.getLogger("redditbot")


class ZoneFormatter(logging.Formatter):
    """Timestamps in a chosen timezone, with its UTC offset: 2026-01-31 09:15:02,481 -0300."""

    def __init__(self, fmt: str, tz: str) -> None:
        super().__init__(fmt)
        self.tz = ZoneInfo(tz)

    def formatTime(self, record: logging.LogRecord, datefmt: str | None = None) -> str:
        moment = datetime.fromtimestamp(record.created, self.tz)
        return f"{moment:%Y-%m-%d %H:%M:%S},{int(record.msecs):03d} {moment:%z}"


LOG_FORMAT = "%(asctime)s  [%(levelname)s]  %(name)s: %(message)s"


def setup_logging() -> None:
    """Log to stdout, and also to LOG_FILE if set, with times in TIMEZONE."""
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if config.LOG_FILE:
        path = Path(config.LOG_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(path, encoding="utf-8"))
    formatter = ZoneFormatter(LOG_FORMAT, config.TIMEZONE)
    for handler in handlers:
        handler.setFormatter(formatter)
    logging.basicConfig(level=config.LOG_LEVEL, handlers=handlers)


def main() -> None:
    setup_logging()

    missing = config.missing_credentials()
    if missing:
        log.error("Missing required environment variables: %s (see .env.example)", ", ".join(missing))
        sys.exit(1)

    # Check the first-run defaults file now, so a mistake in it is a clear
    # one-line error instead of a traceback from inside db.init().
    try:
        defaults.load()
    except ValueError as err:
        log.error("%s", err)
        sys.exit(1)

    # ── Initialise Postgres (creates/migrates tables, seeds defaults) ──
    db.init()

    # ── Start web UI in a background daemon thread ──
    threading.Thread(target=web_ui.start, name="WebUI", daemon=True).start()

    # ── Run the bot in the main thread (blocking) ──
    log.info("🤖 Starting Reddit bot...")
    bot.run()


if __name__ == "__main__":
    main()
