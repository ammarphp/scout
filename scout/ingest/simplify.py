"""SimplifyJobs New-Grad-Positions aggregate feed."""
from scout.ingest.base import http_get_json
from scout.models import Posting


def parse(data) -> list[Posting]:
    out = []
    for j in data:
        if not j.get("active"):
            continue
        out.append(Posting(
            external_id=str(j["id"]),
            title=j.get("title", ""),
            location=", ".join(j.get("locations") or []),
            url=j.get("url", ""),
            company_name=j.get("company_name", ""),
            raw={"sponsorship": j.get("sponsorship"), "category": j.get("category"),
                 "date_posted": j.get("date_posted"), "source": j.get("source")},
        ))
    return out


def fetch(board):
    data, etag = http_get_json(board["endpoint"], etag=board.get("etag"))
    if data is None:
        return None, etag
    return parse(data), etag
