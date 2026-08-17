"""Experience-aware score calibration, driven by an editable config.

The operator's finding: too many postings score highly because the scorer
credits early founder tenure as full professional years and misses
qualitative requirements. The benchmark: screeners read the strict test persona as an
exceptional incoming graduate, pre-degree tenure worth about 1 year post-grad.

The caps live in seeds/calibration.json so they can be re-tuned as his career
evolves, and they are ENFORCED IN CODE at _record time, because the blind-score
incident proved a cap that lives only in a prompt is a suggestion.
"""
import json
import pathlib

import pytest

from scout import db
from scout.judge import calibration, score


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def fields(floor="unstated", kind="na", cohort="none", gap="none"):
    return {"experience_floor": floor, "experience_kind": kind,
            "cohort_target": cohort, "domain_gap": gap}


# --- the operator's benchmark, as a matrix --------------------------------

@pytest.mark.parametrize("f,expected_cap", [
    # explicit 2027 cohort: his literal cohort, may reach 10
    (fields(floor="0-2", cohort="2027"), 10),
    (fields(floor="none", cohort="both"), 10),
    # generic junior / unstated: cap 8
    (fields(floor="0-2"), 8),
    (fields(floor="none"), 8),
    (fields(floor="unstated"), 8),
    # 2-4 years commercial: cap 7. Technical or mixed: cap 6.
    (fields(floor="2-4", kind="commercial"), 7),
    (fields(floor="2-4", kind="technical"), 6),
    (fields(floor="2-4", kind="mixed"), 6),
    # 5+: cap 6
    (fields(floor="5+", kind="commercial"), 6),
    (fields(floor="5+", kind="technical"), 6),
    # wrong cohort (2026 grads / immediate fill): cap 6 even if junior
    (fields(floor="0-2", cohort="2026"), 6),
    # ideal-candidate gap: moderate 7, large 5
    (fields(floor="0-2", gap="moderate"), 7),
    (fields(floor="0-2", gap="large"), 5),
    # gap still binds a cohort-matched posting
    (fields(floor="0-2", cohort="2027", gap="large"), 5),
    # lowest applicable cap wins
    (fields(floor="2-4", kind="technical", gap="moderate", cohort="2026"), 6),
    (fields(floor="5+", gap="large"), 5),
])
def test_benchmark_cap_matrix(f, expected_cap):
    cap, rules = calibration.compute_cap(f)
    assert cap == expected_cap, rules


def test_rules_name_what_fired():
    cap, rules = calibration.compute_cap(fields(floor="2-4", kind="technical"))
    assert cap == 6
    assert any("2_4_technical" in r for r in rules)


def test_missing_fields_are_safe():
    cap, rules = calibration.compute_cap({})
    assert cap == 7, "unreported extraction is unverified, stricter than junior"


# --- enforcement at record time -------------------------------------------

def seed(conn, jd=("About the role. Responsibilities: own analysis. "
                   "Qualifications: strong analytical skills. "
                   "This role requires 2-4 years of experience in commercial "
                   "operations. Also requires 5+ years of experience for the "
                   "senior track. ") * 8):
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('Acme','acme','1',1)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, 'greenhouse', 'e')", (cid,)).lastrowid
    return conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "jd_text, first_seen, last_seen) VALUES (?, ?, 'j1', 'Role', 'u', ?, ?, ?)",
        (bid, cid, jd, db.now(), db.now())).lastrowid


def test_record_clamps_to_calibration_cap(conn):
    pid = seed(conn)
    score._record(conn, pid, "judgment", 9, variant="FDE", rationale="r",
                  jd_present=True,
                  calibration_fields={**fields(floor="2-4", kind="commercial"),
                                      "floor_evidence": "requires 2-4 years of "
                                                        "experience"})
    row = conn.execute("SELECT score, cap_applied, experience_floor, "
                       "experience_kind FROM scores").fetchone()
    assert row["score"] == 7
    assert row["cap_applied"] == 7
    assert row["experience_floor"] == "2-4"
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "score_clamped_calibration" in kinds


def test_record_does_not_raise_a_low_score_to_the_cap(conn):
    pid = seed(conn)
    score._record(conn, pid, "judgment", 4, variant="FDE", rationale="r",
                  jd_present=True,
                  calibration_fields=fields(floor="2-4", kind="commercial"))
    assert conn.execute("SELECT score FROM scores").fetchone()["score"] == 4


