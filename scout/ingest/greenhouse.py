"""Greenhouse embed job board API."""
from scout.ingest.base import http_get_json, strip_html
from scout.models import Posting


def parse(data) -> list[Posting]:
    out = []
    for j in data.get("jobs", []):
        out.append(Posting(
            external_id=str(j["id"]),
            title=j.get("title", ""),
            location=(j.get("location") or {}).get("name", ""),
            url=j.get("absolute_url", ""),
            description=strip_html(j.get("content", "")),
            raw={"updated_at": j.get("updated_at"), "departments": j.get("departments")},
        ))
    return out


def fetch(board):
    url = board["endpoint"]
    if "content=true" not in url:
        url += ("&" if "?" in url else "?") + "content=true"
    data, etag = http_get_json(url, etag=board.get("etag"))
    if data is None:
        return None, etag
    return parse(data), etag
