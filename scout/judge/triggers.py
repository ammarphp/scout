"""Watchlist trigger scan: the producer for trigger_fired events."""
from scout import db
from scout.judge import profile, runner, schemas

RESEARCH_TOOLS = ("WebSearch", "WebFetch")


def run_scan(conn) -> int:
    """Check every company carrying a watch trigger and fire the ones that hit."""
    rows = conn.execute(
        "SELECT id, slug, name, category, triggers, tier, channel FROM companies "
        "WHERE curated=1 AND status='active' AND triggers IS NOT NULL "
        "AND triggers != '' ORDER BY CASE tier WHEN 'watch' THEN 0 WHEN '1' THEN 1 "
        "ELSE 2 END LIMIT 40").fetchall()
    if not rows:
        return 0
    recent = [r["payload_json"] for r in conn.execute(
        "SELECT payload_json FROM events WHERE kind='trigger_fired' "
        "AND ts >= datetime('now','-30 days') ORDER BY id DESC LIMIT 40")]
    context = {
        "companies": [{"slug": r["slug"], "name": r["name"],
                       "category": r["category"], "trigger": r["triggers"]}
                      for r in rows],
        "already_fired_last_30_days": recent,
        "profile": profile.load_redacted(),
    }
    out = runner.run_prompt(conn, "triggers", context, schemas.TRIGGERS,
                            tools=RESEARCH_TOOLS)
    if out is None:
        return 0
    by_slug = {r["slug"]: r["id"] for r in rows}
    n = 0
    for fired in out.get("fired", []):
        cid = by_slug.get(fired.get("company_slug"))
        if not cid:
            continue
        db.record_event(conn, "trigger_fired", company_id=cid,
                        text=fired.get("text", "")[:300],
                        sources=fired.get("sources", [])[:4])
        n += 1
    return n
