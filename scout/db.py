"""SQLite spine. Single source of truth for the scout platform."""
import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_PATH = Path(os.environ.get("SCOUT_DB", "~/.scout/scout.db")).expanduser()

DDL_V1 = """
CREATE TABLE companies (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    slug TEXT NOT NULL UNIQUE,
    category TEXT,
    tier TEXT CHECK (tier IN ('1','2','3','watch','blocked') OR tier IS NULL),
    channel TEXT CHECK (channel IN ('portal','apply_note','cold','network','watch') OR channel IS NULL),
    sponsorship TEXT DEFAULT 'unknown',
    sponsorship_evidence TEXT,
    hq TEXT,
    funding TEXT,
    team_size TEXT,
    thesis TEXT,
    triggers TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    curated INTEGER NOT NULL DEFAULT 1,
    source TEXT,
    dossier_stale_after TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE TABLE boards (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    ats TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    params_json TEXT,
    etag TEXT,
    last_polled_at TEXT,
    last_ok_at TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    acknowledged_failure INTEGER NOT NULL DEFAULT 0,
    notes TEXT
);
CREATE TABLE postings (
    id INTEGER PRIMARY KEY,
    board_id INTEGER NOT NULL REFERENCES boards(id),
    company_id INTEGER REFERENCES companies(id),
    external_id TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT,
    url TEXT,
    jd_text TEXT,
    jd_fetched_at TEXT,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    closed_at TEXT,
    posted_at TEXT,
    posted_at_kind TEXT,
    excluded_reason TEXT,
    raw_json TEXT,
    UNIQUE (board_id, external_id)
);
CREATE TABLE scores (
    id INTEGER PRIMARY KEY,
    posting_id INTEGER NOT NULL REFERENCES postings(id),
    score INTEGER,
    verdict TEXT NOT NULL CHECK (verdict IN ('apply_now','judgment','skip','killed','unscored')),
    kill_reason TEXT,
    resume_variant TEXT,
    rationale TEXT,
    lead_bullets TEXT,
    deadline_date TEXT,
    prompt_version TEXT,
    model TEXT,
    scored_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE TABLE contacts (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    name TEXT NOT NULL,
    title TEXT,
    state TEXT NOT NULL DEFAULT 'identified',
    affinities TEXT,
    email TEXT,
    email_pattern TEXT,
    source_urls TEXT,
    cadence_days INTEGER,
    last_touch_at TEXT,
    next_touch_due TEXT,
    notes TEXT,
    created_by TEXT DEFAULT 'user',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE TABLE applications (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    posting_id INTEGER REFERENCES postings(id),
    status TEXT NOT NULL DEFAULT 'watching',
    variant_sent TEXT,
    applied_at TEXT,
    deadline TEXT,
    next_action TEXT,
    next_action_due TEXT,
    notes TEXT,
    kind TEXT NOT NULL DEFAULT 'application',
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
CREATE TABLE events (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    company_id INTEGER,
    posting_id INTEGER,
    contact_id INTEGER,
    payload_json TEXT
);
CREATE TABLE dossiers (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    contact_id INTEGER REFERENCES contacts(id),
    kind TEXT NOT NULL,
    content_md TEXT,
    sources_json TEXT,
    generated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    stale_after TEXT,
    status TEXT NOT NULL DEFAULT 'fresh'
);
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE INDEX idx_postings_company ON postings(company_id);
CREATE INDEX idx_postings_open ON postings(closed_at) WHERE closed_at IS NULL;
CREATE INDEX idx_postings_posted ON postings(posted_at);
CREATE INDEX idx_scores_posting ON scores(posting_id);
CREATE INDEX idx_events_ts ON events(ts);
CREATE INDEX idx_events_kind ON events(kind);
"""

