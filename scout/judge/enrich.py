"""Company enrichment dossiers (web-researched)."""
from datetime import datetime, timedelta, timezone

from scout import db
from scout.judge import profile, runner, schemas

STALE_DAYS = 30
RESEARCH_TOOLS = ("WebSearch", "WebFetch")


def enrich_company(conn, company_id) -> bool:
    comp = conn.execute("SELECT * FROM companies WHERE id=?", (company_id,)).fetchone()
    if comp is None:
        return False
    context = {
        "company": {k: comp[k] for k in
                    ("name", "category", "tier", "channel", "sponsorship",
                     "funding", "team_size", "thesis", "triggers")},
        "profile": profile.load_redacted(),
    }
    out = runner.run_prompt(conn, "enrich", context, schemas.ENRICH,
                            tools=RESEARCH_TOOLS)
    if out is None:
        return False
    stale_after = (datetime.now(timezone.utc) + timedelta(days=STALE_DAYS)
                   ).strftime("%Y-%m-%dT%H:%M:%SZ")
    import json as _json
    with conn:
        conn.execute(
            "UPDATE companies SET sponsorship=?, funding=COALESCE(?, funding), "
            "team_size=COALESCE(?, team_size), channel=?, "
            "triggers=COALESCE(?, triggers), dossier_stale_after=?, "
            "updated_at=datetime('now') WHERE id=?",
            (out["sponsorship"], out.get("funding"), out.get("team_size"),
             out["channel"], out.get("triggers"), stale_after, company_id))
        conn.execute(
            "INSERT INTO dossiers (company_id, kind, content_md, sources_json, stale_after) "
            "VALUES (?, 'company', ?, ?, ?)",
            (company_id, out["dossier_md"], _json.dumps(out.get("sources", [])),
             stale_after))
    db.record_event(conn, "dossier_added", company_id=company_id,
                    dossier_kind="company")
    return True


def stale_companies(conn, limit=10):
    return conn.execute(
        "SELECT * FROM companies WHERE curated=1 AND status='active' "
        "AND tier IN ('1','2') AND (dossier_stale_after IS NULL "
        "OR dossier_stale_after < datetime('now')) "
        "ORDER BY CASE tier WHEN '1' THEN 0 ELSE 1 END, updated_at LIMIT ?",
        (limit,)).fetchall()
