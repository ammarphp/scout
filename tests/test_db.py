import json
import sqlite3

import pytest

from scout import db

TABLES = {
    "companies", "boards", "postings", "scores", "contacts",
    "applications", "events", "dossiers", "meta",
}


def test_connect_creates_schema(tmp_path):
    conn = db.connect(tmp_path / "scout.db")
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    names = {r["name"] for r in rows}
    assert TABLES <= names
    assert db.get_meta(conn, "schema_version") == str(len(db.MIGRATIONS))


def test_connect_idempotent(tmp_path):
    path = tmp_path / "scout.db"
    db.connect(path).close()
    conn = db.connect(path)
    assert db.get_meta(conn, "schema_version") == str(len(db.MIGRATIONS))


def test_meta_roundtrip(tmp_path):
    conn = db.connect(tmp_path / "scout.db")
    db.set_meta(conn, "last_digest_at", "2026-07-30T07:45:00")
    assert db.get_meta(conn, "last_digest_at") == "2026-07-30T07:45:00"
    assert db.get_meta(conn, "missing") is None


def test_record_event_roundtrip(tmp_path):
    conn = db.connect(tmp_path / "scout.db")
    company_id = conn.execute(
        "INSERT INTO companies (name, slug) VALUES ('Acme', 'acme')"
    ).lastrowid
    db.record_event(conn, "posting_new", company_id=company_id, title="PM", score=9)
    row = conn.execute("SELECT * FROM events").fetchone()
    assert row["kind"] == "posting_new"
    assert row["company_id"] == company_id
    assert json.loads(row["payload_json"]) == {"title": "PM", "score": 9}
    assert row["ts"]


def test_foreign_keys_enforced(tmp_path):
    conn = db.connect(tmp_path / "scout.db")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO boards (company_id, ats, endpoint) VALUES (999, 'greenhouse', 'x')")


def test_posting_unique_per_board(tmp_path):
    conn = db.connect(tmp_path / "scout.db")
    cid = conn.execute(
        "INSERT INTO companies (name, slug) VALUES ('Acme', 'acme')").lastrowid
    bid = conn.execute(
        "INSERT INTO boards (company_id, ats, endpoint) VALUES (?, 'greenhouse', 'x')",
        (cid,)).lastrowid
    conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, first_seen, last_seen) "
        "VALUES (?, ?, 'j1', 'PM', 'u', 't', 't')", (bid, cid))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO postings (board_id, company_id, external_id, title, url, first_seen, last_seen) "
            "VALUES (?, ?, 'j1', 'PM2', 'u2', 't', 't')", (bid, cid))
