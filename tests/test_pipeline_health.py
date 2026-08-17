"""Pipeline invariants: stage-flow failures must self-detect, loudly.

Operator directive after the August outage: jobs loaded but did not score, JDs
were not fetched, and an Amazon MBA-program role scored 9/10 off a page-script
"excerpt" — for a WEEK, because the CLI's OAuth had expired, the stale binary
failed with empty output, the doctor exited fatal into the void, and every
invariant lived in ad-hoc monitors rather than code.

The procedural rule now: every stage emits artifacts, and the next poll
verifies the artifacts moved. A stage that produces nothing while its input is
non-empty is a VIOLATION that pages, pauses what must pause, and fails doctor.
"""
import json

import pytest

from scout import db, pipeline_health
from scout.judge import quality, score


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def seed_posting(conn, jd=None, tier="1", ats="workday", ext="j1", attempts=0,
                 first_seen_hours_ago=0):
    from datetime import datetime, timedelta, timezone
    seen = (datetime.now(timezone.utc) - timedelta(
        hours=first_seen_hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cid = conn.execute(
        "INSERT OR IGNORE INTO companies (name, slug, tier, curated) VALUES "
        "(?, ?, ?, 1)", (f"C{ext}", f"c-{ext}", tier)).lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, ?, 'e')", (cid, ats)).lastrowid
    return conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "jd_text, jd_fetch_attempts, first_seen, last_seen, posted_at) VALUES "
        "(?, ?, ?, 'Analyst Role', 'u', ?, ?, ?, ?, ?)",
        (bid, cid, ext, jd, attempts, seen, db.now(), db.now())).lastrowid


# --- I1: fetch starvation --------------------------------------------------

def test_violation_when_fetchable_jds_exist_but_none_fetched(conn):
    for i in range(5):
        seed_posting(conn, ext=f"a{i}")
    conn.commit()
    v = pipeline_health.check(conn, jds_fetched=0, scored=0, quota_blocked=False)
    kinds = [x["invariant"] for x in v]
    assert "jd_fetch_starved" in kinds


def test_no_violation_when_nothing_needs_fetching(conn):
    seed_posting(conn, jd="A real JD " * 200)
    conn.commit()
    v = pipeline_health.check(conn, jds_fetched=0, scored=1, quota_blocked=False)
    assert not any(x["invariant"] == "jd_fetch_starved" for x in v)


# --- I2: scoring starvation ------------------------------------------------

def test_violation_when_pending_exists_but_nothing_scored(conn):
    seed_posting(conn, jd="Substantive JD text. " * 100, ats="greenhouse")
    conn.commit()
    v = pipeline_health.check(conn, jds_fetched=1, scored=0, quota_blocked=False)
    assert any(x["invariant"] == "scoring_starved" for x in v)


def test_quota_pause_excuses_scoring_starvation(conn):
    seed_posting(conn, jd="Substantive JD text. " * 100, ats="greenhouse")
    conn.commit()
    v = pipeline_health.check(conn, jds_fetched=1, scored=0, quota_blocked=True)
    assert not any(x["invariant"] == "scoring_starved" for x in v)


# --- I3: judge failure breaker ---------------------------------------------

def test_consecutive_judge_failures_trip_the_breaker(conn):
    from scout.judge import quota
    for i in range(pipeline_health.JUDGE_BREAKER_THRESHOLD):
        db.record_event(conn, "judge_call", prompt_name="score", ok=False,
                        error="claude exited 1: ")
    v = pipeline_health.check(conn, jds_fetched=1, scored=0, quota_blocked=False)
    assert any(x["invariant"] == "judge_degraded" for x in v)
    assert quota.blocked_until(conn) is not None, (
        "a degraded judge must pause itself instead of burning retries")


def test_interleaved_other_prompt_successes_do_not_mask_a_dying_path(conn):
    """Live failure, 16 Aug: 72 straight score failures never tripped the
    breaker because triage successes kept resetting a single global streak.
    Streaks are per prompt: the score path must trip on its own count."""
    from scout.judge import quota
    for i in range(pipeline_health.JUDGE_BREAKER_THRESHOLD):
        db.record_event(conn, "judge_call", prompt_name="score", ok=False,
                        error="claude exited 1: ")
        db.record_event(conn, "judge_call", prompt_name="triage", ok=True,
                        seconds=40)
    v = pipeline_health.check(conn, jds_fetched=1, scored=0,
                              quota_blocked=False)
    hits = [x for x in v if x["invariant"] == "judge_degraded"]
    assert hits, "per-prompt streak must trip through interleaved successes"
    assert "score" in hits[0]["detail"], "the dying path must be named"
    assert quota.blocked_until(conn) is not None


