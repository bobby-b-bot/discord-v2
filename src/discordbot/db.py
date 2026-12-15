"""
db.py — Postgres persistence layer for the Discord bot.

Schema (auto-created on startup):

  bot_config
  ──────────
  key        TEXT PRIMARY KEY  -- 'trigger_words' | 'responses' | 'blocked_users'
  value      JSONB NOT NULL    -- JSON array of strings
  updated_at TIMESTAMPTZ       -- set on every write (drives hot-reload)

  replied_messages
  ────────────────
  message_key TEXT PRIMARY KEY -- Discord message ID
  chat_id     BIGINT           -- the server, or the DM channel
  chat_type   TEXT             -- 'server' | 'dm'
  chat_title  TEXT             -- server name; NULL for DMs
  author_id   BIGINT           -- Discord user ID of the sender (erased after AUTHOR_RETENTION_DAYS)
  author      TEXT             -- their username (erased with author_id)
  source      TEXT             -- 'keyword' (trigger word) | 'mention' (addressed to the bot)
  trigger, response TEXT       -- trigger is NULL for mentions
  replied_at  TIMESTAMPTZ DEFAULT now()
"""

import json
import logging
import os

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from discordbot import defaults

log = logging.getLogger(__name__)

_pool: ConnectionPool | None = None

CONFIG_KEYS = ("trigger_words", "responses", "blocked_users")

# Why the bot replied: a trigger word matched, or the message was meant for it.
SOURCES = ("keyword", "mention")

_DDL = """
CREATE TABLE IF NOT EXISTS bot_config (
    key        TEXT PRIMARY KEY,
    value      JSONB        NOT NULL,
    updated_at TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS replied_messages (
    message_key TEXT        PRIMARY KEY,
    chat_id     BIGINT      NOT NULL,
    chat_type   TEXT,
    chat_title  TEXT,
    author_id   BIGINT,
    author      TEXT,
    source      TEXT        NOT NULL DEFAULT 'keyword',
    trigger     TEXT,
    response    TEXT,
    replied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_replied_at     ON replied_messages (replied_at);
CREATE INDEX IF NOT EXISTS idx_replied_author ON replied_messages (author_id);
CREATE INDEX IF NOT EXISTS idx_replied_chat   ON replied_messages (chat_id);
"""


# ─────────────────────────────────────────────
#  Init
# ─────────────────────────────────────────────
def init() -> None:
    """Open the connection pool, create tables, and seed defaults."""
    global _pool
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise RuntimeError(
            "DATABASE_URL environment variable is not set. "
            "Add it to your .env file, e.g.:\n"
            "  DATABASE_URL=postgresql://user:pass@localhost:5432/discord_bot"
        )

    log.info("Connecting to Postgres…")
    _pool = ConnectionPool(dsn, min_size=1, max_size=5, kwargs=_connect_kwargs(), open=True)

    with _pool.connection() as conn:
        conn.execute(_DDL)
        _seed_defaults(conn)

    log.info("Database ready.")


def _connect_kwargs() -> dict:
    """
    Settings for each connection. DATABASE_PASSWORD, when set, is passed on its
    own instead of inside DATABASE_URL (and wins over a password there): in a
    URL, characters such as % @ / : # would break it, and the error would show
    part of the password in the logs. Docker Compose sets it from POSTGRES_PASSWORD.
    """
    kwargs = {"row_factory": dict_row}
    password = os.environ.get("DATABASE_PASSWORD", "")
    if password:
        kwargs["password"] = password
    return kwargs


def _seed_defaults(conn) -> None:
    """
    Insert the first-run config (from the defaults file, see defaults.py) for
    keys that don't exist yet. An existing config is never overwritten.
    """
    seed = defaults.load()["config"]
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO bot_config (key, value) VALUES (%s, %s) ON CONFLICT (key) DO NOTHING",
            [(key, json.dumps(value)) for key, value in seed.items()],
        )


def _get_pool() -> ConnectionPool:
    if _pool is None:
        raise RuntimeError("Database not initialised — call db.init() first.")
    return _pool


