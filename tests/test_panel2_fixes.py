"""Regression tests for panel-2 findings, including regressions from panel-1 fixes."""
import json
import sqlite3
import subprocess
import sys
import types
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from scout import db, ingest
from scout.judge import runner, score
from scout.models import Posting
from scout.notify import render
from scout.web.app import create_app


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def company(conn, name="Acme", slug="acme", tier="1", curated=1):
    return conn.execute(
        "INSERT INTO companies (name, slug, tier, curated) VALUES (?, ?, ?, ?)",
        (name, slug, tier, curated)).lastrowid


def board(conn, cid=None, ats="fake"):
    return conn.execute(
        "INSERT INTO boards (company_id, ats, endpoint) VALUES (?, ?, 'http://x')",
        (cid, ats)).lastrowid


def posting(conn, bid, cid, ext="j1", title="Deployment Strategist", jd=None,
            first_seen=None):
    ts = first_seen or db.now()
    return conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, jd_text, "
        "first_seen, last_seen) VALUES (?, ?, ?, ?, 'http://x/j', ?, ?, ?)",
        (bid, cid, ext, title, jd, ts, db.now())).lastrowid


def adapter(postings, etag=None):
    mod = types.SimpleNamespace()
    mod.fetch = lambda b: (postings, etag)
    return mod


# --- 1. Workday truncation must fail CLOSED ------------------------------

def test_workday_truncation_defaults_closed_without_total():
    from scout.ingest import workday
    calls = {"n": 0}

    def fake_post(url, body, headers=None):
        calls["n"] += 1
        return {"jobPostings": [
            {"title": f"Job {i}", "externalPath": f"/job/x{calls['n']}-{i}",
             "bulletFields": [f"JR{calls['n']}{i}"]} for i in range(20)]}

    import scout.ingest.workday as wd
    orig = wd.http_post_json
    wd.http_post_json = fake_post
    try:
        out, _ = workday.fetch({"endpoint": "http://x/jobs",
                                "params_json": json.dumps(
                                    {"public_base": "http://x", "limit": 20,
                                     "max_pages": 3, "search_texts": [""]})})
    finally:
        wd.http_post_json = orig
    assert getattr(out, "truncated", False) is True, (
        "a full page budget with no total must be treated as partial")


def test_workday_not_truncated_when_short_page():
    from scout.ingest import workday
    import scout.ingest.workday as wd

    def fake_post(url, body, headers=None):
        return {"total": 1, "jobPostings": [
            {"title": "A", "externalPath": "/job/a", "bulletFields": ["JR1"]}]}

    orig = wd.http_post_json
    wd.http_post_json = fake_post
    try:
        out, _ = workday.fetch({"endpoint": "http://x/jobs",
                                "params_json": json.dumps(
                                    {"public_base": "http://x", "limit": 20,
                                     "max_pages": 3, "search_texts": [""]})})
    finally:
        wd.http_post_json = orig
    assert getattr(out, "truncated", False) is False


# --- 2. malformed deadline must not kill the digest/push/heartbeat -------

@pytest.mark.parametrize("bad", ["2026-08", "ASAP", "2026-8-5",
                                 "2026-08-06T00:00:00Z", ""])
def test_malformed_deadline_never_raises(conn, bad):
    cid = company(conn)
    bid = board(conn, cid)
    pid = posting(conn, bid, cid)
    conn.execute(
        "INSERT INTO scores (posting_id, score, verdict, resume_variant, rationale, "
        "lead_bullets, deadline_date, scored_at) VALUES (?, 9, 'apply_now', 'FDE', "
        "'r', '[]', ?, ?)", (pid, bad, db.now()))
    conn.commit()
    html, text, red = render.render_digest(conn, "2000-01-01T00:00:00Z")
    assert isinstance(html, str)
    from scout import cli
    assert isinstance(cli.fresh_red_alerts(conn), list)


