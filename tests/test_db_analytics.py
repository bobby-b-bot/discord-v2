"""
Integration tests for the DB layer and analytics queries.
Require a real Postgres (DATABASE_URL); they run in CI via the Postgres
service in .github/workflows/ci.yml and are skipped otherwise.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from discordbot import db, defaults

_counter = iter(range(1, 1_000_000))


def _insert_reply(conn, key=None, chat_id=-100, chat_type="server", chat_title="Server A",
                  author_id=1, author="@alice", trigger="help me", response="Here to help!",
                  replied_at=None, source="keyword"):
    """Insert a replied_messages row directly. replied_at=None means now()."""
    key = key or f"{chat_id}:{next(_counter)}"
    conn.execute(
        """
        INSERT INTO replied_messages
            (message_key, chat_id, chat_type, chat_title, author_id, author,
             trigger, response, source, replied_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, now()))
        """,
        (key, chat_id, chat_type, chat_title, author_id, author, trigger, response, source,
         replied_at),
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
            triggers, responses, blocked = db.load_bot_data()
            assert triggers == defaults.load()["config"]["trigger_words"]
            assert blocked == []
        finally:
            db._pool.close()

    def test_init_with_password_outside_the_url(self, patched_db_pool, monkeypatch):
        # As Docker Compose runs it: DATABASE_URL without the password, DATABASE_PASSWORD with it
        params = conninfo_to_dict(patched_db_pool.conninfo)
        password = params.pop("password", "")
        monkeypatch.setenv("DATABASE_URL", make_conninfo(**params))
        monkeypatch.setenv("DATABASE_PASSWORD", password)
        db.init()
        try:
            db.ping()
        finally:
            db._pool.close()

    def test_init_seeds_from_custom_defaults_file(self, patched_db_pool, monkeypatch, tmp_path):
        file = tmp_path / "defaults.json"
        file.write_text(json.dumps({
            "trigger_words": ["hello there"], "responses": ["Hi!"], "blocked_users": ["spambot"],
        }), encoding="utf-8")
        monkeypatch.setenv("BOT_DEFAULTS_FILE", str(file))
        monkeypatch.setenv("DATABASE_URL", patched_db_pool.conninfo)
        db.init()
        try:
            assert db.load_bot_data() == (["hello there"], ["Hi!"], ["spambot"])
        finally:
            db._pool.close()

    def test_init_keeps_existing_config(self, patched_db_pool, monkeypatch):
        _seed_config(patched_db_pool)
        db.save_bot_data(["custom"], ["r"])
        monkeypatch.setenv("DATABASE_URL", patched_db_pool.conninfo)
        db.init()
        try:
            assert db.load_bot_data()[0] == ["custom"]
        finally:
            db._pool.close()

    def test_schema_can_be_applied_twice(self, db_conn):
        db_conn.execute(db._DDL)  # runs on every start, so it must be harmless
        db_conn.commit()

    def test_ping(self, patched_db_pool):
        db.ping()  # does not raise


# ─────────────────────────────────────────────
#  Config: load / save
# ─────────────────────────────────────────────
class TestLoadSaveBotData:
    def test_load_defaults_after_seed(self, patched_db_pool):
        _seed_config(patched_db_pool)
        triggers, responses, blocked = db.load_bot_data()
        assert triggers and responses
        assert blocked == []

    def test_missing_config_raises(self, patched_db_pool):
        with pytest.raises(ValueError, match="missing or empty"):
            db.load_bot_data()

    def test_save_and_reload(self, patched_db_pool):
        db.save_bot_data(
            trigger_words=["how do I"],
            responses=["Great question!"],
            blocked_users=["spambot", "123456"],
        )
        assert db.load_bot_data() == (["how do I"], ["Great question!"], ["spambot", "123456"])

    def test_save_overwrites_existing(self, patched_db_pool):
        db.save_bot_data(["t1"], ["resp1"], ["b1"])
        db.save_bot_data(["t2"], ["resp2"])
        assert db.load_bot_data() == (["t2"], ["resp2"], [])

    def test_save_bumps_all_timestamps_together(self, patched_db_pool):
        db.save_bot_data(["t1"], ["resp1"])
        before = db.get_config_updated_at()
        db.save_bot_data(["t2"], ["resp2"])
        after = db.get_config_updated_at()
        assert set(after) == set(db.CONFIG_KEYS)
        assert len(set(after.values())) == 1  # one transaction → one now()
        assert all(after[k] > before[k] for k in after)

    def test_get_config_updated_at_returns_floats(self, patched_db_pool):
        _seed_config(patched_db_pool)
        result = db.get_config_updated_at()
        assert all(isinstance(result[k], float) for k in ("trigger_words", "responses"))


# ─────────────────────────────────────────────
#  Replied messages
# ─────────────────────────────────────────────
class TestReplies:
    def test_save_and_check(self, db_conn):
        db.save_reply("-100:5", chat_id=-100, chat_type="server", chat_title="Server A",
                      author_id=1, author="@alice", trigger="help me", response="Here!")
        assert db.has_replied("-100:5") is True
        assert db.has_replied("-100:6") is False
        row = db_conn.execute("SELECT * FROM replied_messages").fetchone()
        assert (row["chat_id"], row["author_id"], row["source"]) == (-100, 1, "keyword")

    def test_idempotent_insert(self, db_conn):
        db.save_reply("-100:1", chat_id=-100)
        db.save_reply("-100:1", chat_id=-100)  # must not raise
        assert db_conn.execute("SELECT COUNT(*) AS n FROM replied_messages").fetchone()["n"] == 1

    def test_large_discord_ids_fit(self, db_conn):
        """Discord IDs like 1234567890123456789 don't fit in a 32-bit integer."""
        db.save_reply("1234567890123456789", chat_id=987654321098765432, author_id=1234567890123456789)
        assert db.has_replied("1234567890123456789")

    def test_mention_has_no_trigger(self, db_conn):
        db.save_reply("-100:1", chat_id=-100, source="mention")
        row = db_conn.execute("SELECT trigger, source FROM replied_messages").fetchone()
        assert row == {"trigger": None, "source": "mention"}


