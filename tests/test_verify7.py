"""Fable verification: no 7+ score stands, and nothing pages, unverified.

Operator directive: whenever a posting rates 7 or higher, a Fable agent must
independently re-derive the judgment (batched for cost) before the score is
trusted. The verifier sees the full JD and the calibration rubric, runs on the
Fable model explicitly, and its verdict replaces the engine's.
"""
import json

import pytest

from scout import db
from scout.judge import score, verify7
from scout.notify import render


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


_SEQ = [0]


def seed(conn, n=1, score_val=8,
         jd=("A junior-friendly FDE role. We sponsor visas. Responsibilities: "
             "deploy with customers. Qualifications: curiosity. ") * 12,
         tier="1", model="claude-sonnet-5"):
    _SEQ[0] += 1
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) VALUES "
                       "(?, ?, ?, 1)", (f"Co{_SEQ[0]}", f"co-{_SEQ[0]}",
                                        tier)).lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, 'greenhouse', 'e')", (cid,)).lastrowid
    pids = []
    for i in range(n):
        pid = conn.execute(
            "INSERT INTO postings (board_id, company_id, external_id, title, url, "
            "jd_text, first_seen, last_seen) VALUES (?, ?, ?, 'FDE Role', 'u', ?, "
            "?, ?)", (bid, cid, f"j{i}", jd, db.now(), db.now())).lastrowid
        score._record(conn, pid, "apply_now", score_val, variant="FDE",
                      rationale="engine says strong", jd_present=True,
                      model=model)
        pids.append(pid)
    conn.commit()
    return pids


def stub_result(evals):
    return {"evaluations": evals}


def test_pending_selects_unverified_7plus_only(conn):
    hi = seed(conn, score_val=8)[0]
    seed(conn, score_val=6)
    seed(conn, score_val=9, model="claude-fable-5:recal-panel")  # already fable
    rows = verify7.pending_verification(conn)
    assert [r["id"] for r in rows] == [hi]


def test_verifier_runs_on_fable_and_batches(conn, monkeypatch):
    pids = seed(conn, n=7, score_val=8)
    calls = []

    def fake_call(name, context, schema, tools=(), doctrine=None, model=None):
        calls.append((model, len(context["postings"])))
        return (stub_result([{"id": p["id"], "verdict": "confirm",
                              "score": 8, "rationale": "checks out"}
                             for p in context["postings"]]),
                {"prompt_name": name, "ok": True, "seconds": 1})

    monkeypatch.setattr(verify7.runner, "call", fake_call)
    n = verify7.run(conn, batch_size=4)
    assert n == 7
    assert all(m == "claude-fable-5" for m, _ in calls)
    assert sorted(b for _, b in calls) == [3, 4]


def test_confirm_writes_a_fable_row(conn, monkeypatch):
    pid = seed(conn, score_val=8)[0]
    monkeypatch.setattr(verify7.runner, "call", lambda *a, **k: (
        stub_result([{"id": pid, "verdict": "confirm", "score": 8,
                      "rationale": "independent read agrees"}]),
        {"prompt_name": "verify7", "ok": True, "seconds": 1}))
    verify7.run(conn)
    row = conn.execute("SELECT score, verdict, model FROM scores WHERE posting_id=? "
                       "ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    assert row["score"] == 8 and row["verdict"] == "apply_now"
    assert "fable" in row["model"]
    assert verify7.pending_verification(conn) == []


def test_discount_lowers_the_score(conn, monkeypatch):
    pid = seed(conn, score_val=8)[0]
    monkeypatch.setattr(verify7.runner, "call", lambda *a, **k: (
        stub_result([{"id": pid, "verdict": "discount", "score": 5,
                      "rationale": "implied senior floor the engine missed"}]),
        {"prompt_name": "verify7", "ok": True, "seconds": 1}))
    verify7.run(conn)
    row = conn.execute("SELECT score, verdict FROM scores WHERE posting_id=? "
                       "ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    assert row["score"] == 5 and row["verdict"] == "skip"


def test_kill_is_enforced(conn, monkeypatch):
    pid = seed(conn, score_val=8,
               jd=("An FDE role. Responsibilities: deploy with customers. "
                   "Qualifications: curiosity. The employer is unwilling to "
                   "sponsor employment visas for this opening. ") * 10)[0]
    monkeypatch.setattr(verify7.runner, "call", lambda *a, **k: (
        stub_result([{"id": pid, "verdict": "kill", "score": None,
                      "kill_reason": "no_sponsorship",
                      "kill_evidence": "unwilling to sponsor employment visas",
                      "rationale": "spotted a no-sponsorship clause"}]),
        {"prompt_name": "verify7", "ok": True, "seconds": 1}))
    verify7.run(conn)
    row = conn.execute("SELECT verdict, kill_reason FROM scores WHERE posting_id=? "
                       "ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    assert row["verdict"] == "killed" and row["kill_reason"] == "no_sponsorship"


def test_failed_batch_leaves_scores_untouched(conn, monkeypatch):
    pid = seed(conn, score_val=8)[0]
    monkeypatch.setattr(verify7.runner, "call", lambda *a, **k: (
        None, {"prompt_name": "verify7", "ok": False, "seconds": 1}))
    assert verify7.run(conn) == 0
    assert conn.execute("SELECT COUNT(*) c FROM scores WHERE posting_id=?",
                        (pid,)).fetchone()["c"] == 1
    assert [r["id"] for r in verify7.pending_verification(conn)] == [pid]


def test_unverified_high_score_does_not_page(conn):
    """A 7+ from the engine alone must not reach RED; a Fable-verified one must."""
    seed(conn, score_val=9)
    reds = render.red_items(render.collect_facts(conn, "2000-01-01T00:00:00Z"))
    assert not any(r["kind"] == "hot_posting" for r in reds), (
        "unverified engine scores must not page the phone")
    pid2 = seed(conn, n=1, score_val=9, model="claude-fable-5:verify")[0]
    reds = render.red_items(render.collect_facts(conn, "2000-01-01T00:00:00Z"))
    assert any(r["kind"] == "hot_posting" for r in reds)


def test_gates_sweep_kills_existing_violators(conn):
    """Free deterministic re-check of already-scored postings: the J&J case
    retroactively, without a single model call."""
    from scout.judge import gates
    jd = ("Class of 2027 program. " + ("filler " * 300) +
          "Permanently authorized to work in the U.S., i.e., must not require "
          "sponsorship of an employment visa at the time of application or in "
          "the future.")
    # insert the score row RAW: it must predate the gates in _record, exactly
    # like the 2,100 scores written before the gate patterns existed
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('Legacy','legacy','2',1)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, 'greenhouse', 'e')", (cid,)).lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "jd_text, first_seen, last_seen) VALUES (?, ?, 'jj', 'TLDP', 'u', ?, ?, ?)",
        (bid, cid, jd, db.now(), db.now())).lastrowid
    conn.execute("INSERT INTO scores (posting_id, score, verdict, rationale, "
                 "jd_present, scored_at) VALUES (?, 7, 'apply_now', 'legacy', 1, ?)",
                 (pid, db.now()))
    conn.commit()
    n = verify7.gates_sweep(conn)
    assert n == 1
    row = conn.execute("SELECT verdict, kill_reason FROM scores WHERE posting_id=? "
                       "ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    assert row["verdict"] == "killed" and row["kill_reason"] == "no_sponsorship"
    assert verify7.gates_sweep(conn) == 0, "idempotent"
