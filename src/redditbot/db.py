"""
db.py — Postgres persistence layer for the Reddit bot.

Schema (auto-created / migrated on startup):

  bot_config
  ──────────
  key        TEXT PRIMARY KEY  -- 'subreddits' | 'trigger_words' | 'responses' | 'blocked_users'
  value      JSONB NOT NULL     -- JSON array of strings
  updated_at TIMESTAMPTZ        -- set on every write (drives hot-reload)

  replied_comments
  ────────────────
  comment_id    TEXT PRIMARY KEY
  submission_id TEXT            -- Reddit fullname of the post (t3_…)
  source        TEXT            -- 'keyword' (trigger word) | 'mention' (u/bot tag)
  subreddit, trigger, author, response TEXT  -- trigger is NULL for mentions
  replied_at    TIMESTAMPTZ DEFAULT now()
"""

import json
import logging
import os

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from redditbot import defaults

log = logging.getLogger(__name__)

_pool: ConnectionPool | None = None

CONFIG_KEYS = ("subreddits", "trigger_words", "responses", "blocked_users")

# Why the bot replied: a trigger word matched, or someone tagged it.
SOURCES = ("keyword", "mention")

_DDL = """
CREATE TABLE IF NOT EXISTS bot_config (
    key        TEXT PRIMARY KEY,
    value      JSONB        NOT NULL,
    updated_at TIMESTAMPTZ  NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS replied_comments (
    comment_id  TEXT        PRIMARY KEY,
    subreddit   TEXT,
    trigger     TEXT,
    author      TEXT,
    response    TEXT,
    replied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Migrations for databases created by older versions
ALTER TABLE replied_comments ADD COLUMN IF NOT EXISTS submission_id TEXT;
-- Rows from before mentions existed were all keyword replies.
ALTER TABLE replied_comments ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'keyword';

CREATE INDEX IF NOT EXISTS idx_replied_subreddit  ON replied_comments (subreddit);
CREATE INDEX IF NOT EXISTS idx_replied_at         ON replied_comments (replied_at);
CREATE INDEX IF NOT EXISTS idx_replied_author     ON replied_comments (lower(author));
CREATE INDEX IF NOT EXISTS idx_replied_submission ON replied_comments (submission_id);
"""


# ─────────────────────────────────────────────
#  Init
# ─────────────────────────────────────────────
def init() -> None:
    """Open the connection pool, create/migrate tables, and seed defaults."""
    global _pool
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise RuntimeError(
            "DATABASE_URL environment variable is not set. "
            "Add it to your .env file, e.g.:\n"
            "  DATABASE_URL=postgresql://user:pass@localhost:5432/reddit_bot"
        )

    log.info("Connecting to Postgres…")
    _pool = ConnectionPool(dsn, min_size=1, max_size=5, kwargs={"row_factory": dict_row}, open=True)

    with _pool.connection() as conn:
        conn.execute(_DDL)
        _seed_defaults(conn)

    log.info("Database ready.")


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
def load_bot_data() -> tuple[list[str], list[str], list[str], list[str]]:
    """Return (subreddits, trigger_words, responses, blocked_users) from the DB."""
    with _get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT key, value FROM bot_config WHERE key = ANY(%s)",
            (list(CONFIG_KEYS),),
        ).fetchall()

    data = {row["key"]: row["value"] for row in rows}
    for k in ("subreddits", "trigger_words", "responses"):
        if not data.get(k):
            raise ValueError(f"Bot config key '{k}' is missing or empty in the database.")
    blocked_users = data.get("blocked_users") or []

    log.debug(
        "Loaded config — %d subreddit(s), %d trigger(s), %d response(s), %d blocked user(s)",
        len(data["subreddits"]), len(data["trigger_words"]),
        len(data["responses"]), len(blocked_users),
    )
    return data["subreddits"], data["trigger_words"], data["responses"], blocked_users


def save_bot_data(
    subreddits:    list[str],
    trigger_words: list[str],
    responses:     list[str],
    blocked_users: list[str] | None = None,
) -> None:
    """Upsert all config keys in a single transaction."""
    updates = {
        "subreddits":    subreddits,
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
#  Replied comments
# ─────────────────────────────────────────────
def load_replied_ids() -> set[str]:
    """Return the full set of already-replied comment IDs."""
    with _get_pool().connection() as conn:
        rows = conn.execute("SELECT comment_id FROM replied_comments").fetchall()
    return {row["comment_id"] for row in rows}


def has_replied(comment_id: str) -> bool:
    with _get_pool().connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM replied_comments WHERE comment_id = %s", (comment_id,)
        ).fetchone()
    return row is not None


