"""
Tests for the Flask Web UI.

`app_client` runs without a database (DB calls are monkeypatched where needed);
`client` runs against the real, isolated test database.
"""

import base64
import json

import pytest

from discordbot import bot_state, config, db, web_ui

VALID_PAYLOAD = {
    "trigger_words": ["help me", "how do I"],
    "responses":     ["Here to help!", "Great question!"],
}


def basic_auth(user, password):
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def _raise(exc):
    def fn(*a, **kw):
        raise exc
    return fn


def save(key, chat_id=-100, **kw):
    """db.save_reply with server defaults."""
    kw.setdefault("chat_type", "server")
    db.save_reply(key, chat_id=chat_id, **kw)


@pytest.fixture
def stub_db(monkeypatch):
    """Make the DB calls the routes use succeed without a database."""
    monkeypatch.setattr(db, "ping", lambda: None)
    monkeypatch.setattr(db, "load_bot_data", lambda: (["help me"], ["Sure!"], []))
    saved = {}
    monkeypatch.setattr(db, "save_bot_data", lambda **kw: saved.update(kw))
    return saved


@pytest.fixture
def password(flask_app, monkeypatch):
    # Depends on flask_app so it runs after flask_app resets auth to "off"
    monkeypatch.setattr(web_ui, "_UI_PASSWORD", "secret")


# ─────────────────────────────────────────────
#  GET /health
# ─────────────────────────────────────────────
class TestHealth:
    def test_healthy(self, app_client, stub_db):
        bot_state.tick()
        resp = app_client.get("/health")
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "ok"
        assert data["checks"]["database"] == {"ok": True}
        assert data["checks"]["discord"]["ok"] is True
        assert data["checks"]["discord"]["last_heartbeat_seconds_ago"] is not None

    def test_stale_heartbeat_is_503(self, app_client, stub_db, monkeypatch):
        monkeypatch.setattr(bot_state, "_last_heartbeat", 0.0)
        monkeypatch.setattr(bot_state, "HEARTBEAT_TIMEOUT", 0)
        resp = app_client.get("/health")
        assert resp.status_code == 503
        data = resp.get_json()
        assert data["status"] == "degraded"
        assert data["checks"]["discord"]["stale"] is True

    def test_never_connected_is_503(self, app_client, stub_db, monkeypatch):
        monkeypatch.setattr(bot_state, "_last_heartbeat", None)
        assert app_client.get("/health").status_code == 503

    def test_db_failure_is_503_without_leaking_details(self, app_client, monkeypatch):
        bot_state.tick()
        monkeypatch.setattr(db, "ping", _raise(Exception("password authentication failed for bob")))
        resp = app_client.get("/health")
        assert resp.status_code == 503
        assert resp.get_json()["checks"]["database"] == {"ok": False, "error": "unreachable"}
        assert b"bob" not in resp.data

    def test_requires_no_auth(self, app_client, stub_db, password):
        bot_state.tick()
        assert app_client.get("/health").status_code == 200


# ─────────────────────────────────────────────
#  GET /
# ─────────────────────────────────────────────
def test_index_returns_html(app_client):
    resp = app_client.get("/")
    assert resp.status_code == 200
    assert b"Discord Bot" in resp.data


def test_index_passes_default_timezone_to_page(app_client, monkeypatch):
    monkeypatch.setattr(config, "TIMEZONE", "Europe/London")
    html = app_client.get("/").get_data(as_text=True)
    assert 'const SERVER_TZ = "Europe/London";' in html


