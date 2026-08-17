"""Heartbeat to a secret gist so the cloud safety net can detect silence."""
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from scout import db

HEARTBEAT_FILE = Path("~/.scout/heartbeat.json").expanduser()


# The heartbeat leaves the machine: it is pushed to a gist and its URL is handed
# to a third-party cloud agent. Treat it as PUBLIC. Company name and date are
# enough for the safety net to remind him; free text never goes in, because the
# ledger's next_action carries visa, I-20 and CIP-code context.
DENY = ("isss", "i-20", "opt", "cip", "f-1", "visa", "sponsor", "gpa",
        "salary", "immigration", "green card")


def _safe_deadlines(conn) -> list[dict]:
    rows = conn.execute("""
        SELECT c.name, a.deadline FROM applications a
        LEFT JOIN companies c ON c.id=a.company_id
        WHERE a.deadline IS NOT NULL AND a.deadline >= date('now')
          AND a.deadline <= date('now', '+10 days')
          AND a.status NOT IN ('applied','rejected','passed','offer')
        ORDER BY a.deadline""").fetchall()
    out = []
    for r in rows:
        name = (r["name"] or "").strip()
        if any(word in name.lower() for word in DENY):
            name = "a tracked company"
        out.append({"company": name or "unnamed", "deadline": r["deadline"]})
    return out


def write_heartbeat(conn) -> dict:
    payload = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "open_postings": conn.execute(
            "SELECT COUNT(*) c FROM postings WHERE closed_at IS NULL").fetchone()["c"],
        "upcoming_deadlines": _safe_deadlines(conn),
    }
    HEARTBEAT_FILE.parent.mkdir(parents=True, exist_ok=True)
    HEARTBEAT_FILE.write_text(json.dumps(payload, indent=1))
    db.set_meta(conn, "heartbeat", payload["ts"])
    db.record_event(conn, "heartbeat")
    return payload


def push_gist(conn) -> str | None:
    """Create or update the secret heartbeat gist. Returns raw URL or None."""
    gist_id = db.get_meta(conn, "heartbeat_gist_id")
    try:
        if not gist_id:
            # secret is the default; older gh has no --secret flag
            result = subprocess.run(
                ["gh", "gist", "create", str(HEARTBEAT_FILE)],
                capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                return None
            gist_id = result.stdout.strip().rstrip("/").split("/")[-1]
            db.set_meta(conn, "heartbeat_gist_id", gist_id)
        else:
            result = subprocess.run(
                ["gh", "api", f"gists/{gist_id}", "-X", "PATCH",
                 "-F", f"files[heartbeat.json][content]=@{HEARTBEAT_FILE}"],
                capture_output=True, text=True, timeout=30)
            if result.returncode != 0:
                return None
        raw = subprocess.run(
            ["gh", "api", f"gists/{gist_id}", "--jq",
             '.files["heartbeat.json"].raw_url'],
            capture_output=True, text=True, timeout=30)
        url = raw.stdout.strip() if raw.returncode == 0 else None
        if url and "/raw/" in url:
            # drop the revision hash so the URL always serves the latest write
            url = url.split("/raw/")[0] + "/raw/heartbeat.json"
        if url:
            db.set_meta(conn, "heartbeat_gist_raw", url)
        return url
    except (OSError, subprocess.TimeoutExpired):
        return None


def beat(conn) -> str | None:
    """Write the heartbeat and push it. The push outcome is recorded separately
    from the local write: 'a poll finished' is not the same fact as 'the cloud
    safety net can still see us'."""
    write_heartbeat(conn)
    url = push_gist(conn)
    if url:
        db.set_meta(conn, "heartbeat_gist_pushed_at", db.now())
        db.record_event(conn, "heartbeat_pushed")
    else:
        db.record_event(conn, "heartbeat_push_failed",
                        last_ok=db.get_meta(conn, "heartbeat_gist_pushed_at"))
    return url