def save_replied_id(
    comment_id:    str,
    subreddit:     str | None = None,
    trigger:       str | None = None,
    author:        str | None = None,
    response:      str | None = None,
    submission_id: str | None = None,
    source:        str = "keyword",
) -> None:
    """Persist a replied comment with metadata (no-op if already present).

    source is 'keyword' (a trigger word matched) or 'mention' (the bot was tagged).
    """
    if source not in SOURCES:
        raise ValueError(f"source must be one of {SOURCES}, got {source!r}")
    with _get_pool().connection() as conn:
        conn.execute(
            """
            INSERT INTO replied_comments
                (comment_id, subreddit, trigger, author, response, submission_id, source)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (comment_id) DO NOTHING
            """,
            (comment_id, subreddit, trigger, author, response, submission_id, source),
        )


def recent_reply_counts(
    author: str | None,
    submission_id: str | None,
    author_window_hours: float,
) -> dict[str, int]:
    """
    Counts used for rate limiting:
      last_hour     — replies in the past hour (all users)
      author_recent — replies to *author* within author_window_hours
      in_submission — replies in the thread *submission_id* (all time)
    """
    author_secs = float(author_window_hours) * 3600
    with _get_pool().connection() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) FILTER (WHERE replied_at > now() - interval '1 hour')
                    AS last_hour,
                COUNT(*) FILTER (WHERE lower(author) = lower(%(author)s::text)
                                   AND replied_at > now() - make_interval(secs => %(author_secs)s::float8))
                    AS author_recent,
                COUNT(*) FILTER (WHERE submission_id = %(submission)s::text)
                    AS in_submission
            FROM replied_comments
            WHERE replied_at > now() - make_interval(secs => %(scan_secs)s::float8)
               OR submission_id = %(submission)s::text
            """,
            {
                "author": author,
                "submission": submission_id,
                "author_secs": author_secs,
                "scan_secs": max(author_secs, 3600.0),
            },
        ).fetchone()
    return {k: int(row[k]) for k in ("last_hour", "author_recent", "in_submission")}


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
                COUNT(DISTINCT subreddit) AS unique_subreddits,
                COUNT(DISTINCT author)    AS unique_authors,
                MIN(replied_at)           AS first_reply,
                MAX(replied_at)           AS last_reply
            FROM replied_comments
        """).fetchone()
    return {
        "total_replies":     row["total_replies"],
        "keyword_replies":   row["keyword_replies"],
        "mention_replies":   row["mention_replies"],
        "unique_subreddits": row["unique_subreddits"],
        "unique_authors":    row["unique_authors"],
        "first_reply":       row["first_reply"].isoformat() if row["first_reply"] else None,
        "last_reply":        row["last_reply"].isoformat()  if row["last_reply"]  else None,
    }


def stats_by_subreddit(limit: int = 10) -> list[dict]:
    """Reply count per subreddit, descending."""
    with _get_pool().connection() as conn:
        rows = conn.execute("""
            SELECT subreddit, COUNT(*) AS replies
            FROM replied_comments
            WHERE subreddit IS NOT NULL
            GROUP BY subreddit
            ORDER BY replies DESC
            LIMIT %s
        """, (limit,)).fetchall()
    return [{"subreddit": r["subreddit"], "replies": r["replies"]} for r in rows]


def stats_by_trigger(limit: int = 10) -> list[dict]:
    """Which trigger words fire most often."""
    with _get_pool().connection() as conn:
        rows = conn.execute("""
            SELECT trigger, COUNT(*) AS hits
            FROM replied_comments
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
            FROM replied_comments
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
            FROM replied_comments
            GROUP BY dow
        """, {"tz": tz}).fetchall()
    data = {r["dow"]: r["replies"] for r in rows}
    return [{"day": days[d - 1], "replies": data.get(d, 0)} for d in range(1, 8)]


def stats_by_source() -> list[dict]:
    """Replies per source ('keyword' vs 'mention'); both are always listed."""
    with _get_pool().connection() as conn:
        rows = conn.execute("""
            SELECT source, COUNT(*) AS replies
            FROM replied_comments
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
                FROM replied_comments, bounds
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
    """Users who triggered the bot the most."""
    with _get_pool().connection() as conn:
        rows = conn.execute("""
            SELECT author, COUNT(*) AS triggers
            FROM replied_comments
            WHERE author IS NOT NULL
            GROUP BY author
            ORDER BY triggers DESC
            LIMIT %s
        """, (limit,)).fetchall()
    return [{"author": r["author"], "triggers": r["triggers"]} for r in rows]
