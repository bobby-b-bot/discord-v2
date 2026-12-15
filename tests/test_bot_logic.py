"""
Tests for the reply flow and main loop, with PRAW and the DB mocked.

The db module is patched with autospec=True so that calls with the wrong
signature fail here instead of in production.
"""

import itertools
from unittest.mock import MagicMock, call, patch

import praw.exceptions
import prawcore
import pytest

from redditbot import bot, config
from redditbot.bot import CommentHandler

NO_LIMITS_HIT = {"last_hour": 0, "author_recent": 0, "in_submission": 0}


# ─────────────────────────────────────────────
#  Helpers / fixtures
# ─────────────────────────────────────────────
def make_comment(
    comment_id="abc123",
    body="can you help me with this",
    author_name="some_user",
    subreddit_name="learnpython",
    link_id="t3_post1",
):
    comment = MagicMock()
    comment.id = comment_id
    comment.body = body
    comment.link_id = link_id
    if author_name is None:
        comment.author = None
    else:
        comment.author = MagicMock()
        comment.author.name = author_name
    comment.subreddit.__str__ = lambda self: subreddit_name
    return comment


class FakeWatcher:
    def __init__(self, subreddits=None, trigger_words=None, responses=None, blocked_users=()):
        self.subreddits = subreddits or ["learnpython"]
        self.trigger_words = trigger_words or ["help me"]
        self.responses = responses or ["Sure!"]
        self.blocked_users = {u.lower() for u in blocked_users}
        self.reload_results = []  # values returned by successive check_reload() calls

    def is_blocked(self, username):
        return username.lower() in self.blocked_users

    def check_reload(self):
        return self.reload_results.pop(0) if self.reload_results else False


@pytest.fixture
def fake_db():
    with patch("redditbot.bot.db", autospec=True) as mock_db:
        mock_db.has_replied.return_value = False
        mock_db.recent_reply_counts.return_value = dict(NO_LIMITS_HIT)
        yield mock_db


@pytest.fixture
def limits(monkeypatch):
    """Default rate limits, regardless of the environment running the tests."""
    monkeypatch.setattr(config, "MAX_REPLIES_PER_HOUR", 20)
    monkeypatch.setattr(config, "AUTHOR_COOLDOWN_HOURS", 24)
    monkeypatch.setattr(config, "MAX_REPLIES_PER_SUBMISSION", 1)


def handler_for(watcher=None, username="my_bot"):
    return CommentHandler(watcher or FakeWatcher(), username)


# ─────────────────────────────────────────────
#  build_reddit / build_stream
# ─────────────────────────────────────────────
class TestBuildReddit:
    @pytest.fixture
    def creds(self, monkeypatch):
        for name, value in [
            ("REDDIT_CLIENT_ID", "cid"), ("REDDIT_CLIENT_SECRET", "csec"),
            ("REDDIT_USERNAME", "bot_user"), ("REDDIT_PASSWORD", "pass"),
            ("REDDIT_USER_AGENT", "agent"),
        ]:
            monkeypatch.setattr(config, name, value)

    def test_uses_config_credentials(self, creds):
        with patch("redditbot.bot.praw.Reddit") as mock_reddit:
            result = bot.build_reddit()
        mock_reddit.assert_called_once_with(
            client_id="cid", client_secret="csec", username="bot_user",
            password="pass", user_agent="agent",
        )
        assert result is mock_reddit.return_value

    def test_missing_credentials_raise(self, creds, monkeypatch):
        monkeypatch.setattr(config, "REDDIT_PASSWORD", "")
        with patch("redditbot.bot.praw.Reddit") as mock_reddit, \
             pytest.raises(RuntimeError, match="REDDIT_PASSWORD"):
            bot.build_reddit()
        mock_reddit.assert_not_called()


def _response(status):
    response = MagicMock()
    response.status_code = status
    return response