# v2: normalize legacy 'YYYY-MM-DD HH:MM:SS' timestamps written by the old
# datetime('now') defaults to ISO-Z, so every cutoff comparison is sound.
DDL_V2 = """
UPDATE scores SET scored_at = replace(scored_at, ' ', 'T') || 'Z'
  WHERE scored_at LIKE '____-__-__ __:__:__';
UPDATE companies SET created_at = replace(created_at, ' ', 'T') || 'Z'
  WHERE created_at LIKE '____-__-__ __:__:__';
UPDATE companies SET updated_at = replace(updated_at, ' ', 'T') || 'Z'
  WHERE updated_at LIKE '____-__-__ __:__:__';
UPDATE contacts SET created_at = replace(created_at, ' ', 'T') || 'Z'
  WHERE created_at LIKE '____-__-__ __:__:__';
UPDATE contacts SET updated_at = replace(updated_at, ' ', 'T') || 'Z'
  WHERE updated_at LIKE '____-__-__ __:__:__';
UPDATE applications SET updated_at = replace(updated_at, ' ', 'T') || 'Z'
  WHERE updated_at LIKE '____-__-__ __:__:__';
UPDATE dossiers SET generated_at = replace(generated_at, ' ', 'T') || 'Z'
  WHERE generated_at LIKE '____-__-__ __:__:__';
"""

# v3: jd_present marks scores produced without a JD so they can be rescored
# once the JD arrives. Existing rows are assumed JD-less only where the
# posting still has no jd_text.
DDL_V3 = """
ALTER TABLE scores ADD COLUMN jd_present INTEGER NOT NULL DEFAULT 0;
UPDATE scores SET jd_present = 1 WHERE posting_id IN
  (SELECT id FROM postings WHERE jd_text IS NOT NULL AND jd_text != '');
"""

# v4: alias table so aggregate feeds resolve onto curated companies instead of
# creating shadow duplicates. Appended rather than folded into v1, because an
# already-applied migration never re-runs on an existing database.
DDL_V4 = """
CREATE TABLE company_aliases (
    alias_slug TEXT PRIMARY KEY,
    company_id INTEGER NOT NULL REFERENCES companies(id)
);
"""

# v5: applications.kind distinguishes a real deadline from a self-set manual
# watch reminder, so placeholders can never outrank a live posting in RED.
DDL_V5 = """
ALTER TABLE applications ADD COLUMN kind TEXT NOT NULL DEFAULT 'application';
UPDATE applications SET kind='manual_watch'
  WHERE notes LIKE 'manual watch%';
"""

# v6: SQLite cannot alter a column default in place, so the tables created
# under the original DDL still default to datetime('now'). Rebuild them.
DDL_V6 = """
CREATE TABLE scores_new (
    id INTEGER PRIMARY KEY,
    posting_id INTEGER NOT NULL REFERENCES postings(id),
    score INTEGER,
    verdict TEXT NOT NULL CHECK (verdict IN ('apply_now','judgment','skip','killed','unscored')),
    kill_reason TEXT,
    resume_variant TEXT,
    rationale TEXT,
    lead_bullets TEXT,
    deadline_date TEXT,
    prompt_version TEXT,
    model TEXT,
    jd_present INTEGER NOT NULL DEFAULT 0,
    scored_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
INSERT INTO scores_new SELECT id, posting_id, score, verdict, kill_reason,
    resume_variant, rationale, lead_bullets, deadline_date, prompt_version,
    model, jd_present, scored_at FROM scores;
DROP TABLE scores;
ALTER TABLE scores_new RENAME TO scores;
CREATE INDEX idx_scores_posting ON scores(posting_id);
"""

