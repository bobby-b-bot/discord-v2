"""
Tests for reading messages, deciding replies, the Discord glue and the
startup loop, with Discord and the DB mocked.

The db module is patched with autospec=True so that calls with the wrong
signature fail here instead of in production. Async functions are run with
asyncio.run(), so no extra pytest plugin is needed.
"""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import discord
import pytest

from discordbot import bot, config
from discordbot.bot import BotClient, IncomingMessage, Reply, ReplyHandler, read_message

BOT_ID = 999
NO_LIMITS_HIT = {"last_hour": 0, "author_recent": 0, "chat_last_hour": 0}


# ─────────────────────────────────────────────
#  Helpers / fixtures
# ─────────────────────────────────────────────
def user(user_id=1, name="alice", is_bot=False):
    return SimpleNamespace(id=user_id, name=name, bot=is_bot)


SERVER = SimpleNamespace(id=500, name="Westeros fans")


def dc_message(content="can you help me with this", *, message_id=10, guild=SERVER, channel_id=77,
               author=None, mentions=(), replied_to=None, webhook_id=None):
    """A fake discord.Message with the attributes read_message uses."""
    reference = SimpleNamespace(resolved=replied_to) if replied_to is not None else None
    return SimpleNamespace(
        id=message_id, content=content, guild=guild, channel=SimpleNamespace(id=channel_id),
        author=author or user(), mentions=list(mentions), reference=reference,
        webhook_id=webhook_id, reply=AsyncMock(),
    )


def real_message_by(author):
    """Something isinstance() accepts as a discord.Message, as a replied-to message."""
    message = MagicMock(spec=discord.Message)
    message.author = author
    return message


def incoming(text="can you help me with this", *, message_id=10, chat_id=500, chat_type="server",
             author_id=1, author="alice", is_bot=False, for_bot=False):
    return IncomingMessage(
        message_id=message_id, text=text, chat_id=chat_id, chat_type=chat_type,
        chat_title="Westeros fans" if chat_type == "server" else None,
        author_id=author_id, author=author, author_is_bot=is_bot, for_bot=for_bot,
    )


class FakeWatcher:
    def __init__(self, trigger_words=None, responses=None, blocked_users=()):
        self.trigger_words = trigger_words or ["help me"]
        self.responses = responses or ["Sure!"]
        self.blocked_users = {u.lower() for u in blocked_users}
        self.reloads = 0

    def is_blocked(self, *names):
        return any(n and n.lower() in self.blocked_users for n in names)

    def check_reload(self):
        self.reloads += 1
        return False


@pytest.fixture
def fake_db():
    with patch("discordbot.bot.db", autospec=True) as mock_db:
        mock_db.has_replied.return_value = False
        mock_db.recent_reply_counts.return_value = dict(NO_LIMITS_HIT)
        yield mock_db


@pytest.fixture
def limits(monkeypatch):
    """Rate limits and matching settings, regardless of the environment running the tests."""
    monkeypatch.setattr(config, "MAX_REPLIES_PER_HOUR", 20)
    monkeypatch.setattr(config, "AUTHOR_COOLDOWN_HOURS", 24)
    monkeypatch.setattr(config, "MAX_REPLIES_PER_SERVER_PER_HOUR", 5)
    monkeypatch.setattr(config, "REPLY_TO_MENTIONS", True)
    monkeypatch.setattr(config, "TRIGGER_MATCH", "substring")


def handler_for(watcher=None):
    return ReplyHandler(watcher or FakeWatcher(), BOT_ID)


def http_error(cls=discord.HTTPException, status=403, text="Missing Permissions"):
    return cls(SimpleNamespace(status=status, reason="Forbidden"), text)