class TestLoginWithRetry:
    @pytest.fixture
    def sleeps(self, monkeypatch):
        monkeypatch.setattr(config, "STREAM_PAUSE_ON_ERROR", 60)
        monkeypatch.setattr(config, "REDDIT_PASSWORD", "s3cret-pw")
        with patch.object(bot.time, "sleep") as mock_sleep:
            yield mock_sleep

    def test_first_attempt_succeeds(self, sleeps):
        with patch.object(bot, "build_reddit", return_value="reddit") as build:
            assert bot.login_with_retry() == "reddit"
        build.assert_called_once()
        sleeps.assert_not_called()

    def test_wait_doubles_up_to_15_minutes(self, sleeps):
        failures = [prawcore.exceptions.OAuthException(_response(400), "invalid_grant", None)] * 7
        with patch.object(bot, "build_reddit", side_effect=[*failures, "reddit"]):
            assert bot.login_with_retry() == "reddit"
        assert [c.args[0] for c in sleeps.call_args_list] == [60, 120, 240, 480, 900, 900, 900]

    @pytest.mark.parametrize("error, message", [
        (prawcore.exceptions.OAuthException(_response(400), "invalid_grant", None),
         "rejected the username or password"),
        (prawcore.exceptions.ResponseException(_response(401)), "rejected the app's client ID or secret"),
        (prawcore.exceptions.ServerError(_response(503)), "unavailable or busy"),
        (prawcore.exceptions.TooManyRequests(_response(429)), "unavailable or busy"),
        (prawcore.exceptions.ResponseException(_response(403)), "refused the login"),
        (prawcore.exceptions.RequestException(Exception("dns"), (), {}), "Could not reach Reddit"),
    ])
    def test_explains_failure(self, sleeps, caplog, error, message):
        with patch.object(bot, "build_reddit", side_effect=[error, "reddit"]):
            bot.login_with_retry()
        assert message in caplog.text
        assert "retrying in 60s" in caplog.text
        assert "s3cret-pw" not in caplog.text

    def test_credential_failures_name_the_settings(self, sleeps, caplog):
        error = prawcore.exceptions.ResponseException(_response(401))
        with patch.object(bot, "build_reddit", side_effect=[error, "reddit"]):
            bot.login_with_retry()
        assert "REDDIT_CLIENT_ID" in caplog.text and "two-factor" in caplog.text

    def test_missing_credentials_are_not_retried(self, sleeps):
        with patch.object(bot, "build_reddit", side_effect=RuntimeError("Missing Reddit credentials")), \
             pytest.raises(RuntimeError):
            bot.login_with_retry()
        sleeps.assert_not_called()


class TestBuildStream:
    def test_joins_subreddits_with_plus(self):
        reddit = MagicMock()
        bot.build_stream(reddit, ["python", "django", "flask"])
        reddit.subreddit.assert_called_once_with("python+django+flask")

    def test_pauses_after_every_poll(self):
        """pause_after=-1: the stream yields None after each poll, so the loop can take turns."""
        reddit = MagicMock()
        bot.build_stream(reddit, ["learnpython"])
        reddit.subreddit().stream.comments.assert_called_once_with(skip_existing=True, pause_after=-1)


class TestBuildMentionStream:
    def test_reads_inbox_mentions(self):
        reddit = MagicMock()
        reddit.inbox.mentions.return_value = iter([])
        with patch.object(bot, "stream_generator") as gen:
            result = bot.build_mention_stream(reddit)
        gen.assert_called_once_with(reddit.inbox.mentions, skip_existing=True, pause_after=-1)
        assert result is gen.return_value

    def test_real_generator_yields_mentions_then_none(self):
        """The real PRAW stream_generator over a fake inbox: new mentions, then a pause."""
        reddit = MagicMock()
        old, new = MagicMock(fullname="t1_old"), MagicMock(fullname="t1_new")
        polls = [[old], [new, old]]  # newest first, like Reddit listings
        reddit.inbox.mentions.side_effect = lambda **kw: iter(polls.pop(0))
        stream = bot.build_mention_stream(reddit)
        assert next(stream) is None   # first poll: existing mention skipped
        assert next(stream) is new    # second poll: only the new one
        assert next(stream) is None


