"""The review queue must never let an action button read as a status.

A dark button labelled 'Applied' on every card reads as 'this was applied to'.
For a job search that is a dangerous ambiguity in both directions: it can imply
scout submitted something (it never does), or that a real application is
already handled when it is not.
"""
import pytest
from fastapi.testclient import TestClient

from scout import db
from scout.judge import score
from scout.web.app import create_app


@pytest.fixture
def client(tmp_path):
    path = tmp_path / "scout.db"
    c = db.connect(path)
    cid = c.execute("INSERT INTO companies (name, slug, tier, curated) "
                    "VALUES ('Palantir','palantir','1',1)").lastrowid
    bid = c.execute("INSERT INTO boards (company_id, ats, endpoint) "
                    "VALUES (?, 'lever', 'e')", (cid,)).lastrowid
    pid = c.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "first_seen, last_seen) VALUES (?, ?, 'j1', 'Deployment Strategist', "
        "'http://x/j1', ?, ?)", (bid, cid, db.now(), db.now())).lastrowid
    score._record(c, pid, "apply_now", 9, variant="FDE", rationale="fits",
                  jd_present=True)
    c.commit()
    c.close()
    return TestClient(create_app(db_path=path), base_url="http://127.0.0.1:8777")


def test_no_bare_applied_label(client):
    html = client.get("/review").text
    assert ">Applied<" not in html, (
        "a button reading exactly 'Applied' is indistinguishable from a status")


def test_action_buttons_are_first_person_verbs(client):
    html = client.get("/review").text
    assert "I applied" in html
    assert "Not for me" in html or "Dismiss" in html


def test_page_states_scout_never_submits(client):
    html = client.get("/review").text
    assert "never submits" in html.lower() or "does not submit" in html.lower()


def test_applied_action_still_works(client):
    r = client.post("/postings/1/action", data={"action": "applied",
                                                "variant": "FDE"},
                    headers={"Origin": "http://127.0.0.1:8777"},
                    follow_redirects=False)
    assert r.status_code == 303
    html = client.get("/pipeline").text
    assert "Palantir" in html


def test_pipeline_distinguishes_marked_from_submitted(client):
    """The pipeline is a record of what YOU did, and must say so."""
    client.post("/postings/1/action", data={"action": "applied", "variant": "FDE"},
                headers={"Origin": "http://127.0.0.1:8777"})
    html = client.get("/pipeline").text
    assert "you marked" in html.lower() or "self-reported" in html.lower()