# ─────────────────────────────────────────────
#  read_message
# ─────────────────────────────────────────────
class TestReadMessage:
    def test_server_message(self):
        msg = read_message(dc_message(message_id=42), BOT_ID)
        assert msg == IncomingMessage(
            message_id=42, text="can you help me with this", chat_id=500, chat_type="server",
            chat_title="Westeros fans", author_id=1, author="alice", author_is_bot=False,
            for_bot=False,
        )
        assert msg.key == "42"

    def test_dm_is_for_the_bot(self):
        msg = read_message(dc_message("hi", guild=None, channel_id=77), BOT_ID)
        assert (msg.for_bot, msg.chat_type, msg.chat_id, msg.chat_title) == (True, "dm", 77, None)

    def test_mention(self):
        msg = read_message(dc_message("hey <@999>", mentions=[user(BOT_ID, "my_bot", True)]), BOT_ID)
        assert msg.for_bot is True

    def test_mention_of_someone_else(self):
        msg = read_message(dc_message("hey <@5>", mentions=[user(5, "bob")]), BOT_ID)
        assert msg.for_bot is False

    def test_reply_to_the_bot(self):
        earlier = real_message_by(user(BOT_ID, "my_bot", True))
        assert read_message(dc_message("lol", replied_to=earlier), BOT_ID).for_bot is True

    def test_reply_to_someone_else(self):
        earlier = real_message_by(user(5, "bob"))
        assert read_message(dc_message("lol", replied_to=earlier), BOT_ID).for_bot is False

    def test_reply_to_deleted_message(self):
        """A reply whose original was deleted resolves to a DeletedReferencedMessage."""
        deleted = SimpleNamespace(id=1, channel_id=77, guild_id=500)
        assert read_message(dc_message("lol", replied_to=deleted), BOT_ID).for_bot is False

    def test_no_content_without_the_intent(self):
        """Without the Message Content intent, Discord sends an empty text."""
        assert read_message(dc_message(""), BOT_ID).text == ""

    def test_bot_author(self):
        msg = read_message(dc_message(author=user(7, "other_bot", is_bot=True)), BOT_ID)
        assert msg.author_is_bot is True

    def test_webhook_counts_as_bot(self):
        assert read_message(dc_message(webhook_id=123), BOT_ID).author_is_bot is True


# ─────────────────────────────────────────────
#  ReplyHandler
# ─────────────────────────────────────────────
@pytest.mark.usefixtures("limits")
class TestDecide:
    def test_keyword(self, fake_db):
        reply = handler_for().decide(incoming("help me please"))
        assert reply == Reply(response="Sure!", trigger="help me", source="keyword")

    def test_no_reply_without_trigger(self, fake_db):
        assert handler_for().decide(incoming("everything is fine")) is None
        fake_db.has_replied.assert_not_called()  # no DB work for ordinary messages

    def test_mention_without_trigger(self, fake_db):
        reply = handler_for().decide(incoming("hello there", for_bot=True))
        assert reply == Reply(response="Sure!", trigger=None, source="mention")

    def test_mention_with_trigger_counts_as_keyword(self, fake_db):
        assert handler_for().decide(incoming("help me", for_bot=True)).source == "keyword"

    def test_mentions_off(self, fake_db, monkeypatch):
        monkeypatch.setattr(config, "REPLY_TO_MENTIONS", False)
        assert handler_for().decide(incoming("hello there", for_bot=True)) is None
        assert handler_for().decide(incoming("help me", for_bot=True)) is not None

    # ── Authors ──
    def test_ignores_bots(self, fake_db):
        assert handler_for().decide(incoming("help me", is_bot=True)) is None

    def test_ignores_itself(self, fake_db):
        assert handler_for().decide(incoming("help me", author_id=BOT_ID)) is None

    def test_blocked_username_case_insensitive(self, fake_db):
        watcher = FakeWatcher(blocked_users=["Alice"])
        assert handler_for(watcher).decide(incoming("help me")) is None

    def test_blocked_user_id(self, fake_db):
        watcher = FakeWatcher(blocked_users=["123456789012345678"])
        msg = incoming("help me", author_id=123456789012345678, author="renamed")
        assert handler_for(watcher).decide(msg) is None

    def test_blocked_user_also_ignored_when_mentioning(self, fake_db):
        watcher = FakeWatcher(blocked_users=["alice"])
        assert handler_for(watcher).decide(incoming("hi", for_bot=True)) is None

    # ── Deduplication ──
    def test_skips_message_already_in_db(self, fake_db):
        fake_db.has_replied.return_value = True
        assert handler_for().decide(incoming("help me")) is None

    def test_does_not_reply_twice_in_same_session(self, fake_db):
        handler = handler_for()
        msg = incoming("help me")
        handler.record(msg, handler.decide(msg))
        assert handler.decide(msg) is None

    def test_session_cache_prevents_duplicate_when_db_save_fails(self, fake_db):
        fake_db.save_reply.side_effect = Exception("DB down")
        handler = handler_for()
        msg = incoming("help me")
        handler.record(msg, handler.decide(msg))  # error logged, not raised
        assert handler.decide(msg) is None

    def test_recent_cache_is_bounded(self, fake_db, monkeypatch):
        monkeypatch.setattr(ReplyHandler, "_RECENT_MAX", 3)
        handler = handler_for()
        for i in range(5):
            handler.record(incoming("help me", message_id=i), Reply("Sure!", "help me", "keyword"))
        assert list(handler._recent) == ["2", "3", "4"]

    # ── Responses ──
    def test_does_not_repeat_previous_response(self, fake_db):
        handler = handler_for(FakeWatcher(responses=["A", "B"]))
        replies = []
        for i in range(6):
            msg = incoming("help me", message_id=i)
            reply = handler.decide(msg)
            handler.record(msg, reply)
            replies.append(reply.response)
        assert all(a != b for a, b in zip(replies, replies[1:], strict=False))

    # ── Rate limits ──
    def test_hourly_cap(self, fake_db):
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "last_hour": 20}
        assert handler_for().decide(incoming("help me")) is None

    def test_author_cooldown(self, fake_db):
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "author_recent": 1}
        assert handler_for().decide(incoming("help me")) is None

    def test_no_author_cooldown_when_disabled(self, fake_db, monkeypatch):
        monkeypatch.setattr(config, "AUTHOR_COOLDOWN_HOURS", 0)
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "author_recent": 5}
        assert handler_for().decide(incoming("help me")) is not None

    def test_server_limit(self, fake_db):
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "chat_last_hour": 5}
        assert handler_for().decide(incoming("help me")) is None

    def test_server_limit_does_not_apply_to_dms(self, fake_db):
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "chat_last_hour": 5}
        assert handler_for().decide(incoming("help me", chat_type="dm", chat_id=77)) is not None

    def test_no_server_limit_when_disabled(self, fake_db, monkeypatch):
        monkeypatch.setattr(config, "MAX_REPLIES_PER_SERVER_PER_HOUR", 0)
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "chat_last_hour": 50}
        assert handler_for().decide(incoming("help me")) is not None

    def test_rate_limits_apply_to_mentions(self, fake_db):
        fake_db.recent_reply_counts.return_value = {**NO_LIMITS_HIT, "last_hour": 20}
        assert handler_for().decide(incoming("hi", for_bot=True)) is None

    def test_rate_limit_query_arguments(self, fake_db):
        handler_for().decide(incoming("help me", author_id=1, chat_id=500))
        fake_db.recent_reply_counts.assert_called_once_with(1, 500, 24)

    def test_limits_disabled_skip_query(self, fake_db, monkeypatch):
        monkeypatch.setattr(config, "MAX_REPLIES_PER_HOUR", 0)
        monkeypatch.setattr(config, "AUTHOR_COOLDOWN_HOURS", 0)
        monkeypatch.setattr(config, "MAX_REPLIES_PER_SERVER_PER_HOUR", 0)
        assert handler_for().decide(incoming("help me")) is not None
        fake_db.recent_reply_counts.assert_not_called()

    # ── Matching mode ──
    def test_word_mode(self, fake_db, monkeypatch):
        monkeypatch.setattr(config, "TRIGGER_MATCH", "word")
        watcher = FakeWatcher(trigger_words=["cat"])
        assert handler_for(watcher).decide(incoming("Catnip!")) is None
        assert handler_for(watcher).decide(incoming("a cat!")) is not None


