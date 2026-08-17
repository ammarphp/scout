"""Artifact-gated decisions: every kill and every cap claim needs evidence.

Operator directive, 31 July: decision gates must be gated by artifacts before a
score stands, not by instructions we hope a model follows. The forcing case:
J&J's TLDP scored 7/10 apply_now while its JD said "must not require
sponsorship of an employment visa ... at the time of application or in the
future" and excluded OPT/STEM-OPT students by name. Three layers failed at
once: the kill-hint regex missed the phrasing, JD truncation hid the clause
from the model, and nothing in code could overrule the verdict.

The architecture: Tier A gates are deterministic patterns over the FULL JD that
force a kill in code no matter what the model said. Tier B gates are model
claims that only count when their verbatim quote is found in the JD. Anything
unverified degrades conservatively.
"""
import json

import pytest

from scout import db
from scout.judge import gates, score


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


JJ_CLAUSE = ("Permanently authorized to work in the U.S., i.e., must not "
             "require sponsorship of an employment visa (e.g., H-1B or green "
             "card) at the time of application or in the future. Students "
             "currently on CPT, OPT, or STEM OPT usually require future "
             "sponsorship for long term employment and do not meet the "
             "requirements for this role.")


# --- Tier A: deterministic kill patterns over the full JD ------------------

@pytest.mark.parametrize("clause", [
    JJ_CLAUSE,
    "This position is not eligible for visa sponsorship.",
    "We are unable to sponsor employment visas for this role.",
    "Applicants must be authorized to work without sponsorship now or in the future.",
    "The company will not sponsor applicants for work visas.",
    "Visa sponsorship is not available for this position.",
    "must have permanent work authorization that does not require sponsorship",
])
def test_sponsorship_kill_patterns(clause):
    jd = "Role intro. " + ("filler text. " * 200) + clause + " More filler."
    found = gates.deterministic(jd)
    assert "no_sponsorship" in found, clause
    # the evidence must be a verbatim artifact from the JD itself
    assert gates.quote_in_jd(found["no_sponsorship"], jd)


@pytest.mark.parametrize("clause", [
    "We sponsor H-1B visas and support green card processing.",
    "Visa sponsorship is available for exceptional candidates.",
    "J&J has executive management sponsorship of this program.",
    "Company sponsored employee benefit programs: medical, dental, vision.",
    "We comply with all applicable export control laws.",
])
def test_positive_or_boilerplate_sponsorship_not_killed(clause):
    jd = "Role intro. " + clause + " Responsibilities follow."
    assert "no_sponsorship" not in gates.deterministic(jd)


@pytest.mark.parametrize("clause,gate", [
    ("Requires an active TS/SCI security clearance.", "clearance"),
    ("Must be able to obtain and maintain a Secret clearance.", "clearance"),
    ("Applicants must be a U.S. person as defined by ITAR.", "itar_us_person"),
    ("This role requires U.S. citizenship.", "citizenship"),
    ("A PhD in Computer Science is required.", "phd_required"),
])
def test_other_kill_gates(clause, gate):
    jd = ("intro " * 50) + clause + (" outro" * 50)
    assert gate in gates.deterministic(jd)


def test_gates_scan_the_full_jd_not_the_truncation():
    """The J&J clause sat in the omitted middle of the head+tail prompt
    truncation. Gates must run over everything."""
    jd = ("x" * 8000) + JJ_CLAUSE + ("y" * 3000)
    assert "no_sponsorship" in gates.deterministic(jd)


# --- enforcement: gates overrule the model ---------------------------------

def seed(conn, jd, title="Technology Leadership Development Program"):
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('JnJ','jnj','2',1)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, 'greenhouse', 'e')", (cid,)).lastrowid
    return conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "jd_text, first_seen, last_seen) VALUES (?, ?, 'j1', ?, 'u', ?, ?, ?)",
        (bid, cid, title, jd, db.now(), db.now())).lastrowid


def test_gate_overrules_an_apply_now_verdict(conn):
    """The J&J regression, end to end: model says 7 apply_now, gate says dead."""
    jd = ("Class of 2027 rotational program. " + ("filler " * 900) + JJ_CLAUSE)
    pid = seed(conn, jd)
    score._record(conn, pid, "apply_now", 7, variant="STRAT",
                  rationale="targets his exact graduation cohort",
                  jd_present=True)
    row = conn.execute("SELECT verdict, kill_reason, score FROM scores "
                       "WHERE posting_id=?", (pid,)).fetchone()
    assert row["verdict"] == "killed"
    assert row["kill_reason"] == "no_sponsorship"
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "gate_overruled_model" in kinds