def ping() -> None:
    """Raise if the database is unreachable."""
    with _get_pool().connection() as conn:
        conn.execute("SELECT 1")


# ─────────────────────────────────────────────
#  Bot config
# ─────────────────────────────────────────────
def load_bot_data() -> tuple[list[str], list[str], list[str]]:
    """Return (trigger_words, responses, blocked_users) from the DB."""
    with _get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT key, value FROM bot_config WHERE key = ANY(%s)",
            (list(CONFIG_KEYS),),
        ).fetchall()

    data = {row["key"]: row["value"] for row in rows}
    for k in ("trigger_words", "responses"):
        if not data.get(k):
            raise ValueError(f"Bot config key '{k}' is missing or empty in the database.")
    blocked_users = data.get("blocked_users") or []

    log.debug(
        "Loaded config — %d trigger(s), %d response(s), %d blocked user(s)",
        len(data["trigger_words"]), len(data["responses"]), len(blocked_users),
    )
    return data["trigger_words"], data["responses"], blocked_users


def save_bot_data(
    trigger_words: list[str],
    responses:     list[str],
    blocked_users: list[str] | None = None,
) -> None:
    """Upsert all config keys in a single transaction."""
    updates = {
        "trigger_words": trigger_words,
        "responses":     responses,
        "blocked_users": blocked_users or [],
    }
    with _get_pool().connection() as conn, conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO bot_config (key, value, updated_at)
            VALUES (%s, %s, now())
            ON CONFLICT (key) DO UPDATE
                SET value = EXCLUDED.value, updated_at = now()
            """,
            [(key, json.dumps(value)) for key, value in updates.items()],
        )
    log.info("Bot config saved to DB.")


def get_config_updated_at() -> dict[str, float]:
    """Return {key: unix_timestamp} for all config rows (used for change detection)."""
    with _get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT key, EXTRACT(EPOCH FROM updated_at) AS ts FROM bot_config"
        ).fetchall()
    return {row["key"]: float(row["ts"]) for row in rows}


# ─────────────────────────────────────────────
#  Replied messages
# ─────────────────────────────────────────────
def has_replied(message_key: str) -> bool:
    with _get_pool().connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM replied_messages WHERE message_key = %s", (message_key,)
        ).fetchone()
    return row is not None


def save_reply(
    message_key: str,
    chat_id:     int,
    chat_type:   str | None = None,
    chat_title:  str | None = None,
    author_id:   int | None = None,
    author:      str | None = None,
    trigger:     str | None = None,
    response:    str | None = None,
    source:      str = "keyword",
) -> None:
    """Persist a reply with metadata (no-op if already present).

    source is 'keyword' (a trigger word matched) or 'mention' (the message was
    meant for the bot).
    """
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}, got {source!r}")
    with _get_pool().connection() as conn:
        conn.execute(
            """
            INSERT INTO replied_messages
                (message_key, chat_id, chat_type, chat_title, author_id, author,
                 trigger, response, source)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (message_key) DO NOTHING
            """,
            (message_key, chat_id, chat_type, chat_title, author_id, author,
             trigger, response, source),
        )


def recent_reply_counts(
    author_id: int | None,
    chat_id: int | None,
    author_window_hours: float,
) -> dict[str, int]:
    """
    Counts used for rate limiting:
      last_hour      — replies in the past hour (all chats)
      author_recent  — replies to *author_id* within author_window_hours
      chat_last_hour — replies in the chat *chat_id* in the past hour
    """
    author_secs = float(author_window_hours) * 3600
    with _get_pool().connection() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE replied_at > now() - interval '1 hour')
                    AS last_hour,
                COUNT(*) FILTER (WHERE author_id = %(author)s::bigint
                                   AND replied_at > now() - make_interval(secs => %(author_secs)s::float8))
                    AS author_recent,
                COUNT(*) FILTER (WHERE chat_id = %(chat)s::bigint
                                   AND replied_at > now() - interval '1 hour')
                    AS chat_last_hour
            FROM replied_messages
            WHERE replied_at > now() - make_interval(secs => %(scan_secs)s::float8)
            """,
            {
                "author": author_id,
                "chat": chat_id,
                "author_secs": author_secs,
                "scan_secs": max(author_secs, 3600.0),
            },
        ).fetchone()
    return {k: int(row[k]) for k in ("last_hour", "author_recent", "chat_last_hour")}