@pytest.mark.usefixtures("limits")
class TestRecord:
    def test_saves_metadata(self, fake_db):
        handler_for().record(incoming("help me", message_id=42), Reply("Sure!", "help me", "keyword"))
        fake_db.save_reply.assert_called_once_with(
            "42", chat_id=500, chat_type="server", chat_title="Westeros fans",
            author_id=1, author="alice", trigger="help me", response="Sure!", source="keyword",
        )


# ─────────────────────────────────────────────
#  Discord glue
# ─────────────────────────────────────────────
@pytest.mark.usefixtures("limits")
class TestHandleMessage:
    def test_replies_without_pinging_and_records(self, fake_db):
        message = dc_message("help me!", message_id=7)
        asyncio.run(bot.handle_message(message, handler_for()))
        message.reply.assert_awaited_once_with("Sure!", mention_author=False)
        assert fake_db.save_reply.call_args.args == ("7",)

    def test_stays_quiet_without_trigger(self, fake_db):
        message = dc_message("nothing to see")
        asyncio.run(bot.handle_message(message, handler_for()))
        message.reply.assert_not_awaited()
        fake_db.save_reply.assert_not_called()

    @pytest.mark.parametrize("error", [
        http_error(discord.Forbidden), http_error(status=400, text="Unknown message"),
    ])
    def test_failed_send_is_not_recorded(self, fake_db, error):
        message = dc_message("help me")
        message.reply.side_effect = error
        handler = handler_for()
        asyncio.run(bot.handle_message(message, handler))  # logged, not raised
        fake_db.save_reply.assert_not_called()
        assert handler._last_response is None


