"""Score pending postings against the candidate profile."""
import json

from scout import db, prefilter
from scout.judge import calibration as _calib
from scout.judge import profile, runner, schemas

# Pending = never scored, OR last scored without a JD that has since arrived
# (a JD-less score is capped at 7 by the prompt, so it must be revisited).
PENDING_SQL = """
SELECT p.*, c.name AS company_name_c, c.tier, c.category, c.channel,
       c.sponsorship, c.thesis, c.curated
FROM postings p
LEFT JOIN companies c ON p.company_id = c.id
WHERE p.closed_at IS NULL
  AND p.excluded_reason IS NULL
  -- Stage ordering: a posting is not scoreable until a JD exists, a fetch has
  -- been ATTEMPTED, or its ATS carries JDs inline (absence there is real).
  -- Scoring ahead of fetching is how title-only 7s and the Amazon 9 happened.
  AND (
    (p.jd_text IS NOT NULL AND p.jd_text != '')
    OR p.jd_fetch_attempts > 0
    OR EXISTS (SELECT 1 FROM boards b WHERE b.id = p.board_id
               AND b.ats IN ('greenhouse','lever','ashby','jibe'))
  )
  -- Age window: a stale advert is rarely still live and never worth paying to
  -- score. Judged on when the posting went up, not when scout noticed it. An
  -- unknown date is treated as fresh, so a missing field never drops a role.
  AND (p.posted_at IS NULL OR p.posted_at >= :max_age)
  AND (
    -- never scored
    NOT EXISTS (SELECT 1 FROM scores s WHERE s.posting_id = p.id)
    -- Judged blind, and the JD has since arrived. EVERY blind verdict is
    -- provisional, including skip and killed: the judge saw a title, a company
    -- and a location, which is not enough to skip on and not enough to kill on.
    -- Excluding skip/killed here left 121 curated Tier 1/2 postings decided
    -- permanently on no evidence. Cheap skips (prefilter, triage) are excluded
    -- by kill_reason IS NULL; those have their own tier-promotion re-queue.
    OR (
      p.jd_text IS NOT NULL AND p.jd_text != ''
      AND (SELECT s.jd_present FROM scores s WHERE s.posting_id = p.id
           ORDER BY s.id DESC LIMIT 1) = 0
      AND (SELECT s.kill_reason FROM scores s WHERE s.posting_id = p.id
           ORDER BY s.id DESC LIMIT 1) IS NULL
      AND (SELECT s.verdict FROM scores s WHERE s.posting_id = p.id
           ORDER BY s.id DESC LIMIT 1) != 'unscored'
    )
    -- a transient judge failure must not be terminal: retry after a cool-off,
    -- bounded by the number of prior failures
    OR (
      (SELECT s.verdict FROM scores s WHERE s.posting_id = p.id
       ORDER BY s.id DESC LIMIT 1) = 'unscored'
      AND (SELECT s.scored_at FROM scores s WHERE s.posting_id = p.id
           ORDER BY s.id DESC LIMIT 1) < :retry_before
      AND (SELECT COUNT(*) FROM scores s WHERE s.posting_id = p.id
           AND s.verdict = 'unscored') < 4
    )
    -- a posting parked for an unresolvable JD returns the moment a JD exists
    -- (feed update, reopened board, manual paste): title-only was the problem,
    -- so the arrival of text is exactly the re-entry condition
    OR (
      p.jd_text IS NOT NULL AND p.jd_text != ''
      AND (SELECT s.kill_reason FROM scores s WHERE s.posting_id = p.id
           ORDER BY s.id DESC LIMIT 1) = 'jd_unavailable'
    )
    -- a title-family route taken while uncurated must be revisited once the
    -- company is curated: routing is universe admission, not a fit verdict
    OR (
      c.curated = 1
      AND (SELECT s.kill_reason FROM scores s WHERE s.posting_id = p.id
           ORDER BY s.id DESC LIMIT 1) LIKE 'prefilter:%'
      AND (SELECT s.scored_at FROM scores s WHERE s.posting_id = p.id
           ORDER BY s.id DESC LIMIT 1) < c.updated_at
    )
  )
ORDER BY
  -- New arrivals always outrank the backlog.
  CASE WHEN p.first_seen >= :recent THEN 0 ELSE 1 END,
  -- Then round-robin by company. Five orgs are 44% of the queue and 158
  -- companies have 10 or fewer postings waiting; ordered by tier alone, a
  -- 300-posting semiconductor board sits in front of the 8 postings at a
  -- 60-person lab that is a live cold-outreach target. Taking one from each
  -- company per pass drains the small targets immediately and the large ones
  -- steadily, without dropping anybody.
  ROW_NUMBER() OVER (
    PARTITION BY p.company_id
    ORDER BY CASE c.tier WHEN '1' THEN 0 WHEN '2' THEN 1 WHEN 'watch' THEN 2
             ELSE 3 END, p.first_seen DESC, p.id),
  CASE c.tier WHEN '1' THEN 0 WHEN '2' THEN 1 WHEN 'watch' THEN 2
       ELSE 3 END,
  p.first_seen DESC
"""