def test_cohort_2027_posting_can_keep_a_10(conn):
    pid = seed(conn, jd=("New grad program for the Class of 2027. "
                         "Responsibilities: rotate across functions. "
                         "Qualifications: graduating student. ") * 12)
    score._record(conn, pid, "apply_now", 10, variant="FDE", rationale="r",
                  jd_present=True,
                  calibration_fields={**fields(floor="0-2", cohort="2027"),
                                      "cohort_evidence": "Class of 2027"})
    assert conn.execute("SELECT score FROM scores").fetchone()["score"] == 10


def test_no_jd_cap_still_wins_when_lower(conn):
    pid = seed(conn, jd=None)
    score._record(conn, pid, "judgment", 9, variant="FDE", rationale="r",
                  jd_present=False,
                  calibration_fields=fields(floor="0-2", cohort="2027"))
    assert conn.execute("SELECT score FROM scores").fetchone()["score"] == 7


def test_kills_are_not_clamped(conn):
    # the clause is phrased so no Tier A pattern matches: the verbatim quote
    # alone must sustain the kill
    pid = seed(conn, jd=("About the role. Qualifications: rigor. "
                         "The employer is unwilling to sponsor employment "
                         "visas for this opening. ") * 10)
    score._record(conn, pid, "killed", None, kill_reason="no_sponsorship",
                  jd_present=True, calibration_fields=fields(floor="5+"),
                  kill_evidence="unwilling to sponsor employment visas")
    assert conn.execute("SELECT verdict FROM scores").fetchone()["verdict"] == "killed"


# --- config modularity -----------------------------------------------------

def test_caps_are_overridable_from_the_pack(tmp_path, monkeypatch):
    """Future career stages are a one-line edit in the pack's
    calibration.json — the pack outranks every legacy layer."""
    import shutil
    from scout import candidate as cand
    src = pathlib.Path(__file__).parent / "fixtures" / "pack-strict"
    pack = tmp_path / "pack"
    shutil.copytree(src, pack)
    cfg = json.loads((pack / "calibration.json").read_text())
    cfg["caps"]["years_2_4_commercial"] = 9
    (pack / "calibration.json").write_text(json.dumps(cfg))
    monkeypatch.setenv("SCOUT_CANDIDATE_DIR", str(pack))
    cand.reload()
    calibration.reload_config()
    try:
        cap, _ = calibration.compute_cap(fields(floor="2-4", kind="commercial"))
        assert cap == 9
    finally:
        cand.reload()
        calibration.reload_config()


def test_experience_model_text_reaches_the_prompt(conn, monkeypatch):
    from scout.judge import runner
    pid = seed(conn)
    seen = {}
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: seen.update(prompt=p) or
                        json.dumps({"score": 5, "verdict": "judgment",
                                    "resume_variant": "FDE", "rationale": "r",
                                    "lead_bullets": [], "deadline_date": None,
                                    "kill_reason": None,
                                    "experience_floor": "0-2",
                                    "experience_kind": "na",
                                    "cohort_target": "none",
                                    "domain_gap": "none"}))
    score.score_new(conn)
    assert "exceptional incoming graduate" in seen["prompt"].lower()
    assert "ideal candidate" in seen["prompt"].lower()


# --- company-blind scoring -------------------------------------------------

def test_tier_and_thesis_are_not_scoring_inputs(conn, monkeypatch):
    """Rationales like 'tier-1 company whose thesis maps to the CV' showed the
    company prior leaking into scores. Blind by default; sponsorship stays,
    because it is a structural fact rather than the operator's own enthusiasm."""
    from scout.judge import runner
    pid = seed(conn)
    seen = {}
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: seen.update(prompt=p) or
                        json.dumps({"score": 5, "verdict": "judgment",
                                    "resume_variant": "FDE", "rationale": "r",
                                    "lead_bullets": [], "deadline_date": None,
                                    "kill_reason": None,
                                    "experience_floor": "0-2",
                                    "experience_kind": "na",
                                    "cohort_target": "none",
                                    "domain_gap": "none"}))
    score.score_new(conn)
    ctx = seen["prompt"].split("## Context")[1]
    assert '"tier"' not in ctx
    assert '"thesis"' not in ctx
    assert '"channel"' not in ctx
    assert '"sponsorship"' in ctx


