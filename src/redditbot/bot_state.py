"""
Shared bot state
────────────────
Lightweight in-process state that the bot loop writes to and the
web UI / health endpoint reads from.  All access is thread-safe.
"""

import threading
import time

_lock = threading.Lock()

# time.monotonic() of the last stream iteration (a comment, or the None that
# the stream yields after each empty poll because of pause_after=0).
# None means the bot hasn't started iterating yet.
_last_heartbeat: float | None = None

# How long (seconds) without a heartbeat before we consider the bot stalled.
# The loop polls every few seconds (STREAM_IDLE_SLEEP), so this leaves a wide margin.
HEARTBEAT_TIMEOUT = 120


def tick() -> None:
    """Called by the bot loop on every stream iteration to record liveness."""
    global _last_heartbeat
    with _lock:
        _last_heartbeat = time.monotonic()


def status() -> dict:
    """
    Return a dict describing the bot's current liveness:
      - ok (bool): True if the bot is running and not stalled
      - last_heartbeat_seconds_ago (float | None): seconds since last tick
      - stale (bool): True if the heartbeat is overdue
    """
    with _lock:
        hb = _last_heartbeat

    if hb is None:
        return {"ok": False, "last_heartbeat_seconds_ago": None, "stale": True}

    age = time.monotonic() - hb
    stale = age > HEARTBEAT_TIMEOUT
    return {
        "ok": not stale,
        "last_heartbeat_seconds_ago": round(age, 1),
        "stale": stale,
    }
