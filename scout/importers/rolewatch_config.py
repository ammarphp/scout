"""Import the legacy rolewatch config.json (boards + companies)."""
import json
from pathlib import Path

from scout.importers.endpoints import board_endpoint, ensure_board, upsert_company
from scout.ingest import slugify


def import_config(conn, path) -> int:
    cfg = json.loads(Path(path).read_text())
    n = 0
    with conn:
        for src in cfg.get("sources", []):
            name = src["company"]
            slug = slugify(name)
            cid = upsert_company(conn, name, slug, curated=1, source="rolewatch")
            endpoint, params = board_endpoint(
                src["ats"], token=src.get("token"), host=src.get("host"),
                tenant=src.get("tenant"), site=src.get("site"))
            ensure_board(conn, cid, src["ats"], endpoint, params)
            n += 1
    return n