# --- the BUDGETED path is what production uses ----------------------------
# These duplicate the serial-path tests above on purpose. The calibration layer
# shipped working in score_new (serial) and silently absent in
# score_new_budgeted (concurrent), which is the path catchup and every poll
# actually call, so a full rescore produced 46 postings with no extraction
# fields at all. Same class of miss as the JD gap: the tests exercised a path
# production does not take.

def test_budgeted_path_stores_calibration_fields(conn, monkeypatch):
    from scout.judge import runner
    pid = seed(conn)
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: json.dumps(
        {"score": 9, "verdict": "judgment", "resume_variant": "FDE",
         "rationale": "r", "lead_bullets": [], "deadline_date": None,
         "kill_reason": None, "experience_floor": "2-4",
         "experience_kind": "commercial", "cohort_target": "none",
         "domain_gap": "none",
         "floor_evidence": "requires 2-4 years of experience"}))
    score.score_new_budgeted(conn, limit=1, workers=1)
    row = conn.execute("SELECT score, cap_applied, experience_floor "
                       "FROM scores WHERE posting_id=?", (pid,)).fetchone()
    assert row["experience_floor"] == "2-4", "extraction must reach the database"
    assert row["cap_applied"] == 7
    assert row["score"] == 7, "2-4yr commercial caps at 7 in the concurrent path too"


def test_budgeted_path_sends_the_experience_model(conn, monkeypatch):
    from scout.judge import runner
    seed(conn)
    seen = {}
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: seen.update(prompt=p) or
                        json.dumps({"score": 5, "verdict": "judgment",
                                    "resume_variant": "FDE", "rationale": "r",
                                    "lead_bullets": [], "deadline_date": None,
                                    "kill_reason": None,
                                    "experience_floor": "0-2",
                                    "experience_kind": "na",
                                    "cohort_target": "none",
                                    "domain_gap": "none"}))
    score.score_new_budgeted(conn, limit=1, workers=1)
    assert "exceptional incoming graduate" in seen["prompt"].lower()


def test_budgeted_path_is_company_blind(conn, monkeypatch):
    from scout.judge import runner
    seed(conn)
    seen = {}
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: seen.update(prompt=p) or
                        json.dumps({"score": 5, "verdict": "judgment",
                                    "resume_variant": "FDE", "rationale": "r",
                                    "lead_bullets": [], "deadline_date": None,
                                    "kill_reason": None,
                                    "experience_floor": "0-2",
                                    "experience_kind": "na",
                                    "cohort_target": "none",
                                    "domain_gap": "none"}))
    score.score_new_budgeted(conn, limit=1, workers=1)
    ctx = seen["prompt"].split("## Context")[1]
    assert '"tier"' not in ctx and '"thesis"' not in ctx


# --- extraction robustness -------------------------------------------------
# 17 of ~40 live calls failed schema validation on a missing extraction key,
# burning a retry each and parking the posting as unscored. A field the model
# forgot must degrade to a conservative cap, never discard a whole JD read.

def test_missing_extraction_does_not_fail_the_call(conn, monkeypatch):
    from scout.judge import runner
    pid = seed(conn)
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: json.dumps(
        {"score": 9, "verdict": "apply_now", "resume_variant": "FDE",
         "rationale": "r", "lead_bullets": [], "deadline_date": None,
         "kill_reason": None}))  # no extraction fields at all
    score.score_new_budgeted(conn, limit=1, workers=1)
    row = conn.execute("SELECT verdict, score, cap_applied FROM scores "
                       "WHERE posting_id=?", (pid,)).fetchone()
    assert row["verdict"] == "apply_now", "the read is still usable"
    assert row["score"] == 7, "unverified seniority caps below the top band"
    assert row["cap_applied"] == 7


def test_unverified_is_stricter_than_model_stated_unstated():
    """'The model looked and found no floor' (8) differs from 'the model did
    not answer' (7). Absent evidence is not the same as evidence of absence."""
    assert calibration.compute_cap(fields(floor="unstated"))[0] == 8
    assert calibration.compute_cap({})[0] == 7
    assert calibration.compute_cap({"experience_kind": "commercial"})[0] == 7