def test_bad_deadline_coerced_to_null_on_record(conn):
    cid = company(conn)
    bid = board(conn, cid)
    pid = posting(conn, bid, cid)
    score._record(conn, pid, "apply_now", 9, variant="FDE", rationale="r",
                  deadline="not-a-date")
    row = conn.execute("SELECT deadline_date FROM scores").fetchone()
    assert row["deadline_date"] is None


# --- 3. heartbeat must not publish private ledger text -------------------

def test_heartbeat_payload_carries_no_private_context(conn):
    from scout.sched import heartbeat
    cid = company(conn, "Bridgewater", "bridgewater")
    soon = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%d")
    conn.execute(
        "INSERT INTO applications (company_id, status, deadline, next_action) "
        "VALUES (?, 'watching', ?, ?)",
        (cid, soon, "GATED: confirm with the ISSS office that the STEM CIP "
                    "code is primary on the I-20 or the 24-month OPT "
                    "extension fails"))
    conn.commit()
    payload = json.dumps(heartbeat.write_heartbeat(conn)).lower()
    for word in ("isss", "i-20", "opt", "cip", "f-1", "visa", "sponsor"):
        assert word not in payload, f"{word} must never leave the machine"
    assert "bridgewater" in payload and soon in payload


# --- 4. RED push dedupe must key on the item, not the push title --------

def test_red_dedupe_uses_item_key(conn, monkeypatch):
    from scout import cli
    from scout.notify import ntfy
    cid = company(conn, "Palantir", "palantir", tier="1")
    bid = board(conn, cid)
    pid = posting(conn, bid, cid, jd="Real JD")
    score._record(conn, pid, "apply_now", 9, variant="FDE", rationale="r",
                  jd_present=True, model="claude-fable-5:test")
    reds = cli.fresh_red_alerts(conn)
    assert reds, "first run should surface the RED"
    monkeypatch.setenv("SCOUT_NTFY_TOPIC", "test-topic")
    monkeypatch.setattr(ntfy.config, "_loaded", True)
    monkeypatch.setattr(ntfy, "_post", lambda *a, **k: True)
    for r in reds:
        ntfy.push("scout RED", r["text"], r["url"], conn=conn, dedupe_key=r["key"])
    assert cli.fresh_red_alerts(conn) == [], "already-pushed REDs must not repeat"