class TestBrandingPage:
    def _page(self, client, monkeypatch, **env):
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        return client.get("/").get_data(as_text=True)

    def test_default_branding(self, app_client, monkeypatch):
        for var in ("BRAND_NAME", "BRAND_TAGLINE", "BRAND_ICON", "BRAND_LOGO_URL", "BRAND_ACCENT_COLOR"):
            monkeypatch.delenv(var, raising=False)
        html = app_client.get("/").get_data(as_text=True)
        assert "<title>Discord Bot — Control Panel</title>" in html
        assert "🤖 Discord Bot <span>Control Panel</span>" in html
        assert "--brand-accent: #5865f2;" in html
        assert "brand-logo" not in html.split("<body>")[1]
        assert 'rel="icon"' not in html

    def test_custom_branding(self, app_client, monkeypatch):
        html = self._page(
            app_client, monkeypatch,
            BRAND_NAME="HelperBot", BRAND_TAGLINE="Here to help", BRAND_ICON="🦉",
            BRAND_ACCENT_COLOR="#1e90ff",
        )
        assert "<title>HelperBot — Control Panel</title>" in html
        assert "🦉 HelperBot <span>Control Panel</span>" in html
        assert "<p>Here to help</p>" in html
        assert "--brand-accent: #1e90ff;" in html
        assert "Discord Bot" not in html

    def test_logo_replaces_icon_and_sets_favicon(self, app_client, monkeypatch):
        html = self._page(app_client, monkeypatch, BRAND_LOGO_URL="https://example.com/logo.png")
        assert '<img class="brand-logo" src="https://example.com/logo.png"' in html
        assert '<link rel="icon" href="https://example.com/logo.png"' in html
        assert "🤖" not in html

    def test_name_is_html_escaped(self, app_client, monkeypatch):
        html = self._page(app_client, monkeypatch, BRAND_NAME="<script>alert(1)</script>")
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html

    def test_branding_from_defaults_file(self, app_client, monkeypatch, tmp_path):
        file = tmp_path / "defaults.json"
        file.write_text(json.dumps({
            **VALID_PAYLOAD,
            "branding": {"name": "FileBot", "icon": "🦉", "accent_color": "#1e90ff"},
        }), encoding="utf-8")
        for var in ("BRAND_NAME", "BRAND_ICON", "BRAND_ACCENT_COLOR"):
            monkeypatch.delenv(var, raising=False)
        html = self._page(app_client, monkeypatch, BOT_DEFAULTS_FILE=str(file))
        assert "🦉 FileBot <span>Control Panel</span>" in html
        assert "--brand-accent: #1e90ff;" in html

    def test_branding_is_read_once(self, app_client, monkeypatch):
        self._page(app_client, monkeypatch, BRAND_NAME="First")
        html = self._page(app_client, monkeypatch, BRAND_NAME="Second")
        assert "First — Control Panel" in html


# ─────────────────────────────────────────────
#  POST /api/data — request handling (no DB)
# ─────────────────────────────────────────────
class TestSaveDataRequests:
    def test_requires_json_content_type(self, app_client, stub_db):
        resp = app_client.post("/api/data", data="trigger_words=x", content_type="text/plain")
        assert resp.status_code == 415

    def test_invalid_json_returns_400(self, app_client, stub_db):
        resp = app_client.post("/api/data", data="not json", content_type="application/json")
        assert resp.status_code == 400

    def test_non_object_returns_422(self, app_client, stub_db):
        assert app_client.post("/api/data", json=["a"]).status_code == 422

    def test_validation_error_returns_422(self, app_client, stub_db):
        resp = app_client.post("/api/data", json={**VALID_PAYLOAD, "responses": []})
        assert resp.status_code == 422
        assert "error" in resp.get_json()
        assert stub_db == {}  # nothing saved

    def test_cleans_values(self, app_client, stub_db):
        payload = {
            "trigger_words": [" help me ", "help me"],
            "responses":     [" Hi! "],
            "blocked_users": ["@spambot", " troll99 ", "123456"],
        }
        assert app_client.post("/api/data", json=payload).status_code == 200
        assert stub_db == {
            "trigger_words": ["help me"],
            "responses":     ["Hi!"],
            "blocked_users": ["spambot", "troll99", "123456"],
        }

    def test_message_mentions_poll_interval(self, app_client, stub_db, monkeypatch):
        monkeypatch.setattr(web_ui.config, "DB_POLL_INTERVAL", 7)
        data = app_client.post("/api/data", json=VALID_PAYLOAD).get_json()
        assert data["ok"] is True
        assert "7 seconds" in data["message"]

    def test_oversized_body_returns_413(self, app_client, stub_db):
        body = b'{"responses": ["' + b"x" * web_ui.MAX_REQUEST_BYTES + b'"]}'
        resp = app_client.post("/api/data", data=body, content_type="application/json")
        assert resp.status_code == 413
        assert "max 6 MB" in resp.get_json()["error"]
        assert stub_db == {}

    def test_full_size_config_fits(self, app_client, stub_db):
        """500 responses at the 2,000-character maximum must still be accepted."""
        payload = {**VALID_PAYLOAD,
                   "responses": [f"{i:04d}" + "x" * 1_996 for i in range(500)]}
        assert app_client.post("/api/data", json=payload).status_code == 200
        assert len(stub_db["responses"]) == 500

    @pytest.mark.usefixtures("password")
    def test_oversized_body_without_auth_is_401(self, app_client, stub_db):
        """Auth is checked before the body is read, so strangers get 401, not 413."""
        body = b"x" * (web_ui.MAX_REQUEST_BYTES + 1)
        resp = app_client.post("/api/data", data=body, content_type="application/json")
        assert resp.status_code == 401

    def test_trigger_too_long_returns_422(self, app_client, stub_db):
        resp = app_client.post("/api/data", json={**VALID_PAYLOAD, "trigger_words": ["x" * 101]})
        assert resp.status_code == 422
        assert "100 characters" in resp.get_json()["error"]
        assert stub_db == {}

    def test_db_error_is_generic(self, app_client, monkeypatch):
        monkeypatch.setattr(db, "save_bot_data", _raise(Exception("secret dsn detail")))
        resp = app_client.post("/api/data", json=VALID_PAYLOAD)
        assert resp.status_code == 500
        assert b"secret dsn detail" not in resp.data

    def test_get_db_error_is_generic(self, app_client, monkeypatch):
        monkeypatch.setattr(db, "load_bot_data", _raise(Exception("secret dsn detail")))
        resp = app_client.get("/api/data")
        assert resp.status_code == 500
        assert b"secret dsn detail" not in resp.data


