"""Tests for trigger matching and response selection (pure functions)."""

from unittest.mock import patch

import pytest

from discordbot import config
from discordbot.bot import contains_trigger, find_trigger, pick_response


class TestBothModes:
    """Behaviour shared by substring and whole-word matching."""

    @pytest.fixture(params=[False, True], ids=["substring", "word"])
    def whole_words(self, request):
        return request.param

    def test_exact_match(self, whole_words):
        assert contains_trigger("help me please", ["help me"], whole_words) is True

    def test_case_insensitive_text(self, whole_words):
        assert contains_trigger("HELP ME please", ["help me"], whole_words) is True

    def test_case_insensitive_trigger(self, whole_words):
        assert contains_trigger("help me now", ["HELP ME"], whole_words) is True

    def test_phrase_in_middle(self, whole_words):
        assert contains_trigger("I am confused about Python", ["confused about"], whole_words) is True

    def test_no_match(self, whole_words):
        assert contains_trigger("everything is fine", ["help me", "anyone know"], whole_words) is False

    def test_empty_triggers(self, whole_words):
        assert contains_trigger("help me", [], whole_words) is False

    def test_empty_text(self, whole_words):
        assert contains_trigger("", ["help me"], whole_words) is False

    def test_blank_trigger_ignored(self, whole_words):
        assert contains_trigger("anything", ["   "], whole_words) is False

    def test_punctuation_around_trigger(self, whole_words):
        assert contains_trigger("Please, help me!", ["help me"], whole_words) is True

    def test_flexible_whitespace(self, whole_words):
        assert contains_trigger("help\n  me", ["help me"], whole_words) is True

    def test_regex_characters_are_literal(self, whole_words):
        assert contains_trigger("I love c++ so much", ["c++"], whole_words) is True
        assert contains_trigger("I love c so much", ["c++"], whole_words) is False


class TestSubstringMode:
    """Default mode: a trigger matches anywhere in the text, even inside a word."""

    @pytest.mark.parametrize("text", ["Catnip", "CATNIP!", "my catnip's gone", "@Catnip_bot"])
    def test_matches_inside_words(self, text):
        assert contains_trigger(text, ["cat"], whole_words=False) is True

    def test_partial_words_match(self):
        assert contains_trigger("I am a helper", ["help"], whole_words=False) is True
        assert contains_trigger("help meat is tasty", ["help me"], whole_words=False) is True

    def test_space_in_trigger_still_required(self):
        assert contains_trigger("Catnip", ["cat nip"], whole_words=False) is False


class TestWordMode:
    @pytest.mark.parametrize("text", [
        "I am a helper",
        "help meat is tasty",
        "helpme",
        "how do iterate over this",
        "companyone know",
    ])
    def test_no_partial_word_matches(self, text):
        assert contains_trigger(text, ["help me", "how do I", "anyone know"], whole_words=True) is False

    def test_whole_word_inside_punctuation(self):
        assert contains_trigger('"how do I" do this?', ["how do I"], whole_words=True) is True
        assert contains_trigger("Catnip's gone", ["catnip"], whole_words=True) is True

    def test_does_not_match_inside_word(self):
        assert contains_trigger("Catnip", ["cat"], whole_words=True) is False


class TestModeSetting:
    def test_substring_setting(self, monkeypatch):
        monkeypatch.setattr(config, "TRIGGER_MATCH", "substring")
        assert contains_trigger("Catnip", ["cat"]) is True

    def test_word_setting(self, monkeypatch):
        monkeypatch.setattr(config, "TRIGGER_MATCH", "word")
        assert contains_trigger("Catnip", ["cat"]) is False

    def test_default_is_substring(self):
        assert config._choice("UNSET_FOR_TEST", "substring", {"substring", "word"}) == "substring"


class TestFindTrigger:
    def test_returns_matched_trigger(self):
        assert find_trigger("how do I fix this", ["help me", "how do I"]) == "how do I"

    def test_returns_first_in_list_order(self):
        text = "help me, how do I fix this"
        assert find_trigger(text, ["how do I", "help me"]) == "how do I"

    def test_returns_original_casing(self):
        assert find_trigger("HELP ME", ["Help Me"]) == "Help Me"

    def test_none_when_no_match(self):
        assert find_trigger("all good", ["help me"]) is None


class TestPickResponse:
    def test_picks_from_list(self):
        assert pick_response(["a", "b", "c"]) in {"a", "b", "c"}

    def test_avoids_previous(self):
        for _ in range(50):
            assert pick_response(["a", "b"], previous="a") == "b"

    def test_single_response_can_repeat(self):
        assert pick_response(["only"], previous="only") == "only"

    def test_previous_not_in_list(self):
        with patch("discordbot.bot.random.choice", side_effect=lambda xs: xs[0]) as choice:
            pick_response(["a", "b"], previous="zzz")
        choice.assert_called_once_with(["a", "b"])