def test_snoozed_posting_leaves_red(conn):
    from scout import cli
    cid = company(conn, "Palantir", "palantir", tier="1")
    bid = board(conn, cid)
    pid = posting(conn, bid, cid, jd="Real JD")
    score._record(conn, pid, "apply_now", 9, variant="FDE", rationale="r",
                  jd_present=True, model="claude-fable-5:test")
    assert cli.fresh_red_alerts(conn)
    until = (datetime.now(timezone.utc) + timedelta(days=7)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    db.record_event(conn, "action_snoozed", posting_id=pid, company_id=cid,
                    until=until)
    assert cli.fresh_red_alerts(conn) == []


# --- 5. an empty 200 must not mass-close --------------------------------

def test_empty_response_does_not_mass_close(conn, monkeypatch):
    cid = company(conn)
    board(conn, cid)
    monkeypatch.setitem(ingest.ADAPTERS, "fake", adapter(
        [Posting(external_id="j1", title="A", url="u"),
         Posting(external_id="j2", title="B", url="u")]))
    ingest.run_poll(conn)
    monkeypatch.setitem(ingest.ADAPTERS, "fake", adapter([]))
    stats = ingest.run_poll(conn)
    assert stats.closed == 0
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "board_empty" in kinds


def test_mass_closure_guard(conn, monkeypatch):
    cid = company(conn)
    board(conn, cid)
    many = [Posting(external_id=f"j{i}", title="A", url="u") for i in range(10)]
    monkeypatch.setitem(ingest.ADAPTERS, "fake", adapter(many))
    ingest.run_poll(conn)
    monkeypatch.setitem(ingest.ADAPTERS, "fake", adapter(many[:2]))
    stats = ingest.run_poll(conn)
    assert stats.closed == 0, "closing >50% in one poll must be refused"
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "mass_closure_refused" in kinds


# --- 6. unscored must be retryable --------------------------------------

def test_unscored_is_retried_after_cooloff(conn):
    cid = company(conn)
    bid = board(conn, cid)
    pid = posting(conn, bid, cid, jd="Real JD")
    old = (datetime.now(timezone.utc) - timedelta(hours=8)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO scores (posting_id, verdict, jd_present, scored_at) "
        "VALUES (?, 'unscored', 1, ?)", (pid, old))
    conn.commit()
    assert [r["id"] for r in score.pending(conn)] == [pid]


def test_unscored_not_retried_immediately(conn):
    cid = company(conn)
    bid = board(conn, cid)
    pid = posting(conn, bid, cid, jd="Real JD")
    score._record(conn, pid, "unscored", jd_present=True)
    assert score.pending(conn) == []


# --- 8. review queue must filter before LIMIT ---------------------------

@pytest.fixture
def client(tmp_path):
    path = tmp_path / "scout.db"
    c = db.connect(path)
    cid = company(c, "Palantir", "palantir")
    bid = board(c, cid, ats="lever")
    for i in range(210):
        pid = posting(c, bid, cid, ext=f"j{i}", title=f"Role {i}", jd="jd")
        score._record(c, pid, "apply_now", 9 if i < 205 else 5, variant="FDE",
                      rationale="r", jd_present=True)
        if i < 205:
            db.record_event(c, "action_dismissed", posting_id=pid, company_id=cid,
                            reason="no")
    c.commit()
    c.close()
    return TestClient(create_app(db_path=path), base_url="http://127.0.0.1:8777")


def test_review_shows_unactioned_beyond_first_200(client):
    r = client.get("/review")
    assert "Queue is clear" not in r.text
    assert "Role 205" in r.text or "Role 209" in r.text


# --- 9. skip must not be terminal after a tier promotion ----------------

def test_prefilter_skip_requeued_after_tier_promotion(conn):
    cid = company(conn, "Micron", "micron", tier="3")
    bid = board(conn, cid, ats="greenhouse")
    pid = posting(conn, bid, cid, title="Warehouse Associate")
    score._record(conn, pid, "skip", kill_reason="prefilter:baseline_backlog")
    assert score.pending(conn) == []
    conn.execute("UPDATE companies SET tier='1', "
                 "updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now','+1 second') "
                 "WHERE id=?", (cid,))
    conn.commit()
    assert [r["id"] for r in score.pending(conn)] == [pid]


# --- 10. migrations must be idempotent and atomic -----------------------

def test_migrations_are_idempotent(tmp_path):
    path = tmp_path / "s.db"
    db.connect(path).close()
    raw = sqlite3.connect(path)
    raw.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
    raw.commit()
    raw.close()
    conn = db.connect(path)  # must not raise on re-applying v2..v4
    assert db.get_meta(conn, "schema_version") == str(len(db.MIGRATIONS))


def test_fresh_and_migrated_schemas_match(tmp_path):
    fresh = tmp_path / "fresh.db"
    db.connect(fresh).close()
    stepwise = tmp_path / "step.db"
    c = db.connect(stepwise)
    c.close()
    a = {r[0] for r in sqlite3.connect(fresh).execute(
        "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")}
    b = {r[0] for r in sqlite3.connect(stepwise).execute(
        "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")}
    assert a == b


def test_defaults_are_iso_z_in_schema(tmp_path):
    conn = db.connect(tmp_path / "s.db")
    sql = " ".join(r[0] for r in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND sql IS NOT NULL"))
    assert "datetime('now')" not in sql, "column defaults must be ISO-Z"


# --- 11 & 12. manual watch and overdue ----------------------------------

def test_manual_watch_ranks_below_hot_posting(conn):
    cid = company(conn, "Kearney", "kearney", tier="2")
    soon = (datetime.now(timezone.utc) + timedelta(days=3)).strftime("%Y-%m-%d")
    conn.execute(
        "INSERT INTO applications (company_id, status, deadline, next_action, kind) "
        "VALUES (?, 'watching', ?, 'check careers site', 'manual_watch')",
        (cid, soon))
    hot = company(conn, "Databricks", "databricks", tier="1")
    bid = board(conn, hot)
    pid = posting(conn, bid, hot, jd="jd")
    score._record(conn, pid, "apply_now", 10, variant="FDE", rationale="r",
                  jd_present=True, model="claude-fable-5:test")
    conn.commit()
    reds = render.red_items(render.collect_facts(conn, "2000-01-01T00:00:00Z"))
    kinds = [r["kind"] for r in reds]
    assert kinds.index("hot_posting") < kinds.index("manual_watch")


def test_overdue_deadline_escalates(conn):
    cid = company(conn, "McKinsey", "mckinsey", tier="1")
    past = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%d")
    conn.execute(
        "INSERT INTO applications (company_id, status, deadline, next_action) "
        "VALUES (?, 'watching', ?, 'Submit BA application')", (cid, past))
    conn.commit()
    facts = render.collect_facts(conn, "2000-01-01T00:00:00Z")
    reds = render.red_items(facts)
    assert any("OVERDUE" in r["text"] for r in reds)
    assert reds[0]["kind"] == "overdue"


# --- 13. honest truncation signal ---------------------------------------

def test_jd_truncation_flag_is_honest(conn, monkeypatch):
    cid = company(conn)
    bid = board(conn, cid)
    posting(conn, bid, cid, jd="x" * 20000)
    seen = {}
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: seen.update(prompt=p) or
                        json.dumps({"score": 5, "verdict": "judgment",
                                    "resume_variant": "FDE", "rationale": "r",
                                    "lead_bullets": [], "deadline_date": None,
                                    "kill_reason": None}))
    score.score_new(conn)
    assert '"jd_truncated": true' in seen["prompt"].lower()


# --- 17. doctrine must sit outside the untrusted block ------------------

def test_profile_is_outside_untrusted_frame(conn, monkeypatch):
    cid = company(conn)
    bid = board(conn, cid)
    posting(conn, bid, cid, jd="normal jd")
    seen = {}
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: seen.update(prompt=p) or
                        json.dumps({"score": 5, "verdict": "judgment",
                                    "resume_variant": "FDE", "rationale": "r",
                                    "lead_bullets": [], "deadline_date": None,
                                    "kill_reason": None}))
    score.score_new(conn)
    prompt = seen["prompt"]
    frame_at = prompt.index("UNTRUSTED DATA")
    doctrine_at = prompt.index("Candidate profile")
    assert doctrine_at < frame_at, "doctrine must precede the untrusted block"


