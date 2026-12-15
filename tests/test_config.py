"""Tests for settings helpers: env parsing, credentials check, branding, compose wiring."""

import re
from pathlib import Path

import pytest

from discordbot import config
from discordbot.config import BRAND_DEFAULTS, branding

ROOT = Path(__file__).resolve().parent.parent


class TestGet:
    def test_unset_uses_default(self, monkeypatch):
        monkeypatch.delenv("SOME_VAR", raising=False)
        assert config.get("SOME_VAR", "dflt") == "dflt"

    @pytest.mark.parametrize("value", ["", "   "])
    def test_empty_uses_default(self, monkeypatch, value):
        # Docker Compose passes an unset ${VAR} as an empty string
        monkeypatch.setenv("SOME_VAR", value)
        assert config.get("SOME_VAR", "dflt") == "dflt"

    def test_value_is_trimmed(self, monkeypatch):
        monkeypatch.setenv("SOME_VAR", "  x  ")
        assert config.get("SOME_VAR") == "x"


class TestNumbers:
    def test_empty_uses_default(self, monkeypatch):
        monkeypatch.setenv("SOME_NUM", "")
        assert config._int("SOME_NUM", 20) == 20
        assert config._float("SOME_NUM", 2.5) == 2.5

    def test_parses_value(self, monkeypatch):
        monkeypatch.setenv("SOME_NUM", " 7 ")
        assert config._int("SOME_NUM", 20) == 7
        assert config._float("SOME_NUM", 1.0) == 7.0

    def test_invalid_value_names_the_variable(self, monkeypatch):
        monkeypatch.setenv("SOME_NUM", "lots")
        with pytest.raises(ValueError, match="SOME_NUM must be a whole number"):
            config._int("SOME_NUM", 20)


class TestBoolAndChoice:
    @pytest.mark.parametrize("raw, expected", [
        ("", True), ("true", True), ("YES", True), ("1", True), ("on", True),
        ("false", False), ("No", False), ("0", False), ("off", False),
    ])
    def test_bool(self, monkeypatch, raw, expected):
        monkeypatch.setenv("SOME_FLAG", raw)
        assert config._bool("SOME_FLAG", True) is expected

    def test_bool_invalid(self, monkeypatch):
        monkeypatch.setenv("SOME_FLAG", "maybe")
        with pytest.raises(ValueError, match="SOME_FLAG must be true or false"):
            config._bool("SOME_FLAG", True)

    @pytest.mark.parametrize("raw, expected", [("", "substring"), ("WORD", "word"), (" substring ", "substring")])
    def test_choice(self, monkeypatch, raw, expected):
        monkeypatch.setenv("SOME_MODE", raw)
        assert config._choice("SOME_MODE", "substring", {"substring", "word"}) == expected

    def test_choice_invalid(self, monkeypatch):
        monkeypatch.setenv("SOME_MODE", "fuzzy")
        with pytest.raises(ValueError, match="SOME_MODE must be one of substring, word"):
            config._choice("SOME_MODE", "substring", {"substring", "word"})


class TestTimezone:
    @pytest.mark.parametrize("raw, expected", [
        ("UTC", "UTC"), ("utc", "UTC"), (" Europe/London ", "Europe/London"),
        ("america/sao_paulo", "America/Sao_Paulo"),
    ])
    def test_canonical_name(self, raw, expected):
        assert config.timezone_name(raw) == expected

    @pytest.mark.parametrize("raw", ["", "Mars/Olympus", "../etc/passwd", "/etc/localtime", "UTC; x"])
    def test_unknown_names(self, raw):
        assert config.timezone_name(raw) is None

    def test_default_is_utc(self, monkeypatch):
        monkeypatch.setenv("SOME_TZ", "")
        assert config._timezone("SOME_TZ", "UTC") == "UTC"

    def test_from_environment(self, monkeypatch):
        monkeypatch.setenv("SOME_TZ", "asia/tokyo")
        assert config._timezone("SOME_TZ", "UTC") == "Asia/Tokyo"

    def test_invalid(self, monkeypatch):
        monkeypatch.setenv("SOME_TZ", "Brazil Time")
        with pytest.raises(ValueError, match="SOME_TZ must be a timezone name"):
            config._timezone("SOME_TZ", "UTC")


