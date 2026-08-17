"""scout CLI: the orchestrator launchd and humans both call."""
import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scout import config, db, ingest
from scout.judge import contact_brief, digest_compose, discover, enrich, profile, score
from scout.notify import email as email_mod
from scout.notify import macos, ntfy, render

def _universe_path() -> Path:
    """The pack's universe wins; the legacy seeds file remains a fallback."""
    from scout import candidate
    try:
        pack = candidate.load().universe_path
        if pack.exists():
            return pack
    except candidate.CandidateError:
        pass
    legacy = Path(__file__).parent.parent / "seeds" / "universe.json"
    if legacy.exists():
        return legacy
    raise SystemExit(
        "no universe: add universe.json to your candidate pack "
        "(candidate-example/universe.json is a working starter)")



IMPORT_DIR = Path(__file__).parent.parent / "seeds" / "import"
DIGEST_DIR = Path("~/.scout/digests").expanduser()
SIMPLIFY_URL = ("https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/"
                "dev/.github/scripts/listings.json")


ROTATE_BYTES = 5_000_000


def rotate_logs():
    """launchd appends forever; keep one previous generation and cap growth."""
    logs = Path("~/.scout/logs").expanduser()
    if not logs.exists():
        return
    for f in logs.glob("*.log"):
        try:
            if f.stat().st_size > ROTATE_BYTES:
                f.replace(f.with_suffix(".log.1"))
        except OSError:
            pass


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- helpers used by tests ----------

def orphan_count(conn) -> int:
    """One definition, shared by status, doctor and the digest."""
    return len(orphan_names(conn))


def orphan_names(conn) -> list[str]:
    """Tier 1/2 companies with no board AND no dated manual-watch entry.

    A company with a deadline in the applications ledger is a deliberate manual
    watch, not a blind spot: the absence of a board is a decision, and the date
    still reaches the calendar and the digest.
    """
    return [r["name"] for r in conn.execute("""
        SELECT name FROM companies c WHERE curated=1 AND status='active'
        AND tier IN ('1','2')
        AND NOT EXISTS (SELECT 1 FROM boards b WHERE b.company_id=c.id
                        AND b.enabled=1)
        AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.company_id=c.id
                        AND a.deadline IS NOT NULL
                        AND a.deadline >= date('now'))
        ORDER BY tier, name""")]


def status_text(conn) -> str:
    q = lambda sql: conn.execute(sql).fetchone()["c"]  # noqa: E731
    lines = [
        f"companies: {q('SELECT COUNT(*) c FROM companies')}"
        f" (curated {q('SELECT COUNT(*) c FROM companies WHERE curated=1')})",
        f"boards: {q('SELECT COUNT(*) c FROM boards WHERE enabled=1')}"
        f" (failing {q('SELECT COUNT(*) c FROM boards WHERE consecutive_failures>=3')})",
        f"open postings: {q('SELECT COUNT(*) c FROM postings WHERE closed_at IS NULL')}",
        f"scored: {q('SELECT COUNT(DISTINCT posting_id) c FROM scores')}",
        f"applications: {q('SELECT COUNT(*) c FROM applications')}",
        f"awaiting first score: {score.backlog_stats(conn)['pending']}",
        f"tier 1/2 without a working board: {orphan_count(conn)}",
        f"contacts: {q('SELECT COUNT(*) c FROM contacts')}",
        f"last poll: {db.get_meta(conn, 'last_poll_at') or 'never'}",
        f"last digest: {db.get_meta(conn, 'last_digest_at') or 'never'}",
        f"heartbeat: {db.get_meta(conn, 'heartbeat') or 'never'}",
    ]
    return "\n".join(lines)