def forget_old_authors(days: int) -> int:
    """
    Erase who sent the messages replied to more than *days* days ago (user ID
    and username), keeping the rest of each row for the statistics. Returns
    how many rows were changed.
    """
    with _get_pool().connection() as conn:
        cur = conn.execute(
            """
            UPDATE replied_messages SET author_id = NULL, author = NULL
            WHERE replied_at < now() - make_interval(days => %s::int)
              AND (author_id IS NOT NULL OR author IS NOT NULL)
            """,
            (days,),
        )
        return cur.rowcount


# ─────────────────────────────────────────────
#  Analytics queries
# ─────────────────────────────────────────────
def stats_overview() -> dict:
    """High-level totals."""
    with _get_pool().connection() as conn:
        row = conn.execute("""
            SELECT
                COUNT(*)                  AS total_replies,
                COUNT(*) FILTER (WHERE source = 'keyword') AS keyword_replies,
                COUNT(*) FILTER (WHERE source = 'mention') AS mention_replies,
                COUNT(DISTINCT chat_id) FILTER (WHERE chat_type = 'server') AS unique_servers,
                COUNT(DISTINCT author_id) AS unique_authors,
                MIN(replied_at)           AS first_reply,
                MAX(replied_at)           AS last_reply
            FROM replied_messages
        """).fetchone()
    return {
        "total_replies":   row["total_replies"],
        "keyword_replies": row["keyword_replies"],
        "mention_replies": row["mention_replies"],
        "unique_servers":  row["unique_servers"],
        "unique_authors":  row["unique_authors"],
        "first_reply":     row["first_reply"].isoformat() if row["first_reply"] else None,
        "last_reply":      row["last_reply"].isoformat()  if row["last_reply"]  else None,
    }


# All DMs are counted together, so the chart doesn't list people.
PRIVATE_CHATS_LABEL = "Direct messages"


def stats_by_chat(limit: int = 10) -> list[dict]:
    """Reply count per server (by its latest name), with DMs as one row; descending."""
    with _get_pool().connection() as conn:
        rows = conn.execute("""
            WITH per_chat AS (
                SELECT CASE WHEN chat_type = 'dm' THEN NULL ELSE chat_id END AS chat,
                       COUNT(*) AS replies
                FROM replied_messages
                GROUP BY 1
            ),
            latest_title AS (
                SELECT DISTINCT ON (chat_id) chat_id, chat_title
                FROM replied_messages
                WHERE chat_type <> 'dm'
                ORDER BY chat_id, replied_at DESC
            )
            SELECT COALESCE(t.chat_title, p.chat::text, %(private)s) AS chat, p.replies
            FROM per_chat p
            LEFT JOIN latest_title t ON t.chat_id = p.chat
            ORDER BY p.replies DESC, chat
            LIMIT %(limit)s
        """, {"private": PRIVATE_CHATS_LABEL, "limit": limit}).fetchall()
    return [{"chat": r["chat"], "replies": r["replies"]} for r in rows]


def stats_by_trigger(limit: int = 10) -> list[dict]:
    """Which trigger words fire most often."""
    with _get_pool().connection() as conn:
        rows = conn.execute("""
            SELECT trigger, COUNT(*) AS hits
            FROM replied_messages
            WHERE trigger IS NOT NULL
            GROUP BY trigger
            ORDER BY hits DESC
            LIMIT %s
        """, (limit,)).fetchall()
    return [{"trigger": r["trigger"], "hits": r["hits"]} for r in rows]