class TestRecentReplyCounts:
    def test_empty(self, patched_db_pool):
        assert db.recent_reply_counts(1, -100, 24) == {
            "last_hour": 0, "author_recent": 0, "chat_last_hour": 0,
        }

    def test_counts(self, db_conn):
        _insert_reply(db_conn, chat_id=-100, author_id=1)
        _insert_reply(db_conn, chat_id=-100, author_id=2)
        _insert_reply(db_conn, chat_id=-200, author_id=2)
        _insert_reply(db_conn, chat_id=-100, author_id=1, replied_at="2020-01-01 00:00:00+00")
        assert db.recent_reply_counts(1, -100, 24) == {
            "last_hour": 3, "author_recent": 1, "chat_last_hour": 2,
        }

    def test_chat_limit_only_counts_the_last_hour(self, db_conn):
        _insert_reply(db_conn, chat_id=-100, replied_at="2020-01-01 00:00:00+00")
        assert db.recent_reply_counts(None, -100, 0)["chat_last_hour"] == 0

    def test_author_window(self, db_conn):
        _insert_reply(db_conn, author_id=1, replied_at="2020-01-01 00:00:00+00")
        assert db.recent_reply_counts(1, None, 24)["author_recent"] == 0
        assert db.recent_reply_counts(1, None, 24 * 365 * 100)["author_recent"] == 1

    def test_none_author_and_chat(self, db_conn):
        _insert_reply(db_conn, author_id=None)
        assert db.recent_reply_counts(None, None, 24) == {
            "last_hour": 1, "author_recent": 0, "chat_last_hour": 0,
        }


class TestForgetOldAuthors:
    @staticmethod
    def _rows(conn):
        return conn.execute(
            "SELECT message_key, author_id, author, chat_id, trigger, response "
            "FROM replied_messages ORDER BY message_key"
        ).fetchall()

    def test_erases_only_the_author_of_old_replies(self, db_conn):
        _insert_reply(db_conn, key="old", author_id=1, author="alice",
                      replied_at="2020-01-01 00:00:00+00")
        _insert_reply(db_conn, key="new", author_id=2, author="bob")
        assert db.forget_old_authors(90) == 1
        assert self._rows(db_conn) == [
            {"message_key": "new", "author_id": 2, "author": "bob",
             "chat_id": -100, "trigger": "help me", "response": "Here to help!"},
            {"message_key": "old", "author_id": None, "author": None,     # the rest is kept
             "chat_id": -100, "trigger": "help me", "response": "Here to help!"},
        ]

    def test_counts_only_rows_it_changes(self, db_conn):
        _insert_reply(db_conn, author_id=1, replied_at="2020-01-01 00:00:00+00")
        assert db.forget_old_authors(90) == 1
        assert db.forget_old_authors(90) == 0   # already erased

    def test_keeps_replies_within_the_period(self, db_conn):
        _insert_reply(db_conn, author_id=1, replied_at=datetime.now(UTC) - timedelta(days=89))
        assert db.forget_old_authors(90) == 0

    def test_statistics_still_count_erased_replies(self, db_conn):
        _insert_reply(db_conn, author_id=1, replied_at="2020-01-01 00:00:00+00")
        _insert_reply(db_conn, author_id=2)
        db.forget_old_authors(90)
        overview = db.stats_overview()
        assert overview["total_replies"] == 2
        assert overview["unique_authors"] == 1
        assert db.stats_top_authors() == [{"author": "@alice", "triggers": 1}]


