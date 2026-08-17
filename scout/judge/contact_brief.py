"""Contact research briefs from public sources only."""
import json

from scout import db
from scout.judge import profile, runner, schemas

RESEARCH_TOOLS = ("WebSearch", "WebFetch")


def generate(conn, company_id) -> bool:
    comp = conn.execute("SELECT * FROM companies WHERE id=?", (company_id,)).fetchone()
    if comp is None:
        return False
    existing = [r["name"] for r in conn.execute(
        "SELECT name FROM contacts WHERE company_id=?", (company_id,))]
    context = {
        "company": {k: comp[k] for k in ("name", "category", "channel", "thesis")},
        "already_known_contacts": existing,
        "profile": profile.load_redacted(),
    }
    out = runner.run_prompt(conn, "contact_brief", context, schemas.BRIEF,
                            tools=RESEARCH_TOOLS)
    if out is None:
        return False
    with conn:
        conn.execute(
            "INSERT INTO dossiers (company_id, kind, content_md, sources_json) "
            "VALUES (?, 'contact_brief', ?, ?)",
            (company_id, out["brief_md"],
             json.dumps([c.get("source_urls") or [] for c in out["contacts"]])))
        for c in out["contacts"]:
            if c["name"] in existing:
                continue
            conn.execute(
                "INSERT INTO contacts (company_id, name, title, affinities, "
                "email_pattern, source_urls, state, created_by) "
                "VALUES (?, ?, ?, ?, ?, ?, 'identified', 'scout')",
                (company_id, c["name"], c.get("title"), c.get("affinities"),
                 c.get("email_pattern"), json.dumps(c.get("source_urls") or [])))
    db.record_event(conn, "dossier_added", company_id=company_id,
                    dossier_kind="contact_brief", contacts=len(out["contacts"]))
    return True
