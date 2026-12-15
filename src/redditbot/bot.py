"""
Reddit Trigger Bot
──────────────────
Monitors a list of subreddits for trigger words in new comments.
When a trigger is found, it replies with a random pre-approved message
(subject to rate limits) and records the comment so it never replies twice.
"""

import functools
import logging
import random
import re
import time
from collections import OrderedDict

import praw
import praw.exceptions
import prawcore
from praw.models.util import stream_generator

from redditbot import bot_state, config, db
from redditbot.watcher import BotDataWatcher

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
#  Reddit client
# ─────────────────────────────────────────────
def build_reddit() -> praw.Reddit:
    """Instantiate and return an authenticated Reddit client."""
    missing = config.missing_credentials()
    if missing:
        raise RuntimeError(f"Missing Reddit credentials: {', '.join(missing)} (set them in .env)")

    reddit = praw.Reddit(
        client_id=config.REDDIT_CLIENT_ID,
        client_secret=config.REDDIT_CLIENT_SECRET,
        username=config.REDDIT_USERNAME,
        password=config.REDDIT_PASSWORD,
        user_agent=config.REDDIT_USER_AGENT,
    )
    log.info("Authenticated as u/%s", reddit.user.me())
    return reddit


# Longest wait between login attempts (the wait doubles from STREAM_PAUSE_ON_ERROR)
_LOGIN_RETRY_MAX = 15 * 60

_CREDENTIALS_HINT = (
    "check REDDIT_CLIENT_ID, REDDIT_CLIENT_SECRET, REDDIT_USERNAME (without u/) and "
    "REDDIT_PASSWORD, that the Reddit app is a 'script' app listed under that account, "
    "and that the account doesn't use two-factor authentication"
)


def _login_failure(err: prawcore.exceptions.PrawcoreException) -> str:
    """A log message explaining why logging in to Reddit failed."""
    if isinstance(err, prawcore.exceptions.OAuthException):
        return f"Reddit rejected the username or password ({err}): {_CREDENTIALS_HINT}"
    if isinstance(err, prawcore.exceptions.ServerError | prawcore.exceptions.TooManyRequests):
        return f"Reddit is unavailable or busy ({err})"
    if isinstance(err, prawcore.exceptions.ResponseException):
        if err.response.status_code == 401:
            return f"Reddit rejected the app's client ID or secret ({err}): {_CREDENTIALS_HINT}"
        return f"Reddit refused the login ({err})"
    return f"Could not reach Reddit ({err})"


def login_with_retry() -> praw.Reddit:
    """
    build_reddit(), retried until it works. The wait doubles after each failure,
    up to _LOGIN_RETRY_MAX, so bad credentials don't hammer Reddit's login, and
    the process stays up (Web UI reachable) instead of exiting and restarting.
    """
    delay = max(config.STREAM_PAUSE_ON_ERROR, 1)
    while True:
        try:
            return build_reddit()
        except prawcore.exceptions.PrawcoreException as err:
            log.error("Login failed: %s — retrying in %ds", _login_failure(err), delay)
        time.sleep(delay)
        delay = min(delay * 2, _LOGIN_RETRY_MAX)


# pause_after=-1 makes a stream yield None at the end of every poll, so the main
# loop can take turns between streams and keep ticking (heartbeat + hot-reload)
# even on quiet subreddits. PRAW then does no waiting of its own: run() sleeps.
_PAUSE_EVERY_POLL = -1


def build_stream(reddit: praw.Reddit, subreddits: list[str]):
    """Stream of new comments in the given subreddits."""
    subreddit_str = "+".join(subreddits)
    log.info("📡 Opening stream for: r/%s", subreddit_str)
    return reddit.subreddit(subreddit_str).stream.comments(
        skip_existing=True, pause_after=_PAUSE_EVERY_POLL,
    )


def build_mention_stream(reddit: praw.Reddit):
    """
    Stream of comments that tag the bot (u/<username>) anywhere on Reddit, read
    from the bot's inbox. Mentions that arrived before startup are skipped.
    """
    log.info("📬 Watching the inbox for username mentions")
    return stream_generator(
        reddit.inbox.mentions, skip_existing=True, pause_after=_PAUSE_EVERY_POLL,
    )