# ─────────────────────────────────────────────
#  Analytics
# ─────────────────────────────────────────────
class TestStatsOverview:
    def test_empty_db(self, db_conn):
        result = db.stats_overview()
        assert result["total_replies"] == 0
        assert result["keyword_replies"] == 0
        assert result["mention_replies"] == 0
        assert result["unique_servers"] == 0
        assert result["first_reply"] is None
        assert result["last_reply"] is None

    def test_counts_with_data(self, db_conn):
        _insert_reply(db_conn, chat_id=-100, author_id=1)
        _insert_reply(db_conn, chat_id=-200, author_id=2)
        _insert_reply(db_conn, chat_id=-100, author_id=1, source="mention", trigger=None)
        _insert_reply(db_conn, chat_id=3, chat_type="dm", chat_title=None, author_id=3)
        result = db.stats_overview()
        assert result["total_replies"] == 4
        assert result["keyword_replies"] == 3
        assert result["mention_replies"] == 1
        assert result["unique_servers"] == 2   # DMs aren't servers
        assert result["unique_authors"] == 3
        assert result["first_reply"] is not None
        assert result["last_reply"] is not None


class TestStatsByChat:
    def test_empty(self, db_conn):
        assert db.stats_by_chat() == []

    def test_ordering(self, db_conn):
        _insert_reply(db_conn, chat_id=-100, chat_title="Server A")
        _insert_reply(db_conn, chat_id=-100, chat_title="Server A")
        _insert_reply(db_conn, chat_id=-200, chat_title="Server B")
        assert db.stats_by_chat() == [
            {"chat": "Server A", "replies": 2},
            {"chat": "Server B", "replies": 1},
        ]

    def test_dms_are_one_row(self, db_conn):
        for user in (1, 2, 3):
            _insert_reply(db_conn, chat_id=user, chat_type="dm", chat_title=None, author_id=user)
        _insert_reply(db_conn, chat_id=-100, chat_title="Server A")
        assert db.stats_by_chat() == [
            {"chat": db.PRIVATE_CHATS_LABEL, "replies": 3},
            {"chat": "Server A", "replies": 1},
        ]

    def test_renamed_server_uses_latest_name(self, db_conn):
        _insert_reply(db_conn, chat_id=-100, chat_title="Old name", replied_at="2026-01-01 00:00:00+00")
        _insert_reply(db_conn, chat_id=-100, chat_title="New name", replied_at="2026-02-01 00:00:00+00")
        assert db.stats_by_chat() == [{"chat": "New name", "replies": 2}]

    def test_servers_with_the_same_name_stay_apart(self, db_conn):
        _insert_reply(db_conn, chat_id=-100, chat_title="Fans")
        _insert_reply(db_conn, chat_id=-200, chat_title="Fans")
        assert [r["replies"] for r in db.stats_by_chat()] == [1, 1]

    def test_server_without_name_shows_its_id(self, db_conn):
        _insert_reply(db_conn, chat_id=-100, chat_title=None)
        assert db.stats_by_chat() == [{"chat": "-100", "replies": 1}]

    def test_limit(self, db_conn):
        for i in range(15):
            _insert_reply(db_conn, chat_id=-(i + 1), chat_title=f"Server {i}")
        assert len(db.stats_by_chat(limit=5)) == 5


class TestStatsByTrigger:
    def test_empty(self, db_conn):
        assert db.stats_by_trigger() == []

    def test_counts(self, db_conn):
        _insert_reply(db_conn, trigger="help me")
        _insert_reply(db_conn, trigger="help me")
        _insert_reply(db_conn, trigger="how do I")
        assert db.stats_by_trigger()[0] == {"trigger": "help me", "hits": 2}

    def test_null_triggers_excluded(self, db_conn):
        _insert_reply(db_conn, trigger=None, source="mention")
        assert db.stats_by_trigger() == []


class TestStatsBySource:
    def test_empty_lists_both_sources(self, db_conn):
        assert db.stats_by_source() == [
            {"source": "keyword", "replies": 0},
            {"source": "mention", "replies": 0},
        ]

    def test_counts(self, db_conn):
        _insert_reply(db_conn)
        _insert_reply(db_conn, trigger=None, source="mention")
        _insert_reply(db_conn, trigger=None, source="mention")
        assert db.stats_by_source() == [
            {"source": "keyword", "replies": 1},
            {"source": "mention", "replies": 2},
        ]


