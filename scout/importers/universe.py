"""Load the curated universe from the candidate pack."""
import json
from pathlib import Path

from scout.importers.endpoints import board_endpoint, ensure_board, upsert_company
from scout.ingest import slugify


def load_universe(conn, path, reassert=False) -> int:
    """Load the curated universe. With reassert=True, tier and channel are
    forced to the seed values, undoing drift from older importers."""
    entries = json.loads(Path(path).read_text())
    if isinstance(entries, dict):
        entries = entries.get("companies", [])
    n = 0
    with conn:
        if reassert:
            for e in entries:
                slug = e.get("slug") or slugify(e["name"])
                if e.get("tier"):
                    conn.execute(
                        "UPDATE companies SET tier=?, channel=COALESCE(?, channel), "
                        "updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE slug=?",
                        (e["tier"], e.get("channel"), slug))
        for e in entries:
            slug = e.get("slug") or slugify(e["name"])
            cid = upsert_company(
                conn, e["name"], slug,
                category=e.get("category"), tier=e.get("tier"),
                channel=e.get("channel"), sponsorship=e.get("sponsorship"),
                thesis=e.get("thesis"), hq=e.get("hq"),
                triggers=e.get("triggers"), curated=1, source="universe")
            if e.get("ats") and (e.get("token") or e.get("host")):
                endpoint, params = board_endpoint(
                    e["ats"], token=e.get("token"), host=e.get("host"),
                    tenant=e.get("tenant"), site=e.get("site"))
                ensure_board(conn, cid, e["ats"], endpoint, params)
            n += 1
    return n
