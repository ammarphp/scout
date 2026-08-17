"""Generic JSON feed adapter, mapped via board params."""
import json

from scout.ingest.base import http_get_json
from scout.models import Posting


def parse(data, params: dict) -> list[Posting]:
    items = data
    for key in (params.get("items_path") or "").split("."):
        if key:
            items = items[key]
    out = []
    for j in items:
        out.append(Posting(
            external_id=str(j[params.get("id_key", "id")]),
            title=str(j.get(params.get("title_key", "title"), "")),
            location=str(j.get(params.get("location_key", "location"), "") or ""),
            url=str(j.get(params.get("url_key", "url"), "")),
            company_name=str(j.get(params.get("company_key", ""), "") or ""),
            raw={},
        ))
    return out


def fetch(board):
    params = json.loads(board.get("params_json") or "{}")
    data, etag = http_get_json(board["endpoint"], etag=board.get("etag"))
    if data is None:
        return None, etag
    return parse(data, params), etag
