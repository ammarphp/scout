"""Jibe/iCIMS careers API (e.g. careers.amd.com/api/jobs)."""
import json

from scout.ingest.base import http_get_json, strip_html
from scout.models import Posting, TruncatableList


def parse(data, public_base: str) -> list[Posting]:
    out = []
    for wrapper in data.get("jobs", []):
        j = wrapper.get("data", wrapper)
        ext = str(j.get("req_id") or j.get("slug") or "")
        out.append(Posting(
            external_id=ext,
            title=j.get("title", ""),
            location=j.get("full_location") or j.get("location_name", ""),
            url=f"{public_base.rstrip('/')}/{j.get('slug') or ext}",
            description=strip_html(j.get("description", "")),
            raw={"category": j.get("category"), "posted_date": j.get("posted_date"),
                 "employment_type": j.get("employment_type")},
        ))
    return out


def fetch(board):
    params = json.loads(board.get("params_json") or "{}")
    public_base = params.get("public_base", board["endpoint"])
    limit = int(params.get("limit", 100))
    max_pages = int(params.get("max_pages", 12))
    out, seen = [], set()
    for page in range(1, max_pages + 1):
        url = f"{board['endpoint']}?page={page}&limit={limit}"
        data, _ = http_get_json(url)
        batch = parse(data, public_base)
        new = [p for p in batch if p.external_id not in seen]
        for p in new:
            seen.add(p.external_id)
        out.extend(new)
        if len(data.get("jobs", [])) < limit:
            break
    else:
        total = data.get("totalCount")
        if total is not None and len(out) < int(total):
            return TruncatableList(out, True), None
    return out, None
