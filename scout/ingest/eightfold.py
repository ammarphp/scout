"""Eightfold careers API. NOTE: some tenants (Micron since ~28 Jul 2026) now
return 403 "Not authorized for PCSX" to non-browser clients; failures surface
through board health rather than being swallowed."""
from scout.ingest.base import http_get_json, strip_html
from scout.models import Posting


def parse(data) -> list[Posting]:
    out = []
    for j in data.get("positions", []):
        locs = j.get("locations") or ([j["location"]] if j.get("location") else [])
        out.append(Posting(
            external_id=str(j["id"]),
            title=j.get("name", ""),
            location=", ".join(locs),
            url=j.get("canonicalPositionUrl", ""),
            description=strip_html(j.get("job_description", "")),
            raw={"t_update": j.get("t_update")},
        ))
    return out


def fetch(board):
    data, etag = http_get_json(board["endpoint"], etag=board.get("etag"))
    if data is None:
        return None, etag
    return parse(data), etag