def test_gate_evidence_is_stored(conn):
    jd = ("filler " * 400) + JJ_CLAUSE
    pid = seed(conn, jd)
    score._record(conn, pid, "apply_now", 7, jd_present=True)
    row = conn.execute("SELECT gates_json FROM scores WHERE posting_id=?",
                       (pid,)).fetchone()
    g = json.loads(row["gates_json"])
    assert "must not require sponsorship" in g["no_sponsorship"].lower()


def test_clean_jd_is_not_touched(conn):
    pid = seed(conn, ("Great junior role. We sponsor visas. No clearance "
                      "needed. Responsibilities: build things. Qualifications: "
                      "curiosity and rigor. ") * 12)
    score._record(conn, pid, "apply_now", 8, variant="FDE", rationale="r",
                  jd_present=True,
                  calibration_fields={"experience_floor": "0-2",
                                      "experience_kind": "commercial",
                                      "cohort_target": "none",
                                      "domain_gap": "none"})
    row = conn.execute("SELECT verdict, score FROM scores").fetchone()
    assert row["verdict"] == "apply_now" and row["score"] == 8


# --- Tier B: model claims count only with a verifiable quote ---------------

def test_quoted_floor_is_accepted(conn):
    jd = ("Standard role. Requires 5+ years of experience in operations. "
          "Responsibilities: run programs. Qualifications: leadership. ") * 12
    pid = seed(conn, jd, title="Ops Manager")
    score._record(conn, pid, "judgment", 9, rationale="r", jd_present=True,
                  calibration_fields={"experience_floor": "5+",
                                      "floor_evidence": "Requires 5+ years of experience"})
    row = conn.execute("SELECT score, cap_applied FROM scores").fetchone()
    assert row["score"] == 6, "verified 5+ floor caps at 6"


def test_unquoted_cohort_claim_is_discarded(conn):
    """The degenerate-extraction fix: 93% of the corpus was tagged cohort=2026
    with no evidence. A cohort claim without a verifying quote is treated as
    'none' and cannot trigger the wrong-cohort cap."""
    jd = ("An ordinary open requisition with no cohort language at all. "
          "Responsibilities: analysis. Qualifications: rigor. ") * 15
    pid = seed(conn, jd, title="Analyst")
    score._record(conn, pid, "judgment", 8, rationale="r", jd_present=True,
                  calibration_fields={"experience_floor": "0-2",
                                      "cohort_target": "2026"})
    row = conn.execute("SELECT score, cohort_target FROM scores").fetchone()
    assert row["cohort_target"] is None, "unevidenced claim must not persist"
    assert row["score"] == 8, "no wrong-cohort cap without evidence"


def test_quoted_cohort_claim_is_enforced(conn):
    jd = ("We are hiring the Class of 2026 for immediate start. "
          "Responsibilities: analysis. Qualifications: rigor. ") * 15
    pid = seed(conn, jd, title="New Grad Analyst")
    score._record(conn, pid, "judgment", 8, rationale="r", jd_present=True,
                  calibration_fields={"experience_floor": "0-2",
                                      "cohort_target": "2026",
                                      "cohort_evidence": "hiring the Class of 2026"})
    assert conn.execute("SELECT score FROM scores").fetchone()["score"] == 6


def test_fabricated_quote_is_rejected(conn):
    jd = ("A perfectly junior-friendly role description. "
          "Responsibilities: analysis. Qualifications: rigor. ") * 15
    pid = seed(conn, pid_jd := jd, title="Analyst")
    score._record(conn, pid, "judgment", 8, rationale="r", jd_present=True,
                  calibration_fields={"experience_floor": "5+",
                                      "floor_evidence": "requires 15 years commanding starships"})
    row = conn.execute("SELECT score, experience_floor FROM scores").fetchone()
    assert row["experience_floor"] is None
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "gate_quote_unverified" in kinds


def test_quote_matching_survives_whitespace_and_case(conn):
    jd = ("Minimum   Qualifications:\n  Requires 5+ YEARS of experience. "
          "Responsibilities: own delivery end to end. ") * 15
    pid = seed(conn, jd, title="Ops")
    score._record(conn, pid, "judgment", 9, rationale="r", jd_present=True,
                  calibration_fields={"experience_floor": "5+",
                                      "floor_evidence": "requires 5+ years of experience"})
    assert conn.execute("SELECT experience_floor FROM scores").fetchone()[
        "experience_floor"] == "5+"


# --- Tier B for kills: a kill claim needs evidence like any other ----------

NVIDIA_JD = ("Solutions Architect Graduate Program. Responsibilities: work "
             "with customers on AI infrastructure. Qualifications: MS in CS "
             "or Engineering, graduating 2026, based in Munich. ") * 12


