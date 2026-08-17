"""Score consistency: the same role must not carry two different scores.

The forcing case: Databricks' Associate Product Manager New Grad appeared on
two boards (greenhouse and an aggregate) with cosmetically different titles —
"Associate Product Manager, New Grad (2027 Start)" vs "Associate Product
Manager New Grad" — and was scored independently at 7 and 10. Both sat on the
operator's board at once.

Detection is free (SQL + normalization) and runs every poll. Divergent groups
are reconciled by a Fable batch that sees every member's JD and rationale
side by side and issues one unified judgment, written through _record so the
calibration caps and artifact gates still bind.
"""
import re

from scout import db
from scout.judge import calibration, profile, runner, score

RECONCILE_MODEL = "claude-fable-5"
SPREAD_THRESHOLD = 2
MAX_GROUPS_PER_RUN = 12

SCHEMA = {
    "type": "object",
    "required": ["groups"],
    "properties": {
        "groups": {"type": "array", "items": {
            "type": "object",
            "required": ["posting_ids", "score", "verdict", "rationale"],
            "properties": {
                "posting_ids": {"type": "array", "items": {"type": "integer"}},
                "score": {"type": "integer", "minimum": 0, "maximum": 10,
                          "nullable": True},
                "verdict": {"type": "string",
                            "enum": ["apply_now", "judgment", "skip"]},
                "rationale": {"type": "string"},
                "kill_reason": {"type": "string", "nullable": True},
                "kill_evidence": {"type": "string", "nullable": True},
                "experience_floor": {"type": "string", "nullable": True},
                "experience_kind": {"type": "string", "nullable": True},
                "cohort_target": {"type": "string", "nullable": True},
                "cohort_evidence": {"type": "string", "nullable": True},
                "floor_evidence": {"type": "string", "nullable": True},
                "domain_gap": {"type": "string", "nullable": True},
            },
        }},
    },
}

_PARENS = re.compile(r"\([^)]*\)")
_PUNCT = re.compile(r"[^a-z0-9 ]+")
_WS = re.compile(r"\s+")


def norm_title(title: str) -> str:
    """Cosmetic-variation collapse: parentheticals, punctuation, spacing.

    Meaningful words stay — "new grad" and "senior" both survive — because
    the goal is catching the same req posted twice, not clustering roles.
    """
    t = _PARENS.sub(" ", (title or "").lower())
    t = _PUNCT.sub(" ", t)
    return _WS.sub(" ", t).strip()


def find_divergent(conn) -> list[list[dict]]:
    """Groups of open postings at one company whose normalized titles match
    but whose latest numeric scores spread >= SPREAD_THRESHOLD."""
    rows = conn.execute("""
        SELECT p.id, p.title, p.jd_text, p.company_id, co.name AS company,
               s.score, s.verdict, s.rationale
        FROM postings p
        JOIN companies co ON co.id = p.company_id
        JOIN scores s ON s.id = (SELECT MAX(id) FROM scores
                                 WHERE posting_id = p.id)
        WHERE p.closed_at IS NULL AND p.excluded_reason IS NULL
          AND (p.posted_at IS NULL OR p.posted_at >= datetime('now','-30 days'))
          AND s.score IS NOT NULL AND s.kill_reason IS NULL
          AND s.verdict IN ('apply_now', 'judgment', 'skip')""").fetchall()
    buckets: dict[tuple, list] = {}
    for r in rows:
        key = norm_title(r["title"])
        if not key:
            # punctuation-only or empty titles are not one role: 14 blank
            # NVIDIA titles once bucketed into a single fake "group"
            continue
        buckets.setdefault((r["company_id"], key), []).append(dict(r))
    out = []
    for members in buckets.values():
        scores = [m["score"] for m in members]
        if len(members) >= 2 and max(scores) - min(scores) >= SPREAD_THRESHOLD:
            out.append(members)
    return out


def jd_similarity(a: str, b: str) -> float:
    """Token-set Jaccard over normalized words. Two board captures of one
    req score high even when boilerplate differs; genuinely different roles
    do not."""
    wa = set(_PUNCT.sub(" ", (a or "").lower()).split())
    wb = set(_PUNCT.sub(" ", (b or "").lower()).split())
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


SAME_REQ_SIMILARITY = 0.7


