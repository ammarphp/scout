import types

import pytest

from scout import db, ingest
from scout.models import Posting


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def make_company(conn, name="Acme", slug="acme", tier="1"):
    return conn.execute(
        "INSERT INTO companies (name, slug, tier) VALUES (?, ?, ?)",
        (name, slug, tier)).lastrowid


def make_board(conn, company_id, ats="fake", endpoint="http://x"):
    return conn.execute(
        "INSERT INTO boards (company_id, ats, endpoint) VALUES (?, ?, ?)",
        (company_id, ats, endpoint)).lastrowid


def fake_adapter(postings, etag=None, raise_exc=None):
    mod = types.SimpleNamespace()
    def fetch(board):
        if raise_exc:
            raise raise_exc
        return postings, etag
    mod.fetch = fetch
    return mod


P1 = Posting(external_id="j1", title="Deployment Strategist", location="NYC", url="http://x/j1")
P2 = Posting(external_id="j2", title="BizOps Analyst", location="SF", url="http://x/j2")


def test_new_postings_inserted_with_events(conn, monkeypatch):
    cid = make_company(conn)
    make_board(conn, cid)
    monkeypatch.setitem(ingest.ADAPTERS, "fake", fake_adapter([P1, P2]))
    stats = ingest.run_poll(conn)
    assert stats.new == 2
    rows = conn.execute("SELECT * FROM postings ORDER BY external_id").fetchall()
    assert [r["external_id"] for r in rows] == ["j1", "j2"]
    assert all(r["company_id"] == cid and r["first_seen"] for r in rows)
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert kinds.count("posting_new") == 2


def test_second_poll_no_duplicates(conn, monkeypatch):
    cid = make_company(conn)
    make_board(conn, cid)
    monkeypatch.setitem(ingest.ADAPTERS, "fake", fake_adapter([P1]))
    ingest.run_poll(conn)
    stats = ingest.run_poll(conn)
    assert stats.new == 0
    assert conn.execute("SELECT COUNT(*) c FROM postings").fetchone()["c"] == 1
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert kinds.count("posting_new") == 1


def test_removed_posting_closed_with_event(conn, monkeypatch):
    cid = make_company(conn)
    make_board(conn, cid)
    monkeypatch.setitem(ingest.ADAPTERS, "fake", fake_adapter([P1, P2]))
    ingest.run_poll(conn)
    monkeypatch.setitem(ingest.ADAPTERS, "fake", fake_adapter([P1]))
    stats = ingest.run_poll(conn)
    assert stats.closed == 1
    row = conn.execute(
        "SELECT closed_at FROM postings WHERE external_id='j2'").fetchone()
    assert row["closed_at"]
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert kinds.count("posting_closed") == 1


def test_unchanged_etag_skips_and_does_not_close(conn, monkeypatch):
    cid = make_company(conn)
    make_board(conn, cid)
    monkeypatch.setitem(ingest.ADAPTERS, "fake", fake_adapter([P1], etag='"e1"'))
    ingest.run_poll(conn)
    monkeypatch.setitem(ingest.ADAPTERS, "fake", fake_adapter(None, etag='"e1"'))
    stats = ingest.run_poll(conn)
    assert stats.unchanged == 1
    assert stats.closed == 0
    row = conn.execute("SELECT closed_at FROM postings WHERE external_id='j1'").fetchone()
    assert row["closed_at"] is None


def test_failing_board_isolated_and_counted(conn, monkeypatch):
    c1 = make_company(conn, "Bad", "bad")
    c2 = make_company(conn, "Good", "good")
    make_board(conn, c1, ats="failing")
    make_board(conn, c2, ats="fake")
    monkeypatch.setitem(ingest.ADAPTERS, "failing",
                        fake_adapter(None, raise_exc=RuntimeError("boom")))
    monkeypatch.setitem(ingest.ADAPTERS, "fake", fake_adapter([P1]))
    for _ in range(3):
        stats = ingest.run_poll(conn)
    assert stats.failed == 1
    fails = conn.execute(
        "SELECT consecutive_failures FROM boards WHERE ats='failing'").fetchone()
    assert fails["consecutive_failures"] == 3
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert kinds.count("board_failing") == 1
    assert conn.execute("SELECT COUNT(*) c FROM postings").fetchone()["c"] == 1


def test_aggregate_creates_uncurated_company(conn, monkeypatch):
    make_board(conn, None, ats="fake")
    agg = Posting(external_id="a1", title="Strategy Analyst", url="http://y/a1",
                  company_name="Zeta Motors", raw={"sponsorship": "Other"})
    monkeypatch.setitem(ingest.ADAPTERS, "fake", fake_adapter([agg]))
    ingest.run_poll(conn)
    comp = conn.execute("SELECT * FROM companies WHERE name='Zeta Motors'").fetchone()
    assert comp is not None
    assert comp["curated"] == 0
    post = conn.execute("SELECT company_id FROM postings WHERE external_id='a1'").fetchone()
    assert post["company_id"] == comp["id"]
