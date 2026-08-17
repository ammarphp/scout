"""Seed the doctrine's dated ledger (lane 3) and warm-relationship CRM (lane 1).

Contacts are recorded as roles, not private identities: the user fills in real
names in the dashboard. What matters here is that the decay timers exist, so a
warm thread going cold is surfaced instead of silently forgotten.
"""
from datetime import datetime, timedelta, timezone

from scout import db
from scout.ingest import slugify

def _pack() -> dict:
    from scout import candidate
    return candidate.load().doctrine or {}


def DEADLINES_rows():
    return [(d.get("slug"), d.get("date"), d.get("action"), d.get("status"))
            for d in _pack().get("deadline", [])]


def CONTACTS_rows():
    return [(c.get("slug"), c.get("label"), c.get("state"),
             c.get("cadence_days"), c.get("due_in_days"), c.get("note"))
            for c in _pack().get("contact", [])]


def load(conn) -> dict:
    now = datetime.now(timezone.utc)
    stats = {"deadlines": 0, "contacts": 0}
    with conn:
        for slug, deadline, action, status in DEADLINES_rows():
            row = conn.execute("SELECT id FROM companies WHERE slug=?",
                               (slug,)).fetchone()
            if not row:
                continue
            # One dated row per company+deadline: the survey importer also
            # creates calendar rows, and two entries for the same date turn
            # into two RED lines and two push slots for one action.
            exists = conn.execute(
                "SELECT id FROM applications WHERE company_id=? AND "
                "(next_action=? OR (deadline IS NOT NULL AND deadline=?))",
                (row["id"], action, deadline)).fetchone()
            if exists:
                conn.execute(
                    "UPDATE applications SET next_action=?, status=?, kind='application' "
                    "WHERE id=?", (action, status, exists["id"]))
                continue
            conn.execute(
                "INSERT INTO applications (company_id, status, deadline, next_action, "
                "next_action_due) VALUES (?, ?, ?, ?, ?)",
                (row["id"], status, deadline, action, deadline))
            stats["deadlines"] += 1

        for slug, label, state, cadence, due_in, note in CONTACTS_rows():
            row = conn.execute("SELECT id FROM companies WHERE slug=?",
                               (slug,)).fetchone()
            if not row:
                continue
            exists = conn.execute(
                "SELECT id FROM contacts WHERE company_id=? AND name=?",
                (row["id"], label)).fetchone()
            if exists:
                continue
            due = (now + timedelta(days=due_in)).strftime("%Y-%m-%dT%H:%M:%SZ")
            conn.execute(
                "INSERT INTO contacts (company_id, name, state, cadence_days, "
                "next_touch_due, notes, created_by) VALUES (?, ?, ?, ?, ?, ?, 'seed')",
                (row["id"], label, state, cadence, due, note))
            stats["contacts"] += 1
    db.record_event(conn, "doctrine_seeded", **stats)
    return stats