def _ago(hours) -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(hours=hours)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")


def _recent_cutoff() -> str:
    return _ago(48)


# Postings advertised longer ago than this are not scored. Override with
# SCOUT_MAX_POSTING_AGE_DAYS in ~/.scout/env.
MAX_POSTING_AGE_DAYS = 30


def _max_age_cutoff() -> str:
    return _ago(age_window_days() * 24)


def pending(conn, limit=None):
    """Postings awaiting a first or refreshed score, freshest-first."""
    rows = conn.execute(PENDING_SQL, {"recent": _recent_cutoff(),
                                      "retry_before": _ago(6),
                                      "max_age": _max_age_cutoff()}).fetchall()
    return rows[:limit] if limit else rows


def age_window_days() -> int:
    from scout import config
    return int(config.get("SCOUT_MAX_POSTING_AGE_DAYS", 0) or MAX_POSTING_AGE_DAYS)


def mark_stale(conn) -> int:
    """Record never-scored postings that fall outside the age window, so they
    stop counting as backlog and are visibly skipped rather than invisible."""
    rows = conn.execute("""
        SELECT p.id FROM postings p
        WHERE p.closed_at IS NULL AND p.posted_at IS NOT NULL
          AND p.posted_at < ?
          AND NOT EXISTS (SELECT 1 FROM scores s WHERE s.posting_id = p.id)""",
        (_max_age_cutoff(),)).fetchall()
    for r in rows:
        _record(conn, r["id"], "skip", kill_reason="stale_posting")
    if rows:
        db.record_event(conn, "stale_postings_marked", count=len(rows),
                        older_than_days=age_window_days())
    return len(rows)


def backlog_stats(conn) -> dict:
    rows = pending(conn)
    oldest = min((r["first_seen"] for r in rows), default=None)
    stale = conn.execute("""
        SELECT COUNT(*) c FROM postings p
        WHERE p.closed_at IS NULL AND p.posted_at IS NOT NULL AND p.posted_at < ?
          AND NOT EXISTS (SELECT 1 FROM scores s WHERE s.posting_id = p.id)""",
        (_max_age_cutoff(),)).fetchone()["c"]
    return {"pending": len(rows), "oldest": oldest, "stale_skipped": stale}


def clean_date(value):
    """Accept only YYYY-MM-DD. A malformed model date must never reach a
    consumer that parses it, because red_items feeds both alert channels."""
    from datetime import date
    if not value or not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


# A score derived from title, company and location alone cannot see the
# requirements that decide the answer. A live NVIDIA posting scored 8/10 blind;
# its real JD asked for 12+ years and a Masters or PhD, both kills. The judge's
# own rationale said "capped at 7" and returned 8 anyway, because the cap was
# only ever requested in a prompt. It is enforced here instead.
NO_JD_MAX_SCORE = 7


