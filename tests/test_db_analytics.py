"""
Integration tests for the DB layer and analytics queries.
Require a real Postgres (DATABASE_URL); they run in CI via the Postgres
service in .github/workflows/ci.yml and are skipped otherwise.
"""

import json
from datetime import timedelta

import pytest

from redditbot import db, defaults


def _insert_reply(conn, comment_id, subreddit="learnpython", trigger="help me",
                  author="user1", response="Here to help!",
                  replied_at=None, submission_id=None, source="keyword"):
    """Insert a replied_comments row directly. replied_at=None means now()."""
    conn.execute(
        """
        INSERT INTO replied_comments
            (comment_id, subreddit, trigger, author, response, submission_id, source, replied_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, now()))
        """,
        (comment_id, subreddit, trigger, author, response, submission_id, source, replied_at),
    )
    conn.commit()


def _seed_config(pool):
    with pool.connection() as conn:
        for key, val in defaults.load()["config"].items():
            conn.execute(
                "INSERT INTO bot_config (key, value) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (key, json.dumps(val)),
            )


# ─────────────────────────────────────────────
#  Init / ping
# ─────────────────────────────────────────────
class TestInit:
    def test_init_creates_schema_and_seeds(self, patched_db_pool, monkeypatch):
        monkeypatch.setenv("DATABASE_URL", patched_db_pool.conninfo)
        db.init()
        try:
            subs, triggers, responses, blocked = db.load_bot_data()
            assert subs == defaults.load()["config"]["subreddits"]
            assert blocked == []
        finally:
            db._pool.close()

    def test_init_seeds_from_custom_defaults_file(self, patched_db_pool, monkeypatch, tmp_path):
        file = tmp_path / "defaults.json"
        file.write_text(json.dumps({
            "subreddits": ["python"], "trigger_words": ["hello there"],
            "responses": ["Hi!"], "blocked_users": ["spambot"],
        }), encoding="utf-8")
        monkeypatch.setenv("BOT_DEFAULTS_FILE", str(file))
        monkeypatch.setenv("DATABASE_URL", patched_db_pool.conninfo)
        db.init()
        try:
            assert db.load_bot_data() == (["python"], ["hello there"], ["Hi!"], ["spambot"])
        finally:
            db._pool.close()

    def test_init_keeps_existing_config(self, patched_db_pool, monkeypatch):
        _seed_config(patched_db_pool)
        db.save_bot_data(["custom"], ["t"], ["r"])
        monkeypatch.setenv("DATABASE_URL", patched_db_pool.conninfo)
        db.init()
        try:
            assert db.load_bot_data()[0] == ["custom"]
        finally:
            db._pool.close()

    def test_migrates_table_from_older_version(self, db_conn):
        """A replied_comments table from before submission_id/source existed gets the columns, keeping its rows."""
        db_conn.execute("DROP TABLE replied_comments")
        db_conn.execute("""
            CREATE TABLE replied_comments (
                comment_id  TEXT        PRIMARY KEY,
                subreddit   TEXT,
                trigger     TEXT,
                author      TEXT,
                response    TEXT,
                replied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        db_conn.execute("INSERT INTO replied_comments (comment_id, author) VALUES ('old1', 'alice')")
        db_conn.commit()

        db_conn.execute(db._DDL)
        db_conn.execute(db._DDL)  # running it again must be harmless
        db_conn.commit()

        row = db_conn.execute(
            "SELECT comment_id, author, submission_id, source FROM replied_comments"
        ).fetchone()
        # Old rows predate mentions, so they were all keyword replies.
        assert row == {"comment_id": "old1", "author": "alice", "submission_id": None,
                       "source": "keyword"}
        db.save_replied_id("new1", submission_id="t3_x")
        assert db.recent_reply_counts(None, "t3_x", 24)["in_submission"] == 1

    def test_ping(self, patched_db_pool):
        db.ping()  # does not raise


# ─────────────────────────────────────────────
#  Config: load / save
# ─────────────────────────────────────────────
class TestLoadSaveBotData:
    def test_load_defaults_after_seed(self, patched_db_pool):
        _seed_config(patched_db_pool)
        subs, triggers, responses, blocked = db.load_bot_data()
        assert subs and triggers and responses
        assert blocked == []

    def test_missing_config_raises(self, patched_db_pool):
        with pytest.raises(ValueError, match="missing or empty"):
            db.load_bot_data()

    def test_save_and_reload(self, patched_db_pool):
        db.save_bot_data(
            subreddits=["python", "django"],
            trigger_words=["how do I"],
            responses=["Great question!"],
            blocked_users=["spambot", "troll99"],
        )
        assert db.load_bot_data() == (
            ["python", "django"], ["how do I"], ["Great question!"], ["spambot", "troll99"],
        )

    def test_save_overwrites_existing(self, patched_db_pool):
        db.save_bot_data(["r1"], ["t1"], ["resp1"], ["b1"])
        db.save_bot_data(["r2"], ["t2"], ["resp2"])
        assert db.load_bot_data() == (["r2"], ["t2"], ["resp2"], [])

    def test_save_bumps_all_timestamps_together(self, patched_db_pool):
        db.save_bot_data(["r1"], ["t1"], ["resp1"])
        before = db.get_config_updated_at()
        db.save_bot_data(["r2"], ["t2"], ["resp2"])
        after = db.get_config_updated_at()
        assert set(after) == set(db.CONFIG_KEYS)
        assert len(set(after.values())) == 1  # one transaction → one now()
        assert all(after[k] > before[k] for k in after)

    def test_get_config_updated_at_returns_floats(self, patched_db_pool):
        _seed_config(patched_db_pool)
        result = db.get_config_updated_at()
        assert all(isinstance(result[k], float) for k in ("subreddits", "trigger_words", "responses"))


# ─────────────────────────────────────────────
#  Replied comments
# ─────────────────────────────────────────────
class TestRepliedComments:
    def test_save_and_load(self, patched_db_pool):
        db.save_replied_id("abc123", subreddit="python", trigger="help me",
                           author="alice", response="Here!", submission_id="t3_x")
        assert db.load_replied_ids() == {"abc123"}
        assert db.has_replied("abc123") is True
        assert db.has_replied("other") is False

    def test_idempotent_insert(self, patched_db_pool):
        db.save_replied_id("dup1")
        db.save_replied_id("dup1")  # must not raise
        assert db.load_replied_ids() == {"dup1"}

    def test_empty_on_fresh_db(self, patched_db_pool):
        assert db.load_replied_ids() == set()

    def test_source_defaults_to_keyword(self, db_conn):
        db.save_replied_id("k1", trigger="help me")
        db.save_replied_id("m1", source="mention")
        rows = db_conn.execute(
            "SELECT comment_id, trigger, source FROM replied_comments ORDER BY comment_id"
        ).fetchall()
        assert rows == [
            {"comment_id": "k1", "trigger": "help me", "source": "keyword"},
            {"comment_id": "m1", "trigger": None, "source": "mention"},
        ]

    def test_rejects_unknown_source(self, patched_db_pool):
        with pytest.raises(ValueError, match="source must be one of"):
            db.save_replied_id("x1", source="dm")
        assert db.load_replied_ids() == set()


class TestRecentReplyCounts:
    def test_empty(self, patched_db_pool):
        assert db.recent_reply_counts("alice", "t3_a", 24) == {
            "last_hour": 0, "author_recent": 0, "in_submission": 0,
        }

    def test_counts(self, db_conn):
        _insert_reply(db_conn, "c1", author="Alice", submission_id="t3_a")
        _insert_reply(db_conn, "c2", author="bob", submission_id="t3_a")
        _insert_reply(db_conn, "c3", author="bob", submission_id="t3_b",
                      replied_at="2020-01-01 00:00:00+00")
        counts = db.recent_reply_counts("alice", "t3_a", 24)
        assert counts == {"last_hour": 2, "author_recent": 1, "in_submission": 2}

    def test_old_thread_replies_still_count(self, db_conn):
        _insert_reply(db_conn, "c1", submission_id="t3_old", replied_at="2020-01-01 00:00:00+00")
        assert db.recent_reply_counts("x", "t3_old", 24)["in_submission"] == 1

    def test_author_window(self, db_conn):
        _insert_reply(db_conn, "c1", author="alice", replied_at="2020-01-01 00:00:00+00")
        assert db.recent_reply_counts("alice", None, 24)["author_recent"] == 0
        assert db.recent_reply_counts("alice", None, 24 * 365 * 100)["author_recent"] == 1

    def test_none_author_and_submission(self, db_conn):
        _insert_reply(db_conn, "c1", author=None, submission_id=None)
        assert db.recent_reply_counts(None, None, 24) == {
            "last_hour": 1, "author_recent": 0, "in_submission": 0,
        }


# ─────────────────────────────────────────────
#  Analytics
# ─────────────────────────────────────────────
class TestStatsOverview:
    def test_empty_db(self, db_conn):
        result = db.stats_overview()
        assert result["total_replies"] == 0
        assert result["keyword_replies"] == 0
        assert result["mention_replies"] == 0
        assert result["unique_subreddits"] == 0
        assert result["first_reply"] is None
        assert result["last_reply"] is None

    def test_counts_with_data(self, db_conn):
        _insert_reply(db_conn, "c1", subreddit="python", author="alice")
        _insert_reply(db_conn, "c2", subreddit="django", author="bob")
        _insert_reply(db_conn, "c3", subreddit="python", author="alice", source="mention")
        result = db.stats_overview()
        assert result["total_replies"] == 3
        assert result["keyword_replies"] == 2
        assert result["mention_replies"] == 1
        assert result["unique_subreddits"] == 2
        assert result["unique_authors"] == 2
        assert result["first_reply"] is not None
        assert result["last_reply"] is not None


class TestStatsBySubreddit:
    def test_empty(self, db_conn):
        assert db.stats_by_subreddit() == []

    def test_ordering(self, db_conn):
        _insert_reply(db_conn, "c1", subreddit="python")
        _insert_reply(db_conn, "c2", subreddit="python")
        _insert_reply(db_conn, "c3", subreddit="django")
        assert db.stats_by_subreddit() == [
            {"subreddit": "python", "replies": 2},
            {"subreddit": "django", "replies": 1},
        ]

    def test_limit(self, db_conn):
        for i in range(15):
            _insert_reply(db_conn, f"c{i}", subreddit=f"sub{i}")
        assert len(db.stats_by_subreddit(limit=5)) == 5

    def test_null_subreddits_excluded(self, db_conn):
        _insert_reply(db_conn, "c1", subreddit=None)
        assert db.stats_by_subreddit() == []


class TestStatsByTrigger:
    def test_empty(self, db_conn):
        assert db.stats_by_trigger() == []

    def test_counts(self, db_conn):
        _insert_reply(db_conn, "c1", trigger="help me")
        _insert_reply(db_conn, "c2", trigger="help me")
        _insert_reply(db_conn, "c3", trigger="how do I")
        assert db.stats_by_trigger()[0] == {"trigger": "help me", "hits": 2}

    def test_null_triggers_excluded(self, db_conn):
        _insert_reply(db_conn, "c1", trigger=None)
        assert db.stats_by_trigger() == []


class TestStatsBySource:
    def test_empty_lists_both_sources(self, db_conn):
        assert db.stats_by_source() == [
            {"source": "keyword", "replies": 0},
            {"source": "mention", "replies": 0},
        ]

    def test_counts(self, db_conn):
        _insert_reply(db_conn, "c1")
        _insert_reply(db_conn, "c2", trigger=None, source="mention")
        _insert_reply(db_conn, "c3", trigger=None, source="mention")
        assert db.stats_by_source() == [
            {"source": "keyword", "replies": 1},
            {"source": "mention", "replies": 2},
        ]

    def test_mentions_stay_out_of_trigger_stats(self, db_conn):
        _insert_reply(db_conn, "c1", trigger=None, source="mention")
        assert db.stats_by_trigger() == []


class TestStatsByHour:
    def test_always_returns_24_zero_buckets(self, db_conn):
        result = db.stats_by_hour()
        assert [r["hour"] for r in result] == list(range(24))
        assert all(r["replies"] == 0 for r in result)

    def test_counts_at_correct_utc_hour(self, db_conn):
        _insert_reply(db_conn, "c1", replied_at="2026-09-01 14:00:00+00")
        _insert_reply(db_conn, "c2", replied_at="2026-09-01 14:30:00+00")
        _insert_reply(db_conn, "c3", replied_at="2026-09-01 09:00:00+00")
        result = db.stats_by_hour()
        assert result[14]["replies"] == 2
        assert result[9]["replies"] == 1

    def test_counts_in_another_timezone(self, db_conn):
        # 14:00 UTC is 11:00 in São Paulo (UTC-3) and 23:00 in Tokyo (UTC+9)
        _insert_reply(db_conn, "c1", replied_at="2026-09-01 14:00:00+00")
        assert db.stats_by_hour("America/Sao_Paulo")[11]["replies"] == 1
        assert db.stats_by_hour("Asia/Tokyo")[23]["replies"] == 1
        assert db.stats_by_hour("Asia/Tokyo")[14]["replies"] == 0

    def test_follows_daylight_saving_time(self, db_conn):
        # 12:00 UTC is 13:00 in London in summer (BST) and 12:00 in winter (GMT)
        _insert_reply(db_conn, "summer", replied_at="2026-07-01 12:00:00+00")
        _insert_reply(db_conn, "winter", replied_at="2026-01-01 12:00:00+00")
        result = db.stats_by_hour("Europe/London")
        assert (result[13]["replies"], result[12]["replies"]) == (1, 1)


class TestStatsByDayOfWeek:
    def test_always_returns_7_days(self, db_conn):
        assert [r["day"] for r in db.stats_by_day_of_week()] == \
            ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    def test_counts_on_correct_day(self, db_conn):
        # 2026-09-07 is a Monday
        _insert_reply(db_conn, "c1", replied_at="2026-09-07 10:00:00+00")
        _insert_reply(db_conn, "c2", replied_at="2026-09-07 12:00:00+00")
        monday = next(r for r in db.stats_by_day_of_week() if r["day"] == "Mon")
        assert monday["replies"] == 2

    def test_counts_in_another_timezone(self, db_conn):
        # Monday 02:00 UTC is still Sunday evening in New York
        _insert_reply(db_conn, "c1", replied_at="2026-09-07 02:00:00+00")
        by_day = {r["day"]: r["replies"] for r in db.stats_by_day_of_week("America/New_York")}
        assert (by_day["Sun"], by_day["Mon"]) == (1, 0)


def _utc_today(conn):
    return conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date AS d").fetchone()["d"]


class TestStatsOverTime:
    def test_empty_db_lists_every_day_as_zero(self, db_conn):
        rows = db.stats_over_time(days=30)
        assert len(rows) == 30
        assert all((r["replies"], r["keyword"], r["mention"]) == (0, 0, 0) for r in rows)

    def test_days_are_consecutive_and_end_today(self, db_conn):
        today = _utc_today(db_conn)
        days = [r["day"] for r in db.stats_over_time(days=7)]
        assert days == [(today - timedelta(days=n)).isoformat() for n in range(6, -1, -1)]

    def test_one_day_of_replies_is_returned(self, db_conn):
        """Regression: a single day with replies used to leave the chart empty."""
        _insert_reply(db_conn, "c1")
        rows = db.stats_over_time(days=7)
        assert len(rows) == 7
        assert rows[-1]["replies"] == 1
        assert sum(r["replies"] for r in rows) == 1

    def test_quiet_days_in_between_are_zero(self, db_conn):
        today = _utc_today(db_conn)
        _insert_reply(db_conn, "c1", replied_at=f"{today - timedelta(days=3)} 12:00:00+00")
        _insert_reply(db_conn, "c2")
        assert [r["replies"] for r in db.stats_over_time(days=7)] == [0, 0, 0, 1, 0, 0, 1]

    def test_only_includes_data_in_window(self, db_conn):
        today = _utc_today(db_conn)
        _insert_reply(db_conn, "old", replied_at="2020-01-01 10:00:00+00")
        # The day before the 7-day window starts: just outside it
        _insert_reply(db_conn, "edge", replied_at=f"{today - timedelta(days=7)} 23:59:00+00")
        _insert_reply(db_conn, "new")
        assert sum(r["replies"] for r in db.stats_over_time(days=7)) == 1

    def test_groups_by_day(self, db_conn):
        _insert_reply(db_conn, "c1")
        _insert_reply(db_conn, "c2")
        assert db.stats_over_time(days=30)[-1]["replies"] == 2

    def test_splits_by_source(self, db_conn):
        _insert_reply(db_conn, "c1")
        _insert_reply(db_conn, "c2")
        _insert_reply(db_conn, "c3", trigger=None, source="mention")
        day = db.stats_over_time(days=30)[-1]
        assert (day["replies"], day["keyword"], day["mention"]) == (3, 2, 1)

    @pytest.mark.parametrize("tz", ["Pacific/Kiritimati", "Pacific/Pago_Pago"])  # UTC+14, UTC-11
    def test_days_end_today_in_the_timezone(self, db_conn, tz):
        today = db_conn.execute(
            "SELECT (now() AT TIME ZONE %s::text)::date AS d", (tz,)
        ).fetchone()["d"]
        rows = db.stats_over_time(days=3, tz=tz)
        assert [r["day"] for r in rows] == [(today - timedelta(days=n)).isoformat() for n in (2, 1, 0)]

    @pytest.mark.parametrize("tz", ["Pacific/Kiritimati", "Pacific/Pago_Pago", "Asia/Kolkata"])
    def test_days_split_at_local_midnight(self, db_conn, tz):
        # One reply in the last minute of yesterday and one at the start of today, local time
        midnight = db_conn.execute(
            "SELECT (now() AT TIME ZONE %(tz)s::text)::date::timestamp AT TIME ZONE %(tz)s::text AS m",
            {"tz": tz},
        ).fetchone()["m"]
        _insert_reply(db_conn, "yesterday", replied_at=midnight - timedelta(minutes=1))
        _insert_reply(db_conn, "today", replied_at=midnight)
        assert [r["replies"] for r in db.stats_over_time(days=3, tz=tz)] == [0, 1, 1]

class TestStatsTopAuthors:
    def test_empty(self, db_conn):
        assert db.stats_top_authors() == []

    def test_ordering(self, db_conn):
        _insert_reply(db_conn, "c1", author="alice")
        _insert_reply(db_conn, "c2", author="alice")
        _insert_reply(db_conn, "c3", author="bob")
        assert db.stats_top_authors()[0] == {"author": "alice", "triggers": 2}

    def test_null_authors_excluded(self, db_conn):
        _insert_reply(db_conn, "c1", author=None)
        assert db.stats_top_authors() == []

    def test_limit(self, db_conn):
        for i in range(15):
            _insert_reply(db_conn, f"c{i}", author=f"user{i}")
        assert len(db.stats_top_authors(limit=5)) == 5
