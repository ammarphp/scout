"""The same role must not carry two different scores.

Forcing case: Databricks APM New Grad on two boards — "Associate Product
Manager, New Grad (2027 Start)" at 7 and "Associate Product Manager New Grad"
at 10 — both live on the operator's board at once.
"""
import pytest

from scout import db
from scout.judge import consistency, score


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


JD = ("Associate Product Manager, New Grad, Class of 2027. Responsibilities: "
      "ship product. Qualifications: graduating student, 0-2 years, rigor. "
      ) * 12


def seed_pair(conn, t1, t2, s1, s2, company="Databricks", jd2=None):
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES (?, ?, '1', 1)",
                       (company, company.lower())).lastrowid
    pids = []
    for i, (title, sc, jd) in enumerate([(t1, s1, JD), (t2, s2, jd2 or JD)]):
        bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                           "VALUES (?, 'greenhouse', ?)",
                           (cid, f"e{i}")).lastrowid
        pid = conn.execute(
            "INSERT INTO postings (board_id, company_id, external_id, title, "
            "url, jd_text, first_seen, last_seen) VALUES (?, ?, ?, ?, 'u', ?, "
            "?, ?)", (bid, cid, f"j{i}", title, jd, db.now(),
                      db.now())).lastrowid
        score._record(conn, pid, "judgment", sc, rationale="r",
                      jd_present=True,
                      calibration_fields={"experience_floor": "0-2",
                                          "cohort_target": "2027",
                                          "cohort_evidence": "Class of 2027"})
        pids.append(pid)
    conn.commit()
    return pids


def test_norm_title_collapses_cosmetic_variants():
    a = consistency.norm_title("Associate Product Manager, New Grad (2027 Start)")
    b = consistency.norm_title("Associate Product Manager New Grad")
    assert a == b == "associate product manager new grad"
    assert consistency.norm_title("Senior PM") != consistency.norm_title("PM")


def test_divergent_pair_is_found(conn):
    seed_pair(conn, "Associate Product Manager, New Grad (2027 Start)",
              "Associate Product Manager New Grad", 7, 10)
    groups = consistency.find_divergent(conn)
    assert len(groups) == 1 and len(groups[0]) == 2


def test_small_spread_and_distinct_roles_are_left_alone(conn):
    seed_pair(conn, "Associate Product Manager, New Grad (2027 Start)",
              "Associate Product Manager New Grad", 7, 8)
    seed_pair(conn, "Solutions Engineer", "Forward Deployed Engineer", 4, 9,
              company="Palantir")
    assert consistency.find_divergent(conn) == []


DIFFERENT_JD = ("Enterprise sales leadership position covering EMEA "
                "territory quotas, channel partnerships, pipeline forecasting "
                "and contract negotiation with procurement executives. "
                "Qualifications: quota ownership and executive presence. ") * 14


def test_duplicate_req_is_mirrored_without_a_model_call(conn, monkeypatch):
    """Same JD on two boards is one req: the best member's already-verified
    judgment is copied deterministically. No model in the loop."""
    pids = seed_pair(conn, "Associate Product Manager, New Grad (2027 Start)",
                     "Associate Product Manager New Grad", 7, 10)
    monkeypatch.setattr(consistency.runner, "call",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("a duplicate must not need Fable")))
    n = consistency.run(conn)
    assert n == 1
    rows = conn.execute("""SELECT s.score, s.model FROM scores s
        WHERE s.id IN (SELECT MAX(id) FROM scores GROUP BY posting_id)""")
    got = [(r["score"], "mirror" in (r["model"] or "")) for r in rows]
    assert sorted(got) == [(10, False), (10, True)]
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "score_mirrored" in kinds
    assert consistency.find_divergent(conn) == [], "converged"


def test_mirror_member_with_its_own_kill_clause_still_dies(conn, monkeypatch):
    """A duplicate whose capture carries a kill clause is not saved by its
    twin's clean verdict: Tier A gates run on the member's own JD."""
    pids = seed_pair(conn, "PM (US)", "PM", 5, 10,
                     jd2=JD + " This position is not eligible for visa "
                               "sponsorship.")
    # make the dirty capture the LOW one so the clean 10 is the donor
    monkeypatch.setattr(consistency.runner, "call",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("similar JDs must mirror")))
    consistency.run(conn)
    row = conn.execute("SELECT verdict, kill_reason FROM scores WHERE "
                       "id=(SELECT MAX(id) FROM scores WHERE posting_id=?)",
                       (pids[1],)).fetchone()
    assert row["verdict"] == "killed"
    assert row["kill_reason"] == "no_sponsorship"


def test_reconcile_unifies_through_record(conn, monkeypatch):
    """Genuinely different JDs under one title go to the Fable batch, and
    its unified verdict still verifies per member: the caps a member's own
    corpus cannot support do not apply to it."""
    pids = seed_pair(conn, "Analyst (2027 Start)", "Analyst", 4, 10,
                     jd2=DIFFERENT_JD)
    seen = {}

    def fake_call(name, context, schema, tools=(), doctrine=None, model=None):
        seen["model"] = model
        seen["groups"] = context["groups"]
        return ({"groups": [{"posting_ids": pids, "score": 8,
                             "verdict": "judgment",
                             "rationale": "junior-open either way",
                             "experience_floor": "0-2"}]},
                {"prompt_name": name, "ok": True, "seconds": 1})

    monkeypatch.setattr(consistency.runner, "call", fake_call)
    n = consistency.run(conn)
    assert n == 2
    assert seen["model"] == "claude-fable-5"
    assert len(seen["groups"][0]) == 2, "the batch must see both JDs"
    rows = conn.execute("""SELECT s.score, s.model FROM scores s
        WHERE s.id IN (SELECT MAX(id) FROM scores GROUP BY posting_id)
        ORDER BY s.posting_id""").fetchall()
    assert [r["score"] for r in rows] == [8, 8]
    assert all("consistency" in r["model"] for r in rows)


