"""Import the speculative watchlist markdown (summary table)."""
import re
from pathlib import Path

from scout.importers.endpoints import upsert_company
from scout.ingest import slugify

CHANNEL_MAP = {
    "COLD": "cold",
    "APPLY+NOTE": "apply_note",
    "APPLY": "portal",
    "NETWORK": "network",
    "WATCH": "watch",
}


def import_watchlist(conn, path) -> int:
    text = Path(path).read_text()
    n = 0
    with conn:
        for line in text.splitlines():
            m = re.match(r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|"
                         r"\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|$", line)
            if not m:
                continue
            name, cluster, money, team, channel_raw = m.groups()
            if name.lower() in ("company", "---") or set(name) <= {"-"}:
                continue
            channel_key = re.sub(r"[\s(,].*$", "", channel_raw.strip()).upper()
            channel = CHANNEL_MAP.get(channel_key)
            if channel is None:
                continue
            tier = "watch" if channel == "watch" else None
            upsert_company(conn, name, slugify(name), category=cluster,
                           funding=money, team_size=team, channel=channel,
                           tier=tier, curated=1, source="watchlist")
            n += 1
    return n