def test_unevidenced_model_kill_degrades_to_skip(conn):
    """The NVIDIA JR2022440 regression: killed/no_sponsorship recorded off a
    JD with no sponsorship language. The kill must not stand."""
    pid = seed(conn, NVIDIA_JD, title="Solutions Architect, Graduate Program")
    score._record(conn, pid, "killed", 2, rationale="needs Munich work permit",
                  jd_present=True, kill_reason="no_sponsorship")
    row = conn.execute("SELECT verdict, kill_reason FROM scores").fetchone()
    assert row["verdict"] == "skip", "unproven kill must degrade, not stand"
    assert row["kill_reason"] is None
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "kill_unverified" in kinds


def test_quoted_model_kill_stands(conn):
    jd = ("Fine role. " * 100) + ("Applicants must hold United States "
          "citizenship due to the nature of the work. ") + ("More. " * 50)
    pid = seed(conn, jd, title="Analyst")
    score._record(conn, pid, "killed", 2, rationale="citizenship requirement",
                  jd_present=True, kill_reason="citizenship",
                  kill_evidence="must hold United States citizenship")
    row = conn.execute("SELECT verdict, kill_reason FROM scores").fetchone()
    assert row["verdict"] == "killed" and row["kill_reason"] == "citizenship"


def test_engine_issued_kills_pass_through(conn):
    pid = seed(conn, None, title="Ghost")
    score._record(conn, pid, "killed", None, rationale="three dead fetches",
                  jd_present=False, kill_reason="jd_unavailable")
    assert conn.execute("SELECT verdict FROM scores").fetchone()[
        "verdict"] == "killed"


def test_gate_fired_kill_needs_no_quote(conn):
    jd = ("Role. " * 100) + JJ_CLAUSE
    pid = seed(conn, jd)
    score._record(conn, pid, "killed", 1, rationale="no sponsorship",
                  jd_present=True, kill_reason="no_sponsorship")
    assert conn.execute("SELECT verdict FROM scores").fetchone()[
        "verdict"] == "killed"


# --- the gate switchboard: kills derive from declared constraints ----------

def _example_pack(monkeypatch):
    import pathlib
    from scout import candidate
    ex = pathlib.Path(__file__).parent.parent / "candidate-example"
    monkeypatch.setenv("SCOUT_CANDIDATE_DIR", str(ex))
    candidate.reload()


def test_active_gates_for_a_sponsored_new_grad():
    from scout import candidate
    active = gates.active_gates(candidate.load().constraints)
    assert active == {"no_sponsorship", "citizenship", "itar_us_person",
                      "clearance", "phd_required", "wrong_program"}


def test_active_gates_for_a_citizen_professional(monkeypatch):
    from scout import candidate
    _example_pack(monkeypatch)
    active = gates.active_gates(candidate.load().constraints)
    assert "no_sponsorship" not in active, "sponsorship language is fine"
    assert "citizenship" not in active
    assert "itar_us_person" not in active
    assert {"clearance", "phd_required", "wrong_program"} <= active


def test_inactive_gate_flags_instead_of_killing(conn, monkeypatch):
    """A citizen still deserves to KNOW a role is citizenship-required; the
    pattern is stored as an informational flag, never a kill."""
    _example_pack(monkeypatch)
    jd = ("Great product analyst role. Qualifications: SQL, rigor. "
          "Responsibilities: metrics. ") * 15 + \
         "This role requires U.S. citizenship."
    pid = seed(conn, jd, title="Product Analyst")
    score._record(conn, pid, "apply_now", 8, rationale="fits", jd_present=True)
    row = conn.execute("SELECT verdict, score, gates_json FROM scores"
                       ).fetchone()
    assert row["verdict"] == "apply_now" and row["score"] == 8
    g = json.loads(row["gates_json"])
    assert "citizenship" in g.get("_flags", {}), "detected, informational"
    assert "citizenship" not in {k: v for k, v in g.items() if k != "_flags"}


def test_model_kill_for_an_inactive_gate_degrades(conn, monkeypatch):
    """The model may not kill on a constraint this candidate does not have,
    even with a perfect quote."""
    _example_pack(monkeypatch)
    jd = ("Analyst role. Qualifications: SQL. Responsibilities: metrics. "
          ) * 15 + "The company will not sponsor applicants for work visas."
    pid = seed(conn, jd, title="Analyst")
    score._record(conn, pid, "killed", 2, rationale="no sponsorship",
                  jd_present=True, kill_reason="no_sponsorship",
                  kill_evidence="will not sponsor applicants for work visas")
    row = conn.execute("SELECT verdict, kill_reason FROM scores").fetchone()
    assert row["verdict"] == "skip" and row["kill_reason"] is None
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "gate_not_applicable" in kinds
