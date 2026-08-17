import pytest

from scout import cli, db


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def test_status_text_counts(conn):
    conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                 "VALUES ('A', 'a', '1', 1)")
    text = cli.status_text(conn)
    assert "companies: 1" in text
    assert "open postings: 0" in text


def test_doctor_reports_missing_env(conn, monkeypatch, tmp_path):
    monkeypatch.setattr("scout.config.ENV_PATH", tmp_path / "env")
    checks = cli.doctor_checks(conn)
    joined = " ".join(c[1] for c in checks)
    assert any(not ok for ok, _ in checks)  # something is unconfigured in a bare env
    assert "ntfy" in joined.lower() or "smtp" in joined.lower()


def test_red_items_from_scores_helper(conn):
    import json
    cid = conn.execute(
        "INSERT INTO companies (name, slug, tier, curated) VALUES ('P', 'p', '1', 1)"
    ).lastrowid
    bid = conn.execute(
        "INSERT INTO boards (company_id, ats, endpoint) VALUES (?, 'lever', 'e')",
        (cid,)).lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "first_seen, last_seen) VALUES (?, ?, 'x', 'DS', 'u', ?, ?)",
        (bid, cid, db.now(), db.now())).lastrowid
    conn.execute(
        "INSERT INTO scores (posting_id, score, verdict, resume_variant, rationale, "
        "lead_bullets, jd_present, model) VALUES (?, 9, 'apply_now', 'FDE', "
        "'r. r.', ?, 1, 'claude-fable-5:test')",
        (pid, json.dumps([])))
    reds = cli.fresh_red_alerts(conn, since_ts="2000-01-01T00:00:00Z")
    assert len(reds) == 1
    assert "9/10" in reds[0]["text"] or "DS" in reds[0]["text"]