def stats_by_hour(tz: str = "UTC") -> list[dict]:
    """Reply count grouped by hour-of-day (0–23) in timezone *tz*."""
    with _get_pool().connection() as conn:
        rows = conn.execute("""
            SELECT EXTRACT(HOUR FROM replied_at AT TIME ZONE %(tz)s::text)::int AS hour,
                   COUNT(*) AS replies
            FROM replied_messages
            GROUP BY hour
        """, {"tz": tz}).fetchall()
    data = {r["hour"]: r["replies"] for r in rows}
    return [{"hour": h, "replies": data.get(h, 0)} for h in range(24)]


def stats_by_day_of_week(tz: str = "UTC") -> list[dict]:
    """Reply count grouped by ISO day of week (1=Mon … 7=Sun) in timezone *tz*."""
    days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    with _get_pool().connection() as conn:
        rows = conn.execute("""
            SELECT EXTRACT(ISODOW FROM replied_at AT TIME ZONE %(tz)s::text)::int AS dow,
                   COUNT(*) AS replies
            FROM replied_messages
            GROUP BY dow
        """, {"tz": tz}).fetchall()
    data = {r["dow"]: r["replies"] for r in rows}
    return [{"day": days[d - 1], "replies": data.get(d, 0)} for d in range(1, 8)]


def stats_by_source() -> list[dict]:
    """Replies per source ('keyword' vs 'mention'); both are always listed."""
    with _get_pool().connection() as conn:
        rows = conn.execute("""
            SELECT source, COUNT(*) AS replies
            FROM replied_messages
            GROUP BY source
        """).fetchall()
    data = {r["source"]: r["replies"] for r in rows}
    return [{"source": s, "replies": data.get(s, 0)} for s in SOURCES]


def stats_over_time(days: int = 30, tz: str = "UTC") -> list[dict]:
    """
    Daily reply counts for the last N days (today included), in total and per
    source, with days running midnight to midnight in timezone *tz*. Every day
    in the window is listed, with zeros for quiet days.
    """
    with _get_pool().connection() as conn:
        rows = conn.execute("""
            WITH bounds AS (
                SELECT (now() AT TIME ZONE %(tz)s::text)::date - (%(days)s::int - 1) AS first_day,
                       (now() AT TIME ZONE %(tz)s::text)::date                      AS last_day
            ),
            series AS (
                SELECT generate_series(first_day, last_day, interval '1 day')::date AS day
                FROM bounds
            ),
            counts AS (
                SELECT (replied_at AT TIME ZONE %(tz)s::text)::date AS day,
                       COUNT(*) AS replies,
                       COUNT(*) FILTER (WHERE source = 'keyword') AS keyword,
                       COUNT(*) FILTER (WHERE source = 'mention') AS mention
                FROM replied_messages, bounds
                WHERE replied_at >= bounds.first_day::timestamp AT TIME ZONE %(tz)s::text
                GROUP BY 1
            )
            SELECT s.day,
                   COALESCE(c.replies, 0) AS replies,
                   COALESCE(c.keyword, 0) AS keyword,
                   COALESCE(c.mention, 0) AS mention
            FROM series s
            LEFT JOIN counts c USING (day)
            ORDER BY s.day
        """, {"days": int(days), "tz": tz}).fetchall()
    return [
        {"day": r["day"].isoformat(), "replies": r["replies"],
         "keyword": r["keyword"], "mention": r["mention"]}
        for r in rows
    ]


def stats_top_authors(limit: int = 10) -> list[dict]:
    """Users who triggered the bot the most, by their latest name."""
    with _get_pool().connection() as conn:
        rows = conn.execute("""
            WITH per_author AS (
                SELECT author_id, COUNT(*) AS triggers
                FROM replied_messages
                WHERE author_id IS NOT NULL
                GROUP BY author_id
            ),
            latest_name AS (
                SELECT DISTINCT ON (author_id) author_id, author
                FROM replied_messages
                WHERE author_id IS NOT NULL
                ORDER BY author_id, replied_at DESC
            )
            SELECT COALESCE(n.author, p.author_id::text) AS author, p.triggers
            FROM per_author p
            JOIN latest_name n USING (author_id)
            ORDER BY p.triggers DESC, author
            LIMIT %s
        """, (limit,)).fetchall()
    return [{"author": r["author"], "triggers": r["triggers"]} for r in rows]
