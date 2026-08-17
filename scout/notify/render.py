"""Deterministic digest rendering from DB state. House style: numerals, no em-dashes."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

TEMPLATES = Path(__file__).parent / "templates"
DASHBOARD = "http://127.0.0.1:8777"

def _autoescape(name) -> bool:
    """Escape markup templates, never the plaintext one.

    select_autoescape matches on the final suffix only, and these templates end
    in '.j2', so a naive list silently disabled escaping for the HTML digest.
    Escaping everything is the opposite bug: it puts &#39; into the plaintext
    email body.
    """
    if name is None:
        return True
    stem = name[:-3] if name.endswith(".j2") else name
    return stem.endswith((".html", ".htm", ".xml"))


_env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=_autoescape)


def _now():
    return datetime.now(timezone.utc)


def collect_facts(conn, since_ts: str) -> dict:
    now = _now()
    horizon = (now + timedelta(days=7)).strftime("%Y-%m-%d")
    today = now.strftime("%Y-%m-%d")

    new_scores = conn.execute("""
        SELECT s.*, p.title, p.url, p.location, c.name AS company, c.tier,
               c.curated
        FROM scores s JOIN postings p ON p.id=s.posting_id
        LEFT JOIN companies c ON c.id=p.company_id
        WHERE s.id IN (SELECT MAX(id) FROM scores GROUP BY posting_id)
          AND s.scored_at >= ? AND p.closed_at IS NULL
          AND s.verdict IN ('apply_now','judgment')
        ORDER BY COALESCE(s.score,0) DESC""", (since_ts,)).fetchall()

    # Deadlines extracted from JDs, independent of the applications ledger.
    score_deadlines = conn.execute("""
        SELECT s.deadline_date, s.score, s.resume_variant, p.title, p.url,
               c.name AS company
        FROM scores s JOIN postings p ON p.id=s.posting_id
        LEFT JOIN companies c ON c.id=p.company_id
        WHERE s.id IN (SELECT MAX(id) FROM scores GROUP BY posting_id)
          AND s.deadline_date IS NOT NULL AND p.closed_at IS NULL
          AND s.deadline_date >= ? AND s.deadline_date <= ?
          AND s.verdict IN ('apply_now','judgment')
          AND NOT EXISTS (SELECT 1 FROM applications a
                          WHERE a.posting_id=p.id AND a.status='applied')
        ORDER BY s.deadline_date""", (today, horizon)).fetchall()

    # Hot postings regardless of when the digest last ran: anything strong and
    # unactioned stays RED until the user does something about it.
    hot_open = conn.execute("""
        SELECT s.*, p.title, p.url, p.location, c.name AS company, c.tier
        FROM scores s JOIN postings p ON p.id=s.posting_id
        LEFT JOIN companies c ON c.id=p.company_id
        WHERE s.id IN (SELECT MAX(id) FROM scores GROUP BY posting_id)
          AND p.closed_at IS NULL AND s.verdict='apply_now'
          AND c.curated=1 AND c.tier IN ('1','2')
          AND (s.score >= 8 OR (c.tier IN ('1','2') AND s.jd_present=0))
          -- Operator directive: no 7+ pages the phone until a Fable agent has
          -- independently verified it. The verifier writes the latest row.
          AND s.model LIKE '%fable%' 
          AND NOT EXISTS (SELECT 1 FROM events e WHERE e.posting_id=p.id
                          AND e.kind IN ('action_applied','action_dismissed'))
          AND NOT EXISTS (
              SELECT 1 FROM events e WHERE e.posting_id=p.id
              AND e.kind='action_snoozed'
              AND json_extract(e.payload_json, '$.until') > ?)
        ORDER BY p.first_seen DESC, COALESCE(s.score,0) DESC, p.id
        LIMIT 12""", (now.strftime("%Y-%m-%dT%H:%M:%SZ"),)).fetchall()

    deadlines = conn.execute("""
        SELECT a.*, c.name AS company FROM applications a
        LEFT JOIN companies c ON c.id=a.company_id
        WHERE a.deadline IS NOT NULL AND a.deadline >= ? AND a.deadline <= ?
          AND a.status NOT IN ('applied','rejected','passed','offer')
        ORDER BY a.deadline""", (today, horizon)).fetchall()

    # A date that passes unactioned must escalate, not vanish. Every other
    # surface filters deadline >= today, which silently drops missed dates.
    overdue = conn.execute("""
        SELECT a.*, c.name AS company FROM applications a
        LEFT JOIN companies c ON c.id=a.company_id
        WHERE a.deadline IS NOT NULL AND a.deadline < ?
          AND a.deadline >= date(?, '-45 days')
          AND a.status NOT IN ('applied','rejected','passed','offer')
        ORDER BY a.deadline DESC""", (today, today)).fetchall()

    decayed = conn.execute("""
        SELECT ct.*, c.name AS company FROM contacts ct
        LEFT JOIN companies c ON c.id=ct.company_id
        WHERE ct.next_touch_due IS NOT NULL AND ct.next_touch_due <= ?
          AND ct.state IN ('warmed','asked','referred','champion')
        ORDER BY ct.next_touch_due""",
        (now.strftime("%Y-%m-%dT%H:%M:%SZ"),)).fetchall()

    closed = conn.execute("""
        SELECT e.payload_json, c.name AS company FROM events e
        LEFT JOIN companies c ON c.id=e.company_id
        WHERE e.kind='posting_closed' AND e.ts >= ?""", (since_ts,)).fetchall()

    failing = conn.execute("""
        SELECT e.payload_json, e.ts, c.name AS company FROM events e
        LEFT JOIN companies c ON c.id=e.company_id
        WHERE e.kind IN ('board_failing','run_error') AND e.ts >= ?""",
        (since_ts,)).fetchall()

    proposals = conn.execute(
        "SELECT id, content_md FROM dossiers WHERE kind='discovery_proposal' "
        "AND status='fresh'").fetchall()

    triggers = conn.execute(
        "SELECT payload_json, ts FROM events WHERE kind='trigger_fired' AND ts >= ?",
        (since_ts,)).fetchall()

    unscored = conn.execute("""
        SELECT COUNT(*) c FROM scores s
        WHERE s.id IN (SELECT MAX(id) FROM scores GROUP BY posting_id)
          AND s.verdict='unscored' AND s.scored_at >= ?""", (since_ts,)).fetchone()["c"]

    from scout.judge.score import backlog_stats
    backlog = backlog_stats(conn)

    orphans = conn.execute("""
        SELECT COUNT(*) c FROM companies c WHERE curated=1 AND status='active'
        AND tier IN ('1','2') AND NOT EXISTS
        (SELECT 1 FROM boards b WHERE b.company_id=c.id AND b.enabled=1)"""
    ).fetchone()["c"]

    delivery_failures = conn.execute("""
        SELECT payload_json, ts FROM events
        WHERE kind IN ('alert_failed','heartbeat_push_failed','digest_failed')
          AND ts >= ? ORDER BY id DESC LIMIT 5""", (since_ts,)).fetchall()

    return {
        "new_scores": [dict(r) for r in new_scores],
        "overdue": [dict(r) for r in overdue],
        "score_deadlines": [dict(r) for r in score_deadlines],
        "hot_open": [dict(r) for r in hot_open],
        "deadlines": [dict(r) for r in deadlines],
        "decayed": [dict(r) for r in decayed],
        "closed": [{"company": r["company"],
                    **(json.loads(r["payload_json"] or "{}"))} for r in closed],
        "failing": [{"company": r["company"], "ts": r["ts"],
                     **(json.loads(r["payload_json"] or "{}"))} for r in failing],
        "proposals": [dict(r) for r in proposals],
        "triggers": [json.loads(r["payload_json"] or "{}") for r in triggers],
        "unscored": unscored,
        "backlog": backlog,
        "orphans": orphans,
        "delivery_failures": [dict(r) for r in delivery_failures],
        "date": datetime.now().astimezone().strftime("%A %d %B %Y"),
    }


def _days_until(value):
    """Days from now to an ISO date, or None if it will not parse. A single
    malformed model date must never take down both alert channels."""
    try:
        return (datetime.strptime(value, "%Y-%m-%d").replace(
            tzinfo=timezone.utc) - _now()).days
    except (TypeError, ValueError):
        return None


def _key(kind, text, url):
    import hashlib
    return hashlib.sha256(f"{kind}|{url}|{text[:120]}".encode()).hexdigest()[:16]


def red_items(facts: dict) -> list[dict]:
    """The single RED definition. Both the digest and the phone push consume
    this, so the two channels can never disagree about what is urgent.

    Sort bands: overdue, real deadlines, hot postings, decayed threads,
    triggers, manual-watch reminders. Manual watch sits last because those are
    self-set placeholder dates and must never crowd out a live posting.
    """
    red = []
    for d in facts["overdue"]:
        days = _days_until(d["deadline"])
        red.append({"kind": "overdue", "sort": (0, 0),
                    "text": f"OVERDUE: {d['company'] or 'General'} deadline was "
                            f"{d['deadline']}"
                            + (f", {abs(days)} days ago" if days is not None else "")
                            + f", still not marked applied. "
                              f"{d['next_action'] or ''}".rstrip(),
                    "url": DASHBOARD + "/pipeline"})
    for d in facts["deadlines"]:
        days = _days_until(d["deadline"])
        if days is None:
            continue
        manual = (d["kind"] or "") == "manual_watch"
        red.append({"kind": "manual_watch" if manual else "deadline",
                    "sort": (5, days) if manual else (1, days),
                    "text": f"{d['company'] or 'General'} deadline {d['deadline']} "
                            f"({max(days, 0)} days): {d['next_action'] or ''}".strip(),
                    "url": DASHBOARD + "/calendar"})
    for s in facts.get("score_deadlines", []):
        days = _days_until(s["deadline_date"])
        if days is None:
            continue
        red.append({"kind": "deadline", "sort": (1, days),
                    "text": f"{s['company'] or 'Unknown'}: {s['title']} closes "
                            f"{s['deadline_date']} ({max(days, 0)} days), variant "
                            f"{s['resume_variant']}",
                    "url": s["url"]})
    for s in facts.get("hot_open", []):
        detail = (f"{s['score']}/10" if s.get("jd_present")
                  else f"{s['score']}/10, JD not yet read")
        red.append({"kind": "hot_posting", "sort": (2, -(s.get("score") or 0)),
                    "text": f"{s['company']}: {s['title']} scored {detail}, "
                            f"variant {s['resume_variant']}",
                    "url": s["url"]})
    for ct in facts["decayed"]:
        red.append({"kind": "decay", "sort": (3, 0),
                    "text": f"Warm thread decaying: {ct['name']} at "
                            f"{ct['company'] or 'unknown'} (state {ct['state']}, "
                            f"due {ct['next_touch_due'][:10]})",
                    "url": DASHBOARD + "/contacts"})
    for t in facts["triggers"]:
        red.append({"kind": "trigger", "sort": (4, 0),
                    "text": t.get("text", "Watchlist trigger fired"),
                    "url": DASHBOARD + "/system"})
    seen, out = set(), []
    for r in sorted(red, key=lambda r: r["sort"]):
        if r["text"] in seen:
            continue
        seen.add(r["text"])
        r["key"] = _key(r["kind"], r["text"], r["url"])
        out.append(r)
    return out


def render_digest(conn, since_ts: str, narrative: str | None = None):
    facts = collect_facts(conn, since_ts)
    red = red_items(facts)
    ctx = {**facts, "red": red, "narrative": narrative, "dashboard": DASHBOARD,
           "quiet": not (red or facts["new_scores"] or facts["closed"]
                         or facts["proposals"] or facts["failing"]
                         or facts.get("backlog", {}).get("pending"))}
    html = _env.get_template("digest.html.j2").render(**ctx)
    text = _env.get_template("digest.txt.j2").render(**ctx)
    return html, text, red
