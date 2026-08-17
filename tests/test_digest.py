import json
from datetime import datetime, timedelta, timezone

import pytest

from scout import db
from scout.notify import render


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


NOW = datetime.now(timezone.utc)
YESTERDAY = iso(NOW - timedelta(days=1))


def seed_scored_posting(conn, score=9, tier="1", verdict="apply_now",
                        title="Deployment Strategist", company="Palantir"):
    cid = conn.execute(
        "INSERT INTO companies (name, slug, tier, curated) VALUES (?, ?, ?, 1)",
        (company, company.lower(), tier)).lastrowid
    bid = conn.execute(
        "INSERT INTO boards (company_id, ats, endpoint) VALUES (?, 'lever', ?)",
        (cid, company.lower())).lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "first_seen, last_seen) VALUES (?, ?, ?, ?, 'https://x/j', ?, ?)",
        (bid, cid, title, title, db.now(), db.now())).lastrowid
    conn.execute(
        "INSERT INTO scores (posting_id, score, verdict, resume_variant, rationale, "
        "lead_bullets, jd_present, model) VALUES (?, ?, ?, 'FDE', "
        "'Strong operator fit. Door open.', ?, 1, 'claude-fable-5:test')",
        (pid, score, verdict, json.dumps(["Founder scale"])))
    db.record_event(conn, "score_added", posting_id=pid, company_id=cid,
                    title=title, score=score, verdict=verdict)
    return cid, pid


def test_high_score_tier1_is_red(conn):
    seed_scored_posting(conn, score=9)
    html, text, red = render.render_digest(conn, YESTERDAY)
    assert any("Palantir" in r["text"] for r in red)
    assert "Palantir" in html and "Deployment Strategist" in html
    assert "9/10" in text


def test_deadline_within_week_is_red(conn):
    cid = conn.execute(
        "INSERT INTO companies (name, slug, tier, curated) VALUES "
        "('McKinsey', 'mckinsey', '1', 1)").lastrowid
    soon = (NOW + timedelta(days=5)).strftime("%Y-%m-%d")
    conn.execute(
        "INSERT INTO applications (company_id, status, deadline, next_action) "
        "VALUES (?, 'watching', ?, 'Submit BA application')", (cid, soon))
    html, text, red = render.render_digest(conn, YESTERDAY)
    assert any("McKinsey" in r["text"] and "deadline" in r["text"].lower()
               for r in red)


def test_decayed_contact_is_red(conn):
    cid = conn.execute(
        "INSERT INTO companies (name, slug, tier, curated) VALUES "
        "('AMD', 'amd', '1', 1)").lastrowid
    overdue = iso(NOW - timedelta(days=3))
    conn.execute(
        "INSERT INTO contacts (company_id, name, state, next_touch_due) "
        "VALUES (?, 'Engagement Contact', 'warmed', ?)", (cid, overdue))
    html, text, red = render.render_digest(conn, YESTERDAY)
    assert any("Engagement Contact" in r["text"] for r in red)


def test_board_failing_appears_in_system_section(conn):
    cid = conn.execute(
        "INSERT INTO companies (name, slug, curated) VALUES ('Micron', 'micron', 1)"
    ).lastrowid
    db.record_event(conn, "board_failing", company_id=cid, ats="eightfold",
                    error="HTTP 403")
    html, text, red = render.render_digest(conn, YESTERDAY)
    assert "eightfold" in html
    assert "403" in html


def test_quiet_day_copy(conn):
    html, text, red = render.render_digest(conn, YESTERDAY)
    assert red == []
    assert "quiet" in text.lower()


def test_house_style_no_em_dashes(conn):
    seed_scored_posting(conn)
    html, text, _ = render.render_digest(conn, YESTERDAY)
    assert "—" not in text
    assert "—" not in html


def test_closure_section(conn):
    cid, pid = seed_scored_posting(conn)
    conn.execute("UPDATE postings SET closed_at=? WHERE id=?", (db.now(), pid))
    db.record_event(conn, "posting_closed", posting_id=pid, company_id=cid,
                    title="Deployment Strategist")
    html, text, _ = render.render_digest(conn, YESTERDAY)
    assert "closed" in text.lower()