# ─────────────────────────────────────────────
#  CommentHandler
# ─────────────────────────────────────────────
@pytest.mark.usefixtures("limits")
class TestCommentHandler:
    def test_replies_and_saves_metadata(self, fake_db):
        comment = make_comment(comment_id="xyz99", body="help me please",
                               author_name="alice", subreddit_name="python")
        assert handler_for().handle(comment) is True

        comment.reply.assert_called_once_with("Sure!")
        fake_db.save_replied_id.assert_called_once_with(
            "xyz99", subreddit="python", trigger="help me", author="alice",
            response="Sure!", submission_id="t3_post1", source="keyword",
        )

    def test_no_reply_without_trigger(self, fake_db):
        comment = make_comment(body="everything is totally fine")
        assert handler_for().handle(comment) is False
        comment.reply.assert_not_called()
        fake_db.has_replied.assert_not_called()  # no DB work for ordinary comments

    def test_no_reply_on_partial_word(self, fake_db):
        comment = make_comment(body="I am a helper")
        assert handler_for().handle(comment) is False

    def test_saves_first_matching_trigger(self, fake_db):
        watcher = FakeWatcher(trigger_words=["help me", "how do I", "confused about"])
        handler_for(watcher).handle(make_comment(body="how do I fix this, I'm confused about it"))
        assert fake_db.save_replied_id.call_args.kwargs["trigger"] == "how do I"

    # ── Deduplication ──
    def test_skips_comment_already_in_db(self, fake_db):
        fake_db.has_replied.return_value = True
        comment = make_comment()
        assert handler_for().handle(comment) is False
        comment.reply.assert_not_called()

    def test_does_not_reply_twice_in_same_session(self, fake_db):
        handler = handler_for()
        c1, c2 = make_comment(comment_id="dup"), make_comment(comment_id="dup")
        assert handler.handle(c1) is True
        assert handler.handle(c2) is False
        c2.reply.assert_not_called()

    def test_session_cache_prevents_duplicate_when_db_save_fails(self, fake_db):
        fake_db.save_replied_id.side_effect = Exception("DB down")
        handler = handler_for()
        assert handler.handle(make_comment(comment_id="c1")) is True  # error logged, not raised
        second = make_comment(comment_id="c1")
        assert handler.handle(second) is False
        second.reply.assert_not_called()

    def test_recent_cache_is_bounded(self, fake_db, monkeypatch):
        monkeypatch.setattr(CommentHandler, "_RECENT_MAX", 3)
        handler = handler_for()
        for i in range(5):
            handler.handle(make_comment(comment_id=f"c{i}", author_name=f"user{i}"))
        assert list(handler._recent) == ["c2", "c3", "c4"]

    # ── Authors ──
    @pytest.mark.parametrize("author", ["my_bot", "MY_BOT", "My_Bot"])
    def test_skips_own_comments(self, fake_db, author):
        comment = make_comment(author_name=author)
        assert handler_for(username="my_bot").handle(comment) is False
        comment.reply.assert_not_called()

    def test_skips_automoderator(self, fake_db):
        comment = make_comment(author_name="AutoModerator")
        assert handler_for().handle(comment) is False

    def test_skips_blocked_user_case_insensitive(self, fake_db):
        watcher = FakeWatcher(blocked_users=["spambot"])
        comment = make_comment(author_name="SpamBot")
        assert handler_for(watcher).handle(comment) is False
        comment.reply.assert_not_called()

    def test_non_blocked_user_gets_reply(self, fake_db):
        watcher = FakeWatcher(blocked_users=["spambot"])
        assert handler_for(watcher).handle(make_comment(author_name="good_user")) is True

    def test_handles_deleted_author(self, fake_db):
        comment = make_comment(author_name=None)
        assert handler_for().handle(comment) is True
        assert fake_db.save_replied_id.call_args.kwargs["author"] is None

    # ── Reply errors ──
    def test_reddit_api_error_is_not_recorded(self, fake_db):
        comment = make_comment()
        comment.reply.side_effect = praw.exceptions.RedditAPIException(
            [["RATELIMIT", "take a break", None]]
        )
        assert handler_for().handle(comment) is False
        fake_db.save_replied_id.assert_not_called()

    # ── Deleted comments ──
    def test_already_deleted_comment_is_ignored(self, fake_db):
        comment = make_comment(body="[deleted]", author_name=None)
        assert handler_for().handle(comment) is False
        comment.reply.assert_not_called()

    def test_comment_deleted_before_reply(self, fake_db):
        """Matched, then deleted before the reply was posted: Reddit rejects the reply."""
        handler = handler_for(FakeWatcher(responses=["A", "B"]))
        comment = make_comment(comment_id="gone")
        comment.reply.side_effect = praw.exceptions.RedditAPIException(
            [["DELETED_COMMENT", "that comment has been deleted", "parent"]]
        )

        assert handler.handle(comment) is False  # logged, not raised
        fake_db.save_replied_id.assert_not_called()  # doesn't count towards rate limits
        assert "gone" not in handler._recent
        assert handler._last_response is None  # its response doesn't count as "last used"

        # The bot carries on normally with the next comment
        assert handler.handle(make_comment(comment_id="next", author_name="bob")) is True

    def test_forbidden_is_not_recorded(self, fake_db):
        comment = make_comment()
        comment.reply.side_effect = prawcore.exceptions.Forbidden(MagicMock(status_code=403))
        assert handler_for().handle(comment) is False
        fake_db.save_replied_id.assert_not_called()

    # ── Responses ──
    def test_does_not_repeat_previous_response(self, fake_db):
        handler = handler_for(FakeWatcher(responses=["A", "B"]))
        replies = []
        for i in range(6):
            c = make_comment(comment_id=f"c{i}", author_name=f"user{i}")
            handler.handle(c)
            replies.append(c.reply.call_args.args[0])
        assert all(a != b for a, b in zip(replies, replies[1:], strict=False))

    # ── Rate limits ──
    def test_hourly_cap(self, fake_db):
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "last_hour": 20}
        comment = make_comment()
        assert handler_for().handle(comment) is False
        comment.reply.assert_not_called()

    def test_author_cooldown(self, fake_db):
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "author_recent": 1}
        assert handler_for().handle(make_comment()) is False

    def test_no_author_cooldown_when_disabled(self, fake_db, monkeypatch):
        """AUTHOR_COOLDOWN_HOURS=0 (the default): the same user can get a reply every time."""
        monkeypatch.setattr(config, "AUTHOR_COOLDOWN_HOURS", 0)
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "author_recent": 5}
        handler = handler_for()
        for i in range(3):
            c = make_comment(comment_id=f"c{i}", author_name="alice", link_id=f"t3_post{i}")
            assert handler.handle(c) is True

    def test_no_thread_limit_when_disabled(self, fake_db, monkeypatch):
        """MAX_REPLIES_PER_SUBMISSION=0 (the default): any number of replies in one post."""
        monkeypatch.setattr(config, "MAX_REPLIES_PER_SUBMISSION", 0)
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "in_submission": 5}
        handler = handler_for()
        for i in range(3):
            c = make_comment(comment_id=f"c{i}", author_name=f"user{i}", link_id="t3_same_post")
            assert handler.handle(c) is True

    def test_author_cooldown_ignored_for_deleted_author(self, fake_db):
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "author_recent": 1}
        assert handler_for().handle(make_comment(author_name=None)) is True

    def test_thread_limit(self, fake_db):
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "in_submission": 1}
        assert handler_for().handle(make_comment()) is False

    def test_rate_limit_query_arguments(self, fake_db):
        handler_for().handle(make_comment(author_name="alice", link_id="t3_xyz"))
        fake_db.recent_reply_counts.assert_called_once_with("alice", "t3_xyz", 24)

    def test_limits_disabled_skip_query(self, fake_db, monkeypatch):
        monkeypatch.setattr(config, "MAX_REPLIES_PER_HOUR", 0)
        monkeypatch.setattr(config, "AUTHOR_COOLDOWN_HOURS", 0)
        monkeypatch.setattr(config, "MAX_REPLIES_PER_SUBMISSION", 0)
        assert handler_for().handle(make_comment()) is True
        fake_db.recent_reply_counts.assert_not_called()

    # ── Matching mode ──
    def test_substring_mode_matches_inside_words(self, fake_db, monkeypatch):
        monkeypatch.setattr(config, "TRIGGER_MATCH", "substring")
        watcher = FakeWatcher(trigger_words=["cat"])
        assert handler_for(watcher).handle(make_comment(body="Catnip!")) is True
        assert fake_db.save_replied_id.call_args.kwargs["trigger"] == "cat"

    def test_word_mode_does_not(self, fake_db, monkeypatch):
        monkeypatch.setattr(config, "TRIGGER_MATCH", "word")
        watcher = FakeWatcher(trigger_words=["cat"])
        assert handler_for(watcher).handle(make_comment(body="Catnip!")) is False