class TestBotClient:
    def test_intents_follow_the_setting(self, monkeypatch):
        monkeypatch.setattr(config, "READ_MESSAGE_CONTENT", True)
        assert BotClient(FakeWatcher()).intents.message_content is True
        monkeypatch.setattr(config, "READ_MESSAGE_CONTENT", False)
        assert BotClient(FakeWatcher()).intents.message_content is False

    def test_never_pings_anyone(self):
        mentions = BotClient(FakeWatcher()).allowed_mentions
        assert (mentions.everyone, mentions.users, mentions.roles, mentions.replied_user) == \
            (False, False, False, False)

    def test_no_voice_warnings(self, caplog, monkeypatch):
        """The bot doesn't use voice, so missing voice libraries aren't worth a warning."""
        monkeypatch.setattr(discord.VoiceClient, "warn_nacl", True)
        monkeypatch.setattr(discord.VoiceClient, "warn_dave", True, raising=False)
        BotClient(FakeWatcher())
        assert "voice" not in caplog.text

    def test_setup_hook_creates_handler_and_keep_alive(self):
        client = BotClient(FakeWatcher())

        async def setup():
            await client.setup_hook()
            return client._keep_alive

        with patch.object(BotClient, "user", new_callable=PropertyMock,
                          return_value=SimpleNamespace(id=BOT_ID)), \
             patch.object(bot, "keep_alive", AsyncMock()) as keep_alive:
            task = asyncio.run(setup())
        assert client.handler.bot_id == BOT_ID
        assert task is not None
        keep_alive.assert_called_once_with(client, client.watcher)

    def test_on_message_uses_the_handler(self):
        client = BotClient(FakeWatcher())
        client.handler = handler_for()
        message = dc_message()
        with patch.object(bot, "handle_message", AsyncMock()) as handle:
            asyncio.run(client.on_message(message))
        handle.assert_awaited_once_with(message, client.handler)


# ─────────────────────────────────────────────
#  Keep-alive
# ─────────────────────────────────────────────
def fake_client(ready=True, closed=False, ws_open=True, has_ws=True):
    return SimpleNamespace(
        is_ready=lambda: ready, is_closed=lambda: closed,
        ws=SimpleNamespace(open=ws_open) if has_ws else None,
    )


class TestIsConnected:
    def test_connected(self):
        assert bot.is_connected(fake_client()) is True

    @pytest.mark.parametrize("state", [
        {"ready": False}, {"closed": True}, {"ws_open": False}, {"has_ws": False},
    ])
    def test_not_connected(self, state):
        assert bot.is_connected(fake_client(**state)) is False


class _Stop(Exception):
    """Raised by a patched sleep to end an endless loop in a test."""


