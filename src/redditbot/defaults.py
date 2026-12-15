"""
First-run defaults: the bot config written to an empty database, plus
optional Web UI branding.

They come from defaults.json in this package, or from the file named by
BOT_DEFAULTS_FILE. A bot built on this template customizes itself by
shipping its own defaults.json, without touching the code.

The file is a JSON object:
  subreddits, trigger_words, responses   non-empty lists of strings
  blocked_users                          list of strings (optional)
  branding                               object with any of name, tagline,
                                         icon, logo_url, accent_color (optional)

The lists follow the same rules as a save from the Web UI. An invalid file
stops the bot at startup with a message naming the file and the problem.
"""

import json
from pathlib import Path

from redditbot import config
from redditbot.validation import clean_config, validate_config

PACKAGED_FILE = Path(__file__).with_name("defaults.json")


def path() -> Path:
    """The defaults file in use: BOT_DEFAULTS_FILE if set, else the packaged one."""
    custom = config.get("BOT_DEFAULTS_FILE")
    return Path(custom) if custom else PACKAGED_FILE


def load(file: Path | None = None) -> dict:
    """
    Read and validate the defaults file. Returns
    {"config": {subreddits, trigger_words, responses, blocked_users}, "branding": {...}}.
    Raises ValueError if the file is missing, not JSON or invalid.
    """
    file = file or path()
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except OSError as err:
        raise ValueError(f"Cannot read defaults file {file}: {err.strerror or err}") from err
    except json.JSONDecodeError as err:
        raise ValueError(f"Defaults file {file} is not valid JSON: {err}") from err

    error = validate_config(data)
    if error:
        raise ValueError(f"Defaults file {file}: {error}")

    branding = data.get("branding", {})
    if not isinstance(branding, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in branding.items()
    ):
        raise ValueError(f"Defaults file {file}: 'branding' must be an object of strings")
    unknown = set(branding) - set(config.BRAND_DEFAULTS)
    if unknown:
        raise ValueError(
            f"Defaults file {file}: unknown branding key(s) {sorted(unknown)}; "
            f"allowed: {sorted(config.BRAND_DEFAULTS)}"
        )

    return {"config": clean_config(data), "branding": branding}
