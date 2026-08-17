"""Lever v0 postings API."""
from scout.ingest.base import http_get_json
from scout.models import Posting


def parse(data) -> list[Posting]:
    out = []
    for j in data:
        cats = j.get("categories") or {}
        out.append(Posting(
            external_id=str(j["id"]),
            title=j.get("text", ""),
            location=cats.get("location", ""),
            url=j.get("hostedUrl", ""),
            description=j.get("descriptionPlain") or "",
            raw={"team": cats.get("team"), "commitment": cats.get("commitment"),
                 "createdAt": j.get("createdAt")},
        ))
    return out


def fetch(board):
    data, etag = http_get_json(board["endpoint"], etag=board.get("etag"))
    if data is None:
        return None, etag
    return parse(data), etag