def test_partial_extraction_still_applies_what_is_known(conn):
    pid = seed(conn)
    score._record(conn, pid, "judgment", 9, rationale="r", jd_present=True,
                  calibration_fields={"experience_floor": "5+",
                                      "floor_evidence": "requires 5+ years of "
                                                        "experience"})
    assert conn.execute("SELECT score FROM scores").fetchone()["score"] == 6


def test_omitted_lead_bullets_does_not_discard_the_read(conn, monkeypatch):
    """Live: 10 calls died on a missing 'lead_bullets'. Bullets are a
    convenience for drafting, not the judgment. Only the verdict, the score and
    the reasoning are load-bearing; everything else defaults."""
    from scout.judge import runner
    pid = seed(conn)
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: json.dumps(
        {"score": 6, "verdict": "judgment", "rationale": "Solid but senior.",
         "experience_floor": "2-4", "experience_kind": "commercial",
         "cohort_target": "none", "domain_gap": "none"}))
    score.score_new_budgeted(conn, limit=1, workers=1)
    row = conn.execute("SELECT verdict, score, lead_bullets, resume_variant "
                       "FROM scores WHERE posting_id=?", (pid,)).fetchone()
    assert row["verdict"] == "judgment" and row["score"] == 6
    assert json.loads(row["lead_bullets"]) == []
    assert row["resume_variant"] is None


def test_output_schema_block_lists_every_field_the_engine_reads():
    """4% adherence in a live run traced to this: the prompt's closing schema
    block omitted the extraction fields entirely, so the model emitted exactly
    the shape it was shown. Anything _record consumes must appear here."""
    from scout.judge import runner
    text = (runner.PROMPTS_DIR / "score.md").read_text()
    block = text.split("## Output schema")[-1]
    for field in ("experience_floor", "experience_kind", "cohort_target",
                  "domain_gap"):
        assert field in block, f"{field} missing from the output schema block"


def test_missing_extraction_triggers_one_targeted_retry(monkeypatch):
    """Prompt engineering got adherence from 4% to 20%; that is still a
    majority of postings falling to the conservative 'unverified' cap and
    losing their true ceiling. One cheap re-ask when the fields are absent is
    more reliable than more instruction, and it never discards the read."""
    from scout.judge import runner
    calls = []

    def replies(prompt, **kw):
        calls.append(prompt)
        if len(calls) == 1:
            return json.dumps({"score": 6, "verdict": "judgment",
                               "rationale": "r", "lead_bullets": []})
        return json.dumps({"score": 6, "verdict": "judgment", "rationale": "r",
                           "lead_bullets": [], "experience_floor": "2-4",
                           "experience_kind": "technical",
                           "cohort_target": "none", "domain_gap": "none"})

    monkeypatch.setattr(runner, "_invoke", replies)
    out, tel = runner.call("score", {"posting": {}}, __import__(
        "scout.judge.schemas", fromlist=["SCORE"]).SCORE)
    assert len(calls) == 2, "one retry when extraction is absent"
    assert out["experience_floor"] == "2-4"
    assert "experience_floor" in calls[1], "the retry must name what was missing"


def test_extraction_retry_happens_at_most_once(monkeypatch):
    """A model that will not comply must not cost unbounded calls: accept the
    read and let the unverified cap handle it."""
    from scout.judge import runner
    calls = []
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: calls.append(1) or
                        json.dumps({"score": 6, "verdict": "judgment",
                                    "rationale": "r", "lead_bullets": []}))
    out, tel = runner.call("score", {"posting": {}}, __import__(
        "scout.judge.schemas", fromlist=["SCORE"]).SCORE)
    assert len(calls) == 2
    assert out is not None and out["score"] == 6, "the read is still kept"


def test_extraction_retry_only_applies_to_scoring(monkeypatch):
    from scout.judge import runner, schemas
    calls = []
    monkeypatch.setattr(runner, "_invoke", lambda p, **k: calls.append(1) or
                        json.dumps({"fired": []}))
    runner.call("triggers", {"postings": []}, schemas.TRIGGERS)
    assert len(calls) == 1