def test_successes_reset_the_breaker(conn):
    for i in range(pipeline_health.JUDGE_BREAKER_THRESHOLD - 1):
        db.record_event(conn, "judge_call", prompt_name="score", ok=False,
                        error="x")
    db.record_event(conn, "judge_call", prompt_name="score", ok=True, seconds=9)
    v = pipeline_health.check(conn, jds_fetched=1, scored=3, quota_blocked=False)
    assert not any(x["invariant"] == "judge_degraded" for x in v)


# --- I4: violations are loud -----------------------------------------------

def test_violations_are_recorded_and_pushed(conn, monkeypatch):
    from scout.notify import ntfy
    pushes = []
    monkeypatch.setattr(ntfy, "_post", lambda *a, **k: pushes.append(a) or True)
    monkeypatch.setenv("SCOUT_NTFY_TOPIC", "t")
    monkeypatch.setattr(ntfy.config, "_loaded", True)
    for i in range(5):
        seed_posting(conn, ext=f"b{i}")
    conn.commit()
    pipeline_health.check_and_alert(conn, jds_fetched=0, scored=0,
                                    quota_blocked=False)
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "pipeline_invariant_violated" in kinds
    assert pushes, "violations must page the phone"


def test_doctor_fails_on_recent_violations(conn):
    db.record_event(conn, "pipeline_invariant_violated",
                    invariant="jd_fetch_starved", detail="x")
    ok, label = pipeline_health.doctor_check(conn)
    assert ok is False
    assert "jd_fetch_starved" in label


# --- ordering: nothing is scored before a JD fetch was attempted ------------

def test_workday_posting_without_fetch_attempt_is_not_scoreable(conn):
    pid = seed_posting(conn, jd=None, ats="workday", attempts=0)
    conn.commit()
    assert pid not in [r["id"] for r in score.pending(conn)], (
        "scoring must wait for at least one JD fetch attempt")
    conn.execute("UPDATE postings SET jd_fetch_attempts=1 WHERE id=?", (pid,))
    conn.commit()
    assert pid in [r["id"] for r in score.pending(conn)]


def test_inline_jd_ats_needs_no_attempt(conn):
    pid = seed_posting(conn, jd=None, ats="greenhouse", attempts=0)
    conn.commit()
    assert pid in [r["id"] for r in score.pending(conn)], (
        "greenhouse carries JDs inline; an empty one is legitimately absent")


# --- JD quality: soup is not a JD -------------------------------------------

def test_page_script_soup_is_junk():
    soup = ("window.dataLayer = window.dataLayer || []; function gtag(){"
            "dataLayer.push(arguments);} var config = {}; " * 80
            + "Amazon Leadership Accelerator 2027 Product Manager")
    assert quality.grade(soup) == "junk"


def test_marketing_fragment_is_thin():
    text = ("Join our amazing team and change the world with us. "
            "Great benefits and culture. Apply today. " * 8)
    assert quality.grade(text) == "thin"


def test_real_jd_is_full():
    text = ("About the role. You will own the roadmap. "
            "Responsibilities: partner with engineering, define metrics. "
            "Basic qualifications: 1+ years or equivalent internship experience. "
            "Preferred qualifications: SQL, Python. " * 8)
    assert quality.grade(text) == "full"


def test_junk_jd_is_clamped_like_no_jd(conn):
    soup = ("function(){var x;} " * 200
            + "2027 Leadership Accelerator Product Manager class of 2027")
    pid = seed_posting(conn, jd=soup, ats="greenhouse")
    conn.commit()
    score._record(conn, pid, "apply_now", 9, variant="FDE", rationale="r",
                  jd_present=True,
                  calibration_fields={"experience_floor": "none",
                                      "cohort_target": "2027",
                                      "cohort_evidence": "class of 2027"})
    row = conn.execute("SELECT score, jd_present FROM scores").fetchone()
    assert row["jd_present"] == 0, "junk text is not a JD"
    assert row["score"] <= 7, "the Amazon case: no quality JD, no top-band score"


def test_cohort_relaxation_needs_a_quality_jd_quote(conn):
    """A cap-RAISING claim (his own cohort, cap 10) needs evidence exactly as
    much as a cap-tightening one: the Amazon 9 rode an unverifiable 2027 claim."""
    pid = seed_posting(conn, jd="Ordinary role description with requirements. " * 40,
                       ats="greenhouse")
    conn.commit()
    score._record(conn, pid, "apply_now", 9, variant="FDE", rationale="r",
                  jd_present=True,
                  calibration_fields={"experience_floor": "none",
                                      "cohort_target": "2027"})
    row = conn.execute("SELECT score, cohort_target FROM scores").fetchone()
    assert row["cohort_target"] is None
    assert row["score"] <= 8, "junior cap binds without verified cohort"


# --- wrong-program gate -----------------------------------------------------

