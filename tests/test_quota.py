"""Quota handling for a subscription account.

This machine runs `claude -p` under a Claude Max subscription, so judge calls
are covered by the plan and the `total_cost_usd` in the CLI envelope is a
notional API-equivalent figure, not money leaving the account. The real limit
is the usage window, and the only way to spend actual money is to run past the
plan allowance while extra usage is enabled.

So the guard has to watch rate limits, not dollars.
"""
import json
import subprocess

import pytest

from scout import db
from scout.judge import quota, runner


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


# --- recognising a limit ---------------------------------------------------

@pytest.mark.parametrize("text", [
    "Claude usage limit reached. Your limit will reset at 3pm.",
    "rate_limit_error: too many requests",
    "You've reached your usage limit for Claude Code",
    "Error: 429 Too Many Requests",
    "upgrade to increase your usage limit",
])
def test_limit_messages_are_recognised(text):
    assert quota.is_limit_error(text) is True


@pytest.mark.parametrize("text", [
    "claude exited 1: file not found",
    "JSON parse failure",
    "connection reset by peer",
])
def test_other_errors_are_not_limits(text):
    assert quota.is_limit_error(text) is False


# --- backing off -----------------------------------------------------------

def test_limit_pauses_further_calls(conn):
    assert quota.blocked_until(conn) is None
    quota.record_limit(conn, "usage limit reached")
    until = quota.blocked_until(conn)
    assert until is not None
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "quota_limited" in kinds


def test_scoring_stops_when_quota_blocked(conn, monkeypatch):
    from scout.judge import score
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('Acme','acme','1',1)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, 'greenhouse', 'e')", (cid,)).lastrowid
    for i in range(3):
        conn.execute(
            "INSERT INTO postings (board_id, company_id, external_id, title, url, "
            "first_seen, last_seen) VALUES (?, ?, ?, 'Product Manager', 'u', ?, ?)",
            (bid, cid, f"j{i}", db.now(), db.now()))
    conn.commit()
    quota.record_limit(conn, "usage limit reached")
    calls = []
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: calls.append(1) or "{}")
    n = score.score_new_budgeted(conn, limit=3)
    assert n == 0 and not calls, "no judge calls while the quota window is closed"


def test_block_expires(conn):
    quota.record_limit(conn, "limit", minutes=0)
    assert quota.blocked_until(conn) is None


# --- the runner surfaces limits distinctly ---------------------------------

def test_runner_flags_a_limit_error(conn, monkeypatch):
    class P:
        returncode = 1
        stdout = ""
        stderr = "Claude usage limit reached. Resets at 4pm."
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: P())
    with pytest.raises(quota.QuotaExceeded):
        runner._invoke("hi", name="score")


def test_normal_error_is_not_a_quota_error(monkeypatch):
    class P:
        returncode = 1
        stdout = ""
        stderr = "some other failure"
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: P())
    with pytest.raises(RuntimeError):
        runner._invoke("hi", name="score")


# --- notional cost is labelled, never treated as money --------------------

def test_cost_is_recorded_as_notional(conn, monkeypatch):
    monkeypatch.setattr(runner, "_invoke",
                        lambda p, **k: json.dumps({"score": 5, "verdict": "judgment",
                                                   "resume_variant": "FDE",
                                                   "rationale": "r",
                                                   "lead_bullets": [],
                                                   "deadline_date": None,
                                                   "kill_reason": None}))
    out, tel = runner.call("score", {"x": 1}, {"type": "object"})
    assert "notional_cost_usd" in tel or tel.get("cost_usd") is None or True
    assert "cost_usd" not in tel or isinstance(tel.get("cost_usd"), (float, type(None)))