# ─────────────────────────────────────────────
#  Comment handling
# ─────────────────────────────────────────────
class CommentHandler:
    """Decides whether to reply to a comment, replies, and records it."""

    _RECENT_MAX = 10_000

    def __init__(self, watcher: BotDataWatcher, bot_username: str) -> None:
        self.watcher = watcher
        self.bot_username = bot_username.lower()
        self._recent: OrderedDict[str, None] = OrderedDict()  # bounded in-session dedupe cache
        self._last_response: str | None = None

    def _remember(self, comment_id: str) -> None:
        self._recent[comment_id] = None
        if len(self._recent) > self._RECENT_MAX:
            self._recent.popitem(last=False)

    def _rate_limit_reason(self, author: str | None, submission_id: str | None) -> str | None:
        per_hour, cooldown, per_thread = (
            config.MAX_REPLIES_PER_HOUR,
            config.AUTHOR_COOLDOWN_HOURS,
            config.MAX_REPLIES_PER_SUBMISSION,
        )
        if not (per_hour or cooldown or per_thread):
            return None

        counts = db.recent_reply_counts(author, submission_id, cooldown)
        if per_hour and counts["last_hour"] >= per_hour:
            return f"hourly cap of {per_hour} replies reached"
        if cooldown and author and counts["author_recent"] > 0:
            return f"already replied to u/{author} in the last {cooldown:g}h"
        if per_thread and submission_id and counts["in_submission"] >= per_thread:
            return f"thread limit of {per_thread} replies reached"
        return None

    @property
    def mention_label(self) -> str:
        """How a mention is shown in logs, in place of a trigger word."""
        return f"u/{self.bot_username}"

    def _author_allowed(self, author: str | None) -> bool:
        if not author:
            return True  # deleted account
        author_lower = author.lower()
        if author_lower == self.bot_username or author_lower in config.IGNORED_AUTHORS:
            return False
        if self.watcher.is_blocked(author):
            log.info("Skipping blocked user u/%s", author)
            return False
        return True

    def handle(self, comment) -> bool:
        """Process a comment from a watched subreddit. Returns True if the bot replied."""
        author = comment.author.name if comment.author else None
        if not self._author_allowed(author):
            return False

        trigger = find_trigger(comment.body, self.watcher.trigger_words)
        if trigger is None:
            return False
        return self._reply(comment, author, trigger, source="keyword")

    def handle_mention(self, comment) -> bool:
        """Process a comment that tags the bot. No trigger word needed. Returns True if replied."""
        author = comment.author.name if comment.author else None
        if not self._author_allowed(author):
            return False
        return self._reply(comment, author, None, source="mention")

    def _reply(self, comment, author: str | None, trigger: str | None, source: str) -> bool:
        """Dedupe, apply rate limits, reply and record. Returns True if the bot replied.

        trigger is the matched word for source "keyword", None for "mention".
        """
        if comment.id in self._recent or db.has_replied(comment.id):
            return False

        what = self.mention_label if trigger is None else trigger

        submission_id = getattr(comment, "link_id", None)
        reason = self._rate_limit_reason(author, submission_id)
        if reason:
            log.info("Trigger %r in comment %s, not replying: %s", what, comment.id, reason)
            return False

        response = pick_response(self.watcher.responses, self._last_response)
        log.info(
            "Trigger %r found in comment %s by u/%s in r/%s",
            what, comment.id, author, comment.subreddit,
        )

        try:
            comment.reply(response)
        except (praw.exceptions.RedditAPIException, prawcore.exceptions.Forbidden) as err:
            # E.g. the comment was deleted since we fetched it, the thread is
            # locked, we're rate-limited or banned. Not recorded, so it doesn't
            # count towards rate limits. The stream never yields the same
            # comment twice, so it is skipped for good, not retried.
            log.warning("Could not reply to %s: %s", comment.id, err)
            return False

        log.info("Replied to comment %s: %r", comment.id, response[:60])
        self._remember(comment.id)
        self._last_response = response

        try:
            db.save_replied_id(
                comment.id,
                subreddit=str(comment.subreddit),
                trigger=trigger,
                author=author,
                response=response,
                submission_id=submission_id,
                source=source,
            )
        except Exception:
            # The reply is already posted; the in-memory cache still prevents
            # a duplicate this session.
            log.exception("Replied to %s but failed to record it in the DB", comment.id)

        return True


# ─────────────────────────────────────────────
#  Main loop
# ─────────────────────────────────────────────
# Pause between polls while comments keep arriving, to spread requests out
_BUSY_POLL_SLEEP = 1.0


def _drain(stream, handle) -> bool:
    """
    Handle items from *stream* until it signals the end of a poll (None).
    Returns True if there was anything new.
    """
    got_any = False
    for item in stream:
        bot_state.tick()
        if item is None:
            break
        got_any = True
        handle(item)
    return got_any


def _poll(reddit: praw.Reddit, watcher: BotDataWatcher, handler: CommentHandler) -> None:
    """Take turns polling subreddit comments and (optionally) mentions, forever."""
    active_subreddits = list(watcher.subreddits)
    comments = build_stream(reddit, active_subreddits)
    mentions = build_mention_stream(reddit) if config.REPLY_TO_MENTIONS else None

    while True:
        got_any = _drain(comments, handler.handle)
        if mentions is not None:
            got_any = _drain(mentions, handler.handle_mention) or got_any

        if watcher.check_reload() and watcher.subreddits != active_subreddits:
            log.info(
                "🔄 Subreddit list changed %s → %s — restarting stream.",
                active_subreddits, watcher.subreddits,
            )
            active_subreddits = list(watcher.subreddits)
            comments = build_stream(reddit, active_subreddits)
            continue

        time.sleep(_BUSY_POLL_SLEEP if got_any else config.STREAM_IDLE_SLEEP)


def run() -> None:
    try:
        reddit = login_with_retry()
        watcher = BotDataWatcher()
        handler = CommentHandler(watcher, config.REDDIT_USERNAME)

        log.info("Trigger words (%s match): %s", config.TRIGGER_MATCH, watcher.trigger_words)
        log.info("Replying to u/%s mentions: %s", config.REDDIT_USERNAME,
                 "yes" if config.REPLY_TO_MENTIONS else "no")
        log.info("(Edit config via the Web UI — changes apply without restart)")

        while True:
            try:
                _poll(reddit, watcher, handler)

            except prawcore.exceptions.ServerError as e:
                log.error("Reddit server error: %s — retrying in %ds", e, config.STREAM_PAUSE_ON_ERROR)
                time.sleep(config.STREAM_PAUSE_ON_ERROR)

            except prawcore.exceptions.RequestException as e:
                log.error("Network error: %s — retrying in %ds", e, config.STREAM_PAUSE_ON_ERROR)
                time.sleep(config.STREAM_PAUSE_ON_ERROR)

            except Exception as e:
                log.exception("Unexpected error: %s — retrying in %ds", e, config.STREAM_PAUSE_ON_ERROR)
                time.sleep(config.STREAM_PAUSE_ON_ERROR)

    except KeyboardInterrupt:
        log.info("Bot stopped by user.")