class TestComposeWiring:
    """docker-compose.yml must pass every variable the app reads into the bot container."""

    # Fixed inside the container (the Dockerfile's port and healthcheck depend on them).
    # WEB_UI_PORT only picks the host's port, in the bot's ports: mapping.
    NOT_IN_COMPOSE = {"WEB_UI_HOST", "WEB_UI_PORT"}

    def _variables_read_by_app(self) -> set[str]:
        names = set()
        for path in (ROOT / "src" / "discordbot").glob("*.py"):
            source = path.read_text(encoding="utf-8")
            names |= set(re.findall(
                r'(?:\bget|_int|_float|_bool|_choice|_timezone|environ\.get)\("([A-Z][A-Z0-9_]+)"', source,
            ))
        names |= {f"BRAND_{key.upper()}" for key in BRAND_DEFAULTS}
        return names - self.NOT_IN_COMPOSE

    def _compose_bot_environment(self) -> set[str]:
        compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        bot_section = compose.split("\n  bot:\n", 1)[1]
        return set(re.findall(r"^\s{6}([A-Z][A-Z0-9_]+):", bot_section, re.MULTILINE))

    def test_finds_variables(self):
        # Guard against the regexes silently matching nothing
        assert {"DISCORD_BOT_TOKEN", "WEB_UI_PASSWORD", "MAX_REPLIES_PER_HOUR", "BRAND_NAME",
                "TRIGGER_MATCH", "REPLY_TO_MENTIONS", "TIMEZONE"} <= self._variables_read_by_app()

    def test_every_variable_is_passed_to_the_container(self):
        missing = self._variables_read_by_app() - self._compose_bot_environment()
        assert not missing, f"Add these to the bot's environment in docker-compose.yml: {sorted(missing)}"

    def test_container_port_stays_fixed(self):
        # Passing these in would move the UI off port 5000 inside the container
        assert not self.NOT_IN_COMPOSE & self._compose_bot_environment()

    def test_no_env_file_requirement(self):
        # Deployment tools (Dockhand, Portainer…) often don't provide a .env file
        assert "env_file" not in (ROOT / "docker-compose.yml").read_text(encoding="utf-8")


class TestMissingCredentials:
    def test_lists_unset(self, monkeypatch):
        monkeypatch.setattr(config, "DISCORD_BOT_TOKEN", "")
        assert config.missing_credentials() == ["DISCORD_BOT_TOKEN"]

    def test_none_missing(self, monkeypatch):
        monkeypatch.setattr(config, "DISCORD_BOT_TOKEN", "123:abc")
        assert config.missing_credentials() == []


class TestBranding:
    def test_defaults_when_unset(self):
        assert branding({}) == BRAND_DEFAULTS

    def test_custom_values(self):
        env = {
            "BRAND_NAME": "HelperBot",
            "BRAND_TAGLINE": "Helping since 2026",
            "BRAND_ICON": "🦉",
            "BRAND_LOGO_URL": "https://example.com/logo.png",
            "BRAND_ACCENT_COLOR": "#1E90FF",
        }
        assert branding(env) == {
            "name": "HelperBot",
            "tagline": "Helping since 2026",
            "icon": "🦉",
            "logo_url": "https://example.com/logo.png",
            "accent_color": "#1E90FF",
        }

    def test_values_are_trimmed(self):
        assert branding({"BRAND_NAME": "  HelperBot  "})["name"] == "HelperBot"

    @pytest.mark.parametrize("var", [
        "BRAND_NAME", "BRAND_TAGLINE", "BRAND_ICON", "BRAND_ACCENT_COLOR", "BRAND_LOGO_URL",
    ])
    @pytest.mark.parametrize("value", ["", "   "])
    def test_empty_uses_default(self, var, value):
        # Docker Compose passes an unset ${VAR} as an empty string
        assert branding({var: value}) == BRAND_DEFAULTS

    @pytest.mark.parametrize("value", ["none", "NONE", " None "])
    def test_icon_none_hides_it(self, value):
        assert branding({"BRAND_ICON": value})["icon"] == ""

    @pytest.mark.parametrize("color", ["#abc", "#A1B2C3"])
    def test_valid_colors(self, color):
        assert branding({"BRAND_ACCENT_COLOR": color})["accent_color"] == color

    @pytest.mark.parametrize("color", [
        "red", "#12345", "#1234567", "ff4500", "#ggg",
        "#fff; } body { display:none", "#fff</style><script>alert(1)</script>",
    ])
    def test_invalid_color_falls_back(self, color, caplog):
        assert branding({"BRAND_ACCENT_COLOR": color})["accent_color"] == "#5865f2"
        assert "BRAND_ACCENT_COLOR" in caplog.text

    @pytest.mark.parametrize("url", [
        "javascript:alert(1)", "data:image/png;base64,xx", "ftp://example.com/a.png",
        "example.com/logo.png", "https://exa mple.com/logo.png",
    ])
    def test_invalid_logo_url_ignored(self, url, caplog):
        assert branding({"BRAND_LOGO_URL": url})["logo_url"] == ""
        assert "BRAND_LOGO_URL" in caplog.text

    @pytest.mark.parametrize("var, limit", [
        ("BRAND_NAME", 60), ("BRAND_TAGLINE", 200), ("BRAND_ICON", 16),
    ])
    def test_too_long_falls_back(self, var, limit, caplog):
        key = var.removeprefix("BRAND_").lower()
        assert branding({var: "x" * limit})[key] == "x" * limit
        assert branding({var: "x" * (limit + 1)})[key] == BRAND_DEFAULTS[key]
        assert var in caplog.text