@pytest.mark.parametrize("clause", [
    "This role is open to current MBA students graduating in 2027.",
    "Candidates must be currently enrolled in a full-time MBA program.",
    "We are hiring MBA candidates for our Leadership Accelerator.",
])
def test_mba_program_requirement_is_gated(clause):
    from scout.judge import gates
    jd = ("About the program. " * 30) + clause + (" More details. " * 30)
    assert "wrong_program" in gates.deterministic(jd)


@pytest.mark.parametrize("clause", [
    "An MBA is preferred but not required.",
    "Bachelor's degree required; MBA a plus.",
])
def test_mba_preferred_is_not_gated(clause):
    from scout.judge import gates
    jd = ("About the role. " * 30) + clause + (" More. " * 30)
    assert "wrong_program" not in gates.deterministic(jd)


# --- I5: the aged tail must not starve while polls score fresh arrivals ----

def _poll_health_yesterday(conn, aged):
    conn.execute(
        "INSERT INTO events (kind, ts, payload_json) VALUES ('poll_health', "
        "datetime('now','-21 hours'), ?)", (json.dumps({"aged": aged}),))
    conn.commit()


def test_growing_aged_tail_trips_coverage_stalled(conn):
    _poll_health_yesterday(conn, aged=10)
    for i in range(60):
        seed_posting(conn, ext=f"aged{i}", first_seen_hours_ago=72)
    conn.commit()
    v = pipeline_health.check(conn, jds_fetched=1, scored=5,
                              quota_blocked=False)
    assert any(x["invariant"] == "coverage_stalled" for x in v), (
        "60 aged unscored postings, up from 10 a day ago, while the poll "
        "scored plenty of fresh ones: exactly the round-robin starvation case")


def test_shrinking_aged_tail_is_healthy_drain(conn):
    _poll_health_yesterday(conn, aged=500)
    for i in range(60):
        seed_posting(conn, ext=f"aged{i}", first_seen_hours_ago=72)
    conn.commit()
    v = pipeline_health.check(conn, jds_fetched=1, scored=5,
                              quota_blocked=False)
    assert not any(x["invariant"] == "coverage_stalled" for x in v), (
        "a backlog being drained (500 -> 60) must not page")


def test_quota_pause_excuses_the_aged_tail(conn):
    _poll_health_yesterday(conn, aged=10)
    for i in range(60):
        seed_posting(conn, ext=f"aged{i}", first_seen_hours_ago=72)
    conn.commit()
    v = pipeline_health.check(conn, jds_fetched=1, scored=0,
                              quota_blocked=True)
    assert not any(x["invariant"] == "coverage_stalled" for x in v)


# --- the per-poll chain: verification is scheduled work, not manual work ---

def test_post_score_chain_runs_every_stage_and_survives_failures(conn,
                                                                 monkeypatch):
    from scout import cli
    from scout.judge import consistency, verify7
    ran = []
    monkeypatch.setattr(verify7, "gates_sweep",
                        lambda c: ran.append("gates_sweep") or 1)
    monkeypatch.setattr(verify7, "run",
                        lambda c: (_ for _ in ()).throw(RuntimeError("boom")))
    monkeypatch.setattr(consistency, "run",
                        lambda c: ran.append("consistency") or 0)
    cli._post_score_chain(conn)
    assert ran == ["gates_sweep", "consistency"], (
        "a failing stage must not stop the stages after it")
    errs = [r["payload_json"] for r in conn.execute(
        "SELECT payload_json FROM events WHERE kind='run_error'")]
    assert any("verify7" in (e or "") for e in errs), "the failure is named"


def test_css_soup_is_junk():
    """pid-1268 regression: 30KB of site CSS/JS evaded the junk vocabulary
    and graded thin, occupying jd_text and blocking re-fetch forever."""
    soup = ("var db_debug = function(){}; window.schema_highlighter={a:1}; "
            + ".max-h-4{max-height:32px}.max-h-5{max-height:40px}"
              ".grid-cols-2{display:grid}.px-4{padding:16px}" * 220)
    assert quality.grade(soup) == "junk", (
        "the real capture was two JS lines then 29KB of pure CSS: density "
        "over the whole text must still catch it")


def test_application_form_page_is_junk():
    """pid-5838 regression: a greenhouse application FORM page graded full,
    and its start-date dropdown supplied 'verified' cohort evidence for a
    10/10. A form is not a job description."""
    form = ("Job Application for Associate Product Manager, New Grad at "
            "Databricks Apply for this job * indicates a required field "
            "First Name * Last Name * Email * Phone * Resume/CV * "
            "LinkedIn Profile Website How did you hear about this job? "
            'options {"value":214819308002,"label":"Spring 2027"} '
            "Qualifications and responsibilities discussed in interview. "
            * 30)
    assert quality.grade(form) == "junk"
