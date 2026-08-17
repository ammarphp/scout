"""Ashby posting-api job board."""
from scout.ingest.base import http_get_json
from scout.models import Posting


def parse(data) -> list[Posting]:
    out = []
    for j in data.get("jobs", []):
        out.append(Posting(
            external_id=str(j["id"]),
            title=j.get("title", ""),
            location=j.get("location", ""),
            url=j.get("jobUrl") or j.get("applyUrl") or "",
            description=j.get("descriptionPlain") or "",
            raw={"department": j.get("department"), "team": j.get("team"),
                 "publishedAt": j.get("publishedAt"), "isRemote": j.get("isRemote")},
        ))
    return out


def fetch(board):
    data, etag = http_get_json(board["endpoint"], etag=board.get("etag"))
    if data is None:
        return None, etag
    return parse(data), etag