# v7: rebuild the remaining tables created under the original DDL so their
# column defaults are ISO-Z too. Fresh databases already match; this brings a
# migrated database to an identical schema.
DDL_V7 = """
CREATE TABLE companies_new (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    slug TEXT NOT NULL UNIQUE,
    category TEXT,
    tier TEXT CHECK (tier IN ('1','2','3','watch','blocked') OR tier IS NULL),
    channel TEXT CHECK (channel IN ('portal','apply_note','cold','network','watch') OR channel IS NULL),
    sponsorship TEXT DEFAULT 'unknown',
    sponsorship_evidence TEXT,
    hq TEXT,
    funding TEXT,
    team_size TEXT,
    thesis TEXT,
    triggers TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    curated INTEGER NOT NULL DEFAULT 1,
    source TEXT,
    dossier_stale_after TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
INSERT INTO companies_new SELECT id, name, slug, category, tier, channel,
    sponsorship, sponsorship_evidence, hq, funding, team_size, thesis, triggers,
    status, curated, source, dossier_stale_after, created_at, updated_at
    FROM companies;
DROP TABLE companies;
ALTER TABLE companies_new RENAME TO companies;
CREATE TABLE contacts_new (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    name TEXT NOT NULL,
    title TEXT,
    state TEXT NOT NULL DEFAULT 'identified',
    affinities TEXT,
    email TEXT,
    email_pattern TEXT,
    source_urls TEXT,
    cadence_days INTEGER,
    last_touch_at TEXT,
    next_touch_due TEXT,
    notes TEXT,
    created_by TEXT DEFAULT 'user',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
INSERT INTO contacts_new SELECT id, company_id, name, title, state, affinities,
    email, email_pattern, source_urls, cadence_days, last_touch_at,
    next_touch_due, notes, created_by, created_at, updated_at FROM contacts;
DROP TABLE contacts;
ALTER TABLE contacts_new RENAME TO contacts;
CREATE TABLE applications_new (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    posting_id INTEGER REFERENCES postings(id),
    status TEXT NOT NULL DEFAULT 'watching',
    variant_sent TEXT,
    applied_at TEXT,
    deadline TEXT,
    next_action TEXT,
    next_action_due TEXT,
    notes TEXT,
    kind TEXT NOT NULL DEFAULT 'application',
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);
INSERT INTO applications_new SELECT id, company_id, posting_id, status,
    variant_sent, applied_at, deadline, next_action, next_action_due, notes,
    kind, updated_at FROM applications;
DROP TABLE applications;
ALTER TABLE applications_new RENAME TO applications;
CREATE TABLE dossiers_new (
    id INTEGER PRIMARY KEY,
    company_id INTEGER REFERENCES companies(id),
    contact_id INTEGER REFERENCES contacts(id),
    kind TEXT NOT NULL,
    content_md TEXT,
    sources_json TEXT,
    generated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
    stale_after TEXT,
    status TEXT NOT NULL DEFAULT 'fresh'
);
INSERT INTO dossiers_new SELECT id, company_id, contact_id, kind, content_md,
    sources_json, generated_at, stale_after, status FROM dossiers;
DROP TABLE dossiers;
ALTER TABLE dossiers_new RENAME TO dossiers;
"""

# v8: a board whose breakage is known and has a documented backstop can be
# acknowledged, so doctor stays meaningful. An acknowledged board still polls
# and still appears in the digest; it just stops masking NEW failures.
DDL_V8 = """
ALTER TABLE boards ADD COLUMN acknowledged_failure INTEGER NOT NULL DEFAULT 0;
ALTER TABLE boards ADD COLUMN notes TEXT;
"""

# v9: posted_at is when the ADVERT went up, which first_seen cannot tell us
# (everything in a fresh install was first seen today). Drives the age window.
DDL_V9 = """
ALTER TABLE postings ADD COLUMN posted_at TEXT;
CREATE INDEX idx_postings_posted ON postings(posted_at);
"""

# v10: what posted_at MEANS. 'posted' is when the advert went up; 'updated' is
# when it was last edited, which some boards bump constantly. Only a 'posted'
# date proves freshness; both bound staleness.
DDL_V10 = """
ALTER TABLE postings ADD COLUMN posted_at_kind TEXT;
"""

# v11: excluded_reason records an ingest-time filter decision. Excluded
# postings are still stored, so closure detection keeps working and every
# decision stays auditable and reversible.
DDL_V11 = """
ALTER TABLE postings ADD COLUMN excluded_reason TEXT;
CREATE INDEX idx_postings_excluded ON postings(excluded_reason);
"""

# v12: calibration extraction fields on scores, so every clamp is auditable
# and yield analysis can slice by experience floor and cohort.
DDL_V12 = """
ALTER TABLE scores ADD COLUMN experience_floor TEXT;
ALTER TABLE scores ADD COLUMN experience_kind TEXT;
ALTER TABLE scores ADD COLUMN cohort_target TEXT;
ALTER TABLE scores ADD COLUMN domain_gap TEXT;
ALTER TABLE scores ADD COLUMN cap_applied INTEGER;
"""

