"""
Validation and cleaning of the bot config (trigger words, responses, blocked
users). Shared by the web UI's save endpoint and the first-run defaults file,
so both follow the same rules.
"""

import re

# A Discord username (2–32 letters, digits, underscores and periods) or a
# numeric user ID. Usernames can change, IDs never do.
BLOCKED_USER_RE  = re.compile(r"^[A-Za-z0-9_.]{2,32}$")
MAX_RESPONSE_LEN = 2000  # Discord's message length limit
MAX_TRIGGER_LEN  = 100
MAX_ITEMS = 500

_LIST_KEYS = ("trigger_words", "responses", "blocked_users")


def validate_config(data) -> str | None:
    """Return an error message string, or None if valid. Values are checked after stripping."""
    if not isinstance(data, dict):
        return "Body must be a JSON object"

    for key in _LIST_KEYS:
        required = key != "blocked_users"
        if key not in data:
            if required:
                return f"Missing key: '{key}'"
            continue
        items = data[key]
        if not isinstance(items, list):
            return f"'{key}' must be a list"
        if required and not items:
            return f"'{key}' must not be empty"
        if len(items) > MAX_ITEMS:
            return f"'{key}' has too many items (max {MAX_ITEMS})"
        if not all(isinstance(item, str) and item.strip() for item in items):
            return f"All items in '{key}' must be non-empty strings"

    for name in data.get("blocked_users", []):
        if not BLOCKED_USER_RE.match(name.strip().removeprefix("@")):
            return f"Invalid username or user ID: {name.strip()!r}"
    for trigger in data["trigger_words"]:
        if len(trigger.strip()) > MAX_TRIGGER_LEN:
            return f"Trigger words must be at most {MAX_TRIGGER_LEN} characters"
    for resp in data["responses"]:
        if len(resp.strip()) > MAX_RESPONSE_LEN:
            return f"Responses must be at most {MAX_RESPONSE_LEN} characters"
    return None


def clean_list(items: list[str], prefix: str = "") -> list[str]:
    """Strip whitespace and an optional @ prefix, dropping duplicates (order kept)."""
    seen: dict[str, None] = {}
    for item in items:
        seen.setdefault(item.strip().removeprefix(prefix), None)
    return list(seen)


def clean_config(data: dict) -> dict[str, list[str]]:
    """Cleaned copy of a config that passed validate_config()."""
    return {
        "trigger_words": clean_list(data["trigger_words"]),
        "responses":     clean_list(data["responses"]),
        "blocked_users": clean_list(data.get("blocked_users", []), "@"),
    }
