"""
Hot-reload of the bot's runtime config from Postgres.

The bot calls BotDataWatcher.check_reload() on every stream iteration;
at most every DB_POLL_INTERVAL seconds it compares the updated_at
timestamps in bot_config and reloads everything if any changed.
"""

import logging
import time

from redditbot import config, db

log = logging.getLogger(__name__)


class BotDataWatcher:
    def __init__(self) -> None:
        self.subreddits:    list[str] = []
        self.trigger_words: list[str] = []
        self.responses:     list[str] = []
        self.blocked_users: set[str]  = set()  # lower-cased
        self._last_timestamps: dict[str, float] = {}
        self._last_poll: float = 0.0
        self._reload()

    def is_blocked(self, username: str) -> bool:
        return username.lower() in self.blocked_users

    def check_reload(self) -> bool:
        """Reload if the poll interval has elapsed and the config changed. Returns True on reload."""
        now = time.monotonic()
        if now - self._last_poll < config.DB_POLL_INTERVAL:
            return False
        self._last_poll = now

        try:
            current = db.get_config_updated_at()
        except Exception as e:
            log.warning("DB poll failed (%s) — keeping previous config.", e)
            return False

        if current != self._last_timestamps:
            return self._reload()
        return False

    def _reload(self) -> bool:
        try:
            subreddits, trigger_words, responses, blocked_users = db.load_bot_data()
            timestamps = db.get_config_updated_at()
        except Exception as e:
            if not self.subreddits:
                raise  # nothing to fall back to on first load
            log.warning("Failed to reload config from DB (%s) — keeping previous data.", e)
            return False

        self.subreddits    = subreddits
        self.trigger_words = trigger_words
        self.responses     = responses
        self.blocked_users = {u.lower() for u in blocked_users}
        self._last_timestamps = timestamps
        self._last_poll = time.monotonic()
        log.info("🔄 Bot config reloaded from Postgres.")
        return True
