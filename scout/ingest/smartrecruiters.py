"""SmartRecruiters public postings API."""
import json

from scout.ingest.base import http_get_json
from scout.models import Posting, TruncatableList


def parse(data, company: str) -> list[Posting]:
    out = []
    for j in data.get("content", []):
        out.append(Posting(
            external_id=str(j["id"]),
            title=j.get("name", ""),
            location=(j.get("location") or {}).get("city", ""),
            url=f"https://jobs.smartrecruiters.com/{company}/{j['id']}",
            raw={"releasedDate": j.get("releasedDate"),
                 "department": (j.get("department") or {}).get("label")},
        ))
    return out


def fetch_jd(endpoint: str, external_id: str) -> str | None:
    """SmartRecruiters list API carries no description; the detail endpoint does."""
    from scout.ingest.base import strip_html
    data, _ = http_get_json(f"{endpoint.rstrip('/')}/{external_id}")
    sections = ((data or {}).get("jobAd") or {}).get("sections") or {}
    parts = []
    for key in ("companyDescription", "jobDescription", "qualifications",
                "additionalInformation"):
        text = (sections.get(key) or {}).get("text")
        if text:
            parts.append(strip_html(text))
    return "\n\n".join(parts) or None


def fetch(board):
    params = json.loads(board.get("params_json") or "{}")
    company = params.get("company", "")
    limit = int(params.get("limit", 100))
    out, offset = [], 0
    for _ in range(int(params.get("max_pages", 5))):
        url = f"{board['endpoint']}?limit={limit}&offset={offset}"
        data, _ = http_get_json(url)
        batch = parse(data, company)
        out.extend(batch)
        offset += limit
        if offset >= int(data.get("totalFound", 0)) or not batch:
            break
    else:
        if offset < int(data.get("totalFound", 0)):
            return TruncatableList(out, True), None
    return out, None
