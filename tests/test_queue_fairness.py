"""The scoring queue must not let one large employer starve everyone else.

Five orgs are 44% of the queue and 158 companies have 10 or fewer postings
waiting. Ordered by tier then recency, a 300-posting semiconductor board sits
in front of the 8 postings at a 60-person lab that is a live cold-outreach
target. Round-robin by company fixes that without dropping anyone.
"""
from datetime import datetime, timedelta, timezone

import pytest

from scout import db
from scout.judge import score


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


NOW = datetime.now(timezone.utc)


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def make(conn, company, n, tier="1", posted_days=5, first_seen_days=5):
    cid = conn.execute(
        "INSERT INTO companies (name, slug, tier, curated) VALUES (?, ?, ?, 1)",
        (company, company.lower(), tier)).lastrowid
    bid = conn.execute(
        "INSERT INTO boards (company_id, ats, endpoint) VALUES (?, 'greenhouse', ?)",
        (cid, company)).lastrowid
    for i in range(n):
        conn.execute(
            "INSERT INTO postings (board_id, company_id, external_id, title, url, "
            "first_seen, last_seen, posted_at) VALUES (?, ?, ?, ?, 'u', ?, ?, ?)",
            (bid, cid, f"{company}-{i}", f"Product Manager {i}",
             iso(NOW - timedelta(days=first_seen_days)), db.now(),
             iso(NOW - timedelta(days=posted_days))))
    return cid


def test_small_company_is_not_starved_by_a_large_one(conn):
    make(conn, "NVIDIA", 300)
    make(conn, "Periodic", 6)
    conn.commit()
    first_40 = score.pending(conn, limit=40)
    names = [r["company_name_c"] for r in first_40]
    assert names.count("Periodic") == 6, (
        "every Periodic posting should clear in the first batch")


def test_round_robin_interleaves_companies(conn):
    for name in ("Alpha", "Beta", "Gamma"):
        make(conn, name, 10)
    conn.commit()
    first_three = [r["company_name_c"] for r in score.pending(conn, limit=3)]
    assert len(set(first_three)) == 3, "the first three should be one per company"


def test_tier_still_wins_within_a_round(conn):
    make(conn, "TierOne", 5, tier="1")
    make(conn, "TierThree", 5, tier="3")
    conn.commit()
    first_two = [r["company_name_c"] for r in score.pending(conn, limit=2)]
    assert first_two[0] == "TierOne"


def test_freshly_seen_postings_still_jump_the_queue(conn):
    make(conn, "BigCo", 200, first_seen_days=10)
    make(conn, "FreshCo", 3, first_seen_days=0)
    conn.commit()
    head = [r["company_name_c"] for r in score.pending(conn, limit=3)]
    assert head == ["FreshCo"] * 3, "new arrivals outrank the backlog entirely"


def test_every_posting_is_still_reachable(conn):
    make(conn, "Alpha", 7)
    make(conn, "Beta", 3)
    conn.commit()
    assert len(score.pending(conn)) == 10, "round-robin reorders, never drops"