def _record(conn, posting_id, verdict, score_val=None, kill_reason=None,
            variant=None, rationale=None, bullets=None, deadline=None,
            jd_present=False, model=None, calibration_fields=None,
            kill_evidence=None, mirror_of=None):
    from scout.judge import calibration as calib
    from scout.judge import gates as _gates

    gate_evidence = {}
    # A mirror is a provenance copy of a score row that already cleared
    # verification and the caps against the same req's text (a duplicate
    # posting on another board). Claims are not re-verified — the donor's
    # stood — but Tier A gates still run on THIS member's own JD below:
    # a duplicate whose capture carries a kill clause must still die.
    if mirror_of is not None:
        db.record_event(conn, "score_mirrored", posting_id=posting_id,
                        donor_score_id=mirror_of)
    is_cheap_pre = kill_reason is not None and str(kill_reason).startswith(
        ("prefilter:", "stale", "jd_unavailable"))
    if not is_cheap_pre:
        jd_row = conn.execute("SELECT jd_text, title FROM postings WHERE id=?",
                              (posting_id,)).fetchone()
        jd_full = (jd_row["jd_text"] or "") if jd_row else ""
        # The title is employer-authored artifact text: "(2027 Start)" in a
        # title is as real as the same words in the body, and one board's JD
        # capture omitting them capped a legitimate 10 at 7 forever.
        evidence_corpus = (((jd_row["title"] or "") + "\n") if jd_row
                           else "") + jd_full
        # A stored JD only counts when it grades 'full': the Amazon incident
        # stored 19KB of page scripts, jd_present flipped true, and the no-JD
        # clamp never applied to a 9/10 scored off soup.
        from scout.judge import quality as _quality
        if jd_full and not _quality.is_usable(jd_full):
            db.record_event(conn, "jd_quality_rejected", posting_id=posting_id,
                            grade=_quality.grade(jd_full), chars=len(jd_full))
            jd_present = False
        if jd_full:
            # Tier A: deterministic patterns over the FULL JD. Which ones
            # KILL (versus merely flag) derives from the candidate pack's
            # declared constraints; the original hard-coded set assumed an
            # F-1 new-grad and was simply wrong for anyone else.
            from scout import candidate as _cand
            active = _gates.active_gates(_cand.load().constraints)
            detected = _gates.deterministic(jd_full)
            gate_evidence = {g: ev for g, ev in detected.items()
                             if g in active}
            if set(detected) - active:
                gate_evidence["_flags"] = {g: ev for g, ev in detected.items()
                                           if g not in active}
            for gate in sorted(set(detected) & active):
                if verdict != "killed":
                    db.record_event(conn, "gate_overruled_model",
                                    posting_id=posting_id, gate=gate,
                                    model_verdict=verdict,
                                    model_score=score_val,
                                    evidence=detected[gate][:200])
                    verdict, kill_reason, score_val = "killed", gate, None
                    break
            # a model kill on a gate this candidate does not have is not a
            # kill at all, however well quoted
            if verdict == "killed" and kill_reason in _gates.KILL_TOKENS \
                    and kill_reason not in active:
                db.record_event(conn, "gate_not_applicable",
                                posting_id=posting_id, claimed=kill_reason)
                verdict, kill_reason = "skip", None
            # Tier B: extraction claims count only with a verifiable quote.
            if calibration_fields and mirror_of is None:
                verified, rejected = _gates.verify_claims(calibration_fields,
                                                          evidence_corpus)
                for claim in rejected:
                    db.record_event(conn, "gate_quote_unverified",
                                    posting_id=posting_id, claim=claim)
                calibration_fields = verified
        # Tier B for kills: a model-asserted kill stands only with a fired
        # gate or a verbatim reason-bearing quote. NVIDIA's graduate program
        # was recorded killed/no_sponsorship off a JD with no sponsorship
        # language at all; unproven kills degrade to an honest scored skip.
        if verdict == "killed" and mirror_of is None \
                and not _gates.verify_kill(
                kill_reason, kill_evidence, evidence_corpus, gate_evidence):
            db.record_event(conn, "kill_unverified", posting_id=posting_id,
                            claimed=kill_reason,
                            evidence=str(kill_evidence or "")[:200])
            verdict, kill_reason = "skip", None

    if variant is not None:
        from scout import candidate as _cand2
        known = _cand2.load().variant_ids()
        if known and variant not in known:
            db.record_event(conn, "variant_unknown", posting_id=posting_id,
                            got=str(variant)[:40])
            variant = None
    raw_deadline, deadline = deadline, clean_date(deadline)
    if raw_deadline and not deadline:
        db.record_event(conn, "score_deadline_unparseable", posting_id=posting_id,
                        value=str(raw_deadline)[:60])
    cap_applied = None
    is_cheap = kill_reason is not None and verdict in ("skip",) \
        and str(kill_reason).startswith(("prefilter:", "stale"))
    if verdict != "killed" and not is_cheap and score_val is not None \
            and mirror_of is None:
        # Experience-aware caps, enforced here because a cap that lives only in
        # a prompt is a suggestion (the blind-score incident proved it).
        if calibration_fields is not None:
            cap, rules = calib.compute_cap(calibration_fields)
            if score_val > cap:
                db.record_event(conn, "score_clamped_calibration",
                                posting_id=posting_id, model_score=score_val,
                                clamped_to=cap, rules=rules)
                score_val = cap
            cap_applied = cap
        if not jd_present and score_val > NO_JD_MAX_SCORE:
            db.record_event(conn, "score_clamped_no_jd", posting_id=posting_id,
                            model_score=score_val, clamped_to=NO_JD_MAX_SCORE)
            score_val = NO_JD_MAX_SCORE
            cap_applied = min(cap_applied or 10, NO_JD_MAX_SCORE)
    cf = calibration_fields or {}
    with conn:
        conn.execute(
            "INSERT INTO scores (posting_id, score, verdict, kill_reason, "
            "resume_variant, rationale, lead_bullets, deadline_date, prompt_version, "
            "model, scored_at, jd_present, experience_floor, experience_kind, "
            "cohort_target, domain_gap, cap_applied, gates_json) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (posting_id, score_val, verdict, kill_reason, variant, rationale,
             json.dumps(bullets or []), deadline, runner.prompt_version(),
             model, db.now(), 1 if jd_present else 0,
             cf.get("experience_floor"), cf.get("experience_kind"),
             cf.get("cohort_target"), cf.get("domain_gap"), cap_applied,
             json.dumps(gate_evidence) if gate_evidence else None))


