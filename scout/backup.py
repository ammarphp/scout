"""Online-safe database backups.

The DB is the only thing here that cannot be regenerated: curated tiers,
aliases, warm-thread decay timers, the dated ledger, every score and every
dashboard action. Copying the file is unsafe under WAL, so use VACUUM INTO,
which produces a consistent snapshot without stopping the writer.
"""
from datetime import datetime, timezone
from pathlib import Path

from scout import db

BACKUP_DIR = Path("~/.scout/backups").expanduser()
KEEP_DAILY = 14


def run(conn) -> Path:
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path = BACKUP_DIR / f"scout-{day}.db"
    if path.exists():
        path.unlink()
    conn.execute("VACUUM INTO ?", (str(path),))
    prune()
    db.record_event(conn, "backup_written", path=str(path),
                    bytes=path.stat().st_size)
    return path


def prune(keep=KEEP_DAILY) -> int:
    files = sorted(BACKUP_DIR.glob("scout-*.db"), reverse=True)
    removed = 0
    for old in files[keep:]:
        try:
            old.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def latest() -> Path | None:
    files = sorted(BACKUP_DIR.glob("scout-*.db"), reverse=True)
    return files[0] if files else None
