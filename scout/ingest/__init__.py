"""Ingestion: ATS adapters + poll engine."""
import re
from dataclasses import dataclass, field

from scout import db
from scout.ingest import (ashby, dates, eightfold, filters, greenhouse, jibe,
                          jsonfeed, lever, simplify, smartrecruiters, workday)

ADAPTERS = {
    "greenhouse": greenhouse,
    "lever": lever,
    "ashby": ashby,
    "workday": workday,
    "eightfold": eightfold,
    "smartrecruiters": smartrecruiters,
    "simplify": simplify,
    "jsonfeed": jsonfeed,
    "jibe": jibe,
}

FAIL_ALERT_THRESHOLD = 3


@dataclass
class PollStats:
    new: int = 0
    reopened: int = 0
    closed: int = 0
    updated: int = 0
    unchanged: int = 0
    ok: int = 0
    failed: int = 0
    truncated: int = 0
    excluded: int = 0
    errors: list = field(default_factory=list)


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


SUFFIXES = (" technology", " technologies", " inc", " inc.", " llc", " corp",
            " corporation", " ltd", " limited", " company", " co", " group",
            " labs", " lab", " ai", " semiconductor", " semiconductors")


def normalize_name(name: str) -> str:
    """Collapse common corporate suffixes so 'Micron Technology' -> 'micron'."""
    s = " " + re.sub(r"[^a-z0-9 ]+", " ", name.lower()).strip()
    changed = True
    while changed:
        changed = False
        for suffix in SUFFIXES:
            if s.endswith(suffix):
                s = s[: -len(suffix)]
                changed = True
    return slugify(s.strip())


def _company_for(conn, board, posting):
    """Curated boards attribute by board.company_id; aggregates resolve via
    alias table, then exact slug, then normalized name, else auto-create."""
    if board["company_id"]:
        return board["company_id"]
    if not posting.company_name:
        return None
    slug = slugify(posting.company_name)
    alias = conn.execute(
        "SELECT company_id FROM company_aliases WHERE alias_slug=?", (slug,)).fetchone()
    if alias:
        return alias["company_id"]
    row = conn.execute("SELECT id FROM companies WHERE slug=?", (slug,)).fetchone()
    if row:
        return row["id"]
    norm = normalize_name(posting.company_name)
    if norm:
        row = conn.execute(
            "SELECT id FROM companies WHERE curated=1 AND slug=?", (norm,)).fetchone()
        if row:
            with conn:
                conn.execute("INSERT OR IGNORE INTO company_aliases "
                             "(alias_slug, company_id) VALUES (?, ?)", (slug, row["id"]))
            return row["id"]
    cur = conn.execute(
        "INSERT INTO companies (name, slug, curated, source, tier) "
        "VALUES (?, ?, 0, 'aggregate', NULL)", (posting.company_name, slug))
    return cur.lastrowid


AUTO_DISABLE_AFTER = 30  # ~5 days of 6 polls/day failing


def _record_failure(conn, board, stats, error, ts):
    fails = board["consecutive_failures"] + 1
    with conn:
        conn.execute(
            "UPDATE boards SET consecutive_failures=?, last_polled_at=? WHERE id=?",
            (fails, ts, board["id"]))
    if fails >= AUTO_DISABLE_AFTER and not board["acknowledged_failure"]:
        with conn:
            conn.execute("UPDATE boards SET enabled=0 WHERE id=?", (board["id"],))
        db.record_event(conn, "board_auto_disabled", board_id=board["id"],
                        company_id=board["company_id"], ats=board["ats"],
                        failures=fails, error=str(error)[:200])
    if fails >= FAIL_ALERT_THRESHOLD and fails % FAIL_ALERT_THRESHOLD == 0:
        db.record_event(conn, "board_failing", company_id=board["company_id"],
                        board_id=board["id"], ats=board["ats"],
                        failures=fails, error=str(error)[:300])
    stats.failed += 1
    stats.errors.append(f"board {board['id']} ({board['ats']}): {error}")


