"""
Discord Trigger Bot
───────────────────
Receives messages from the servers the bot is in and from direct messages.
When a message contains a trigger word, or is meant for the bot (an
@mention, a reply to one of its messages, or a DM), it replies with a random
pre-approved message, subject to rate limits, and records the reply.

How it is split up
──────────────────
discord.py is asynchronous (asyncio): one thread juggles many waiting tasks,
switching between them at each `await`. The database code is ordinary
blocking code, so the async functions here hand it to a worker thread with
asyncio.to_thread(), which keeps the bot responsive while a query runs.

  IncomingMessage   the facts about a message that the bot needs (plain data)
  ReplyHandler      decides whether and what to reply, and records replies
                    (no Discord calls, so it is easy to test)
  handle_message    the async glue: Discord message in, reply out
  BotClient         the discord.py client: connects, receives events
  run()             connects to Discord, retrying until it works
"""

import asyncio
import functools
import logging
import random
import re
import time
from collections import OrderedDict
from dataclasses import dataclass

import aiohttp
import discord

from discordbot import bot_state, config, db
from discordbot.watcher import BotDataWatcher

log = logging.getLogger(__name__)


# ─────────────────────────────────────────────
#  Trigger detection
# ─────────────────────────────────────────────
@functools.lru_cache(maxsize=32)
def _compile_triggers(
    triggers: tuple[str, ...], whole_words: bool,
) -> tuple[tuple[str, re.Pattern], ...]:
    """
    Compile each trigger into a case-insensitive regex. Any run of whitespace
    in a phrase matches any run of whitespace in the text.

    whole_words=False: matches anywhere ("cat" matches "Catnip", "help" matches "helpful")
    whole_words=True:  matches whole words/phrases only ("help me" matches "Help me!"
                       but not "help meat" or "helpme")
    """
    compiled = []
    for trigger in triggers:
        words = trigger.split()
        if not words:
            continue
        body = r"\s+".join(re.escape(w) for w in words)
        if whole_words:
            body = rf"(?<!\w){body}(?!\w)"
        compiled.append((trigger, re.compile(body, re.IGNORECASE)))
    return tuple(compiled)


def find_trigger(text: str, triggers: list[str], whole_words: bool | None = None) -> str | None:
    """
    Return the first trigger (in list order) found in *text*, or None.
    whole_words defaults to the TRIGGER_MATCH setting.
    """
    if whole_words is None:
        whole_words = config.TRIGGER_MATCH == "word"
    for trigger, pattern in _compile_triggers(tuple(triggers), whole_words):
        if pattern.search(text):
            return trigger
    return None


def contains_trigger(text: str, triggers: list[str], whole_words: bool | None = None) -> bool:
    return find_trigger(text, triggers, whole_words) is not None


def pick_response(responses: list[str], previous: str | None = None) -> str:
    """Pick a random response, avoiding an immediate repeat when possible."""
    choices = [r for r in responses if r != previous] or responses
    return random.choice(choices)


# ─────────────────────────────────────────────
#  Incoming messages
# ─────────────────────────────────────────────
@dataclass(frozen=True)
class IncomingMessage:
    """The parts of a Discord message the bot needs, as plain values."""

    message_id: int
    text: str
    chat_id: int                 # the server, or the DM channel
    chat_type: str               # "server" or "dm"
    chat_title: str | None       # server name; None for DMs
    author_id: int
    author: str                  # username
    author_is_bot: bool
    for_bot: bool                # an @mention, a reply to the bot, or a DM

    @property
    def key(self) -> str:
        """Unique ID of the message (Discord message IDs are unique everywhere)."""
        return str(self.message_id)


def read_message(message: discord.Message, bot_id: int) -> IncomingMessage:
    """Turn a Discord message into an IncomingMessage."""
    guild = message.guild
    reference = message.reference
    replied_to = reference.resolved if reference else None
    for_bot = (
        guild is None
        or any(user.id == bot_id for user in message.mentions)
        or (isinstance(replied_to, discord.Message) and replied_to.author.id == bot_id)
    )
    return IncomingMessage(
        message_id=message.id,
        text=message.content or "",
        chat_id=guild.id if guild else message.channel.id,
        chat_type="server" if guild else "dm",
        chat_title=guild.name if guild else None,
        author_id=message.author.id,
        author=message.author.name,
        # Webhook messages (e.g. from other integrations) count as bots too
        author_is_bot=message.author.bot or message.webhook_id is not None,
        for_bot=for_bot,
    )


# ─────────────────────────────────────────────
#  Deciding and recording replies
# ─────────────────────────────────────────────
@dataclass(frozen=True)
class Reply:
    response: str
    trigger: str | None  # the matched word for "keyword", None for "mention"
    source: str          # "keyword" or "mention"