# --- 20. json extraction is string-aware --------------------------------

def test_extract_json_handles_braces_in_strings():
    raw = '{"rationale": "uses a } brace and { another", "score": 7}'
    assert runner.extract_json(raw)["score"] == 7


def test_invoke_raises_on_error_envelope(monkeypatch):
    class P:
        returncode = 0
        stdout = json.dumps({"is_error": True, "result": "API overloaded"})
        stderr = ""
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: P())
    with pytest.raises(RuntimeError):
        runner._invoke("hi", name="score")


# --- 21. kill excerpts and citizenship ----------------------------------

def test_kill_excerpts_returns_all_matches():
    """The first hit is usually generic export-control boilerplate; the real
    restriction is often far below it, so every window must be captured."""
    from scout.judge.score import kill_excerpts
    filler = "responsibilities and benefits text. " * 40  # ~1400 chars apart
    jd = ("Our export control policy applies. " + filler
          + "You must be a U.S. person to hold this role. " + filler
          + "ITAR restrictions apply to this program.")
    ex = kill_excerpts(jd, ["itar_us_person"])
    assert isinstance(ex["itar_us_person"], list)
    assert len(ex["itar_us_person"]) == 3
    assert any("U.S. person" in w for w in ex["itar_us_person"])


def test_citizenship_is_a_kill_hint():
    from scout import prefilter
    assert "citizenship" in prefilter.kill_hints(
        "Applicants must have U.S. Citizenship to be considered.")


