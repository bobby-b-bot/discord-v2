"""
Discord Bot — Web UI
────────────────────
A lightweight Flask app to view and edit the bot config and see analytics.
Served by waitress in a background thread alongside the bot.

Password protection
───────────────────
Set WEB_UI_USERNAME and WEB_UI_PASSWORD to enable HTTP Basic Auth on every
route except /health. Without a password the UI only listens on 127.0.0.1,
so it is never exposed unauthenticated.
"""

import functools
import hashlib
import hmac
import logging
import os

from flask import Flask, Response, jsonify, render_template, request

from discordbot import bot_state, config, db, defaults
from discordbot.validation import clean_config, validate_config

log = logging.getLogger(__name__)

app = Flask(__name__)

# ─────────────────────────────────────────────
#  Auth configuration
# ─────────────────────────────────────────────
_UI_USERNAME = config.get("WEB_UI_USERNAME", "admin")
_UI_PASSWORD = os.environ.get("WEB_UI_PASSWORD", "")   # empty = no auth (loopback only)

_LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def _check_auth(username: str, password: str) -> bool:
    """Constant-time comparison to prevent timing attacks."""
    ok_user = hmac.compare_digest(username.encode(), _UI_USERNAME.encode())
    ok_pass = hmac.compare_digest(
        hashlib.sha256(password.encode()).digest(),
        hashlib.sha256(_UI_PASSWORD.encode()).digest(),
    )
    return ok_user and ok_pass


def _auth_required(f):
    """Enforce HTTP Basic Auth when WEB_UI_PASSWORD is set."""
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        if not _UI_PASSWORD:
            return f(*args, **kwargs)
        auth = request.authorization
        if not auth or not _check_auth(auth.username or "", auth.password or ""):
            return Response(
                "Authentication required.",
                401,
                {"WWW-Authenticate": 'Basic realm="Discord Bot UI"'},
            )
        return f(*args, **kwargs)
    return wrapper


# ─────────────────────────────────────────────
#  Validation
# ─────────────────────────────────────────────
# Largest accepted request body. 500 responses of 2,000 characters is ~1 MB of
# JSON (more if non-ASCII is \u-escaped), so 6 MB leaves room for a full config.
MAX_REQUEST_BYTES = 6 * 1024 * 1024
app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_BYTES

# The rules themselves live in validation.py (shared with the defaults file).
_validate = validate_config

# ─────────────────────────────────────────────
#  Routes
# ─────────────────────────────────────────────
@app.route("/health")
def health():
    """
    Unauthenticated liveness probe used by the Docker healthcheck.
    200 if the DB is reachable and the bot was connected to Discord recently,
    else 503. Deliberately reveals no error details.
    """
    checks = {}
    try:
        db.ping()
        checks["database"] = {"ok": True}
    except Exception:
        log.warning("Health check: database unreachable", exc_info=True)
        checks["database"] = {"ok": False, "error": "unreachable"}

    checks["discord"] = bot_state.status()

    healthy = all(c["ok"] for c in checks.values())
    return jsonify({"status": "ok" if healthy else "degraded", "checks": checks}), (
        200 if healthy else 503
    )


def _branding() -> dict[str, str]:
    """Branding is read once, on first use (after logging is set up, so warnings show)."""
    if "BRANDING" not in app.config:
        app.config["BRANDING"] = config.branding(file_values=defaults.load()["branding"])
    return app.config["BRANDING"]


@app.after_request
def _no_store_api(resp):
    """
    API answers change all the time: tell browsers not to keep a copy. Without
    this, a browser may reuse an old answer for a while (Firefox does), so the
    page shows stale stats or config.
    """
    if request.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.errorhandler(413)
def too_large(_err):
    limit_mb = MAX_REQUEST_BYTES // (1024 * 1024)
    return jsonify({"error": f"Request too large (max {limit_mb} MB)"}), 413


@app.route("/")
@_auth_required
def index():
    return render_template("index.html", brand=_branding(), default_timezone=config.TIMEZONE)


@app.route("/api/data", methods=["GET"])
@_auth_required
def get_data():
    try:
        trigger_words, responses, blocked_users = db.load_bot_data()
    except Exception:
        log.exception("Error loading bot config from DB")
        return jsonify({"error": "Could not load config — check the server logs."}), 500
    return jsonify({
        "trigger_words": trigger_words,
        "responses":     responses,
        "blocked_users": blocked_users,
    })


@app.route("/api/data", methods=["POST"])
@_auth_required
def save_data():
    # Requiring application/json means browsers must send a CORS preflight,
    # so other sites can't forge this request with the user's cached credentials.
    if not request.is_json:
        return jsonify({"error": "Content-Type must be application/json"}), 415

    data = request.get_json(silent=True)
    if data is None:
        return jsonify({"error": "Invalid JSON body"}), 400

    error = _validate(data)
    if error:
        return jsonify({"error": error}), 422

    try:
        db.save_bot_data(**clean_config(data))
    except Exception:
        log.exception("Error saving bot config to DB")
        return jsonify({"error": "Could not save config — check the server logs."}), 500

    return jsonify({
        "ok": True,
        "message": f"Saved! The bot will pick up changes within {config.DB_POLL_INTERVAL:g} seconds.",
    })


@app.route("/api/stats")
@_auth_required
def get_stats():
    try:
        days = int(request.args.get("days", 30))
    except ValueError:
        return jsonify({"error": "'days' must be an integer"}), 400
    days = max(1, min(days, 365))

    # Days and hours are counted in this timezone; TIMEZONE unless the browser picks one.
    requested_tz = request.args.get("tz", "")[:64]
    tz = config.timezone_name(requested_tz) if requested_tz else config.TIMEZONE
    if tz is None:
        return jsonify({"error": f"Unknown timezone {requested_tz!r}"}), 400

    try:
        return jsonify({
            "timezone":    tz,
            "overview":    db.stats_overview(),
            "by_chat":     db.stats_by_chat(),
            "by_source":   db.stats_by_source(),
            "by_trigger":  db.stats_by_trigger(),
            "by_hour":     db.stats_by_hour(tz),
            "by_dow":      db.stats_by_day_of_week(tz),
            "over_time":   db.stats_over_time(days, tz),
            "top_authors": db.stats_top_authors(),
        })
    except Exception:
        log.exception("Error fetching stats")
        return jsonify({"error": "Could not load stats — check the server logs."}), 500


# ─────────────────────────────────────────────
#  Server
# ─────────────────────────────────────────────
def resolve_host(host: str) -> str:
    """Never expose the UI beyond localhost without a password."""
    if not _UI_PASSWORD and host not in _LOOPBACK:
        log.warning(
            "WEB_UI_PASSWORD is not set — the Web UI will only listen on 127.0.0.1. "
            "Set a password to make it reachable from other machines."
        )
        return "127.0.0.1"
    return host


def start(host: str = config.WEB_UI_HOST, port: int = config.WEB_UI_PORT) -> None:
    """Serve the UI with waitress (blocking — call from a thread)."""
    from waitress import serve

    host = resolve_host(host)
    brand = _branding()  # validate now so warnings appear at startup
    log.info("🌐 Web UI (%s) listening on http://%s:%d", brand["name"], host, port)
    serve(app, host=host, port=port, threads=4)
