"""Stage-flow invariants: the pipeline verifies its own artifacts moved.

The August outage ran for a week — OAuth expired, the stale CLI failed with
empty output, 306 judge calls burned in 24 hours, JD fetching starved to zero
eligibility, and the doctor exited fatal into the void. Every one of those was
visible in a counter nobody was watching in code.

This module is those counters, in code, evaluated at the end of every poll:

  I1 jd_fetch_starved   fetch-eligible postings exist, none were fetched
  I2 scoring_starved    scoreable postings exist, none were scored, no pause
  I3 judge_degraded     N consecutive judge failures — trips a breaker that
                        pauses scoring and names the last error
  I4 backlog_rising     the pending queue grew across the last 3 polls
  I5 coverage_stalled   in-scope postings >48h old without any full score
                        grew over ~24h — the tail is starving even though
                        polls are scoring

Violations are recorded as events, pushed to the phone (deduped), surfaced in
the digest System section, and fail `scout doctor` as FATAL for 24 hours.
"""
import json

from scout import db

JUDGE_BREAKER_THRESHOLD = 5
JUDGE_BREAKER_PAUSE_MIN = 60
VIOLATION_FATAL_HOURS = 24

FETCHABLE_SQL = """
SELECT COUNT(*) c FROM postings p
LEFT JOIN companies co ON co.id = p.company_id
WHERE p.closed_at IS NULL AND p.excluded_reason IS NULL
  AND (p.jd_text IS NULL OR p.jd_text = '')
  AND (p.posted_at IS NULL OR p.posted_at >= datetime('now','-30 days'))
  AND p.jd_fetch_attempts < 3
"""


# In scope, older than 48h, and still without any numeric/kill/park verdict:
# these are the postings a round-robin queue can starve indefinitely while
# every poll happily scores fresher arrivals. Growth over ~a day pages.
AGED_UNSCORED_SQL = """
SELECT COUNT(*) c FROM postings p
LEFT JOIN companies co ON co.id = p.company_id
WHERE p.closed_at IS NULL AND p.excluded_reason IS NULL
  AND (p.posted_at IS NULL OR p.posted_at >= datetime('now','-30 days'))
  AND p.first_seen < datetime('now','-48 hours')
  AND NOT EXISTS (
    SELECT 1 FROM scores s
    WHERE s.id = (SELECT MAX(id) FROM scores WHERE posting_id = p.id)
      AND s.verdict != 'unscored')
"""


def _consecutive_judge_failures(conn) -> tuple[int, str]:
    """Longest current failure streak, tracked PER PROMPT.

    A single global streak once let 72 straight score failures hide behind
    interleaved successes of another prompt: any success reset the count.
    Each prompt path (score, enrich, verify7...) fails independently, so each keeps its
    own streak; the worst one trips the breaker and is named.
    """
    rows = conn.execute(
        "SELECT payload_json FROM events WHERE kind='judge_call' "
        "ORDER BY id DESC LIMIT ?", (JUDGE_BREAKER_THRESHOLD * 12,)).fetchall()
    streaks: dict[str, int] = {}
    errors: dict[str, str] = {}
    closed: set[str] = set()
    for r in rows:
        p = json.loads(r["payload_json"] or "{}")
        name = str(p.get("prompt_name") or "unknown")
        if name in closed:
            continue
        if p.get("ok"):
            closed.add(name)
            continue
        streaks[name] = streaks.get(name, 0) + 1
        errors.setdefault(name, str(p.get("error") or "no error text"))
    if not streaks:
        return 0, ""
    worst = max(streaks, key=streaks.get)
    return streaks[worst], f"[{worst}] {errors[worst]}"


def check(conn, jds_fetched: int, scored: int, quota_blocked: bool) -> list[dict]:
    """Evaluate invariants. Pure read except the judge breaker's pause."""
    from scout.judge.score import backlog_stats
    violations = []

    fetchable = conn.execute(FETCHABLE_SQL).fetchone()["c"]
    if fetchable > 0 and jds_fetched == 0:
        violations.append({
            "invariant": "jd_fetch_starved",
            "detail": f"{fetchable} postings await a JD fetch attempt and this "
                      f"poll fetched 0"})

    pending = backlog_stats(conn)["pending"]
    if pending > 0 and scored == 0 and not quota_blocked:
        violations.append({
            "invariant": "scoring_starved",
            "detail": f"{pending} postings are scoreable and this poll "
                      f"scored 0 with no quota pause"})

    streak, last_err = _consecutive_judge_failures(conn)
    if streak >= JUDGE_BREAKER_THRESHOLD:
        violations.append({
            "invariant": "judge_degraded",
            "detail": f"{streak} consecutive judge failures; last error: "
                      f"{last_err[:160]}"})
        from scout.judge import quota
        if not quota.blocked_until(conn):
            quota.record_limit(conn, f"judge breaker: {last_err[:120]}",
                               minutes=JUDGE_BREAKER_PAUSE_MIN)

    aged = conn.execute(AGED_UNSCORED_SQL).fetchone()["c"]
    day_ago = [json.loads(r["payload_json"] or "{}").get("aged")
               for r in conn.execute(
                   "SELECT payload_json FROM events WHERE kind='poll_health' "
                   "AND ts <= datetime('now','-20 hours') "
                   "ORDER BY id DESC LIMIT 1")]
    prior = day_ago[0] if day_ago and day_ago[0] is not None else None
    if prior is not None and aged > prior and aged > 50 and not quota_blocked:
        violations.append({
            "invariant": "coverage_stalled",
            "detail": f"{aged} in-scope postings >48h old have no full score "
                      f"(was {prior} a day ago): the tail is starving"})

    trend = [json.loads(r["payload_json"] or "{}").get("backlog")
             for r in conn.execute(
                 "SELECT payload_json FROM events WHERE kind='poll_health' "
                 "ORDER BY id DESC LIMIT 3")]
    trend = [t for t in trend if t is not None]
    if len(trend) == 3 and pending > trend[0] > trend[1] > trend[2]:
        violations.append({
            "invariant": "backlog_rising",
            "detail": f"pending grew across 4 polls: "
                      f"{trend[2]} -> {trend[1]} -> {trend[0]} -> {pending}"})

    db.record_event(conn, "poll_health", backlog=pending, fetchable=fetchable,
                    aged=aged, jds_fetched=jds_fetched, scored=scored,
                    violations=[v["invariant"] for v in violations])
    return violations


def check_and_alert(conn, jds_fetched: int, scored: int,
                    quota_blocked: bool) -> list[dict]:
    from scout.notify import ntfy
    violations = check(conn, jds_fetched, scored, quota_blocked)
    for v in violations:
        db.record_event(conn, "pipeline_invariant_violated", **v)
        ntfy.push("scout pipeline FAULT",
                  f"{v['invariant']}: {v['detail']}",
                  conn=conn, dedupe_key=f"invariant-{v['invariant']}")
    return violations


def doctor_check(conn) -> tuple[bool, str]:
    """FATAL when any invariant violated in the last VIOLATION_FATAL_HOURS."""
    rows = conn.execute(
        "SELECT payload_json FROM events WHERE kind='pipeline_invariant_violated' "
        "AND ts >= datetime('now', ?) ORDER BY id DESC LIMIT 6",
        (f"-{VIOLATION_FATAL_HOURS} hours",)).fetchall()
    if not rows:
        return True, "no pipeline invariant violations in 24h"
    names = sorted({json.loads(r["payload_json"] or "{}").get("invariant", "?")
                    for r in rows})
    return False, f"pipeline invariants violated in last 24h: {', '.join(names)}"