def poll_board(conn, board, stats):
    """Poll one board. Never raises: a bad board must not end the run."""
    adapter = ADAPTERS[board["ats"]]
    ts = db.now()
    try:
        postings, etag = adapter.fetch(dict(board))
        truncated = bool(getattr(adapter, "TRUNCATED", False)) or bool(
            getattr(postings, "truncated", False))
    except Exception as e:  # noqa: BLE001
        _record_failure(conn, board, stats, e, ts)
        return

    try:
        if board["consecutive_failures"] >= FAIL_ALERT_THRESHOLD:
            db.record_event(conn, "board_recovered", company_id=board["company_id"],
                            board_id=board["id"])
        if postings is None:  # 304 unchanged — do NOT run closure logic
            stats.unchanged += 1
            with conn:
                conn.execute(
                    "UPDATE boards SET consecutive_failures=0, last_polled_at=?, "
                    "last_ok_at=?, etag=? WHERE id=?", (ts, ts, etag, board["id"]))
            return

        rows = conn.execute(
            "SELECT id, external_id, closed_at FROM postings WHERE board_id=?",
            (board["id"],)).fetchall()
        known = {r["external_id"]: r for r in rows}
        seen_now = set()

        for p in postings:
            seen_now.add(p.external_id)
            existing = known.get(p.external_id)
            if existing is not None:
                with conn:
                    conn.execute(
                        "UPDATE postings SET last_seen=?, title=?, location=?, url=? "
                        "WHERE id=?", (ts, p.title, p.location, p.url, existing["id"]))
                    if p.description:
                        conn.execute(
                            "UPDATE postings SET jd_text=?, jd_fetched_at=? "
                            "WHERE id=? AND (jd_text IS NULL OR jd_text='')",
                            (p.description, ts, existing["id"]))
                    if existing["closed_at"]:
                        conn.execute("UPDATE postings SET closed_at=NULL WHERE id=?",
                                     (existing["id"],))
                if existing["closed_at"]:
                    db.record_event(conn, "posting_reopened",
                                    company_id=board["company_id"],
                                    posting_id=existing["id"], title=p.title, url=p.url)
                    stats.reopened += 1
                else:
                    stats.updated += 1
                continue
            company_id = _company_for(conn, board, p)
            import json as _json
            posted_at = dates.parse_posted(p.raw or {}, board["ats"])
            posted_kind = dates.date_kind(board["ats"]) if posted_at else None
            excluded = filters.posting_verdict(p, board["ats"])
            with conn:
                cur = conn.execute(
                    "INSERT INTO postings (board_id, company_id, external_id, title, "
                    "location, url, jd_text, jd_fetched_at, first_seen, last_seen, "
                    "posted_at, posted_at_kind, excluded_reason, raw_json) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(board_id, external_id) DO UPDATE SET "
                    "closed_at=NULL, last_seen=excluded.last_seen, title=excluded.title",
                    (board["id"], company_id, p.external_id, p.title, p.location, p.url,
                     p.description or None, ts if p.description else None, ts, ts,
                     posted_at, posted_kind, excluded,
                     _json.dumps(p.raw) if p.raw else None))
            if excluded:
                stats.excluded += 1
            else:
                db.record_event(conn, "posting_new", company_id=company_id,
                                posting_id=cur.lastrowid, title=p.title,
                                url=p.url)
            stats.new += 1

        open_before = sum(1 for r in rows if r["closed_at"] is None)
        would_close = sum(1 for ext, r in known.items()
                          if ext not in seen_now and r["closed_at"] is None)
        # An empty or drastically shrunken payload is far more often a broken
        # endpoint than a company closing every req at once. Refuse to act on it.
        empty_wipe = not postings and open_before > 0
        mass_closure = open_before >= 4 and would_close > open_before * 0.5

        if truncated or empty_wipe or mass_closure:
            stats.truncated += 1
            kind = ("board_empty" if empty_wipe else
                    "mass_closure_refused" if mass_closure else "board_truncated")
            db.record_event(conn, kind, company_id=board["company_id"],
                            board_id=board["id"], ats=board["ats"],
                            fetched=len(postings), open_before=open_before,
                            would_close=would_close)
            if empty_wipe or mass_closure:
                # Treat as a soft failure so it counts toward the alert threshold
                # instead of being recorded as a healthy poll.
                fails = board["consecutive_failures"] + 1
                with conn:
                    conn.execute("UPDATE boards SET consecutive_failures=?, "
                                 "last_polled_at=? WHERE id=?",
                                 (fails, ts, board["id"]))
                if fails >= FAIL_ALERT_THRESHOLD and fails % FAIL_ALERT_THRESHOLD == 0:
                    db.record_event(conn, "board_failing",
                                    company_id=board["company_id"],
                                    board_id=board["id"], ats=board["ats"],
                                    failures=fails,
                                    error=f"{kind}: {len(postings)} rows returned "
                                          f"for {open_before} open postings")
                stats.ok += 1
                return
        else:
            for ext_id, row in known.items():
                if ext_id not in seen_now and row["closed_at"] is None:
                    with conn:
                        conn.execute("UPDATE postings SET closed_at=? WHERE id=?",
                                     (ts, row["id"]))
                    prow = conn.execute(
                        "SELECT company_id, title FROM postings WHERE id=?",
                        (row["id"],)).fetchone()
                    db.record_event(conn, "posting_closed",
                                    company_id=prow["company_id"],
                                    posting_id=row["id"], title=prow["title"])
                    stats.closed += 1

        with conn:
            conn.execute(
                "UPDATE boards SET consecutive_failures=0, last_polled_at=?, "
                "last_ok_at=?, etag=? WHERE id=?", (ts, ts, etag, board["id"]))
        stats.ok += 1
    except Exception as e:  # noqa: BLE001 — storage errors are board-local too
        _record_failure(conn, board, stats, e, ts)


def run_poll(conn, boards=None) -> PollStats:
    stats = PollStats()
    # Commit any caller-pending work first: a board failure rolls back the
    # active transaction, and that must never take unrelated writes with it.
    conn.commit()
    if boards is None:
        boards = conn.execute(
            "SELECT * FROM boards WHERE enabled=1 ORDER BY id").fetchall()
    for board in boards:
        poll_board(conn, board, stats)
    db.record_event(conn, "poll_run", new=stats.new, closed=stats.closed,
                    excluded=stats.excluded,
                    reopened=stats.reopened, ok=stats.ok, failed=stats.failed,
                    unchanged=stats.unchanged, truncated=stats.truncated,
                    errors=stats.errors[:10])
    return stats
