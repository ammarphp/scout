"""Workday cxs jobs API (POST, paginated)."""
import json

from scout.ingest.base import http_post_json
from scout.models import Posting, TruncatableList


def parse(data, public_base: str) -> list[Posting]:
    out = []
    for j in data.get("jobPostings", []):
        path = j.get("externalPath", "")
        bullets = j.get("bulletFields") or []
        out.append(Posting(
            external_id=str(bullets[0]) if bullets else path,
            title=j.get("title", ""),
            location=j.get("locationsText", ""),
            url=public_base.rstrip("/") + path,
            raw={"postedOn": j.get("postedOn")},
        ))
    return out


def fetch_jd(endpoint: str, posting_url: str) -> str | None:
    """Fetch one posting's JD via the cxs detail endpoint.

    endpoint: .../wday/cxs/{tenant}/{site}/jobs ; posting_url: public_base + /job/...
    """
    from scout.ingest.base import http_get_json, strip_html
    marker = "/job/"
    if marker not in posting_url:
        return None
    path = posting_url[posting_url.index(marker):]
    detail_url = endpoint[:-len("/jobs")] + path
    data, _ = http_get_json(detail_url)
    info = (data or {}).get("jobPostingInfo") or {}
    return strip_html(info.get("jobDescription", "")) or None


def fetch(board):
    params = json.loads(board.get("params_json") or "{}")
    public_base = params.get("public_base") or board["endpoint"]
    limit = int(params.get("limit", 20))
    max_pages = int(params.get("max_pages", 5))
    search_texts = params.get("search_texts") or [""]

    seen, out = set(), []
    truncated = False
    for text in search_texts:
        total = None
        complete = False
        for page in range(max_pages):
            data = http_post_json(board["endpoint"], {
                "searchText": text, "limit": limit, "offset": page * limit,
                "appliedFacets": params.get("appliedFacets", {}),
            })
            total = data.get("total", total)
            batch = parse(data, public_base)
            for p in batch:
                if p.external_id not in seen:
                    seen.add(p.external_id)
                    out.append(p)
            if len(data.get("jobPostings", [])) < limit:
                # A short page is the only proof this search text is exhausted.
                complete = True
                break
        # Fail CLOSED: a fetch is complete only when a short page ended it and,
        # where the tenant reports a total, we actually reached it. Anything
        # else is partial, and closures must not be computed from it.
        if not complete:
            truncated = True
        elif total is not None and len(seen) < int(total):
            truncated = True
    return TruncatableList(out, truncated), None  # workday has no etag