class TestStatsByHour:
    def test_always_returns_24_zero_buckets(self, db_conn):
        result = db.stats_by_hour()
        assert [r["hour"] for r in result] == list(range(24))
        assert all(r["replies"] == 0 for r in result)

    def test_counts_at_correct_utc_hour(self, db_conn):
        _insert_reply(db_conn, replied_at="2026-09-01 14:00:00+00")
        _insert_reply(db_conn, replied_at="2026-09-01 14:30:00+00")
        _insert_reply(db_conn, replied_at="2026-09-01 09:00:00+00")
        result = db.stats_by_hour()
        assert result[14]["replies"] == 2
        assert result[9]["replies"] == 1

    def test_counts_in_another_timezone(self, db_conn):
        # 14:00 UTC is 11:00 in São Paulo (UTC-3) and 23:00 in Tokyo (UTC+9)
        _insert_reply(db_conn, replied_at="2026-09-01 14:00:00+00")
        assert db.stats_by_hour("America/Sao_Paulo")[11]["replies"] == 1
        assert db.stats_by_hour("Asia/Tokyo")[23]["replies"] == 1
        assert db.stats_by_hour("Asia/Tokyo")[14]["replies"] == 0


class TestStatsByDayOfWeek:
    def test_always_returns_7_days(self, db_conn):
        assert [r["day"] for r in db.stats_by_day_of_week()] == \
            ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    def test_counts_in_another_timezone(self, db_conn):
        # Monday 02:00 UTC is still Sunday evening in New York
        _insert_reply(db_conn, replied_at="2026-09-07 02:00:00+00")
        by_day = {r["day"]: r["replies"] for r in db.stats_by_day_of_week("America/New_York")}
        assert (by_day["Sun"], by_day["Mon"]) == (1, 0)


def _utc_today(conn):
    return conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date AS d").fetchone()["d"]


class TestStatsOverTime:
    def test_empty_db_lists_every_day_as_zero(self, db_conn):
        rows = db.stats_over_time(days=30)
        assert len(rows) == 30
        assert all((r["replies"], r["keyword"], r["mention"]) == (0, 0, 0) for r in rows)

    def test_quiet_days_in_between_are_zero(self, db_conn):
        today = _utc_today(db_conn)
        _insert_reply(db_conn, replied_at=f"{today - timedelta(days=3)} 12:00:00+00")
        _insert_reply(db_conn)
        assert [r["replies"] for r in db.stats_over_time(days=7)] == [0, 0, 0, 1, 0, 0, 1]

    def test_splits_by_source(self, db_conn):
        _insert_reply(db_conn)
        _insert_reply(db_conn)
        _insert_reply(db_conn, trigger=None, source="mention")
        day = db.stats_over_time(days=30)[-1]
        assert (day["replies"], day["keyword"], day["mention"]) == (3, 2, 1)

    @pytest.mark.parametrize("tz", ["Pacific/Kiritimati", "Pacific/Pago_Pago", "Asia/Kolkata"])
    def test_days_split_at_local_midnight(self, db_conn, tz):
        # One reply in the last minute of yesterday and one at the start of today, local time
        midnight = db_conn.execute(
            "SELECT (now() AT TIME ZONE %(tz)s::text)::date::timestamp AT TIME ZONE %(tz)s::text AS m",
            {"tz": tz},
        ).fetchone()["m"]
        _insert_reply(db_conn, replied_at=midnight - timedelta(minutes=1))
        _insert_reply(db_conn, replied_at=midnight)
        assert [r["replies"] for r in db.stats_over_time(days=3, tz=tz)] == [0, 1, 1]


class TestStatsTopAuthors:
    def test_empty(self, db_conn):
        assert db.stats_top_authors() == []

    def test_ordering(self, db_conn):
        _insert_reply(db_conn, author_id=1, author="@alice")
        _insert_reply(db_conn, author_id=1, author="@alice")
        _insert_reply(db_conn, author_id=2, author="Bob")
        assert db.stats_top_authors() == [
            {"author": "@alice", "triggers": 2},
            {"author": "Bob", "triggers": 1},
        ]

    def test_counts_by_user_not_name(self, db_conn):
        """Someone who changes their username is still one person, shown by the latest name."""
        _insert_reply(db_conn, author_id=1, author="@old_name", replied_at="2026-01-01 00:00:00+00")
        _insert_reply(db_conn, author_id=1, author="@new_name", replied_at="2026-02-01 00:00:00+00")
        assert db.stats_top_authors() == [{"author": "@new_name", "triggers": 2}]

    def test_anonymous_senders_excluded(self, db_conn):
        _insert_reply(db_conn, author_id=None, author=None)
        assert db.stats_top_authors() == []

    def test_limit(self, db_conn):
        for i in range(15):
            _insert_reply(db_conn, author_id=i, author=f"user{i}")
        assert len(db.stats_top_authors(limit=5)) == 5
