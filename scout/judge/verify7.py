"""Independent Fable verification of every 7+ score, and a free gates sweep.

Operator directive: a posting rated 7 or higher is not trusted until a Fable
agent has re-derived the judgment from the full JD. The verifier runs on the
Fable model explicitly, sees the calibration rubric, and its verdict replaces
the engine's. Nothing unverified reaches the RED channels — that filter lives
in the digest layer, keyed on the model of the latest score row.

gates_sweep() is the retroactive arm: it re-runs the deterministic Tier A kill
patterns over every already-scored open posting for free, so a pattern added
today (the J&J phrasing) retro-kills yesterday's misses without a model call.
"""
from scout import db
from scout.judge import calibration, gates, profile, runner, score

VERIFY_MODEL = "claude-fable-5"
BATCH_SIZE = 6

SCHEMA = {
    "type": "object",
    "required": ["evaluations"],
    "properties": {
        "evaluations": {"type": "array", "items": {
            "type": "object",
            "required": ["id", "verdict", "rationale"],
            "properties": {
                "id": {"type": "integer"},
                "verdict": {"type": "string",
                            "enum": ["confirm", "discount", "kill"]},
                "score": {"type": "integer", "minimum": 0, "maximum": 10,
                          "nullable": True},
                "kill_reason": {"type": "string", "nullable": True},
                "kill_evidence": {"type": "string", "nullable": True},
                "rationale": {"type": "string"},
            },
        }},
    },
}

PENDING_SQL = """
SELECT p.id, p.title, p.url, p.jd_text, s.score, s.verdict, s.rationale,
       s.resume_variant, co.name AS company
FROM postings p
JOIN scores s ON s.id = (SELECT MAX(id) FROM scores WHERE posting_id = p.id)
JOIN companies co ON co.id = p.company_id
WHERE p.closed_at IS NULL AND p.excluded_reason IS NULL
  AND s.score >= 7 AND s.kill_reason IS NULL
  AND s.verdict IN ('apply_now', 'judgment')
  AND (s.model IS NULL OR s.model NOT LIKE '%fable%')
ORDER BY s.score DESC, p.id
"""


def pending_verification(conn):
    return conn.execute(PENDING_SQL).fetchall()


def _verdict_for(rec_verdict: str, rec_score) -> str:
    if rec_verdict == "kill":
        return "killed"
    if rec_score is None:
        return "judgment"
    if rec_score >= 8:
        return "apply_now"
    if rec_score >= 6:
        return "judgment"
    return "skip"


def run(conn, batch_size: int = BATCH_SIZE) -> int:
    """Verify every pending 7+ posting in Fable batches. Returns rows written.

    A failed batch writes nothing: the postings stay pending and the RED filter
    keeps them off the phone until a verification succeeds.
    """
    rows = pending_verification(conn)
    if not rows:
        return 0
    doctrine = {"profile": profile.load(),
                "experience_model": calibration.experience_model()}
    written = 0
    for i in range(0, len(rows), batch_size):
        batch = rows[i:i + batch_size]
        context = {"postings": [{
            "id": r["id"], "company": r["company"], "title": r["title"],
            "jd_text": score.jd_for_prompt(r["jd_text"] or ""),
            "engine_score": r["score"], "engine_verdict": r["verdict"],
            "engine_rationale": (r["rationale"] or "")[:400],
        } for r in batch]}
        out, telemetry = runner.call("verify7", context, SCHEMA,
                                     doctrine=doctrine, model=VERIFY_MODEL)
        db.record_event(conn, "judge_call", **telemetry)
        if out is None:
            continue
        by_id = {r["id"]: r for r in batch}
        for ev in out.get("evaluations", []):
            row = by_id.get(ev.get("id"))
            if row is None:
                continue
            verdict = _verdict_for(ev["verdict"], ev.get("score"))
            score._record(
                conn, row["id"], verdict,
                ev.get("score") if verdict != "killed" else None,
                kill_reason=ev.get("kill_reason") if verdict == "killed" else None,
                kill_evidence=ev.get("kill_evidence"),
                variant=row["resume_variant"],
                rationale=(ev.get("rationale") or "")[:600],
                jd_present=bool(row["jd_text"]),
                model=f"{VERIFY_MODEL}:verify")
            db.record_event(conn, "score_verified", posting_id=row["id"],
                            engine_score=row["score"], panel_verdict=ev["verdict"],
                            panel_score=ev.get("score"))
            written += 1
    return written


def gates_sweep(conn) -> int:
    """Re-run Tier A kill gates over every scored open posting. Free.

    Uses _record with the existing verdict so the gate logic inside it does the
    overruling; only postings where a gate actually fires get a new row.
    """
    rows = conn.execute("""
        SELECT p.id, p.jd_text, s.verdict, s.score, s.resume_variant
        FROM postings p
        JOIN scores s ON s.id = (SELECT MAX(id) FROM scores WHERE posting_id = p.id)
        WHERE p.closed_at IS NULL AND p.excluded_reason IS NULL
          AND p.jd_text IS NOT NULL AND p.jd_text != ''
          AND s.kill_reason IS NULL AND s.verdict IN ('apply_now', 'judgment')
    """).fetchall()
    n = 0
    for r in rows:
        fired = gates.deterministic(r["jd_text"])
        if not any(g in fired for g in ("no_sponsorship", "clearance",
                                        "itar_us_person", "citizenship",
                                        "phd_required")):
            continue
        score._record(conn, r["id"], r["verdict"], r["score"],
                      variant=r["resume_variant"],
                      rationale="Retroactive gate sweep.",
                      jd_present=True, model="gates:sweep")
        n += 1
    if n:
        db.record_event(conn, "gates_sweep_run", killed=n,
                        considered=len(rows))
    return n
