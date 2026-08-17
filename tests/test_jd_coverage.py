"""A score given without the job description must never look confident.

Live failure: an NVIDIA Workday posting scored 8/10 on title, company and
location alone. Its actual JD asked for 12+ years and a Masters or PhD, either
of which is a kill. The judge's own rationale said "capped at 7 per
calibration" and then returned 8, because the cap lived only in the prompt.

Two things have to be true:
  1. The cap is enforced in code, not requested in a prompt.
  2. Postings that CAN have a JD fetched get one before they are scored.
"""
import types

import pytest

from scout import db
from scout.judge import score


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def seed(conn, ats="workday", jd=None, title="Applied AI Engineer",
         curated=1):
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('NVIDIA','nvidia','1',?)", (curated,)).lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, ?, 'http://x/jobs')", (cid, ats)).lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "jd_text, first_seen, last_seen, posted_at) VALUES (?, ?, 'j1', ?, "
        "'http://x/j1', ?, ?, ?, ?)",
        (bid, cid, title, jd, db.now(), db.now(), db.now())).lastrowid
    conn.commit()
    return cid, bid, pid


# --- 1. the cap is enforced in code ---------------------------------------

@pytest.mark.parametrize("model_score,expected", [(10, 7), (9, 7), (8, 7),
                                                  (7, 7), (5, 5), (3, 3)])
def test_jdless_score_is_clamped(conn, model_score, expected):
    _, _, pid = seed(conn)
    score._record(conn, pid, "apply_now", model_score, variant="SEMI",
                  rationale="r", jd_present=False)
    row = conn.execute("SELECT score FROM scores WHERE posting_id=?",
                       (pid,)).fetchone()
    assert row["score"] == expected


def test_jd_present_score_is_not_clamped(conn):
    _, _, pid = seed(conn, jd=("Full description here. Responsibilities: "
                               "ship things. Qualifications: 0-2 years. ") * 15)
    score._record(conn, pid, "apply_now", 10, variant="FDE", rationale="r",
                  jd_present=True)
    assert conn.execute("SELECT score FROM scores WHERE posting_id=?",
                        (pid,)).fetchone()["score"] == 10


def test_clamping_is_recorded(conn):
    _, _, pid = seed(conn)
    score._record(conn, pid, "apply_now", 9, variant="SEMI", rationale="r",
                  jd_present=False)
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "score_clamped_no_jd" in kinds


def test_no_jdless_score_exceeds_the_cap(conn):
    """The invariant, expressed as a query anyone can run against the live DB."""
    cid, bid, _ = seed(conn)
    for i, s in enumerate((6, 7, 8, 9, 10)):
        pid = conn.execute(
            "INSERT INTO postings (board_id, company_id, external_id, title, url, "
            "first_seen, last_seen) VALUES (?, ?, ?, 'Role', 'u', ?, ?)",
            (bid, cid, f"x{i}", db.now(), db.now())).lastrowid
        score._record(conn, pid, "judgment", s, jd_present=False)
    bad = conn.execute(
        "SELECT COUNT(*) c FROM scores WHERE jd_present=0 AND score > 7"
    ).fetchone()["c"]
    assert bad == 0


# --- 2. JDs are fetched before scoring ------------------------------------

def test_backfill_covers_every_fetchable_posting(conn, monkeypatch):
    from scout import cli
    from scout.ingest import resolve
    _, _, pid = seed(conn)
    monkeypatch.setattr(resolve, "fetch_detail_meta",
                        lambda url: ("ok", "Requires 12+ years", {}))
    n = cli._fetch_missing_jds(conn, cap=None)
    assert n == 1
    assert "12+ years" in conn.execute(
        "SELECT jd_text FROM postings WHERE id=?", (pid,)).fetchone()["jd_text"]


def test_backfill_counts_attempts_when_unresolvable(conn, monkeypatch):
    """Simplify postings are no longer skipped outright: the resolver follows
    their URL. When it cannot resolve, the attempt is counted toward parking."""
    from scout import cli
    from scout.ingest import resolve
    _, _, pid = seed(conn, ats="simplify")
    monkeypatch.setattr(resolve, "fetch_detail_meta", lambda url: ("unknown", None, {}))
    assert cli._fetch_missing_jds(conn, cap=None) == 0
    assert conn.execute("SELECT jd_fetch_attempts FROM postings WHERE id=?",
                        (pid,)).fetchone()["jd_fetch_attempts"] == 1


def test_posting_requeues_for_rescore_once_its_jd_arrives(conn):
    _, _, pid = seed(conn)
    score._record(conn, pid, "apply_now", 9, variant="SEMI", rationale="blind",
                  jd_present=False)
    assert score.pending(conn) == []
    conn.execute("UPDATE postings SET jd_text='Requires a PhD' WHERE id=?", (pid,))
    conn.commit()
    assert [r["id"] for r in score.pending(conn)] == [pid]


def test_catchup_fetches_jds_before_scoring(monkeypatch, tmp_path):
    """The live gap: catchup scored 1,521 postings and never fetched a JD."""
    import inspect

    from scout import cli
    src = inspect.getsource(cli.cmd_catchup)
    assert "_fetch_missing_jds" in src, (
        "catchup must backfill job descriptions before it spends calls scoring")


# --- 3. a blind verdict of ANY kind is provisional ------------------------

@pytest.mark.parametrize("verdict", ["skip", "killed", "judgment", "apply_now"])
def test_any_blind_judge_verdict_is_rescored_when_the_jd_lands(conn, verdict):
    """A blind 'skip' is not a reliable skip: the judge saw a title.

    Live gap: 121 curated Tier 1/2 postings were skipped without a JD, then had
    their JD fetched, and were excluded from rescoring because the branch
    ignored skip and killed. That makes an evidence-free decision permanent,
    which is the founding-trauma failure wearing a different hat.
    """
    _, _, pid = seed(conn)
    score._record(conn, pid, verdict, 4, jd_present=False)
    assert score.pending(conn) == []
    conn.execute("UPDATE postings SET jd_text='Real description' WHERE id=?", (pid,))
    conn.commit()
    assert [r["id"] for r in score.pending(conn)] == [pid], (
        f"a blind '{verdict}' must be revisited once the JD exists")


def test_cheap_skips_are_not_rescored_just_because_a_jd_exists(conn):
    """Title-family routes on uncurated companies have their own re-queue
    rule (curation). A JD arriving must not drag them all back."""
    _, _, pid = seed(conn, jd="Already had a JD", curated=0)
    score._record(conn, pid, "skip",
                  kill_reason="prefilter:no_title_family_match",
                  jd_present=False)
    assert score.pending(conn) == []