# ─────────────────────────────────────────────
#  GET /api/stats — parameters (no DB)
# ─────────────────────────────────────────────
NO_TZ_QUERIES = ("stats_overview", "stats_by_chat", "stats_by_source", "stats_by_trigger",
                 "stats_top_authors")


class TestStatsParams:
    @pytest.fixture
    def days_seen(self, monkeypatch):
        seen = []
        for name in (*NO_TZ_QUERIES, "stats_by_hour", "stats_by_day_of_week"):
            monkeypatch.setattr(db, name, lambda *a, **kw: [])
        monkeypatch.setattr(db, "stats_over_time", lambda days, tz: seen.append(days) or [])
        return seen

    @pytest.fixture
    def zones_seen(self, monkeypatch):
        """The timezone each query that groups by day or hour was given."""
        seen = {}
        for name in NO_TZ_QUERIES:
            monkeypatch.setattr(db, name, lambda *a, **kw: [])
        monkeypatch.setattr(db, "stats_by_hour", lambda tz: seen.update(hour=tz) or [])
        monkeypatch.setattr(db, "stats_by_day_of_week", lambda tz: seen.update(dow=tz) or [])
        monkeypatch.setattr(db, "stats_over_time", lambda days, tz: seen.update(days=tz) or [])
        return seen

    def test_invalid_days_returns_400(self, app_client, days_seen):
        assert app_client.get("/api/stats?days=abc").status_code == 400

    @pytest.mark.parametrize("raw, expected", [("7", 7), ("0", 1), ("-5", 1), ("100000", 365)])
    def test_days_clamped(self, app_client, days_seen, raw, expected):
        assert app_client.get(f"/api/stats?days={raw}").status_code == 200
        assert days_seen == [expected]

    def test_defaults_to_30(self, app_client, days_seen):
        app_client.get("/api/stats")
        assert days_seen == [30]

    def test_timezone_defaults_to_config(self, app_client, zones_seen, monkeypatch):
        monkeypatch.setattr(config, "TIMEZONE", "Europe/London")
        resp = app_client.get("/api/stats")
        assert resp.get_json()["timezone"] == "Europe/London"
        assert zones_seen == {"hour": "Europe/London", "dow": "Europe/London", "days": "Europe/London"}

    def test_timezone_from_query(self, app_client, zones_seen):
        # Any capitalisation is accepted and passed on in its canonical spelling
        resp = app_client.get("/api/stats?tz=america/sao_paulo")
        assert resp.status_code == 200
        assert resp.get_json()["timezone"] == "America/Sao_Paulo"
        assert set(zones_seen.values()) == {"America/Sao_Paulo"}

    def test_never_cached(self, app_client, zones_seen):
        # Browsers must ask again every time, or they show stats from before
        assert app_client.get("/api/stats").headers["Cache-Control"] == "no-store"

    @pytest.mark.parametrize("tz", ["Mars/Olympus", "../../etc/passwd", "UTC'; DROP TABLE x;--", "x" * 500])
    def test_unknown_timezone_returns_400(self, app_client, zones_seen, tz):
        resp = app_client.get("/api/stats", query_string={"tz": tz})
        assert resp.status_code == 400
        assert "Unknown timezone" in resp.get_json()["error"]
        assert zones_seen == {}