def _mirror_group(conn, members: list[dict]) -> int:
    """Deterministic unification for a duplicate req: copy the best member's
    already-verified judgment onto the others. No model call; the donor row
    cleared verification and the caps once, and re-verifying per member is
    exactly what split the group (one board's capture omitted the cohort
    line and its twin re-capped at 7 against a verified 10)."""
    donor = max(members,
                key=lambda m: (("fable" in (_model_of(conn, m["id"]) or "")),
                               m["score"]))
    donor_row = conn.execute(
        "SELECT * FROM scores WHERE id=(SELECT MAX(id) FROM scores WHERE "
        "posting_id=?)", (donor["id"],)).fetchone()
    written = 0
    for m in members:
        if m["id"] == donor["id"] or m["score"] == donor["score"]:
            continue
        score._record(conn, m["id"], donor_row["verdict"], donor_row["score"],
                      variant=donor_row["resume_variant"],
                      rationale=(f"Duplicate of posting {donor['id']} "
                                 f"(same req on another board): "
                                 + (donor_row["rationale"] or ""))[:600],
                      jd_present=bool(m["jd_text"]),
                      model=f"{RECONCILE_MODEL}:consistency-mirror",
                      mirror_of=donor_row["id"])
        written += 1
    return written


def _model_of(conn, pid: int) -> str:
    r = conn.execute("SELECT model FROM scores WHERE id=(SELECT MAX(id) "
                     "FROM scores WHERE posting_id=?)", (pid,)).fetchone()
    return (r["model"] or "") if r else ""


def run(conn, max_groups: int = MAX_GROUPS_PER_RUN) -> int:
    """Reconcile divergent groups in one Fable call. Returns rows written."""
    all_groups = find_divergent(conn)
    groups = all_groups[:max_groups]
    if len(all_groups) > max_groups:
        # no silent caps: deferred groups are next poll's work, on the record
        db.record_event(conn, "consistency_deferred",
                        deferred=len(all_groups) - max_groups)
    if not groups:
        return 0
    # Duplicate reqs (near-identical JDs) unify deterministically; only
    # groups whose JDs genuinely differ need a Fable judgment.
    mirrored = 0
    modeled = []
    for g in groups:
        best = max(g, key=lambda m: m["score"])
        if all(jd_similarity(m["jd_text"], best["jd_text"])
               >= SAME_REQ_SIMILARITY for m in g if m["id"] != best["id"]):
            mirrored += _mirror_group(conn, g)
        else:
            modeled.append(g)
    groups = modeled
    if not groups:
        db.record_event(conn, "consistency_reconciled", groups=0,
                        rows=mirrored, mirrored=mirrored)
        return mirrored
    context = {"groups": [[{
        "posting_id": m["id"], "company": m["company"], "title": m["title"],
        "current_score": m["score"], "current_verdict": m["verdict"],
        "current_rationale": (m["rationale"] or "")[:300],
        "jd_text": score.jd_for_prompt(m["jd_text"] or ""),
    } for m in g] for g in groups]}
    doctrine = {"profile": profile.load(),
                "experience_model": calibration.experience_model()}
    out, telemetry = runner.call("consistency", context, SCHEMA,
                                 doctrine=doctrine, model=RECONCILE_MODEL)
    db.record_event(conn, "judge_call", **telemetry)
    if out is None:
        return 0
    valid_ids = {m["id"] for g in groups for m in g}
    written = 0
    for g in out.get("groups", []):
        for pid in g.get("posting_ids", []):
            if pid not in valid_ids:
                continue
            jd = conn.execute("SELECT jd_text FROM postings WHERE id=?",
                              (pid,)).fetchone()
            # calibration_fields is ALWAYS passed: _record only applies the
            # caps when fields are present, and an omitted dict once let a
            # reconcile verdict bypass calibration entirely. Empty extraction
            # degrades to the conservative unverified cap, as everywhere.
            score._record(conn, pid, g["verdict"], g.get("score"),
                          kill_reason=g.get("kill_reason"),
                          kill_evidence=g.get("kill_evidence"),
                          rationale=(g.get("rationale") or "")[:600],
                          jd_present=bool(jd and jd["jd_text"]),
                          model=f"{RECONCILE_MODEL}:consistency",
                          calibration_fields={k: g.get(k) for k in (
                              "experience_floor", "experience_kind",
                              "cohort_target", "domain_gap",
                              "cohort_evidence", "floor_evidence")})
            written += 1
    written += mirrored
    if written:
        db.record_event(conn, "consistency_reconciled", groups=len(groups),
                        rows=written, mirrored=mirrored)
        # the artifact this sweep exists to produce is CONVERGENCE; writing
        # rows is not it. Re-detect the touched groups and put any survivor
        # on the record instead of trusting that the writes worked.
        touched = {(m["company_id"], norm_title(m["title"]))
                   for g in groups for m in g}
        still = [g for g in find_divergent(conn)
                 if (g[0]["company_id"], norm_title(g[0]["title"])) in touched]
        for g in still:
            db.record_event(conn, "consistency_unresolved",
                            posting_ids=[m["id"] for m in g],
                            scores=[m["score"] for m in g],
                            company=g[0]["company"])
    return written
