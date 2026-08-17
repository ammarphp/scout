"""Postings older than the age window are not worth paying to score."""
import json
import types
from datetime import datetime, timedelta, timezone

import pytest

from scout import db, ingest
from scout.ingest import dates
from scout.judge import score
from scout.models import Posting


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


NOW = datetime.now(timezone.utc)


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


# --- date extraction per ATS ---------------------------------------------

def test_parse_greenhouse_iso():
    got = dates.parse_posted({"updated_at": "2026-07-14T18:35:00-04:00"}, "greenhouse")
    assert got.startswith("2026-07-14")


def test_parse_lever_epoch_millis():
    got = dates.parse_posted({"createdAt": 1731430306017}, "lever")
    assert got.startswith("2024-11-12")


def test_parse_ashby_iso_with_micros():
    got = dates.parse_posted({"publishedAt": "2026-07-17T21:32:12.986+00:00"}, "ashby")
    assert got.startswith("2026-07-17")


def test_parse_simplify_epoch_seconds():
    got = dates.parse_posted({"date_posted": 1778076634}, "simplify")
    assert got.startswith("2026-")


def test_parse_smartrecruiters_iso():
    got = dates.parse_posted({"releasedDate": "2021-03-05T09:36:11.000Z"},
                             "smartrecruiters")
    assert got.startswith("2021-03-05")


def test_parse_jibe_iso():
    got = dates.parse_posted({"posted_date": "2026-04-27T09:16:00+0000"}, "jibe")
    assert got.startswith("2026-04-27")


def test_parse_eightfold_epoch():
    got = dates.parse_posted({"t_update": 1753600000}, "eightfold")
    assert got.startswith("2025-") or got.startswith("2026-")


@pytest.mark.parametrize("text,max_age_days", [
    ("Posted Today", 0),
    ("Posted Yesterday", 1),
    ("Posted 4 Days Ago", 4),
    ("Posted 30+ Days Ago", 30),
])
def test_parse_workday_relative(text, max_age_days):
    got = dates.parse_posted({"postedOn": text}, "workday")
    assert got is not None
    age = (NOW - datetime.strptime(got, "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=timezone.utc)).days
    assert abs(age - max_age_days) <= 1


def test_parse_unknown_returns_none():
    assert dates.parse_posted({}, "greenhouse") is None
    assert dates.parse_posted({"updated_at": "garbage"}, "greenhouse") is None


# --- poll stores posted_at ------------------------------------------------

def test_poll_records_posted_at(conn, monkeypatch):
    cid = conn.execute(
        "INSERT INTO companies (name, slug, tier, curated) "
        "VALUES ('Acme','acme','1',1)").lastrowid
    conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                 "VALUES (?, 'greenhouse', 'http://x')", (cid,))
    mod = types.SimpleNamespace()
    mod.fetch = lambda b: ([Posting(external_id="j1", title="DS", url="u",
                                    raw={"updated_at": "2026-05-01T00:00:00Z"})], None)
    monkeypatch.setitem(ingest.ADAPTERS, "greenhouse", mod)
    ingest.run_poll(conn)
    row = conn.execute("SELECT posted_at FROM postings").fetchone()
    assert row["posted_at"].startswith("2026-05-01")


# --- the age window -------------------------------------------------------

def seed(conn, posted_at, title="Deployment Strategist", tier="1"):
    cid = conn.execute(
        "INSERT INTO companies (name, slug, tier, curated) VALUES (?, ?, ?, 1)",
        (title, title.lower().replace(" ", "-"), tier)).lastrowid
    bid = conn.execute(
        "INSERT INTO boards (company_id, ats, endpoint) VALUES (?, 'greenhouse', ?)",
        (cid, title)).lastrowid
    return conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "first_seen, last_seen, posted_at) VALUES (?, ?, ?, ?, 'u', ?, ?, ?)",
        (bid, cid, title, title, db.now(), db.now(), posted_at)).lastrowid


def test_posting_older_than_window_is_not_scored(conn):
    old = seed(conn, iso(NOW - timedelta(days=45)), "Old Role")
    fresh = seed(conn, iso(NOW - timedelta(days=3)), "Fresh Role")
    conn.commit()
    ids = [r["id"] for r in score.pending(conn)]
    assert fresh in ids
    assert old not in ids


def test_unknown_posted_at_still_scored(conn):
    """A missing date must not silently drop a live posting."""
    unknown = seed(conn, None, "Undated Role")
    conn.commit()
    assert unknown in [r["id"] for r in score.pending(conn)]


def test_stale_postings_marked_once_not_rechecked(conn):
    seed(conn, iso(NOW - timedelta(days=60)), "Ancient Role")
    conn.commit()
    n = score.mark_stale(conn)
    assert n == 1
    row = conn.execute("SELECT verdict, kill_reason FROM scores").fetchone()
    assert row["verdict"] == "skip"
    assert row["kill_reason"] == "stale_posting"
    assert score.mark_stale(conn) == 0


def test_window_is_configurable(conn, monkeypatch):
    monkeypatch.setattr(score, "MAX_POSTING_AGE_DAYS", 90)
    old = seed(conn, iso(NOW - timedelta(days=45)), "Old Role")
    conn.commit()
    assert old in [r["id"] for r in score.pending(conn)]


def test_reopened_old_posting_still_excluded(conn):
    """Age is about the advert, not about when we noticed it."""
    pid = seed(conn, iso(NOW - timedelta(days=200)), "Zombie Role")
    conn.execute("UPDATE postings SET first_seen=? WHERE id=?", (db.now(), pid))
    conn.commit()
    assert pid not in [r["id"] for r in score.pending(conn)]