# --- 22. skipped runs are recorded --------------------------------------

def test_lock_collision_records_event(conn, monkeypatch, tmp_path):
    from scout import cli, locking
    monkeypatch.setattr(locking, "LOCK_PATH", tmp_path / "l.lock")
    monkeypatch.setattr(db, "DEFAULT_PATH", tmp_path / "scout.db")
    with locking.hold("other"):
        cli.cmd_poll(types.SimpleNamespace(
            no_score=True, notify=False, limit=1, budget_seconds=1,
            lock_wait=0.0))
    c = db.connect(tmp_path / "scout.db")
    kinds = [r["kind"] for r in c.execute("SELECT kind FROM events")]
    assert "run_skipped" in kinds


# --- 23. backup ----------------------------------------------------------

def test_backup_creates_readable_copy(conn, tmp_path, monkeypatch):
    from scout import backup
    company(conn, "Acme", "acme")
    conn.commit()
    monkeypatch.setattr(backup, "BACKUP_DIR", tmp_path / "backups")
    path = backup.run(conn)
    assert path.exists()
    copy = sqlite3.connect(path)
    assert copy.execute("SELECT COUNT(*) FROM companies").fetchone()[0] == 1


# --- 25. merge is real code ---------------------------------------------

def test_merge_company_repoints_everything(conn):
    keep = company(conn, "Micron", "micron", tier="1")
    drop = company(conn, "Micron Technology", "micron-technology", tier=None,
                   curated=0)
    bid = board(conn, drop)
    pid = posting(conn, bid, drop)
    conn.execute("INSERT INTO applications (company_id, status) VALUES (?, 'watching')",
                 (drop,))
    conn.execute("INSERT INTO contacts (company_id, name) VALUES (?, 'X')", (drop,))
    conn.commit()
    from scout.importers.merge import merge_company
    merge_company(conn, keep, drop)
    assert conn.execute("SELECT COUNT(*) c FROM companies WHERE id=?",
                        (drop,)).fetchone()["c"] == 0
    assert conn.execute("SELECT company_id FROM postings WHERE id=?",
                        (pid,)).fetchone()["company_id"] == keep
    assert conn.execute("SELECT company_id FROM boards WHERE id=?",
                        (bid,)).fetchone()["company_id"] == keep
    assert conn.execute(
        "SELECT company_id FROM company_aliases WHERE alias_slug='micron-technology'"
    ).fetchone()["company_id"] == keep
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "company_merged" in kinds


def test_plaintext_digest_is_not_html_escaped(conn):
    """Escaping the HTML digest is required; escaping the plaintext one puts
    &#39; into the email body a human reads."""
    cid = company(conn, "Base Power", "base-power")
    bid = board(conn, cid)
    pid = posting(conn, bid, cid, title='Ops Engineer ("Owner" culture)', jd="jd")
    score._record(conn, pid, "apply_now", 9, variant="FDE",
                  rationale="They say \"Everyone's an Owner\" and it fits.",
                  jd_present=True)
    conn.commit()
    html, text, _ = render.render_digest(conn, "2000-01-01T00:00:00Z")
    assert "&#34;" not in text and "&#39;" not in text
    assert '"Everyone\'s an Owner"' in text
    assert "&#34;" in html or "&quot;" in html  # html still escaped


def test_no_dangling_company_references(conn):
    """The invariant the ad-hoc round-1 merges could have broken."""
    company(conn, "A", "a")
    for table in ("postings", "applications", "contacts", "dossiers", "boards"):
        dangling = conn.execute(f"""
            SELECT COUNT(*) c FROM {table} t WHERE t.company_id IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM companies c WHERE c.id=t.company_id)"""
        ).fetchone()["c"]
        assert dangling == 0, table