def test_reconciled_scores_still_face_the_caps(conn, monkeypatch):
    """A reconciliation verdict is not above the calibration law: with no
    verified cohort quote, 10 clamps like any other unverified claim."""
    pids = seed_pair(conn, "Analyst (Chicago)", "Analyst", 3, 10,
                     jd2=DIFFERENT_JD)
    monkeypatch.setattr(consistency.runner, "call",
                        lambda *a, **k: ({"groups": [{
                            "posting_ids": pids, "score": 10,
                            "verdict": "apply_now", "rationale": "great"}]},
                            {"prompt_name": "consistency", "ok": True,
                             "seconds": 1}))
    consistency.run(conn)
    top = conn.execute("SELECT MAX(score) s FROM scores WHERE verdict != "
                       "'judgment' OR 1=1").fetchone()
    rows = conn.execute("""SELECT score FROM scores s
        WHERE s.id IN (SELECT MAX(id) FROM scores GROUP BY posting_id)""")
    assert all(r["score"] <= 7 for r in rows), (
        "no extraction fields from the reconcile: the unverified cap (7) "
        "binds even a Fable verdict")


def test_failed_call_writes_nothing(conn, monkeypatch):
    seed_pair(conn, "PM (A)", "PM", 5, 10, jd2=DIFFERENT_JD)
    monkeypatch.setattr(consistency.runner, "call",
                        lambda *a, **k: (None, {"prompt_name": "consistency",
                                                "ok": False, "seconds": 1}))
    assert consistency.run(conn) == 0
    assert conn.execute("SELECT COUNT(*) c FROM scores").fetchone()["c"] == 2


def test_title_text_verifies_evidence(conn):
    """pid-1268 regression: the title said "(2027 Start)" but the JD capture
    omitted the year, so the cohort claim could never verify and one twin
    capped at 7 while the other held 10. Employer-authored title text is
    part of the evidence corpus."""
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('D','d','1',1)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, 'greenhouse', 'e')", (cid,)).lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "jd_text, first_seen, last_seen) VALUES (?, ?, 'j', "
        "'Associate Product Manager, New Grad (2027 Start)', 'u', ?, ?, ?)",
        (bid, cid, ("New grad role. Responsibilities: ship. Qualifications: "
                    "student, rigor. ") * 20, db.now(), db.now())).lastrowid
    score._record(conn, pid, "apply_now", 10, rationale="r", jd_present=True,
                  calibration_fields={"experience_floor": "0-2",
                                      "cohort_target": "2027",
                                      "cohort_evidence": "2027 Start"})
    assert conn.execute("SELECT score FROM scores").fetchone()["score"] == 10


def test_deferred_groups_are_on_the_record(conn, monkeypatch):
    for i in range(3):
        seed_pair(conn, f"Role {i} (A)", f"Role {i}", 4, 9,
                  company=f"Co{i}")
    monkeypatch.setattr(consistency.runner, "call",
                        lambda *a, **k: ({"groups": []},
                                         {"prompt_name": "consistency",
                                          "ok": True, "seconds": 1}))
    consistency.run(conn, max_groups=1)
    ev = conn.execute("SELECT payload_json FROM events WHERE "
                      "kind='consistency_deferred'").fetchone()
    assert ev and '"deferred": 2' in ev["payload_json"]


def test_unresolved_divergence_is_on_the_record(conn, monkeypatch):
    """Writing rows is not the artifact; convergence is. A reconcile whose
    writes still leave the group split must say so."""
    pids = seed_pair(conn, "PM (X)", "PM", 4, 9, jd2=DIFFERENT_JD)
    monkeypatch.setattr(consistency.runner, "call",
                        lambda *a, **k: ({"groups": [
                            {"posting_ids": [pids[0]], "score": 4,
                             "verdict": "skip", "rationale": "half a fix"}]},
                            {"prompt_name": "consistency", "ok": True,
                             "seconds": 1}))
    consistency.run(conn)
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "consistency_unresolved" in kinds


def test_empty_titles_never_form_a_group(conn):
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('N','n','1',1)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, 'greenhouse', 'e')", (cid,)).lastrowid
    for i, sc in enumerate((1, 9)):
        pid = conn.execute(
            "INSERT INTO postings (board_id, company_id, external_id, title, "
            "url, jd_text, first_seen, last_seen) VALUES (?, ?, ?, '', 'u', "
            "?, ?, ?)", (bid, cid, f"e{i}", JD, db.now(), db.now())).lastrowid
        score._record(conn, pid, "judgment", sc, rationale="r",
                      jd_present=True)
    conn.commit()
    assert consistency.find_divergent(conn) == []


def test_stale_postings_never_group(conn):
    """pid-5838 endgame: a 31-day-old duplicate was correctly refused by the
    fetch window but grouped anyway, and its reconcile row kept a phantom
    twin on the board. Out of window means out of scope, here too."""
    pids = seed_pair(conn, "APM (X)", "APM", 4, 10)
    conn.execute("UPDATE postings SET posted_at=datetime('now','-40 days') "
                 "WHERE id=?", (pids[0],))
    conn.commit()
    assert consistency.find_divergent(conn) == []