class ReplyHandler:
    """Decides whether to reply to a message, and records replies. Blocking (uses the DB)."""

    _RECENT_MAX = 10_000

    def __init__(self, watcher: BotDataWatcher, bot_id: int) -> None:
        self.watcher = watcher
        self.bot_id = bot_id
        self._recent: OrderedDict[str, None] = OrderedDict()  # bounded in-session dedupe cache
        self._last_response: str | None = None

    def _remember(self, key: str) -> None:
        self._recent[key] = None
        if len(self._recent) > self._RECENT_MAX:
            self._recent.popitem(last=False)

    def _author_allowed(self, msg: IncomingMessage) -> bool:
        if msg.author_is_bot or msg.author_id == self.bot_id:
            return False  # never talk to other bots (or itself): they could reply forever
        if self.watcher.is_blocked(msg.author, str(msg.author_id)):
            log.info("Skipping blocked user %s", msg.author)
            return False
        return True

    def _rate_limit_reason(self, msg: IncomingMessage) -> str | None:
        per_hour, cooldown, per_server = (
            config.MAX_REPLIES_PER_HOUR,
            config.AUTHOR_COOLDOWN_HOURS,
            config.MAX_REPLIES_PER_SERVER_PER_HOUR,
        )
        if not (per_hour or cooldown or per_server):
            return None

        counts = db.recent_reply_counts(msg.author_id, msg.chat_id, cooldown)
        if per_hour and counts["last_hour"] >= per_hour:
            return f"hourly cap of {per_hour} replies reached"
        if cooldown and counts["author_recent"] > 0:
            return f"already replied to {msg.author} in the last {cooldown:g}h"
        if per_server and msg.chat_type == "server" and counts["chat_last_hour"] >= per_server:
            return f"server limit of {per_server} replies an hour reached"
        return None

    def decide(self, msg: IncomingMessage) -> Reply | None:
        """The reply to send, or None to stay quiet."""
        if not self._author_allowed(msg):
            return None

        trigger = find_trigger(msg.text, self.watcher.trigger_words)
        if trigger is not None:
            source = "keyword"
        elif msg.for_bot and config.REPLY_TO_MENTIONS:
            source = "mention"
        else:
            return None

        if msg.key in self._recent or db.has_replied(msg.key):
            return None

        what = "a mention" if trigger is None else repr(trigger)
        reason = self._rate_limit_reason(msg)
        if reason:
            log.info("Got %s in message %s, not replying: %s", what, msg.key, reason)
            return None

        where = msg.chat_title or "a DM"
        log.info("Got %s in message %s from %s in %s", what, msg.key, msg.author, where)
        return Reply(pick_response(self.watcher.responses, self._last_response), trigger, source)

    def record(self, msg: IncomingMessage, reply: Reply) -> None:
        """Remember a reply that was sent, in memory and in the DB."""
        self._remember(msg.key)
        self._last_response = reply.response
        try:
            db.save_reply(
                msg.key,
                chat_id=msg.chat_id,
                chat_type=msg.chat_type,
                chat_title=msg.chat_title,
                author_id=msg.author_id,
                author=msg.author,
                trigger=reply.trigger,
                response=reply.response,
                source=reply.source,
            )
        except Exception:
            # The reply is already sent; the in-memory cache still prevents
            # a duplicate this session.
            log.exception("Replied to %s but failed to record it in the DB", msg.key)


# ─────────────────────────────────────────────
#  Discord glue (async)
# ─────────────────────────────────────────────
async def handle_message(message: discord.Message, handler: ReplyHandler) -> None:
    """Called for every message the bot can see: decide, reply, record."""
    msg = read_message(message, handler.bot_id)
    reply = await asyncio.to_thread(handler.decide, msg)
    if reply is None:
        return

    try:
        # Replying links to the original message. mention_author=False: don't
        # ping them (the client also blocks @everyone, roles and users).
        await message.reply(reply.response, mention_author=False)
    except discord.HTTPException as err:
        # E.g. no permission to write in the channel, or the message was
        # deleted. Not recorded, so it doesn't count towards rate limits.
        log.warning("Could not reply to %s: %s", msg.key, err)
        return

    log.info("Replied to %s: %r", msg.key, reply.response[:60])
    await asyncio.to_thread(handler.record, msg, reply)


def is_connected(client: discord.Client) -> bool:
    """True if the client has logged in and its gateway connection is open."""
    ws = client.ws
    return client.is_ready() and not client.is_closed() and ws is not None and ws.open


# How often to erase old authors (see forget_old_authors)
FORGET_AUTHORS_EVERY = 24 * 3600


def forget_old_authors() -> None:
    """Erase who sent messages older than AUTHOR_RETENTION_DAYS from the reply history."""
    try:
        erased = db.forget_old_authors(config.AUTHOR_RETENTION_DAYS)
    except Exception as e:  # a database hiccup must not stop keep_alive; it runs again tomorrow
        log.warning("Could not erase old authors from the reply history: %s", e)
        return
    if erased:
        log.info("Erased the author of %d repl%s older than %d days",
                 erased, "y" if erased == 1 else "ies", config.AUTHOR_RETENTION_DAYS)


