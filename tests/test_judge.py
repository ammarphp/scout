import json

import pytest

from scout import db
from scout.judge import enrich, runner, score, schemas


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def seed_posting(conn, title="Deployment Strategist", tier="1",
                 jd=("Great role for the Class of 2027. Responsibilities: "
                     "deploy with customers and own outcomes. Qualifications: "
                     "0-2 years, curiosity, SQL. ") * 12,
                 slug="acme"):
    cid = conn.execute(
        "INSERT INTO companies (name, slug, tier, curated) VALUES (?, ?, ?, 1)",
        (slug, slug, tier)).lastrowid
    bid = conn.execute(
        "INSERT INTO boards (company_id, ats, endpoint) VALUES (?, 'greenhouse', ?)",
        (cid, slug)).lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, jd_text, "
        "first_seen, last_seen) VALUES (?, ?, 'j1', ?, 'u', ?, 't', 't')",
        (bid, cid, title, jd)).lastrowid
    return cid, pid


GOOD = json.dumps({
    "score": 9, "verdict": "apply_now", "resume_variant": "FDE",
    "rationale": "Strong operator fit for a deployment seat.",
    "lead_bullets": ["Founder scale", "Client engagement"],
    "deadline_date": None, "kill_reason": None,
    # calibration extraction: a 2027-cohort posting, so the 9 survives the caps
    "experience_floor": "0-2", "experience_kind": "commercial",
    "cohort_target": "2027", "cohort_evidence": "Class of 2027",
    "domain_gap": "none",
})


def test_score_new_writes_score_and_event(conn, monkeypatch):
    _, pid = seed_posting(conn)
    monkeypatch.setattr(runner, "_invoke", lambda prompt, **kw: GOOD)
    n = score.score_new(conn)
    assert n == 1
    row = conn.execute("SELECT * FROM scores WHERE posting_id=?", (pid,)).fetchone()
    assert row["verdict"] == "apply_now"
    assert row["score"] == 9
    assert row["resume_variant"] == "FDE"
    assert json.loads(row["lead_bullets"]) == ["Founder scale", "Client engagement"]
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "score_added" in kinds


def test_invalid_output_retries_then_unscored(conn, monkeypatch):
    _, pid = seed_posting(conn)
    calls = []

    def bad(prompt, **kw):
        calls.append(1)
        return "not json at all"

    monkeypatch.setattr(runner, "_invoke", bad)
    score.score_new(conn)
    assert len(calls) == 2  # one retry
    row = conn.execute("SELECT verdict FROM scores WHERE posting_id=?", (pid,)).fetchone()
    assert row["verdict"] == "unscored"


def test_prefilter_skip_never_invokes_claude(conn, monkeypatch):
    _, pid = seed_posting(conn, title="Staff Software Engineer, Compute")
    called = []
    monkeypatch.setattr(runner, "_invoke", lambda p, **kw: called.append(1) or GOOD)
    score.score_new(conn)
    assert not called
    row = conn.execute("SELECT verdict, kill_reason FROM scores WHERE posting_id=?",
                       (pid,)).fetchone()
    assert row["verdict"] == "skip"
    assert row["kill_reason"].startswith("prefilter:")


def test_kill_hints_reach_prompt_context(conn, monkeypatch):
    seed_posting(conn, jd="Active TS/SCI clearance required for this role.")
    seen = {}

    def capture(prompt, **kw):
        seen["prompt"] = prompt
        return GOOD

    monkeypatch.setattr(runner, "_invoke", capture)
    score.score_new(conn)
    assert "clearance" in seen["prompt"]


def test_already_scored_not_rescored(conn, monkeypatch):
    seed_posting(conn)
    monkeypatch.setattr(runner, "_invoke", lambda p, **kw: GOOD)
    assert score.score_new(conn) == 1
    assert score.score_new(conn) == 0


def test_schema_validate_rejects_bad_enum():
    with pytest.raises(schemas.SchemaError):
        schemas.validate({"score": 5, "verdict": "maybe", "resume_variant": "FDE",
                          "rationale": "x", "lead_bullets": []}, schemas.SCORE)


def test_enrich_updates_company_and_dossier(conn, monkeypatch):
    cid, _ = seed_posting(conn)
    out = json.dumps({
        "dossier_md": "# Acme\nGood fit.",
        "sponsorship": "sponsors", "funding": "$1B Series C", "team_size": "~300",
        "channel": "apply_note", "triggers": None,
        "sources": ["https://example.com/a"],
    })
    monkeypatch.setattr(runner, "_invoke", lambda p, **kw: out)
    enrich.enrich_company(conn, cid)
    comp = conn.execute("SELECT * FROM companies WHERE id=?", (cid,)).fetchone()
    assert comp["sponsorship"] == "sponsors"
    assert comp["funding"] == "$1B Series C"
    dossier = conn.execute("SELECT * FROM dossiers WHERE company_id=?", (cid,)).fetchone()
    assert dossier["kind"] == "company"
    assert "Good fit" in dossier["content_md"]
    assert dossier["stale_after"]
