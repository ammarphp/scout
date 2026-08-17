"""Cloud safety net: the prompt for a daily scheduled cloud agent.

The board list and title tokens are BUILT from the Candidate Pack at deploy
time (tier-1 universe boards + the pack's title families), so the deployed
prompt tracks the user's own search, not anyone else's.
"""
import json

from scout import config, db

PROMPT_TEMPLATE = """\
You are the daily cloud safety net for a local job-scouting system. Send at
most ONE ntfy notification per run, to https://ntfy.sh/{ntfy_topic} only.
Never email, never post anywhere else, never take any other action. Keep the
run under 6 minutes. Use only web fetches; do not read or modify local files.

IMPORTANT ORDERING: run steps 2 and 3 EVERY time, even when step 1 detects
silence. The board backstop is the whole point of this task; a silence alert
must never replace it. Collect everything worth reporting, then send ONE
notification combining the findings (silence first, then deadlines, then
postings).

1. SILENCE CHECK. Fetch {gist_url} — a heartbeat JSON with a "ts" field in
   UTC. If the fetch fails, or ts is more than 36 hours old, note "LOCAL
   SYSTEM SILENT since <ts>" for the notification. Then CONTINUE to step 2.

2. DEADLINES. If the heartbeat was readable, check its upcoming_deadlines
   list (each entry has company and deadline). Note any deadline within 3
   days.

3. BOARD BACKSTOP (public JSON APIs, no auth):
{board_lines}
   Look ONLY for titles containing: {title_tokens}.
   Note any match that looks accessible to this candidate, with title and
   URL.
{blind_spots}
4. If nothing was noted in any step, send nothing at all.
"""


def prompt_hash(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def build_prompt(conn, mark_deployed=False) -> str | None:
    gist = db.get_meta(conn, "heartbeat_gist_raw")
    topic = config.get("SCOUT_NTFY_TOPIC")
    if not gist or not topic:
        return None
    text = PROMPT_TEMPLATE.format(gist_url=gist, ntfy_topic=topic,
                                  board_lines=_board_lines(conn),
                                  title_tokens=_title_tokens(),
                                  blind_spots=_blind_spots(conn))
    if mark_deployed:
        db.set_meta(conn, "cloudnet_prompt_sha", prompt_hash(text))
        db.set_meta(conn, "cloudnet_deployed_at", db.now())
    return text


def deployed_is_current(conn) -> bool:
    """False when cloudnet.py has changed since the prompt was last deployed:
    the safety net is only a backstop if what is running matches the source."""
    stored = db.get_meta(conn, "cloudnet_prompt_sha")
    if not stored:
        return False
    current = build_prompt(conn)
    return bool(current) and prompt_hash(current) == stored


_API = {
    "greenhouse": "https://api.greenhouse.io/v1/boards/{tok}/embed/jobs",
    "lever": "https://api.lever.co/v0/postings/{tok}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{tok}",
}


def _board_lines(conn, cap: int = 6) -> str:
    rows = conn.execute("""
        SELECT b.ats, b.endpoint FROM boards b
        JOIN companies c ON c.id = b.company_id
        WHERE c.tier = '1' AND c.curated = 1 AND b.enabled = 1
        ORDER BY c.name LIMIT ?""", (cap,)).fetchall()
    lines = [f"   - {r['endpoint']}" for r in rows]
    return "\n".join(lines) or "   - (no tier-1 boards configured)"


def _title_tokens(cap: int = 10) -> str:
    from scout import candidate
    c = candidate.load()
    toks = []
    cohort = (c.constraints or {}).get("cohort", {})
    if cohort.get("type") == "new_grad":
        toks += ["new grad", str(cohort.get("graduation_year", ""))]
    fams = (c.targets or {}).get("title_families", [])[:cap]
    toks += [f.replace("\\b", "").replace("\\", "") for f in fams[:6]]
    return ", ".join(x for x in toks if x)


def _blind_spots(conn) -> str:
    rows = conn.execute("""
        SELECT c.name FROM boards b JOIN companies c ON c.id = b.company_id
        WHERE b.acknowledged_failure = 1 AND c.curated = 1""").fetchall()
    if not rows:
        return ""
    names = ", ".join(r["name"] for r in rows)
    return (f"3b. These boards are known-broken for the local poller and are "
            f"its blind spots: {names}. Check each company's careers site by "
            f"web search; a live opening matching the tokens above is exactly "
            f"what the local system cannot see — POST one ntfy alert.\n")
