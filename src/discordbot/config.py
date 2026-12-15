"""
Static settings, read once from the environment (and .env if present).

Bot behaviour that is edited at runtime (trigger words, responses, blocked
users) lives in Postgres instead — see discordbot.watcher.
"""

import functools
import logging
import os
import re
import zoneinfo
from collections.abc import Mapping

from dotenv import load_dotenv

load_dotenv()


def get(name: str, default: str = "") -> str:
    """
    Read an environment variable, treating an empty value like an unset one.
    Docker Compose turns an unset ${VAR} into "", so both must mean "default".
    """
    value = os.environ.get(name, "").strip()
    return value or default


def _number(name: str, default: float, kind: type):
    raw = get(name)
    if not raw:
        return default
    try:
        return kind(raw)
    except ValueError:
        what = "a whole number" if kind is int else "a number"
        raise ValueError(f"{name} must be {what}, got {raw!r}") from None


def _int(name: str, default: int) -> int:
    return _number(name, default, int)


def _float(name: str, default: float) -> float:
    return _number(name, default, float)


_TRUE, _FALSE = {"1", "true", "yes", "on"}, {"0", "false", "no", "off"}


def _bool(name: str, default: bool) -> bool:
    raw = get(name).lower()
    if not raw:
        return default
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ValueError(f"{name} must be true or false, got {raw!r}")


def _choice(name: str, default: str, choices: set[str]) -> str:
    value = get(name, default).lower()
    if value not in choices:
        raise ValueError(f"{name} must be one of {', '.join(sorted(choices))}, got {value!r}")
    return value


@functools.cache
def _timezones_by_lower_name() -> dict[str, str]:
    return {name.lower(): name for name in zoneinfo.available_timezones()}


def timezone_name(name: str) -> str | None:
    """
    The canonical spelling of IANA timezone *name* ("america/sao_paulo" ->
    "America/Sao_Paulo"), or None if there is no such timezone. Only names from
    the timezone database are accepted, so the result is safe to pass on.
    """
    return _timezones_by_lower_name().get(name.strip().lower()) if name else None


def _timezone(name: str, default: str) -> str:
    raw = get(name, default)
    canonical = timezone_name(raw)
    if canonical is None:
        raise ValueError(
            f"{name} must be a timezone name such as UTC, Europe/London or America/New_York, got {raw!r}"
        )
    return canonical


# ── Discord bot token (required) ──
# From the Developer Portal (your application → Bot). Treat it like a
# password: anyone with it controls the bot.
DISCORD_BOT_TOKEN = get("DISCORD_BOT_TOKEN")

_REQUIRED = ("DISCORD_BOT_TOKEN",)

# ── Behaviour ──
RETRY_PAUSE      = _int("RETRY_PAUSE", 60)         # first wait (s) after a failed start; doubles up to 15 min
DB_POLL_INTERVAL = _float("DB_POLL_INTERVAL", 10)  # seconds between config change checks

# ── Rate limits (0 disables a limit) ──
MAX_REPLIES_PER_HOUR            = _int("MAX_REPLIES_PER_HOUR", 0)              # off by default
AUTHOR_COOLDOWN_HOURS           = _float("AUTHOR_COOLDOWN_HOURS", 0)           # off by default
MAX_REPLIES_PER_SERVER_PER_HOUR = _int("MAX_REPLIES_PER_SERVER_PER_HOUR", 0)   # off by default

# ── Privacy ──
# After this many days, who sent a message the bot replied to (user ID and
# username) is erased from the reply history; the rest stays for the
# statistics. 0 keeps it forever.
AUTHOR_RETENTION_DAYS = _int("AUTHOR_RETENTION_DAYS", 90)

# ── Matching ──
# substring: a trigger matches anywhere in the text ("cat" matches "Catnip")
# word:      only whole words/phrases ("cat" does not match "Catnip")
TRIGGER_MATCH = _choice("TRIGGER_MATCH", "substring", {"substring", "word"})

# Reply without a trigger word when the message is meant for the bot: it
# @mentions the bot, replies to one of the bot's messages, or is a DM.
REPLY_TO_MENTIONS = _bool("REPLY_TO_MENTIONS", True)

# Read the text of every message, to find trigger words. Needs the privileged
# Message Content intent, turned on in the Developer Portal (for bots in 100+
# servers, Discord must approve it first). With false, the bot still sees the
# text of messages that mention it and of DMs, so it only answers those.
READ_MESSAGE_CONTENT = _bool("READ_MESSAGE_CONTENT", True)

# ── Web UI ──
WEB_UI_PORT = _int("WEB_UI_PORT", 5000)
WEB_UI_HOST = get("WEB_UI_HOST", "0.0.0.0")

# ── Logging ──
LOG_LEVEL = get("LOG_LEVEL", "INFO").upper()
LOG_FILE  = get("LOG_FILE")  # empty = log to stdout only

# ── Timezone ──
# Used for log timestamps and as the analytics tab's default (each browser can
# pick another one there). Replies are always stored in UTC.
TIMEZONE = _timezone("TIMEZONE", "UTC")


# ── Web UI branding (all optional) ──
BRAND_DEFAULTS = {
    "name":         "Discord Bot",
    "tagline":      "Edit triggers and responses live — the bot picks up changes within seconds.",
    "icon":         "🤖",
    "logo_url":     "",
    "accent_color": "#5865f2",
}
_BRAND_MAX_LEN = {"name": 60, "tagline": 200, "icon": 16, "logo_url": 2048}
_HEX_COLOR_RE  = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_LOGO_URL_RE   = re.compile(r"^https?://\S+$", re.IGNORECASE)


def _check_brand(key: str, value: str, source: str) -> str | None:
    """The value to use for branding *key*, or None (with a warning) if invalid."""
    log = logging.getLogger(__name__)
    if key == "icon" and value.lower() == "none":
        return ""  # "none" hides the icon
    if key in _BRAND_MAX_LEN and len(value) > _BRAND_MAX_LEN[key]:
        log.warning("%s is longer than %d characters — ignoring it.", source, _BRAND_MAX_LEN[key])
        return None
    if key == "accent_color" and not _HEX_COLOR_RE.match(value):
        log.warning("%s=%r is not a hex colour like #5865f2 — ignoring it.", source, value)
        return None
    if key == "logo_url" and not _LOGO_URL_RE.match(value):
        log.warning("%s must be an http(s):// URL — ignoring it.", source)
        return None
    return value


def branding(
    env: Mapping[str, str] = os.environ,
    file_values: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """
    Web UI branding. For each setting, a BRAND_* variable wins over the
    defaults file's "branding" section (file_values), which wins over the
    built-in default. Invalid values are logged and skipped, so a typo never
    breaks or injects into the page.
    """
    result = dict(BRAND_DEFAULTS)
    for key in BRAND_DEFAULTS:
        var = f"BRAND_{key.upper()}"
        candidates = (
            ((file_values or {}).get(key, ""), f"branding.{key} in the defaults file"),
            (env.get(var, ""), var),  # last, so it wins
        )
        for raw, source in candidates:
            value = raw.strip()
            if not value:
                continue  # unset or empty (Compose passes unset ${VAR} as "")
            checked = _check_brand(key, value, source)
            if checked is not None:
                result[key] = checked
    return result


def missing_credentials() -> list[str]:
    """Names of required credential variables that are not set."""
    return [name for name in _REQUIRED if not globals()[name]]