# ─────────────────────────────────────────────
#  Authentication
# ─────────────────────────────────────────────
class TestAuth:
    PROTECTED_ROUTES = ["/", "/api/data", "/api/stats"]

    def test_no_password_set_allows_all(self, app_client, stub_db):
        for route in self.PROTECTED_ROUTES:
            assert app_client.get(route).status_code != 401, route

    @pytest.mark.usefixtures("password")
    def test_password_set_blocks_unauthenticated(self, app_client, stub_db):
        for route in self.PROTECTED_ROUTES:
            resp = app_client.get(route)
            assert resp.status_code == 401, route
            assert "Basic" in resp.headers["WWW-Authenticate"]

    @pytest.mark.usefixtures("password")
    def test_correct_credentials_allow_access(self, app_client, stub_db):
        assert app_client.get("/api/data", headers=basic_auth("admin", "secret")).status_code == 200

    @pytest.mark.usefixtures("password")
    @pytest.mark.parametrize("user, pw", [("admin", "wrong"), ("hacker", "secret"), ("admin", "")])
    def test_wrong_credentials_return_401(self, app_client, stub_db, user, pw):
        assert app_client.get("/api/data", headers=basic_auth(user, pw)).status_code == 401

    @pytest.mark.usefixtures("password")
    def test_post_also_protected(self, app_client, stub_db):
        assert app_client.post("/api/data", json=VALID_PAYLOAD).status_code == 401
        assert stub_db == {}


class TestCheckAuth:
    @pytest.fixture(autouse=True)
    def creds(self, monkeypatch):
        monkeypatch.setattr(web_ui, "_UI_USERNAME", "admin")
        monkeypatch.setattr(web_ui, "_UI_PASSWORD", "secret")

    def test_correct_credentials(self):
        assert web_ui._check_auth("admin", "secret") is True

    @pytest.mark.parametrize("user, pw", [
        ("admin", "wrong"), ("hacker", "secret"), ("hacker", "wrong"),
        ("admin", ""), ("Admin", "secret"), ("admin", "Secret"),
    ])
    def test_rejects(self, user, pw):
        assert web_ui._check_auth(user, pw) is False


class TestResolveHost:
    def test_no_password_forces_loopback(self, monkeypatch):
        monkeypatch.setattr(web_ui, "_UI_PASSWORD", "")
        assert web_ui.resolve_host("0.0.0.0") == "127.0.0.1"

    def test_no_password_keeps_loopback(self, monkeypatch):
        monkeypatch.setattr(web_ui, "_UI_PASSWORD", "")
        assert web_ui.resolve_host("localhost") == "localhost"

    def test_password_allows_any_host(self, monkeypatch):
        monkeypatch.setattr(web_ui, "_UI_PASSWORD", "secret")
        assert web_ui.resolve_host("0.0.0.0") == "0.0.0.0"