async def keep_alive(client: discord.Client, watcher: BotDataWatcher) -> None:
    """
    Forever: pick up config changes, record a heartbeat while connected, and
    once a day erase old authors. discord.py reconnects by itself after a
    dropped connection; if that takes longer than bot_state.HEARTBEAT_TIMEOUT,
    /health reports the bot as down.
    """
    was_connected = True
    last_forget = None  # time.monotonic() of the last run; None = not yet
    while True:
        await asyncio.to_thread(watcher.check_reload)
        now = time.monotonic()
        if config.AUTHOR_RETENTION_DAYS > 0 and (
            last_forget is None or now - last_forget >= FORGET_AUTHORS_EVERY
        ):
            last_forget = now
            await asyncio.to_thread(forget_old_authors)
        connected = is_connected(client)
        if connected:
            bot_state.tick()
        if connected != was_connected:
            if connected:
                log.info("Connection to Discord is back")
            else:
                log.warning("Not connected to Discord (discord.py keeps trying to reconnect)")
        was_connected = connected
        await asyncio.sleep(max(config.DB_POLL_INTERVAL, 1))


class BotClient(discord.Client):
    """The discord.py client: what to receive, and what to do with it."""

    def __init__(self, watcher: BotDataWatcher) -> None:
        # The bot never joins voice channels, so skip discord.py's startup
        # warnings about missing voice libraries (they'd look like problems
        # to anyone, or any alert, watching the logs).
        discord.VoiceClient.warn_nacl = False
        discord.VoiceClient.warn_dave = False

        # Intents say which events Discord sends the bot. Reading the text of
        # messages that don't mention it ("message content") is a privileged
        # intent that must also be turned on in the Developer Portal.
        intents = discord.Intents.default()
        intents.message_content = config.READ_MESSAGE_CONTENT
        super().__init__(
            intents=intents,
            # Quotes can never ping @everyone, roles or users
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.watcher = watcher
        self.handler: ReplyHandler | None = None
        self.was_ready = False
        self._keep_alive: asyncio.Task | None = None

    async def setup_hook(self) -> None:
        """Runs once after logging in, before connecting to the gateway."""
        self.handler = ReplyHandler(self.watcher, self.user.id)
        self._keep_alive = asyncio.create_task(keep_alive(self, self.watcher))

    async def on_ready(self) -> None:
        self.was_ready = True
        log.info("Connected as %s, in %d server(s)", self.user, len(self.guilds))

    async def on_message(self, message: discord.Message) -> None:
        if self.handler is not None:
            await handle_message(message, self.handler)

    async def close(self) -> None:
        if self._keep_alive is not None:
            self._keep_alive.cancel()
        await super().close()


# ─────────────────────────────────────────────
#  Startup
# ─────────────────────────────────────────────
# Longest wait between start attempts (the wait doubles from RETRY_PAUSE)
_RETRY_MAX = 15 * 60

_NETWORK_ERRORS = (OSError, aiohttp.ClientError, discord.GatewayNotFound, discord.DiscordServerError)
_START_ERRORS = (discord.LoginFailure, discord.PrivilegedIntentsRequired, *_NETWORK_ERRORS)


def _start_failure(err: Exception) -> str:
    """A log message explaining why connecting to Discord failed."""
    if isinstance(err, discord.LoginFailure):
        return ("Discord rejected the bot token: check DISCORD_BOT_TOKEN (Developer Portal → "
                "your application → Bot → Reset Token)")
    if isinstance(err, discord.PrivilegedIntentsRequired):
        return ("Discord refused the Message Content intent: turn it on in the Developer Portal "
                "(your application → Bot → Message Content Intent), or set "
                "READ_MESSAGE_CONTENT=false to answer only mentions, replies and DMs")
    return f"Could not reach Discord ({err})"


async def run_async(make_client=BotClient) -> None:
    """
    Connect to Discord and run until stopped. When the token is rejected, the
    Message Content intent isn't allowed, or Discord can't be reached, wait
    and try again with a new client. The wait doubles after each failure, up
    to _RETRY_MAX, and the process stays up (Web UI reachable) instead of
    exiting and being restarted by Docker over and over.
    """
    watcher = await asyncio.to_thread(BotDataWatcher)
    log.info("Trigger words (%s match): %s", config.TRIGGER_MATCH, watcher.trigger_words)
    log.info("Reading message text for trigger words: %s",
             "yes" if config.READ_MESSAGE_CONTENT else "no (mentions, replies and DMs only)")
    log.info("Authors kept in the reply history for: %s",
             f"{config.AUTHOR_RETENTION_DAYS} days" if config.AUTHOR_RETENTION_DAYS > 0 else "ever")
    log.info("(Edit config via the Web UI — changes apply without restart)")

    first_pause = max(config.RETRY_PAUSE, 1)
    delay = first_pause
    while True:
        client = make_client(watcher)
        try:
            async with client:
                await client.start(config.DISCORD_BOT_TOKEN)
            return  # closed on purpose
        except _START_ERRORS as err:
            if client.was_ready:
                delay = first_pause  # it had been working: start the backoff over
            log.error("%s — retrying in %ds", _start_failure(err), delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, _RETRY_MAX)


def run() -> None:
    try:
        asyncio.run(run_async())
    except KeyboardInterrupt:
        log.info("Bot stopped by user.")
