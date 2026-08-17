"""Weekly discovery: propose new companies for the curated universe."""
import json

from scout import db
from scout.judge import profile, runner, schemas
from scout.ingest import slugify

RESEARCH_TOOLS = ("WebSearch", "WebFetch")


def run_weekly(conn) -> int:
    existing = [r["slug"] for r in conn.execute("SELECT slug FROM companies")]
    declined = [r["content_md"][:80] for r in conn.execute(
        "SELECT content_md FROM dossiers WHERE kind='discovery_proposal' "
        "AND status='declined'")]
    context = {
        "existing_company_slugs": existing,
        "previously_declined": declined,
        "profile": profile.load_redacted(),
    }
    out = runner.run_prompt(conn, "discover", context, schemas.DISCOVER,
                            tools=RESEARCH_TOOLS)
    if out is None:
        return 0
    n = 0
    with conn:
        for p in out["proposals"]:
            slug = slugify(p["name"])
            if slug in existing:
                continue
            pending = conn.execute(
                "SELECT 1 FROM dossiers WHERE kind='discovery_proposal' "
                "AND status='fresh' AND content_md LIKE ?", (f"%[{slug}]%",)).fetchone()
            if pending:
                continue
            content = (f"# Discovery proposal [{slug}]\n\n**{p['name']}** — "
                       f"{p['category']}, suggested tier {p['suggested_tier']}, "
                       f"channel {p['channel']}\n\n{p['evidence']}\n")
            conn.execute(
                "INSERT INTO dossiers (kind, content_md, sources_json, status) "
                "VALUES ('discovery_proposal', ?, ?, 'fresh')",
                (content, json.dumps({"proposal": p})))
            n += 1
    if n:
        db.record_event(conn, "discovery_proposed", count=n)
    return n


def approve_proposal(conn, dossier_id) -> int | None:
    row = conn.execute("SELECT * FROM dossiers WHERE id=?", (dossier_id,)).fetchone()
    if not row or row["kind"] != "discovery_proposal":
        return None
    p = json.loads(row["sources_json"])["proposal"]
    slug = slugify(p["name"])
    from scout.importers.endpoints import upsert_company
    with conn:
        cid = upsert_company(conn, p["name"], slug, category=p["category"],
                             tier=p["suggested_tier"], channel=p["channel"],
                             thesis=p.get("evidence", "")[:400], curated=1,
                             source="discovery")
        conn.execute("UPDATE dossiers SET status='approved', company_id=? WHERE id=?",
                     (cid, dossier_id))
    db.record_event(conn, "discovery_approved", company_id=cid, name=p["name"])
    return cid
