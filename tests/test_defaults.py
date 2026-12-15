"""Tests for the first-run defaults file (defaults.py) and branding from it."""

import json

import pytest

from redditbot import db, defaults
from redditbot.config import BRAND_DEFAULTS, branding


def write(tmp_path, data, name="defaults.json"):
    file = tmp_path / name
    file.write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")
    return file


MINIMAL = {"subreddits": ["test"], "trigger_words": ["hi"], "responses": ["Hello!"]}


class TestPackagedFile:
    def test_is_valid_and_covers_all_config_keys(self):
        loaded = defaults.load(defaults.PACKAGED_FILE)
        assert set(loaded["config"]) == set(db.CONFIG_KEYS)
        for key in ("subreddits", "trigger_words", "responses"):
            assert loaded["config"][key]

    def test_branding_values_are_valid(self, caplog):
        """Branding in the packaged file must pass the same checks as BRAND_* (no warnings)."""
        loaded = defaults.load(defaults.PACKAGED_FILE)
        branding({}, loaded["branding"])
        assert "defaults file" not in caplog.text

    def test_used_when_no_override(self, monkeypatch):
        monkeypatch.delenv("BOT_DEFAULTS_FILE", raising=False)
        assert defaults.path() == defaults.PACKAGED_FILE


class TestCustomFile:
    def test_env_var_selects_file(self, tmp_path, monkeypatch):
        file = write(tmp_path, MINIMAL)
        monkeypatch.setenv("BOT_DEFAULTS_FILE", str(file))
        assert defaults.path() == file
        assert defaults.load()["config"]["trigger_words"] == ["hi"]

    def test_empty_env_var_means_packaged(self, monkeypatch):
        monkeypatch.setenv("BOT_DEFAULTS_FILE", "  ")  # Compose passes unset ${VAR} as ""
        assert defaults.path() == defaults.PACKAGED_FILE

    def test_values_are_cleaned(self, tmp_path):
        file = write(tmp_path, {
            "subreddits": [" r/python ", "python", "Django"],
            "trigger_words": [" hi "],
            "responses": ["Hello!", "Hello!"],
            "blocked_users": ["u/spambot"],
        })
        assert defaults.load(file)["config"] == {
            "subreddits": ["python", "Django"],
            "trigger_words": ["hi"],
            "responses": ["Hello!"],
            "blocked_users": ["spambot"],
        }

    def test_blocked_users_and_branding_optional(self, tmp_path):
        loaded = defaults.load(write(tmp_path, MINIMAL))
        assert loaded["config"]["blocked_users"] == []
        assert loaded["branding"] == {}

    def test_utf8_content(self, tmp_path):
        file = tmp_path / "defaults.json"
        file.write_text(json.dumps({**MINIMAL, "responses": ["Olá! 🎉"]}, ensure_ascii=False),
                        encoding="utf-8")
        assert defaults.load(file)["config"]["responses"] == ["Olá! 🎉"]


class TestInvalidFile:
    def test_missing_file(self, tmp_path):
        with pytest.raises(ValueError, match="Cannot read defaults file"):
            defaults.load(tmp_path / "nope.json")

    def test_not_json(self, tmp_path):
        with pytest.raises(ValueError, match="not valid JSON"):
            defaults.load(write(tmp_path, "{not json"))

    @pytest.mark.parametrize("data, message", [
        ([], "JSON object"),
        ({**MINIMAL, "subreddits": []}, "'subreddits' must not be empty"),
        ({"subreddits": ["test"], "responses": ["x"]}, "Missing key: 'trigger_words'"),
        ({**MINIMAL, "subreddits": ["not a sub"]}, "Invalid subreddit name"),
        ({**MINIMAL, "trigger_words": ["x" * 101]}, "at most 100 characters"),
        ({**MINIMAL, "blocked_users": ["bad name!"]}, "Invalid username"),
    ])
    def test_same_rules_as_web_ui(self, tmp_path, data, message):
        file = write(tmp_path, data)
        with pytest.raises(ValueError, match=message) as exc:
            defaults.load(file)
        assert str(file) in str(exc.value)  # the message names the file

    @pytest.mark.parametrize("brand", [["name"], {"name": 5}, "HelperBot"])
    def test_branding_must_be_object_of_strings(self, tmp_path, brand):
        with pytest.raises(ValueError, match="'branding' must be an object of strings"):
            defaults.load(write(tmp_path, {**MINIMAL, "branding": brand}))

    def test_unknown_branding_key(self, tmp_path):
        with pytest.raises(ValueError, match=r"unknown branding key\(s\) \['colour'\]"):
            defaults.load(write(tmp_path, {**MINIMAL, "branding": {"colour": "#fff"}}))


class TestBrandingFromFile:
    def test_file_values_replace_built_in_defaults(self):
        file_values = {"name": "HelperBot", "icon": "🦉", "accent_color": "#1e90ff"}
        assert branding({}, file_values) == {
            **BRAND_DEFAULTS, "name": "HelperBot", "icon": "🦉", "accent_color": "#1e90ff",
        }

    def test_env_wins_over_file(self):
        assert branding({"BRAND_NAME": "From env"}, {"name": "From file"})["name"] == "From env"

    def test_empty_env_keeps_file_value(self):
        assert branding({"BRAND_NAME": ""}, {"name": "From file"})["name"] == "From file"

    def test_invalid_env_falls_back_to_file_value(self, caplog):
        result = branding({"BRAND_ACCENT_COLOR": "red"}, {"accent_color": "#1e90ff"})
        assert result["accent_color"] == "#1e90ff"
        assert "BRAND_ACCENT_COLOR" in caplog.text

    def test_invalid_file_value_falls_back_to_default(self, caplog):
        assert branding({}, {"logo_url": "javascript:alert(1)"})["logo_url"] == ""
        assert "branding.logo_url in the defaults file" in caplog.text

    def test_file_icon_none_hides_icon(self):
        assert branding({}, {"icon": "none"})["icon"] == ""

    def test_env_can_restore_icon_hidden_by_file(self):
        assert branding({"BRAND_ICON": "🤖"}, {"icon": "none"})["icon"] == "🤖"

