"""Quota awareness for a subscription account.

This machine authenticates `claude -p` against a Claude Max subscription, so
judge calls are covered by the plan. The `total_cost_usd` field in the CLI
envelope is a notional API-equivalent price, not a charge: a three-token "reply
ok" call reports $0.042 because the figure is dominated by system-prompt cache
tokens that the subscription already covers.

That makes a dollar budget the wrong instrument. The real limit is the usage
window, and the only route to an actual bill is running past the plan allowance
while extra usage is enabled on the account. So the guard watches for rate-limit
responses and stops until the window reopens.
"""
import json
import re
from datetime import datetime, timedelta, timezone

from scout import db

DEFAULT_PAUSE_MINUTES = 45

_LIMIT_RE = re.compile(
    r"usage limit|rate.?limit|too many requests|\b429\b|quota exceeded|"
    r"limit will reset|reached your (usage|plan) limit|upgrade to increase",
    re.I)


class QuotaExceeded(RuntimeError):
    """The plan's usage window is closed. Not a failure, just a wait."""


def is_limit_error(text: str) -> bool:
    return bool(text) and bool(_LIMIT_RE.search(str(text)))


def _reset_hint(text: str) -> int | None:
    """Minutes until reset, when the message says so."""
    m = re.search(r"reset[s]?\s+(?:at\s+)?(\d{1,2})\s*(am|pm)", str(text), re.I)
    if not m:
        return None
    hour = int(m.group(1)) % 12 + (12 if m.group(2).lower() == "pm" else 0)
    now = datetime.now().astimezone()
    target = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return max(1, int((target - now).total_seconds() // 60))


def record_limit(conn, message: str, minutes: int | None = None) -> str:
    """Note that the window is closed and when to try again."""
    if minutes is None:
        minutes = _reset_hint(message) or DEFAULT_PAUSE_MINUTES
    until = (datetime.now(timezone.utc) + timedelta(minutes=minutes)
             ).strftime("%Y-%m-%dT%H:%M:%SZ")
    db.set_meta(conn, "quota_blocked_until", until)
    db.record_event(conn, "quota_limited", until=until,
                    message=str(message)[:200], pause_minutes=minutes)
    return until


def blocked_until(conn) -> str | None:
    """The timestamp the pause lifts, or None if calls may proceed."""
    until = db.get_meta(conn, "quota_blocked_until")
    if not until:
        return None
    if until <= datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"):
        db.set_meta(conn, "quota_blocked_until", "")
        return None
    return until


def clear(conn) -> None:
    db.set_meta(conn, "quota_blocked_until", "")


def usage_today(conn) -> dict:
    """Call counts and notional (not billed) cost for the trailing 24 hours."""
    since = (datetime.now(timezone.utc) - timedelta(hours=24)
             ).strftime("%Y-%m-%dT%H:%M:%SZ")
    calls = notional = 0
    for r in conn.execute(
            "SELECT payload_json FROM events WHERE kind='judge_call' AND ts >= ?",
            (since,)):
        p = json.loads(r["payload_json"] or "{}")
        if not p.get("ok"):
            continue
        calls += 1
        notional += float(p.get("notional_cost_usd") or p.get("cost_usd") or 0)
    return {"calls": calls, "notional_cost_usd": round(notional, 2)}