# ─────────────────────────────────────────────
#  Validation helper
# ─────────────────────────────────────────────
class TestValidate:
    def test_valid_returns_none(self):
        assert web_ui._validate(VALID_PAYLOAD) is None

    @pytest.mark.parametrize("blocked", [["@spam_bot1"], ["spambot"], ["123456789012345678"], ["first.last"], ["ab"]])
    def test_valid_blocklist(self, blocked):
        assert web_ui._validate({**VALID_PAYLOAD, "blocked_users": blocked}) is None

    def test_missing_key(self):
        assert web_ui._validate({"trigger_words": ["b"]}) is not None

    @pytest.mark.parametrize("change", [
        {"responses": []},
        {"trigger_words": "help me"},
        {"trigger_words": [""]},
        {"trigger_words": ["   "]},
        {"trigger_words": [123]},
        {"blocked_users": "spambot"},
        {"blocked_users": ["  "]},
        {"blocked_users": ["bad name!"]},
        {"blocked_users": ["spam-bot"]},   # Discord usernames have no hyphens
        {"blocked_users": ["a"]},          # too short
        {"blocked_users": ["x" * 33]},     # too long
        {"responses": ["x" * 2_001]},
        {"trigger_words": ["x" * 101]},
        {"trigger_words": ["t"] * 501},
    ])
    def test_invalid(self, change):
        assert web_ui._validate({**VALID_PAYLOAD, **change}) is not None

    def test_trigger_length_limit(self):
        assert web_ui._validate({**VALID_PAYLOAD, "trigger_words": ["x" * 100]}) is None
        # Surrounding whitespace is stripped before saving, so it doesn't count.
        assert web_ui._validate({**VALID_PAYLOAD, "trigger_words": ["  " + "x" * 100 + "  "]}) is None

    def test_non_dict(self):
        assert web_ui._validate(["a"]) is not None


# ─────────────────────────────────────────────
#  Round trips against the real DB
# ─────────────────────────────────────────────
class TestWithDatabase:
    def test_save_then_load(self, client):
        payload = {**VALID_PAYLOAD, "blocked_users": ["spambot", "123456"]}
        assert client.post("/api/data", json=payload).status_code == 200
        assert client.get("/api/data").get_json() == payload

    def test_blocked_users_default_empty(self, client):
        client.post("/api/data", json=VALID_PAYLOAD)
        assert client.get("/api/data").get_json()["blocked_users"] == []

    def test_overwrites_previous_config(self, client):
        client.post("/api/data", json=VALID_PAYLOAD)
        client.post("/api/data", json={"trigger_words": ["breaking"], "responses": ["Thanks!"]})
        assert client.get("/api/data").get_json()["trigger_words"] == ["breaking"]

    def test_health_uses_real_db(self, client):
        bot_state.tick()
        assert client.get("/health").status_code == 200

    def test_stats_empty(self, client):
        data = client.get("/api/stats").get_json()
        assert {"overview", "by_chat", "by_source", "by_trigger", "by_hour",
                "by_dow", "over_time", "top_authors"} <= data.keys()
        assert data["overview"]["total_replies"] == 0
        assert len(data["by_hour"]) == 24
        assert len(data["by_dow"]) == 7
        assert data["by_chat"] == [] and data["top_authors"] == []
        assert [r["replies"] for r in data["by_source"]] == [0, 0]

    def test_stats_reflect_saved_replies(self, client):
        save("-100:1", chat_title="Westeros fans", author_id=1, author="@alice", trigger="help me")
        data = client.get("/api/stats?days=7").get_json()
        assert data["overview"]["total_replies"] == 1
        assert data["by_chat"][0]["chat"] == "Westeros fans"
        assert data["by_trigger"][0]["trigger"] == "help me"
        assert data["top_authors"][0]["author"] == "@alice"
        assert data["over_time"][-1]["replies"] == 1

    def test_stats_in_another_timezone(self, client):
        data = client.get("/api/stats?days=7&tz=Asia/Tokyo").get_json()
        assert data["timezone"] == "Asia/Tokyo"
        assert len(data["over_time"]) == 7 and len(data["by_hour"]) == 24

    def test_stats_split_keyword_and_mention(self, client):
        save("-100:1", author_id=1, author="@alice", trigger="help me")
        save("-100:2", author_id=2, author="Bob", source="mention")
        data = client.get("/api/stats").get_json()
        assert data["overview"]["keyword_replies"] == 1
        assert data["overview"]["mention_replies"] == 1
        assert data["by_source"] == [
            {"source": "keyword", "replies": 1},
            {"source": "mention", "replies": 1},
        ]
        assert [r["trigger"] for r in data["by_trigger"]] == ["help me"]
        assert data["over_time"][-1]["keyword"] == 1
        assert data["over_time"][-1]["mention"] == 1