JD_HEAD = 5500
JD_TAIL = 1500


def jd_for_prompt(jd: str) -> str:
    """Head plus tail: sponsorship, export-control and clearance clauses live in
    end-of-JD boilerplate, so head-only truncation hides the kill evidence."""
    if not jd:
        return "(JD not yet fetched)"
    if len(jd) <= JD_HEAD + JD_TAIL:
        return jd
    return (jd[:JD_HEAD] + "\n\n[... middle omitted ...]\n\n" + jd[-JD_TAIL:])


def kill_excerpts(jd: str, hints: list[str], per_hint=4) -> dict:
    """Every verbatim window around each kill-hint match, so the judge can
    confirm a kill from evidence even when the clause fell outside the
    truncation. One match is not enough: the first hit is usually generic
    export-control boilerplate while the real restriction sits further down."""
    out = {}
    for name in hints:
        rx = prefilter.KILL_HINTS[name]
        windows, last_end = [], -1
        for m in rx.finditer(jd or ""):
            start, end = max(0, m.start() - 220), min(len(jd), m.end() + 220)
            if start <= last_end:      # overlaps the previous window
                continue
            windows.append(jd[start:end].replace("\n", " "))
            last_end = end
            if len(windows) >= per_hint:
                break
        if windows:
            out[name] = windows
    return out


