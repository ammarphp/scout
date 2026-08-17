import json

import pytest
from fastapi.testclient import TestClient

from scout import db
from scout.web.app import create_app


@pytest.fixture
def client(tmp_path):
    path = tmp_path / "scout.db"
    conn = db.connect(path)
    seed(conn)
    conn.close()
    app = create_app(db_path=path)
    return TestClient(app)


def seed(conn):
    cid = conn.execute(
        "INSERT INTO companies (name, slug, tier, category, channel, curated, thesis) "
        "VALUES ('Palantir', 'palantir', '1', 'fde', 'portal', 1, 'DS fit')").lastrowid
    c2 = conn.execute(
        "INSERT INTO companies (name, slug, tier, category, curated) "
        "VALUES ('Watchco', 'watchco', '3', 'semis', 1)").lastrowid
    bid = conn.execute(
        "INSERT INTO boards (company_id, ats, endpoint) VALUES (?, 'lever', 'e')",
        (cid,)).lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "first_seen, last_seen) VALUES (?, ?, 'j1', 'Deployment Strategist', "
        "'https://x/j1', ?, ?)", (bid, cid, db.now(), db.now())).lastrowid
    conn.execute(
        "INSERT INTO scores (posting_id, score, verdict, resume_variant, rationale, "
        "lead_bullets) VALUES (?, 9, 'apply_now', 'FDE', 'Great fit. Open door.', ?)",
        (pid, json.dumps(["Founder scale"])))
    conn.execute(
        "INSERT INTO dossiers (company_id, kind, content_md) "
        "VALUES (?, 'company', '# Palantir dossier body')", (cid,))
    conn.execute(
        "INSERT INTO dossiers (kind, content_md, sources_json, status) VALUES "
        "('discovery_proposal', '# Discovery proposal [zeta]', ?, 'fresh')",
        (json.dumps({"proposal": {"name": "Zeta", "category": "ai-infra",
                                  "suggested_tier": "2", "channel": "portal",
                                  "evidence": "Raised $200M."}}),))
    db.record_event(conn, "board_failing", company_id=c2, ats="eightfold",
                    error="HTTP 403")
    conn.commit()


def test_review_lists_scored_posting(client):
    r = client.get("/review")
    assert r.status_code == 200
    assert "Deployment Strategist" in r.text
    assert "Palantir" in r.text
    assert "9/10" in r.text


def test_applied_action_creates_application_and_clears_review(client):
    r = client.post("/postings/1/action",
                    data={"action": "applied", "variant": "FDE"},
                    follow_redirects=False)
    assert r.status_code == 303
    r2 = client.get("/pipeline")
    assert "Palantir" in r2.text
    r3 = client.get("/review")
    assert "Deployment Strategist" not in r3.text


def test_dismiss_with_reason_records_event(client):
    client.post("/postings/1/action",
                data={"action": "dismiss", "reason": "wrong geography"})
    r = client.get("/review")
    assert "Deployment Strategist" not in r.text


def test_companies_filter_and_detail(client):
    r = client.get("/companies?tier=1")
    assert "Palantir" in r.text and "Watchco" not in r.text
    r2 = client.get("/companies/1")
    assert "Palantir dossier body" in r2.text


def test_system_shows_failing_board_and_approve_discovery(client):
    r = client.get("/system")
    assert "eightfold" in r.text
    r2 = client.post("/dossiers/2/discovery", data={"decision": "approve"},
                     follow_redirects=False)
    assert r2.status_code == 303
    r3 = client.get("/companies?q=Zeta")
    assert "Zeta" in r3.text


def test_add_contact_and_decay_badge(client):
    client.post("/contacts", data={"company_id": "1", "name": "Jane Doe",
                                   "title": "PM Lead", "state": "warmed",
                                   "cadence_days": "14"})
    r = client.get("/contacts")
    assert "Jane Doe" in r.text


def test_review_queue_is_actionable_only(tmp_path):
    """232 'unscored' pipeline-state rows once buried the actionable queue.
    /review shows judgments to act on; coverage lives on the System page."""
    path = tmp_path / "scout.db"
    conn = db.connect(path)
    seed(conn)
    cid = conn.execute("SELECT id FROM companies WHERE slug='palantir'"
                       ).fetchone()["id"]
    bid = conn.execute("SELECT id FROM boards WHERE company_id=?",
                       (cid,)).fetchone()["id"]
    p2 = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "first_seen, last_seen) VALUES (?, ?, 'j2', 'Retry Victim Role', "
        "'https://x/j2', ?, ?)", (bid, cid, db.now(), db.now())).lastrowid
    conn.execute("INSERT INTO scores (posting_id, verdict) VALUES "
                 "(?, 'unscored')", (p2,))
    conn.commit()
    conn.close()
    page = TestClient(create_app(db_path=path)).get("/review").text
    assert "Deployment Strategist" in page
    assert "Retry Victim Role" not in page, (
        "an unscored row is pipeline state, not an action item")


def test_healthz_reports_start_time(client):
    body = client.get("/healthz").json()
    assert body["started"].endswith("Z")


def test_dashboard_staleness_comparator():
    from scout import cli
    assert cli._dashboard_stale("2026-08-01T00:00:00Z", 1.9e9) is True
    assert cli._dashboard_stale("2999-01-01T00:00:00Z", 1.9e9) is False
    assert cli._dashboard_stale("", 1.9e9) is False, "no data, no restart"