def doctor_checks(conn) -> list[tuple[bool, str]]:
    checks = []
    checks.append((shutil.which("claude") is not None, "claude CLI on PATH"))
    checks.append((shutil.which("gh") is not None, "gh CLI on PATH (heartbeat gist)"))
    checks.append((bool(config.get("SCOUT_NTFY_TOPIC")),
                   "SCOUT_NTFY_TOPIC set (phone push)"))
    checks.append((bool(config.get("SCOUT_SMTP_USER")
                        and config.get("SCOUT_SMTP_APP_PASSWORD")),
                   "SMTP creds set (email digest); until then digest saves to "
                   "~/.scout/digests and banners"))
    last_poll = db.get_meta(conn, "last_poll_at")
    fresh = False
    if last_poll:
        age = datetime.now(timezone.utc) - datetime.strptime(
            last_poll, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        fresh = age < timedelta(hours=6)
    checks.append((fresh, f"poll ran in last 6h (last: {last_poll or 'never'})"))
    failing = conn.execute(
        "SELECT COUNT(*) c FROM boards WHERE consecutive_failures>=3 "
        "AND acknowledged_failure=0").fetchone()["c"]
    known = conn.execute(
        "SELECT COUNT(*) c FROM boards WHERE consecutive_failures>=3 "
        "AND acknowledged_failure=1").fetchone()["c"]
    checks.append((failing == 0, f"no unacknowledged failing boards "
                                 f"({failing} failing, {known} known-broken)"))

    pushed = db.get_meta(conn, "heartbeat_gist_pushed_at")
    push_fresh = False
    if pushed:
        push_fresh = (datetime.now(timezone.utc) - datetime.strptime(
            pushed, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            ) < timedelta(hours=12)
    checks.append((push_fresh, f"heartbeat gist pushed in last 12h "
                               f"(last: {pushed or 'never'}); the cloud safety net "
                               f"reads this"))
    gh_ok = False
    if shutil.which("gh"):
        gh_ok = subprocess.run(["gh", "auth", "status"], capture_output=True,
                               timeout=20).returncode == 0
    checks.append((gh_ok, "gh authenticated (heartbeat gist writes)"))

    last_digest = db.get_meta(conn, "last_digest_at")
    digest_fresh = False
    if last_digest:
        digest_fresh = (datetime.now(timezone.utc) - datetime.strptime(
            last_digest, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            ) < timedelta(hours=26)
    checks.append((digest_fresh, f"digest sent in last 26h "
                                 f"(last: {last_digest or 'never'})"))

    orphans = orphan_names(conn)
    checks.append((not orphans, f"every tier 1/2 company has a working board "
                                f"({len(orphans)} without: "
                                f"{', '.join(orphans[:8])}"
                                f"{'...' if len(orphans) > 8 else ''})"))
    contacts = conn.execute(
        "SELECT COUNT(*) c FROM contacts WHERE next_touch_due IS NOT NULL"
    ).fetchone()["c"]
    checks.append((contacts > 0, f"CRM has dated contacts ({contacts}); lane 1 "
                                 f"decay alerts need these"))
    from scout.sched import cloudnet
    checks.append((cloudnet.deployed_is_current(conn),
                   "cloud safety-net prompt matches cloudnet.py "
                   f"(deployed {db.get_meta(conn, 'cloudnet_deployed_at') or 'never'})"))
    from scout import backup
    latest = backup.latest()
    checks.append((latest is not None,
                   f"database backup exists ({latest.name if latest else 'none'})"))
    if sys.platform == "darwin":
        from scout.sched import launchd
        loaded = launchd.app_id() in launchd.status()
        checks.append((loaded, "launchd agents loaded"))
    else:
        checks.append((True, "non-macOS: schedule polls with cron "
                             "(see SETUP.md step 4)"))
    from scout import pipeline_health
    checks.append(pipeline_health.doctor_check(conn))
    return checks


def fresh_red_alerts(conn, since_ts=None) -> list[dict]:
    """RED items not yet pushed. Uses the SAME definition as the digest, and
    dedupes against alert_sent history so a standing RED pages once, not hourly."""
    facts = render.collect_facts(conn, since_ts or "1970-01-01T00:00:00Z")
    reds = render.red_items(facts)
    cutoff = (datetime.now(timezone.utc) - timedelta(days=3)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    already = {json.loads(r["payload_json"] or "{}").get("dedupe_key")
               for r in conn.execute(
                   "SELECT payload_json FROM events WHERE kind='alert_sent' "
                   "AND ts >= ?", (cutoff,))}
    already.discard(None)
    return [r for r in reds if r["key"] not in already]


# ---------- commands ----------

def cmd_init(args):
    conn = db.connect()
    profile.rebuild()
    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    config.ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not config.ENV_PATH.exists():
        config.ENV_PATH.write_text(
            "# scout secrets. chmod 600. Fill these in:\n"
            "# SCOUT_NTFY_TOPIC=pick-a-long-random-topic\n"
            "# SCOUT_SMTP_USER=you@gmail.com\n"
            "# SCOUT_SMTP_APP_PASSWORD=google-app-password\n"
            "# SCOUT_DIGEST_TO=you@gmail.com\n")
        config.ENV_PATH.chmod(0o600)
    print(f"db at {db.DEFAULT_PATH}\nenv at {config.ENV_PATH}\nprofile written")
    conn.close()


def cmd_seed(args):
    from scout.importers import (probe, rolewatch_config, survey_xlsx, universe,
                                 watchlist_md)
    conn = db.connect()
    n = universe.load_universe(conn, _universe_path())
    print(f"universe: {n} companies")
    for name, fn in (("config", rolewatch_config.import_config),
                     ("watchlist", watchlist_md.import_watchlist)):
        path = IMPORT_DIR / {"config": "config.json",
                             "watchlist": "speculative-watchlist.md"}[name]
        if path.exists():
            print(f"{name}: {fn(conn, path)}")
    survey = next(IMPORT_DIR.glob("*Role_Survey*.xlsx"), None)
    if survey and survey.exists():
        print(f"survey: {survey_xlsx.import_survey(conn, survey)}")
    row = conn.execute("SELECT 1 FROM boards WHERE ats='simplify'").fetchone()
    if not row:
        conn.execute(
            "INSERT INTO boards (company_id, ats, endpoint) VALUES (NULL, 'simplify', ?)",
            (SIMPLIFY_URL,))
        conn.commit()
        print("simplify aggregate board added")
    if args.probe:
        result = probe.probe_all(conn, limit=args.probe_limit)
        print(f"probe: found {len(result['found'])} boards "
              f"({', '.join(result['found'][:12])}{'...' if len(result['found']) > 12 else ''})")
        print(f"probe: no board found for {len(result['missed'])} companies")
    # Re-assert seed tiers last: the survey and watchlist are older curations
    # and must never silently demote a Tier-1 door.
    universe.load_universe(conn, _universe_path(), reassert=True)
    from scout.importers import doctrine
    print(f"doctrine ledger: {doctrine.load(conn)}")
    from scout.importers.aliases import load_aliases
    print(f"aliases: {load_aliases(conn)}")
    db.record_event(conn, "seeded")
    print(status_text(conn))
    conn.close()


JD_FETCHERS = ("workday", "smartrecruiters")


def _fetch_missing_jds(conn, cap=25, workers=6, all_tiers=False,
                       time_budget_s=None):
    """Resolve real JDs for every open, in-scope posting that lacks one.

    Routes each posting URL to its ATS detail API via ingest.resolve — which
    covers the aggregate feed too, the operator's "JD not fetched" gap. A 404
    from the detail endpoint means the posting is dead: close it, because a
    dead link surfaced to the user is worse than a missing one. Postings whose
    JD stays unresolvable after MAX_ATTEMPTS are parked as a visible skip
    (kill_reason='jd_unavailable') rather than left masquerading as scoreable.
    """
    from concurrent.futures import ThreadPoolExecutor

    from scout.ingest import resolve
    # Curated tier 1/2/watch always; PLUS anything already surfaced (score 6+,
    # apply_now/judgment) regardless of tier — a 7/10 at an aggregate-discovered
    # company must resolve or park like everything else. Title-only is never an
    # acceptable steady state for something the user might act on.
    sql = """
        SELECT p.id, p.url, p.company_id, p.jd_fetch_attempts
        FROM postings p
        LEFT JOIN companies c ON c.id = p.company_id
        WHERE p.closed_at IS NULL AND p.excluded_reason IS NULL
          AND (p.jd_text IS NULL OR p.jd_text='')
          AND (p.posted_at IS NULL OR p.posted_at >= datetime('now','-30 days'))
          AND p.jd_fetch_attempts < ?
          AND (
            ?
            OR c.tier IN ('1','2','watch')
            OR EXISTS (
              SELECT 1 FROM scores s
              WHERE s.id = (SELECT MAX(id) FROM scores WHERE posting_id = p.id)
                AND s.score >= 6 AND s.verdict IN ('apply_now','judgment'))
          )
        ORDER BY CASE c.tier WHEN '1' THEN 0 WHEN '2' THEN 1 ELSE 2 END,
                 p.first_seen DESC"""
    args_ = [resolve.MAX_ATTEMPTS, 1 if all_tiers else 0]
    if cap:
        sql += " LIMIT ?"
        args_.append(cap)
    rows = [dict(r) for r in conn.execute(sql, args_).fetchall()]
    # greenhouse-in-disguise URLs resolve to the boards API instead of
    # scraping site chrome; the canonical form is also the better link
    for r in rows:
        canon = resolve.canonicalize_url(conn, r["company_id"], r["url"])
        if canon != r["url"]:
            with conn:
                conn.execute("UPDATE postings SET url=? WHERE id=?",
                             (canon, r["id"]))
            r["url"] = canon

    def grab(r):
        return (r["id"], r["jd_fetch_attempts"],
                *resolve.fetch_detail_meta(r["url"]))

    fetched = dead = parked = 0
    deadline = (time.monotonic() + time_budget_s) if time_budget_s else None
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for chunk_at in range(0, len(rows), workers * 4):
            if deadline and time.monotonic() > deadline:
                break  # the remainder drains next poll; invariants watch it
            chunk = rows[chunk_at:chunk_at + workers * 4]
            for pid, attempts, status, jd, meta in pool.map(grab, chunk):
                if status == "ok" and jd:
                    with conn:
                        conn.execute(
                            "UPDATE postings SET jd_text=?, jd_fetched_at=?, "
                            "last_verified_at=? WHERE id=?",
                            (jd, now_iso(), now_iso(), pid))
                    _refine_location(conn, pid, meta)
                    fetched += 1
                elif status == "gone":
                    resolve.mark_dead(conn, pid, context="jd_backfill")
                    dead += 1
                else:
                    attempts += 1
                    with conn:
                        conn.execute(
                            "UPDATE postings SET jd_fetch_attempts=? WHERE id=?",
                            (attempts, pid))
                    if attempts >= resolve.MAX_ATTEMPTS:
                        score._record(conn, pid, "skip",
                                      kill_reason="jd_unavailable",
                                      rationale="JD unresolvable after "
                                                f"{attempts} attempts; do not "
                                                "trust a title-only read.")
                        parked += 1
    if fetched or dead or parked:
        db.record_event(conn, "jds_fetched", count=fetched, dead_links=dead,
                        parked=parked, considered=len(rows))
    return fetched


def _refine_location(conn, pid: int, meta: dict) -> None:
    """Replace a placeholder location with detail-payload truth, then
    re-adjudicate the location filter.

    A Workday list payload said "2 Locations" for NVIDIA's graduate program;
    the placeholder is kept as ambiguous by design, but the detail payload
    knew the real sites. Truth arriving means the filter must run again —
    in both directions (a foreign placeholder excludes; nothing here
    un-excludes, since excluded postings never reach this path).
    """
    loc = (meta or {}).get("location")
    if not loc:
        return
    row = conn.execute("SELECT location FROM postings WHERE id=?",
                       (pid,)).fetchone()
    current = (row["location"] or "") if row else ""
    from scout.ingest import filters
    if current and not filters._UNKNOWN_RE.match(current.strip().lower()):
        return  # a real location stands; detail meta only fills placeholders
    with conn:
        conn.execute("UPDATE postings SET location=? WHERE id=?", (loc, pid))
    reason = filters.location_verdict(loc)
    if reason:
        with conn:
            conn.execute("UPDATE postings SET excluded_reason=? WHERE id=?",
                         (reason, pid))
        db.record_event(conn, "location_refined_excluded", posting_id=pid,
                        location=loc[:120], reason=reason)
    else:
        db.record_event(conn, "location_refined", posting_id=pid,
                        location=loc[:120])


def _newest_source_mtime() -> float:
    root = Path(__file__).parent
    return max((f.stat().st_mtime for f in root.rglob("*.py")), default=0.0)


def _dashboard_stale(started_iso: str, newest_mtime: float) -> bool:
    """True when the running server predates the newest source file."""
    try:
        started = datetime.strptime(started_iso, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        return False
    return started.replace(tzinfo=timezone.utc).timestamp() < newest_mtime


def _ensure_fresh_dashboard(conn) -> None:
    """Restart the KeepAlive dashboard when its code is stale.

    Every other agent gets fresh code by construction (a new process per
    run); serve alone is long-lived, and it once served launch-day code for
    16 days while the review-queue fix sat unread on disk. The poll runs
    with current code, so it is the natural freshness authority.
    """
    import urllib.request

    from scout.sched import launchd
    try:
        with urllib.request.urlopen("http://127.0.0.1:8777/healthz",
                                    timeout=2) as resp:
            started = json.loads(resp.read()).get("started", "")
    except Exception:  # noqa: BLE001 — no server (or old code without the
        return         # route): launchd owns liveness; next restart heals it
    if not _dashboard_stale(started, _newest_source_mtime()):
        return
    import os
    subprocess.run(["launchctl", "kickstart", "-k",
                    f"gui/{os.getuid()}/{launchd.app_id()}.serve"],
                   capture_output=True, timeout=20)
    db.record_event(conn, "dashboard_restarted", was_started=started)
    print("dashboard restarted: it predated the newest source file")


def _post_score_chain(conn) -> None:
    """Every verification stage, every poll. Durability directive, 16 Aug:
    the gates sweep, Fable verification of 7+ scores, and consistency
    reconciliation ran only in manual catchups, so a 7+ scored by a morning
    poll sat unverified — off the phone and the digest hot list — until a
    human intervened. Each stage is fenced: one failing must not kill the
    poll, and each failure is a named event the breaker can see.
    """
    from scout.judge import consistency as _cons
    from scout.judge import verify7 as _v7
    for label, fn in (("gates_sweep", lambda: _v7.gates_sweep(conn)),
                      ("verify7", lambda: _v7.run(conn)),
                      ("consistency", lambda: _cons.run(conn))):
        try:
            n = fn()
            if n:
                print(f"{label}: {n}")
        except Exception as e:  # noqa: BLE001 — the poll must survive a stage
            db.record_event(conn, "run_error", error=f"{label}: {e}"[:200])


def cmd_poll(args):
    from scout import locking
    with locking.hold("poll", wait=args.lock_wait) as got:
        if not got:
            conn = db.connect()
            db.record_event(conn, "run_skipped", job="poll",
                            holder=locking.holder())
            conn.close()
            print(f"poll: skipped, lock held by {locking.holder()}")
            return
        rotate_logs()
        conn = db.connect()
        from scout import backup
        if db.get_meta(conn, "last_backup_day") != now_iso()[:10]:
            try:
                backup.run(conn)
                db.set_meta(conn, "last_backup_day", now_iso()[:10])
            except Exception as e:
                db.record_event(conn, "run_error", error=f"backup: {e}"[:200])
        stats = ingest.run_poll(conn)
        db.set_meta(conn, "last_poll_at", now_iso())
        jds = _fetch_missing_jds(conn, cap=None, all_tiers=True,
                                     time_budget_s=900)
        from scout.ingest import resolve as _resolve
        verify = _resolve.verify_links(conn, cap=40)
        if verify["dead"]:
            print(f"link check: {verify['dead']} dead postings closed "
                  f"of {verify['checked']} verified")
        print(f"poll: +{stats.new} new, {stats.reopened} reopened, {stats.closed} "
              f"closed, {stats.ok} ok, {stats.failed} failed, "
              f"{stats.unchanged} unchanged, {stats.truncated} truncated, "
              f"{jds} JDs fetched")
        for err in stats.errors:
            print(f"  board error: {err}", file=sys.stderr)
        stale = score.mark_stale(conn)
        if stale:
            print(f"stale: {stale} postings older than "
                  f"{score.age_window_days()} days skipped")
        if not db.get_meta(conn, "baseline_done"):
            skipped = score.mark_baseline(conn)
            db.set_meta(conn, "baseline_done", now_iso())
            print(f"baseline: {skipped} backlog postings marked as prefilter skips")
        if db.get_meta(conn, "baseline_repaired") is None:
            restored = score.repair_baseline_overreach(conn)
            db.set_meta(conn, "baseline_repaired", now_iso())
            if restored:
                print(f"baseline repair: {restored} curated tier 1/2/watch postings "
                      "returned to the queue")
        if not args.no_score:
            deadline = time.monotonic() + args.budget_seconds
            n = score.score_new_budgeted(conn, limit=args.limit, deadline=deadline,
                                         max_spend=args.max_spend,
                                         workers=args.workers)
            print(f"scored: {n}")
            _post_score_chain(conn)
            _ensure_fresh_dashboard(conn)
            back = score.backlog_stats(conn)
            print(f"backlog: {back['pending']} awaiting first score")
        if args.notify:
            reds = fresh_red_alerts(conn, since_ts=None)
            # Reserve slots for live postings so self-set manual-watch
            # reminders can never consume the whole push budget.
            postings_first = [r for r in reds if r["kind"] == "hot_posting"][:2]
            rest = [r for r in reds if r not in postings_first][:3]
            for red in postings_first + rest:
                ntfy.push("scout RED", red["text"], red["url"], conn=conn,
                          dedupe_key=red["key"])
        from scout import pipeline_health
        from scout.judge import quota as _q
        try:
            pipeline_health.check_and_alert(
                conn, jds_fetched=jds, scored=n if not args.no_score else 0,
                quota_blocked=bool(_q.blocked_until(conn)))
        except Exception as e:  # noqa: BLE001 — health checks must not kill polls
            db.record_event(conn, "run_error", error=f"pipeline_health: {e}"[:200])
        from scout.sched import heartbeat
        heartbeat.beat(conn)
        conn.close()


def cmd_verify(args):
    """Liveness-check every surfaced posting now."""
    from scout.ingest import resolve
    conn = db.connect()
    stats = resolve.verify_links(conn, cap=args.cap)
    print(f"checked {stats['checked']}, dead closed {stats['dead']}, "
          f"JDs recovered {stats['jd_recovered']}")
    conn.close()


def cmd_quota(args):
    """Plan usage: call counts and whether a pause is active."""
    from scout.judge import quota
    conn = db.connect()
    if args.clear:
        quota.clear(conn)
        print("quota pause cleared")
    u = quota.usage_today(conn)
    blocked = quota.blocked_until(conn)
    print(f"judge calls in the last 24h: {u['calls']}")
    print(f"notional API-equivalent cost: ${u['notional_cost_usd']} "
          "(not billed, covered by the Claude subscription)")
    print(f"state: {'PAUSED until ' + blocked if blocked else 'running'}")
    conn.close()


def cmd_yield(args):
    """Per-company hit rate: which employers actually produce roles worth applying to.

    The honest way to answer 'is this big poster worth the spend'. Only counts
    postings that got a real read, so cheap skips do not distort the rate.
    """
    conn = db.connect()
    rows = conn.execute("""
        SELECT c.name, c.tier, COUNT(*) scored,
               SUM(CASE WHEN s.score >= 7 THEN 1 ELSE 0 END) hits,
               SUM(CASE WHEN s.score >= 8 THEN 1 ELSE 0 END) strong
        FROM scores s JOIN postings p ON p.id = s.posting_id
        JOIN companies c ON c.id = p.company_id
        WHERE s.id IN (SELECT MAX(id) FROM scores GROUP BY posting_id)
          AND s.kill_reason IS NULL AND s.verdict != 'unscored'
        GROUP BY c.id HAVING scored >= ?
        ORDER BY (CAST(hits AS REAL) / scored) DESC, scored DESC""",
        (args.min_scored,)).fetchall()
    if not rows:
        print(f"No company has {args.min_scored}+ fully scored postings yet. "
              "Run `scout catchup` first, then check back.")
        conn.close()
        return
    print(f"{'company':22} {'tier':5} {'read':>5} {'7+':>4} {'8+':>4} {'hit rate':>9}")
    for r in rows:
        rate = 100 * r["hits"] / r["scored"]
        print(f"  {r['name'][:20]:20} {r['tier'] or '-':5} {r['scored']:5} "
              f"{r['hits']:4} {r['strong']:4} {rate:8.1f}%")
    tot = sum(r["scored"] for r in rows)
    hits = sum(r["hits"] for r in rows)
    print(f"\n  overall: {hits}/{tot} = {100*hits/tot:.1f}% worth applying to")
    print("  Low rate at a big employer is a reason to demote its tier, not to "
          "stop watching it: warm leads live there.")
    conn.close()


def cmd_filter(args):
    """Apply, inspect or reverse the ingest-time filters."""
    from scout.ingest import filters
    conn = db.connect()
    if args.undo:
        n = filters.unexclude(conn, reason=args.undo)
        print(f"un-excluded {n} postings previously filtered as {args.undo}")
    elif args.apply:
        filters.reload_config()
        stats = filters.backfill(conn)
        print(f"newly excluded: {stats or 'none'}")
    counts = filters.counts(conn)
    total = sum(counts.values())
    open_now = conn.execute(
        "SELECT COUNT(*) c FROM postings WHERE closed_at IS NULL "
        "AND excluded_reason IS NULL").fetchone()["c"]
    print(f"\nexcluded by reason: {counts}")
    print(f"total excluded: {total} | still in scope: {open_now}")
    conn.close()


def cmd_catchup(args):
    """Drain the backlog: fetch every JD, then fully score everything.

    Triage is retired (operator directive, 16 Aug): title-only judgment
    dismissed real fits at curated targets. Only deterministic ingest
    filters, artifact gates, and uncurated title-family routing may skip.
    """
    from scout import locking
    with locking.hold("catchup", wait=args.lock_wait) as got:
        if not got:
            print(f"catchup: skipped, lock held by {locking.holder()}")
            return
        conn = db.connect()
        before = score.backlog_stats(conn)["pending"]
        print(f"backlog before: {before}")
        # Fetch every missing JD FIRST. Scoring blind caps at 7 and has to be
        # redone, so paying for the read before the text arrives wastes the call
        # and produces a number that cannot see the disqualifying requirements.
        if not args.no_jd_fetch:
            jds = _fetch_missing_jds(conn, cap=None, all_tiers=True)
            print(f"JDs fetched: {jds}")
            from scout.ingest import resolve as _resolve
            verify = _resolve.verify_links(conn, cap=10000)
            print(f"links verified: {verify['checked']}, dead closed: "
                  f"{verify['dead']}, JDs recovered: {verify['jd_recovered']}")
        remaining = score.backlog_stats(conn)["pending"]
        print(f"awaiting full scoring: {remaining}")
        deadline = time.monotonic() + args.budget_seconds
        n = score.score_new_budgeted(conn, limit=args.limit, deadline=deadline,
                                     max_spend=args.max_spend,
                                     workers=args.workers)
        print(f"scored: {n}")
        from scout.judge import verify7 as _v7c
        swept = _v7c.gates_sweep(conn)
        print(f"gates sweep: {swept} retro-killed")
        verified = _v7c.run(conn)
        print(f"fable verification: {verified} of the 7+ re-derived")
        from scout.judge import consistency as _consc
        print(f"consistency: {_consc.run(conn)} reconciled rows")
        print(f"backlog now: {score.backlog_stats(conn)['pending']}")
        conn.close()


def cmd_validate(args):
    from scout import candidate
    problems = candidate.validate_pack()
    if not problems:
        print(f"candidate pack at {candidate.pack_dir()} validates clean")
        return
    print(f"candidate pack at {candidate.pack_dir()}: "
          f"{len(problems)} problem(s)")
    for p in problems:
        print(f"  - {p}")
    sys.exit(1)


def cmd_interview(args):
    from scout import candidate, onboard
    onboard.interview(Path(args.resume), candidate.pack_dir())


def cmd_score(args):
    conn = db.connect()
    print(f"scored: {score.score_new(conn, limit=args.limit)}")
    conn.close()


def cmd_digest(args):
    conn = db.connect()
    since = args.since or db.get_meta(conn, "last_digest_at") or (
        datetime.now(timezone.utc) - timedelta(days=1)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    facts = render.collect_facts(conn, since)
    narrative = None
    if not args.no_narrative:
        digest_facts = {k: facts[k] for k in
                        ("deadlines", "decayed", "unscored", "date")}
        digest_facts["new_scores"] = [
            {k: s.get(k) for k in ("company", "title", "score", "verdict",
                                   "resume_variant", "deadline_date")}
            for s in facts["new_scores"][:12]]
        narrative = digest_compose.narrative(conn, digest_facts)
    html, text, red = render.render_digest(conn, since, narrative)
    DIGEST_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now().astimezone().strftime("%Y-%m-%d")
    out = DIGEST_DIR / f"{day}.html"
    out.write_text(html)
    subject = f"scout digest {day}" + (f" ({len(red)} RED)" if red else "")
    if args.dry:
        print(text)
    else:
        sent = False
        try:
            sent = email_mod.send_digest(html, text, subject)
        except Exception as e:  # smtp failure degrades, never blocks
            db.record_event(conn, "run_error", error=f"smtp: {e}"[:300])
        if not sent:
            macos.banner("scout digest ready", f"{len(red)} RED items. {out}")
        ntfy.push(subject, (red[0]["text"] if red else "Digest ready."),
                  "http://127.0.0.1:8777/review")
        db.set_meta(conn, "last_digest_at", now_iso())
        db.record_event(conn, "digest_sent", red=len(red), emailed=sent)
    print(f"digest written to {out}")
    conn.close()


def cmd_serve(args):
    import uvicorn
    from scout.web.app import create_app
    uvicorn.run(create_app(), host="127.0.0.1", port=args.port, log_level="warning")


def cmd_weekly(args):
    from scout import locking
    with locking.hold("weekly", wait=120) as got:
        if not got:
            conn = db.connect()
            db.record_event(conn, "run_skipped", job="weekly",
                            holder=locking.holder())
            conn.close()
            print("weekly: skipped, another scout job holds the lock")
            return
        _weekly(args)


def _weekly(args):
    conn = db.connect()
    since = db.get_meta(conn, "last_weekly_at") or "1970-01-01T00:00:00Z"
    for e in conn.execute(
            "SELECT * FROM events WHERE kind='research_requested' AND ts >= ?",
            (since,)).fetchall():
        enrich.enrich_company(conn, e["company_id"])
    for e in conn.execute(
            "SELECT * FROM events WHERE kind='brief_requested' AND ts >= ?",
            (since,)).fetchall():
        contact_brief.generate(conn, e["company_id"])
    for comp in enrich.stale_companies(conn, limit=args.enrich_limit):
        enrich.enrich_company(conn, comp["id"])
    active = conn.execute("""
        SELECT DISTINCT c.id FROM companies c
        JOIN applications a ON a.company_id=c.id
        WHERE a.status IN ('preparing','applied','in_process','interview')
          AND NOT EXISTS (SELECT 1 FROM dossiers d WHERE d.company_id=c.id
                          AND d.kind='contact_brief')""").fetchall()
    for row in active[:args.brief_limit]:
        contact_brief.generate(conn, row["id"])
    from scout.importers.merge import sweep
    merged = sweep(conn)
    if merged:
        print(f"duplicate companies merged: {merged}")
    from scout.judge import triggers
    fired = triggers.run_scan(conn)
    print(f"triggers fired: {fired}")
    n = discover.run_weekly(conn)
    print(f"discovery proposals: {n}")
    overdue = conn.execute("""
        SELECT id, company_id FROM contacts
        WHERE next_touch_due <= ? AND state IN ('warmed','asked','referred','champion')
    """, (now_iso(),)).fetchall()
    for c in overdue:
        db.record_event(conn, "decay_nudge", contact_id=c["id"],
                        company_id=c["company_id"])
    db.set_meta(conn, "last_weekly_at", now_iso())
    conn.close()


def cmd_monthly(args):
    conn = db.connect()
    for comp in enrich.stale_companies(conn, limit=20):
        enrich.enrich_company(conn, comp["id"])
    orphans = conn.execute("""
        SELECT name FROM companies c WHERE curated=1 AND status='active'
        AND tier IN ('1','2') AND NOT EXISTS
        (SELECT 1 FROM boards b WHERE b.company_id=c.id)""").fetchall()
    if orphans:
        db.record_event(conn, "board_failing", ats="none",
                        error=f"tier 1/2 without boards: "
                              f"{', '.join(r['name'] for r in orphans)[:200]}")
    print(f"tier 1/2 companies without boards: {len(orphans)}")
    conn.close()


def cmd_heartbeat(args):
    from scout.sched import heartbeat
    conn = db.connect()
    url = heartbeat.beat(conn)
    print(f"heartbeat pushed, gist raw: {url or 'gist unavailable'}")
    conn.close()


def cmd_backup(args):
    from scout import backup
    conn = db.connect()
    print(f"backup written to {backup.run(conn)}")
    conn.close()


def cmd_status(args):
    conn = db.connect()
    print(status_text(conn))
    conn.close()


ADVISORY = ("SMTP creds", "Micron")


def cmd_doctor(args):
    """Exit 0 clean, 1 advisory-only, 2 fatal. The cloud net gates on 2."""
    conn = db.connect()
    fatal = advisory = 0
    for ok, label in doctor_checks(conn):
        soft = any(word in label for word in ADVISORY)
        if ok:
            print("PASS  " + label)
        elif soft:
            advisory += 1
            print("WARN  " + label)
        else:
            fatal += 1
            print("FAIL  " + label)
    if fatal and args.notify:
        ntfy.push("scout health FAIL", f"{fatal} fatal checks failing. "
                  f"Run: python3 -m scout.cli doctor", conn=conn,
                  dedupe_key=f"doctor-{now_iso()[:10]}")
    conn.close()
    sys.exit(2 if fatal else (1 if advisory else 0))


def cmd_sched(args):
    from scout.sched import launchd
    if args.action == "install":
        print("\n".join(launchd.install()))
    elif args.action == "uninstall":
        print("\n".join(launchd.uninstall()))
    else:
        print(launchd.status())


def cmd_cloudnet(args):
    from scout.sched import cloudnet
    conn = db.connect()
    prompt = cloudnet.build_prompt(conn, mark_deployed=args.deployed)
    print(prompt or "Not ready: need heartbeat gist (run scout heartbeat) and "
                    "SCOUT_NTFY_TOPIC in ~/.scout/env")
    conn.close()


def cmd_export(args):
    import openpyxl
    conn = db.connect()
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Companies"
    ws.append(["Name", "Tier", "Category", "Channel", "Sponsorship", "Thesis",
               "Open postings"])
    for c in conn.execute("""
            SELECT c.*, (SELECT COUNT(*) FROM postings p WHERE p.company_id=c.id
            AND p.closed_at IS NULL) AS open FROM companies c
            WHERE curated=1 ORDER BY tier, name"""):
        ws.append([c["name"], c["tier"], c["category"], c["channel"],
                   c["sponsorship"], c["thesis"], c["open"]])
    ws2 = wb.create_sheet("Pipeline")
    ws2.append(["Company", "Status", "Variant", "Deadline", "Next action"])
    for a in conn.execute("""SELECT a.*, c.name AS company FROM applications a
            LEFT JOIN companies c ON c.id=a.company_id ORDER BY a.deadline"""):
        ws2.append([a["company"], a["status"], a["variant_sent"], a["deadline"],
                    a["next_action"]])
    out = Path("~/.scout/exports").expanduser()
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"scout_export_{datetime.now(timezone.utc).strftime('%Y-%m-%d')}.xlsx"
    wb.save(path)
    print(f"exported {path}")
    conn.close()


def cmd_profile(args):
    from scout import candidate
    print(f"the profile lives in your candidate pack: "
          f"{candidate.pack_dir() / 'profile.md'} — edit it there")


def main(argv=None):
    p = argparse.ArgumentParser(prog="scout")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init").set_defaults(fn=cmd_init)
    s = sub.add_parser("seed")
    s.add_argument("--probe", action="store_true")
    s.add_argument("--probe-limit", type=int, default=None)
    s.set_defaults(fn=cmd_seed)
    s = sub.add_parser("poll")
    s.add_argument("--no-score", action="store_true")
    s.add_argument("--notify", action="store_true")
    s.add_argument("--limit", type=int, default=40)
    s.add_argument("--budget-seconds", type=int, default=2400)
    s.add_argument("--max-spend", type=float, default=None,
                   help="optional notional-cost ceiling; calls are covered by "
                        "the Claude subscription, so normally leave unset")
    s.add_argument("--workers", type=int, default=None,
                   help="concurrent judge calls (default 6)")
    s.add_argument("--lock-wait", type=float, default=0.0)
    s.set_defaults(fn=cmd_poll)
    s = sub.add_parser("validate", help="check the candidate pack")
    s.set_defaults(fn=cmd_validate)
    s = sub.add_parser("interview",
                       help="draft your candidate pack from a resume")
    s.add_argument("--resume", required=True,
                   help="path to your resume as plain text or markdown")
    s.set_defaults(fn=cmd_interview)
    s = sub.add_parser("score")
    s.add_argument("--limit", type=int, default=None)
    s.set_defaults(fn=cmd_score)
    s = sub.add_parser("verify7", help="Fable-verify all unverified 7+ scores")
    s.set_defaults(fn=lambda a: (lambda c: (print(f"swept: {__import__('scout.judge.verify7', fromlist=['x']).gates_sweep(c)}"), print(f"verified: {__import__('scout.judge.verify7', fromlist=['x']).run(c)}"), c.close()))(db.connect()))
    s = sub.add_parser("verify", help="liveness-check surfaced posting links")
    s.add_argument("--cap", type=int, default=10000)
    s.set_defaults(fn=cmd_verify)
    s = sub.add_parser("quota", help="plan usage and pause state")
    s.add_argument("--clear", action="store_true", help="lift a pause manually")
    s.set_defaults(fn=cmd_quota)
    s = sub.add_parser("yield", help="per-company hit rate from real scores")
    s.add_argument("--min-scored", type=int, default=15,
                   help="minimum fully scored postings to include a company")
    s.set_defaults(fn=cmd_yield)
    s = sub.add_parser("filter", help="ingest-time location/department/title filters")
    s.add_argument("--apply", action="store_true", help="apply to existing postings")
    s.add_argument("--undo", metavar="REASON",
                   help="reverse exclusions with this reason")
    s.set_defaults(fn=cmd_filter)
    s = sub.add_parser("catchup", help="drain the backlog: fetch all JDs, score everything")
    s.add_argument("--limit", type=int, default=None)
    s.add_argument("--workers", type=int, default=None)
    s.add_argument("--budget-seconds", type=int, default=7200)
    s.add_argument("--max-spend", type=float, default=None)
    s.add_argument("--lock-wait", type=float, default=60.0)
    s.add_argument("--no-jd-fetch", action="store_true")
    s.set_defaults(fn=cmd_catchup)
    s = sub.add_parser("digest")
    s.add_argument("--dry", action="store_true")
    s.add_argument("--since")
    s.add_argument("--no-narrative", action="store_true")
    s.set_defaults(fn=cmd_digest)
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8777)
    s.set_defaults(fn=cmd_serve)
    s = sub.add_parser("weekly")
    s.add_argument("--enrich-limit", type=int, default=5)
    s.add_argument("--brief-limit", type=int, default=3)
    s.set_defaults(fn=cmd_weekly)
    sub.add_parser("monthly").set_defaults(fn=cmd_monthly)
    sub.add_parser("heartbeat").set_defaults(fn=cmd_heartbeat)
    sub.add_parser("backup").set_defaults(fn=cmd_backup)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    s = sub.add_parser("doctor")
    s.add_argument("--notify", action="store_true")
    s.set_defaults(fn=cmd_doctor)
    s = sub.add_parser("sched")
    s.add_argument("action", choices=["install", "uninstall", "status"])
    s.set_defaults(fn=cmd_sched)
    s = sub.add_parser("cloudnet")
    s.add_argument("--deployed", action="store_true",
                   help="record this prompt text as the deployed version")
    s.set_defaults(fn=cmd_cloudnet)
    sub.add_parser("export").set_defaults(fn=cmd_export)
    s = sub.add_parser("profile")
    s.add_argument("action", choices=["rebuild"], nargs="?", default="rebuild")
    s.set_defaults(fn=cmd_profile)
    args = p.parse_args(argv)
    try:
        args.fn(args)
    except Exception as e:
        try:
            conn = db.connect()
            db.record_event(conn, "run_error", command=args.cmd, error=str(e)[:300])
            conn.close()
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