def calibration_note(conn, limit=12) -> str:
    """Recent dismissal reasons, so the judge stops resurfacing rejected shapes."""
    rows = conn.execute(
        "SELECT payload_json FROM events WHERE kind='action_dismissed' "
        "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    reasons = []
    for r in rows:
        reason = (json.loads(r["payload_json"] or "{}").get("reason") or "").strip()
        if reason and reason not in reasons:
            reasons.append(reason)
    if not reasons:
        return ""
    return ("The user recently dismissed postings for these reasons; weigh them: "
            + "; ".join(reasons))


def build_context(row) -> dict:
    """Prompt context for one posting. Pure: safe to call from a worker."""
    jd = row["jd_text"] or ""
    hints = prefilter.kill_hints(jd)
    raw = json.loads(row["raw_json"]) if row["raw_json"] else {}
    return {
        "posting": {
            "title": row["title"], "location": row["location"], "url": row["url"],
            "jd_text": jd_for_prompt(jd),
        },
        # Company priors (tier, channel, the operator thesis) inflate scores
        # when the scorer can see them; blind by default per calibration. The
        # sponsorship posture stays: it is a structural fact, not enthusiasm.
        "company": (
            {"name": row["company_name_c"] or row["title"],
             "sponsorship": row["sponsorship"]}
            if _calib.company_blind() else
            {"name": row["company_name_c"] or row["title"], "tier": row["tier"],
             "category": row["category"], "channel": row["channel"],
             "sponsorship": row["sponsorship"], "thesis": row["thesis"]}),
        "kill_hints_from_regex": hints,
        "kill_relevant_excerpts": kill_excerpts(jd, hints),
        "jd_present": bool(jd),
        "jd_truncated": len(jd) > JD_HEAD + JD_TAIL,
        "jd_chars_shown_of_total": [min(len(jd), JD_HEAD + JD_TAIL), len(jd)],
        "aggregate_metadata": {k: raw.get(k) for k in ("sponsorship", "category")
                               if k in raw},
    }


_DOCTRINE_CACHE = {}


def judge_only(row: dict):
    """Run the judge for one posting. No database access: worker-thread safe."""
    doctrine = {"profile": profile.load(),
                "experience_model": _calib.experience_model(),
                "calibration_note": _DOCTRINE_CACHE.get("calibration", "")}
    return runner.call("score", build_context(row), schemas.SCORE,
                       doctrine=doctrine)


def persist_score(conn, row, result) -> None:
    """Write one judge result. Main thread only."""
    out, telemetry = result if result else (None, {"prompt_name": "score",
                                                   "ok": False})
    db.record_event(conn, "judge_call", **telemetry)
    jd_present = bool(row["jd_text"])
    if out is None:
        _record(conn, row["id"], "unscored", jd_present=jd_present)
        db.record_event(conn, "score_failed", posting_id=row["id"],
                        company_id=row["company_id"], title=row["title"])
        return
    _record(conn, row["id"], out["verdict"], out.get("score"),
            out.get("kill_reason"), out.get("resume_variant"),
            out.get("rationale"), out.get("lead_bullets"),
            out.get("deadline_date"), jd_present=jd_present,
            model=telemetry.get("model"),
            kill_evidence=out.get("kill_evidence"),
            calibration_fields={k: out.get(k) for k in (
                "experience_floor", "experience_kind", "cohort_target",
                "domain_gap", "floor_evidence", "gap_evidence",
                "cohort_evidence")})
    db.record_event(conn, "score_added", posting_id=row["id"],
                    company_id=row["company_id"], title=row["title"],
                    score=out.get("score"), verdict=out["verdict"],
                    variant=out.get("resume_variant"), jd_present=jd_present)


def score_posting(conn, row) -> dict | None:
    jd = row["jd_text"] or ""
    hints = prefilter.kill_hints(jd)
    raw = json.loads(row["raw_json"]) if row["raw_json"] else {}
    context = {
        "posting": {
            "title": row["title"], "location": row["location"], "url": row["url"],
            "jd_text": jd_for_prompt(jd),
        },
        # Company priors (tier, channel, the operator thesis) inflate scores
        # when the scorer can see them; blind by default per calibration. The
        # sponsorship posture stays: it is a structural fact, not enthusiasm.
        "company": (
            {"name": row["company_name_c"] or row["title"],
             "sponsorship": row["sponsorship"]}
            if _calib.company_blind() else
            {"name": row["company_name_c"] or row["title"], "tier": row["tier"],
             "category": row["category"], "channel": row["channel"],
             "sponsorship": row["sponsorship"], "thesis": row["thesis"]}),
        "kill_hints_from_regex": hints,
        "kill_relevant_excerpts": kill_excerpts(jd, hints),
        "jd_present": bool(jd),
        "jd_truncated": len(jd) > JD_HEAD + JD_TAIL,
        "jd_chars_shown_of_total": [min(len(jd), JD_HEAD + JD_TAIL), len(jd)],
        "aggregate_metadata": {k: raw.get(k) for k in ("sponsorship", "category")
                               if k in raw},
    }
    doctrine = {"profile": profile.load(),
                "experience_model": _calib.experience_model(),
                "calibration_note": calibration_note(conn)}
    out = runner.run_prompt(conn, "score", context, schemas.SCORE,
                            doctrine=doctrine)
    if out is None:
        _record(conn, row["id"], "unscored", jd_present=bool(jd))
        db.record_event(conn, "score_failed", posting_id=row["id"],
                        company_id=row["company_id"], title=row["title"])
        return None
    _record(conn, row["id"], out["verdict"], out.get("score"),
            out.get("kill_reason"), out.get("resume_variant"),
            out.get("rationale"), out.get("lead_bullets"),
            out.get("deadline_date"), jd_present=bool(jd),
            model=runner.last_model(),
            calibration_fields={k: out.get(k) for k in (
                "experience_floor", "experience_kind", "cohort_target",
                "domain_gap", "floor_evidence", "gap_evidence",
                "cohort_evidence")})
    db.record_event(conn, "score_added", posting_id=row["id"],
                    company_id=row["company_id"], title=row["title"],
                    score=out.get("score"), verdict=out["verdict"],
                    variant=out.get("resume_variant"), jd_present=bool(jd))
    return out


def mark_baseline(conn) -> int:
    """One-time cost control for the initial backlog. Marks only postings that
    prefilter.route would skip anyway, so curated Tier 1/2/watch is NEVER
    title-gated (the founding-trauma rule) and stays pending to drain."""
    n = 0
    rows = pending(conn)
    for row in rows:
        company = None
        if row["company_id"]:
            company = conn.execute("SELECT * FROM companies WHERE id=?",
                                   (row["company_id"],)).fetchone()
        if prefilter.route(conn, row, company) == "skip":
            _record(conn, row["id"], "skip", kill_reason="prefilter:baseline_backlog")
            n += 1
    db.record_event(conn, "baseline_marked", skipped=n, kept=len(rows) - n)
    return n


def repair_baseline_overreach(conn) -> int:
    """Undo the pre-fix baseline pass, which title-gated curated Tier 1/2/watch
    postings into permanent 'skip'. Deletes those score rows so they re-enter
    the queue; leaves genuine prefilter skips alone."""
    rows = conn.execute("""
        SELECT s.id, s.posting_id FROM scores s
        JOIN postings p ON p.id = s.posting_id
        JOIN companies c ON c.id = p.company_id
        WHERE s.kill_reason = 'prefilter:baseline_backlog'
          AND c.curated = 1 AND c.tier IN ('1','2','watch')
          AND p.closed_at IS NULL""").fetchall()
    if not rows:
        return 0
    with conn:
        conn.executemany("DELETE FROM scores WHERE id=?",
                         [(r["id"],) for r in rows])
    db.record_event(conn, "baseline_repaired", restored=len(rows))
    return len(rows)


def spend_last_24h(conn) -> float:
    """Judge spend in the trailing 24h, from recorded call costs."""
    total = 0.0
    for r in conn.execute(
            "SELECT payload_json FROM events WHERE kind='judge_call' "
            "AND ts >= ?", (_ago(24),)):
        try:
            total += float(json.loads(r["payload_json"] or "{}").get("cost_usd") or 0)
        except (TypeError, ValueError):
            pass
    return total


WORKERS = 6


def score_new_budgeted(conn, limit=None, deadline=None, max_spend=None,
                       workers=None) -> int:
    """Score with a wall-clock deadline and bounded concurrency.

    Each judge call is an independent subprocess that spends most of its life
    waiting on the API, so running them one at a time wasted almost all of the
    available throughput. Writes stay on this thread: SQLite connections are
    not shared across threads.
    """
    import time as _time
    from concurrent.futures import ThreadPoolExecutor

    from scout.judge import quota
    blocked = quota.blocked_until(conn)
    if blocked:
        print(f"scoring paused: plan usage window reopens {blocked}")
        return 0

    workers = workers or WORKERS
    _DOCTRINE_CACHE["calibration"] = calibration_note(conn)
    rows = pending(conn)

    # Free prefilter skips first, on this thread: they cost nothing and must
    # not consume a worker or the paid-call budget.
    to_score = []
    for row in rows:
        company = None
        if row["company_id"]:
            company = conn.execute("SELECT * FROM companies WHERE id=?",
                                   (row["company_id"],)).fetchone()
        if prefilter.route(conn, row, company) == "skip":
            reason_row = conn.execute(
                "SELECT payload_json FROM events WHERE kind='prefilter_skip' "
                "AND posting_id=? ORDER BY id DESC", (row["id"],)).fetchone()
            reason = "unknown"
            if reason_row and reason_row["payload_json"]:
                reason = json.loads(reason_row["payload_json"]).get("reason", "unknown")
            _record(conn, row["id"], "skip", kill_reason=f"prefilter:{reason}")
            continue
        to_score.append(row)
        if limit and len(to_score) >= limit:
            break

    if not to_score:
        return 0

    n = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending_futures = {}
        queue = list(to_score)
        while queue or pending_futures:
            if deadline and _time.monotonic() >= deadline:
                for fut in pending_futures:
                    fut.cancel()
                db.record_event(conn, "score_budget_exhausted", scored=n,
                                remaining=len(queue) + len(pending_futures))
                break
            while queue and len(pending_futures) < workers:
                row = queue.pop(0)
                pending_futures[pool.submit(judge_only, dict(row))] = row
            if not pending_futures:
                continue
            from concurrent.futures import FIRST_COMPLETED, wait
            done, _ = wait(list(pending_futures), timeout=5,
                           return_when=FIRST_COMPLETED)
            hit_limit = None
            for fut in done:
                row = pending_futures.pop(fut)
                try:
                    out = fut.result()
                except quota.QuotaExceeded as e:
                    # The plan's window closed. Leave the posting pending and
                    # stop the run: retrying now just burns more calls.
                    hit_limit = str(e)
                    continue
                except Exception:  # noqa: BLE001 — a bad call is not fatal
                    out = None
                persist_score(conn, row, out)
                n += 1
            if hit_limit:
                until = quota.record_limit(conn, hit_limit)
                for fut in pending_futures:
                    fut.cancel()
                print(f"scoring paused: plan usage limit reached, resumes {until}")
                break
    return n


def score_new(conn, limit=None) -> int:
    """Score up to `limit` postings. Prefilter skips do not consume the budget."""
    rows = pending(conn)
    n = 0
    for row in rows:
        company = None
        if row["company_id"]:
            company = conn.execute("SELECT * FROM companies WHERE id=?",
                                   (row["company_id"],)).fetchone()
        if prefilter.route(conn, row, company) == "skip":
            reason_row = conn.execute(
                "SELECT payload_json FROM events WHERE kind='prefilter_skip' "
                "AND posting_id=? ORDER BY id DESC", (row["id"],)).fetchone()
            reason = "unknown"
            if reason_row and reason_row["payload_json"]:
                reason = json.loads(reason_row["payload_json"]).get("reason", "unknown")
            _record(conn, row["id"], "skip", kill_reason=f"prefilter:{reason}")
            continue
        score_posting(conn, row)
        n += 1
        if limit and n >= limit:
            break
    return n


def latest_scores(conn, verdicts=("apply_now", "judgment"), since_ts=None, limit=100):
    """Most recent score per posting, filtered to open postings."""
    sql = """
    SELECT s.*, p.title, p.url, p.location, p.first_seen, p.company_id,
           c.name AS company, c.tier, c.channel
    FROM scores s
    JOIN postings p ON p.id = s.posting_id
    LEFT JOIN companies c ON c.id = p.company_id
    WHERE s.id IN (SELECT MAX(id) FROM scores GROUP BY posting_id)
      AND p.closed_at IS NULL
    """
    args = []
    if verdicts:
        sql += f" AND s.verdict IN ({','.join('?' for _ in verdicts)})"
        args.extend(verdicts)
    if since_ts:
        sql += " AND s.scored_at >= ?"
        args.append(since_ts)
    sql += " ORDER BY COALESCE(s.score, 0) DESC, s.scored_at DESC LIMIT ?"
    args.append(limit)
    return conn.execute(sql, args).fetchall()