# v13: URL-resolution bookkeeping. last_verified_at proves a surfaced link was
# recently alive; jd_fetch_attempts caps how long we chase an unresolvable JD
# before parking the posting visibly.
DDL_V13 = """
ALTER TABLE postings ADD COLUMN last_verified_at TEXT;
ALTER TABLE postings ADD COLUMN jd_fetch_attempts INTEGER NOT NULL DEFAULT 0;
"""

# v14: per-score gate evidence. Every kill and every cap claim stores the
# verbatim JD sentence that justified it, so decisions are auditable artifacts
# rather than model assertions.
DDL_V14 = """
ALTER TABLE scores ADD COLUMN gates_json TEXT;
"""

MIGRATIONS = [DDL_V1, DDL_V2, DDL_V3, DDL_V4, DDL_V5, DDL_V6, DDL_V7, DDL_V8,
              DDL_V9, DDL_V10, DDL_V11, DDL_V12, DDL_V13, DDL_V14]


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path=None) -> sqlite3.Connection:
    path = Path(path) if path else DEFAULT_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    _migrate(conn)
    return conn


def _already_applied(conn, stmt: str) -> bool:
    """True when a DDL statement's effect is already present, so a migration
    interrupted between its DDL and its version bump can be safely re-run."""
    import re
    m = re.match(r"\s*CREATE TABLE (\w+)", stmt, re.I)
    if m:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (m.group(1),)).fetchone() is not None
    m = re.match(r"\s*CREATE INDEX (\w+)", stmt, re.I)
    if m:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
            (m.group(1),)).fetchone() is not None
    m = re.match(r"\s*ALTER TABLE (\w+) ADD COLUMN (\w+)", stmt, re.I)
    if m:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({m.group(1)})")}
        return m.group(2) in cols
    m = re.match(r"\s*ALTER TABLE (\w+) RENAME TO (\w+)", stmt, re.I)
    if m:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (m.group(1),)).fetchone() is None
    m = re.match(r"\s*DROP TABLE (\w+)", stmt, re.I)
    if m:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (m.group(1),)).fetchone() is None
    return False  # UPDATEs are written to be naturally idempotent


def _migrate(conn: sqlite3.Connection) -> None:
    """Apply pending migrations atomically.

    executescript() issues an implicit COMMIT, which would land the DDL outside
    the transaction carrying the version bump: an interruption in between left
    the schema ahead of its recorded version and bricked every later connect.
    Statements are executed individually inside one BEGIN IMMEDIATE, and each is
    skipped when its effect is already present.
    """
    have_meta = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
    version = int(get_meta(conn, "schema_version") or 0) if have_meta else 0
    if version >= len(MIGRATIONS):
        return
    # A table rebuild (DROP + RENAME) trips FK constraints on referencing
    # tables, so enforcement is suspended for the migration and verified with
    # foreign_key_check before the version bump. This is SQLite's documented
    # procedure; the pragma cannot be changed inside a transaction.
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        for i, ddl in enumerate(MIGRATIONS[version:], start=version + 1):
            statements = [s.strip() for s in ddl.split(";") if s.strip()]
            conn.execute("BEGIN IMMEDIATE")
            try:
                for stmt in statements:
                    if _already_applied(conn, stmt):
                        continue
                    conn.execute(stmt)
                violations = conn.execute("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise sqlite3.IntegrityError(
                        f"migration {i} left {len(violations)} FK violations")
                conn.execute(
                    "INSERT INTO meta (key, value) VALUES ('schema_version', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(i),))
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def get_meta(conn: sqlite3.Connection, key: str):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    with conn:
        conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


def record_event(conn: sqlite3.Connection, kind: str, company_id=None,
                 posting_id=None, contact_id=None, **payload) -> int:
    with conn:
        cur = conn.execute(
            "INSERT INTO events (ts, kind, company_id, posting_id, contact_id, payload_json) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (now(), kind, company_id, posting_id, contact_id,
             json.dumps(payload) if payload else None))
    return cur.lastrowid