@pytest.mark.usefixtures("limits")
class TestMentions:
    def test_replies_without_trigger_word(self, fake_db):
        comment = make_comment(comment_id="m1", body="hey u/my_bot what do you think?",
                               author_name="alice", subreddit_name="anywhere")
        assert handler_for(username="My_Bot").handle_mention(comment) is True
        comment.reply.assert_called_once_with("Sure!")
        fake_db.save_replied_id.assert_called_once_with(
            "m1", subreddit="anywhere", trigger=None, author="alice",
            response="Sure!", submission_id="t3_post1", source="mention",
        )

    def test_blocked_user_ignored(self, fake_db):
        watcher = FakeWatcher(blocked_users=["troll"])
        comment = make_comment(author_name="Troll")
        assert handler_for(watcher).handle_mention(comment) is False
        comment.reply.assert_not_called()

    def test_own_mention_ignored(self, fake_db):
        comment = make_comment(author_name="my_bot")
        assert handler_for(username="my_bot").handle_mention(comment) is False

    def test_rate_limits_apply(self, fake_db):
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "author_recent": 1}
        comment = make_comment()
        assert handler_for().handle_mention(comment) is False
        comment.reply.assert_not_called()

    def test_tagged_comment_with_trigger_gets_one_reply(self, fake_db):
        """Seen in a watched subreddit AND in the inbox: reply only once."""
        handler = handler_for()
        in_stream = make_comment(comment_id="both", body="help me u/my_bot")
        in_inbox = make_comment(comment_id="both", body="help me u/my_bot")
        assert handler.handle(in_stream) is True
        assert handler.handle_mention(in_inbox) is False
        in_inbox.reply.assert_not_called()