def test_keep_alive_reloads_config_and_ticks_while_connected(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(config, "DB_POLL_INTERVAL", 10)
    monkeypatch.setattr(config, "AUTHOR_RETENTION_DAYS", 0)
    watcher = FakeWatcher()
    states = iter([True, False, False, True])
    sleep = AsyncMock(side_effect=[None, None, None, _Stop()])
    with patch.object(bot, "is_connected", lambda client: next(states)), \
         patch("discordbot.bot.asyncio.sleep", sleep), \
         patch.object(bot.bot_state, "tick") as tick, pytest.raises(_Stop):
        asyncio.run(bot.keep_alive(object(), watcher))
    assert watcher.reloads == 4
    assert tick.call_count == 2                   # only while connected
    assert caplog.text.count("Not connected to Discord") == 1   # logged once, not every loop
    assert "Connection to Discord is back" in caplog.text
    assert [c.args[0] for c in sleep.await_args_list] == [10, 10, 10, 10]


class TestForgetOldAuthors:
    def _run_keep_alive(self, monotonic_times):
        """Run keep_alive for one loop per time in *monotonic_times*."""
        sleep = AsyncMock(side_effect=[None] * (len(monotonic_times) - 1) + [_Stop()])
        with patch.object(bot, "is_connected", return_value=True), \
             patch.object(bot, "time", MagicMock(**{"monotonic.side_effect": monotonic_times})), \
             patch("discordbot.bot.asyncio.sleep", sleep), \
             patch.object(bot.bot_state, "tick"), pytest.raises(_Stop):
            asyncio.run(bot.keep_alive(object(), FakeWatcher()))

    def test_runs_at_start_and_then_once_a_day(self, monkeypatch, fake_db):
        monkeypatch.setattr(config, "AUTHOR_RETENTION_DAYS", 90)
        fake_db.forget_old_authors.return_value = 0
        day = bot.FORGET_AUTHORS_EVERY
        self._run_keep_alive([0, 10, day - 1, day, day + 10])
        assert fake_db.forget_old_authors.call_count == 2   # at 0 and at one day
        fake_db.forget_old_authors.assert_called_with(90)

    def test_off_when_zero(self, monkeypatch, fake_db):
        monkeypatch.setattr(config, "AUTHOR_RETENTION_DAYS", 0)
        self._run_keep_alive([0, 10])
        fake_db.forget_old_authors.assert_not_called()

    def test_logs_what_it_erased(self, monkeypatch, fake_db, caplog):
        caplog.set_level(logging.INFO)
        monkeypatch.setattr(config, "AUTHOR_RETENTION_DAYS", 90)
        fake_db.forget_old_authors.return_value = 3
        bot.forget_old_authors()
        assert "Erased the author of 3 replies older than 90 days" in caplog.text

    def test_database_error_does_not_stop_the_loop(self, monkeypatch, fake_db, caplog):
        monkeypatch.setattr(config, "AUTHOR_RETENTION_DAYS", 90)
        fake_db.forget_old_authors.side_effect = OSError("connection lost")
        self._run_keep_alive([0, 10])   # would raise OSError instead of _Stop if it escaped
        assert "Could not erase old authors" in caplog.text


# ─────────────────────────────────────────────
#  Startup
# ─────────────────────────────────────────────
class FakeClient:
    """Stands in for BotClient in run_async: start() raises or returns in turn."""

    def __init__(self, outcome, was_ready=False):
        self.start = AsyncMock(side_effect=outcome)
        self.was_ready = was_ready

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class TestRunAsync:
    @pytest.fixture
    def sleeps(self, monkeypatch):
        monkeypatch.setattr(config, "RETRY_PAUSE", 60)
        monkeypatch.setattr(config, "DISCORD_BOT_TOKEN", "s3cret-token")
        with patch.object(bot, "BotDataWatcher", return_value=FakeWatcher()), \
             patch("discordbot.bot.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
            yield mock_sleep

    @staticmethod
    def clients(*clients):
        made = list(clients)
        return lambda watcher: made.pop(0)

    def test_returns_when_closed_normally(self, sleeps):
        client = FakeClient(None)
        asyncio.run(bot.run_async(self.clients(client)))
        client.start.assert_awaited_once_with("s3cret-token")
        sleeps.assert_not_awaited()

    def test_wait_doubles_up_to_15_minutes(self, sleeps):
        failing = [FakeClient(discord.LoginFailure()) for _ in range(7)]
        asyncio.run(bot.run_async(self.clients(*failing, FakeClient(None))))
        assert [c.args[0] for c in sleeps.await_args_list] == [60, 120, 240, 480, 900, 900, 900]

    def test_wait_starts_over_after_a_working_connection(self, sleeps):
        clients = [FakeClient(OSError("down")), FakeClient(OSError("down")),
                   FakeClient(OSError("dropped"), was_ready=True), FakeClient(None)]
        asyncio.run(bot.run_async(self.clients(*clients)))
        assert [c.args[0] for c in sleeps.await_args_list] == [60, 120, 60]

    @pytest.mark.parametrize("error, message", [
        (discord.LoginFailure("Improper token has been passed."), "rejected the bot token"),
        (discord.PrivilegedIntentsRequired(None), "Message Content intent"),
        (OSError("Cannot connect to host discord.com"), "Could not reach Discord"),
        (discord.GatewayNotFound(), "Could not reach Discord"),
    ])
    def test_explains_failure_without_leaking_token(self, sleeps, caplog, error, message):
        asyncio.run(bot.run_async(self.clients(FakeClient(error), FakeClient(None))))
        assert message in caplog.text
        assert "retrying in 60s" in caplog.text
        assert "s3cret-token" not in caplog.text

    def test_other_errors_are_not_swallowed(self, sleeps):
        with pytest.raises(ValueError):
            asyncio.run(bot.run_async(self.clients(FakeClient(ValueError("bug")))))


def test_keyboard_interrupt_exits_cleanly(caplog):
    caplog.set_level(logging.INFO)
    with patch.object(bot, "run_async", MagicMock()), \
         patch.object(bot.asyncio, "run", side_effect=KeyboardInterrupt):
        bot.run()  # must not raise
    assert "stopped" in caplog.text