# ─────────────────────────────────────────────
#  Main loop
# ─────────────────────────────────────────────
def stream_of(*items):
    """A stream generator that yields items and raises any exception items."""
    def gen():
        for item in items:
            if isinstance(item, BaseException):
                raise item
            yield item
    return gen()


@pytest.mark.usefixtures("limits")
class TestRunLoop:
    @pytest.fixture
    def env(self, fake_db, monkeypatch):
        """Patch everything run() touches; returns (watcher, mock_sleep, mock_tick)."""
        monkeypatch.setattr(config, "REDDIT_USERNAME", "my_bot")
        monkeypatch.setattr(config, "STREAM_PAUSE_ON_ERROR", 7)
        monkeypatch.setattr(config, "STREAM_IDLE_SLEEP", 3)
        monkeypatch.setattr(config, "REPLY_TO_MENTIONS", False)
        watcher = FakeWatcher()
        with patch.object(bot, "build_reddit"), \
             patch.object(bot, "BotDataWatcher", return_value=watcher), \
             patch.object(bot.time, "sleep") as mock_sleep, \
             patch.object(bot.bot_state, "tick") as mock_tick:
            yield watcher, mock_sleep, mock_tick

    def test_replies_to_comments_from_stream(self, env):
        comment = make_comment()
        with patch.object(bot, "build_stream", return_value=stream_of(comment, KeyboardInterrupt())):
            bot.run()
        comment.reply.assert_called_once_with("Sure!")

    def test_idle_poll_ticks_and_sleeps(self, env):
        _, mock_sleep, mock_tick = env
        with patch.object(bot, "build_stream", return_value=stream_of(None, None, KeyboardInterrupt())):
            bot.run()
        assert mock_tick.call_count == 2
        assert mock_sleep.call_args_list == [call(3), call(3)]

    def test_busy_poll_sleeps_briefly(self, env):
        _, mock_sleep, _ = env
        stream = stream_of(make_comment(body="nothing here"), None, KeyboardInterrupt())
        with patch.object(bot, "build_stream", return_value=stream):
            bot.run()
        assert mock_sleep.call_args_list == [call(bot._BUSY_POLL_SLEEP)]

    def test_mention_stream_not_built_when_disabled(self, env):
        with patch.object(bot, "build_stream", return_value=stream_of(KeyboardInterrupt())), \
             patch.object(bot, "build_mention_stream") as build_mentions:
            bot.run()
        build_mentions.assert_not_called()

    def test_replies_to_mentions(self, env, monkeypatch):
        monkeypatch.setattr(config, "REPLY_TO_MENTIONS", True)
        mention = make_comment(comment_id="m1", body="u/my_bot hello")  # no trigger word
        with patch.object(bot, "build_stream", return_value=itertools.repeat(None)), \
             patch.object(bot, "build_mention_stream",
                          return_value=stream_of(mention, None, KeyboardInterrupt())):
            bot.run()
        mention.reply.assert_called_once_with("Sure!")

    def test_takes_turns_between_streams(self, env, monkeypatch):
        """A busy subreddit must not starve the inbox (and vice versa)."""
        monkeypatch.setattr(config, "REPLY_TO_MENTIONS", True)
        order = []

        def item(name, body):
            c = make_comment(comment_id=name, author_name=f"user_{name}", body=body)
            c.reply.side_effect = lambda _resp: order.append(name)
            return c

        comments = stream_of(item("c1", "help me"), None, item("c2", "help me"), None,
                             KeyboardInterrupt())
        mentions = stream_of(item("m1", "u/my_bot"), None, item("m2", "u/my_bot"), None)
        with patch.object(bot, "build_stream", return_value=comments), \
             patch.object(bot, "build_mention_stream", return_value=mentions):
            bot.run()
        assert order == ["c1", "m1", "c2", "m2"]

    def test_rebuilds_stream_when_subreddits_change(self, env, monkeypatch):
        monkeypatch.setattr(config, "REPLY_TO_MENTIONS", True)
        watcher, _, _ = env
        watcher.reload_results = [True]

        def first_stream():
            watcher.subreddits = ["python"]  # simulates the reload's effect
            yield None

        streams = [first_stream(), stream_of(KeyboardInterrupt())]
        with patch.object(bot, "build_stream", side_effect=lambda *a: streams.pop(0)) as build, \
             patch.object(bot, "build_mention_stream", return_value=itertools.repeat(None)) as mentions:
            bot.run()
        assert [c.args[1] for c in build.call_args_list] == [["learnpython"], ["python"]]
        mentions.assert_called_once()  # the inbox stream is kept, not rebuilt

    @pytest.mark.parametrize("error", [
        prawcore.exceptions.ServerError(MagicMock()),
        prawcore.exceptions.RequestException(Exception("boom"), (), {}),
        ValueError("unexpected"),
    ])
    def test_errors_sleep_then_retry(self, env, error):
        _, mock_sleep, _ = env
        streams = [stream_of(error), stream_of(KeyboardInterrupt())]
        with patch.object(bot, "build_stream", side_effect=lambda *a: streams.pop(0)) as build:
            bot.run()
        mock_sleep.assert_called_once_with(7)
        assert build.call_count == 2

    def test_keyboard_interrupt_while_building_stream_exits_cleanly(self, env):
        with patch.object(bot, "build_stream", side_effect=KeyboardInterrupt):
            bot.run()  # must not raise

    def test_failed_login_is_retried_not_fatal(self, env):
        """A bad login must not end the process (Docker would restart it in a tight loop)."""
        _, mock_sleep, _ = env
        comment = make_comment()
        error = prawcore.exceptions.ResponseException(_response(401))
        with patch.object(bot, "build_reddit", side_effect=[error, error, MagicMock()]), \
             patch.object(bot, "build_stream", return_value=stream_of(comment, KeyboardInterrupt())):
            bot.run()
        assert mock_sleep.call_args_list[:2] == [call(7), call(14)]
        comment.reply.assert_called_once_with("Sure!")

    def test_keyboard_interrupt_while_waiting_to_log_in_exits_cleanly(self, env):
        _, mock_sleep, _ = env
        mock_sleep.side_effect = KeyboardInterrupt
        error = prawcore.exceptions.ResponseException(_response(401))
        with patch.object(bot, "build_reddit", side_effect=error):
            bot.run()  # must not raise
