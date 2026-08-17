"""Resolve a posting URL to its real JD, and detect dead links doing it.

The system stored thousands of URLs it never followed: aggregate-feed postings
sat at "JD not fetched" forever, and surfaced postings sometimes linked to
pages that no longer exist. Both are one defect. Most job URLs identify their
ATS by shape, and every major ATS has a public detail endpoint:

  greenhouse   boards-api.greenhouse.io/v1/boards/{token}/jobs/{id}
  lever        api.lever.co/v0/postings/{token}/{id}
  ashby        api.ashbyhq.com/posting-api/job-board/{org} (match the job id)
  smartrec.    api.smartrecruiters.com/v1/companies/{co}/postings/{id}
  workday      {host}/wday/cxs/{tenant}/{site}/job/{path-tail}

A 404 from the detail endpoint IS the dead-link signal. Unrecognized hosts get
one honest page fetch with tombstone-marker detection. Everything is
rate-limited through the shared HTTP layer.
"""
import re
from urllib.parse import urlparse

from scout import db
from scout.ingest.base import FetchError, http_get_json, strip_html

_GH = re.compile(r"https?://(?:job-)?boards\.greenhouse\.io/([^/]+)/jobs/(\d+)", re.I)
_LEVER = re.compile(
    r"https?://jobs\.lever\.co/([^/]+)/([0-9a-f-]{8,})(?:/apply)?/?$", re.I)
_ASHBY = re.compile(r"https?://jobs\.ashbyhq\.com/([^/]+)/([0-9a-f-]{6,})", re.I)
_SR = re.compile(r"https?://jobs\.smartrecruiters\.com/([^/]+)/(\d+)", re.I)
_WD = re.compile(
    r"https?://([a-z0-9-]+)(\.wd\d+\.myworkdayjobs\.com)/(?:([a-z]{2}-[A-Z]{2})/)?"
    r"([^/]+)(/job/.+)$")

GONE_MARKERS = (
    "no longer accepting applications", "job is no longer available",
    "position has been filled", "job not found", "posting not found",
    "this job is closed", "no longer active", "requisition is closed",
    "page not found", "job you are looking for is no longer",
)

MIN_JD_CHARS = 400
VERIFY_FRESH_HOURS = 72
MAX_ATTEMPTS = 3


def classify(url: str):
    """(ats, token, job_id) for a recognized job URL, else None."""
    if not url:
        return None
    m = _GH.search(url)
    if m:
        return ("greenhouse", m.group(1), m.group(2))
    m = _LEVER.search(url)
    if m:
        return ("lever", m.group(1), m.group(2))
    m = _ASHBY.search(url)
    if m:
        return ("ashby", m.group(1), m.group(2))
    m = _SR.search(url)
    if m:
        return ("smartrecruiters", m.group(1), m.group(2))
    m = _WD.search(url)
    if m:
        host = m.group(1) + m.group(2)
        tenant, site, tail = m.group(1), m.group(4), m.group(5)
        return ("workday", f"{host}|{tenant}|{site}", tail)
    return None


def _get_json(url):
    data, _ = http_get_json(url)
    return data


def _get_text(url):
    """(status_code, text) for a plain page fetch."""
    import ssl
    import urllib.error
    import urllib.request
    try:
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except ImportError:  # pragma: no cover
        ctx = ssl.create_default_context()
    from scout.ingest.base import USER_AGENT, _throttle
    _throttle(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
            return resp.status, resp.read(400_000).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except (urllib.error.URLError, OSError, ValueError):
        return 0, ""


_GH_HIDDEN = re.compile(r"[?&](?:gh_jid|token)=(\d{6,})")
_GH_BOARD_TOKEN = re.compile(r"greenhouse\.io/(?:v1/boards/|embed/)?([a-z0-9_-]+)")


def canonicalize_url(conn, company_id: int, url: str) -> str:
    """Rewrite greenhouse-in-disguise URLs to the canonical job page.

    databricks.com/...?gh_jid=758... and boards.greenhouse.io/embed/
    job_app?token=758... both hide a greenhouse job id; scraped directly
    they yield site CSS soup and a bare application form respectively —
    the pair that carried a 7 and a fable-verified 10 for one req. When
    the company has a greenhouse board, its token plus the id is the real
    posting, and classify() then routes it to the boards API.
    """
    if "greenhouse" not in url and "gh_jid" not in url:
        return url
    if classify(url):
        return url
    m = _GH_HIDDEN.search(url)
    if not m:
        return url
    row = conn.execute(
        "SELECT endpoint FROM boards WHERE company_id=? AND ats='greenhouse' "
        "AND enabled=1", (company_id,)).fetchone()
    if not row:
        return url
    tok = _GH_BOARD_TOKEN.search(row["endpoint"] or "")
    if not tok or tok.group(1) in ("v1", "embed"):
        return url
    return f"https://job-boards.greenhouse.io/{tok.group(1)}/jobs/{m.group(1)}"


def fetch_detail_meta(url: str):
    """(status, jd_text, meta) where status is ok|gone|unknown|junk.

    meta may carry 'location' and 'posted_at' truth from the detail payload:
    list payloads lie ("2 Locations"), and a placeholder location let a
    Munich-based NVIDIA variant masquerade as takeable. Text that grades as
    junk (page scripts, cookie banners) is REFUSED here, at the store
    boundary, not just discounted at scoring time: stored soup once blocked
    all future re-fetches while a 19KB script dump impersonated a JD.
    """
    status, jd, meta = _fetch_detail_raw(url)
    if status == "ok" and jd:
        from scout.judge import quality
        if quality.grade(jd) == "junk":
            return ("junk", None, meta)
    return status, jd, meta


def fetch_detail(url: str):
    """('ok', jd_text) | ('gone', None) | ('unknown', None) | ('junk', None)."""
    status, jd, _ = fetch_detail_meta(url)
    return status, jd


def _fetch_detail_raw(url: str):
    kind = classify(url)
    try:
        if kind is None:
            return _generic(url)
        ats, token, job = kind
        if ats == "greenhouse":
            data = _get_json(
                f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{job}")
            jd = strip_html((data or {}).get("content") or "")
            return ("ok", jd, {}) if jd else ("unknown", None, {})
        if ats == "lever":
            data = _get_json(f"https://api.lever.co/v0/postings/{token}/{job}")
            jd = (data or {}).get("descriptionPlain") or strip_html(
                (data or {}).get("description") or "")
            return ("ok", jd, {}) if jd else ("unknown", None, {})
        if ats == "ashby":
            data = _get_json(f"https://api.ashbyhq.com/posting-api/job-board/{token}")
            for j in (data or {}).get("jobs", []):
                if str(j.get("id", "")).startswith(job) or job.startswith(str(j.get("id", ""))[:8]):
                    jd = j.get("descriptionPlain") or strip_html(
                        j.get("descriptionHtml") or "")
                    return ("ok", jd, {}) if jd else ("unknown", None, {})
            return ("gone", None, {})  # board answered; the job is not on it
        if ats == "smartrecruiters":
            data = _get_json(
                f"https://api.smartrecruiters.com/v1/companies/{token}/postings/{job}")
            sections = ((data or {}).get("jobAd") or {}).get("sections") or {}
            parts = [strip_html((sections.get(k) or {}).get("text") or "")
                     for k in ("companyDescription", "jobDescription",
                               "qualifications", "additionalInformation")]
            jd = "\n\n".join(p for p in parts if p)
            return ("ok", jd, {}) if jd else ("unknown", None, {})
        if ats == "workday":
            host, tenant, site = token.split("|")
            data = _get_json(f"https://{host}/wday/cxs/{tenant}/{site}{job}")
            info = (data or {}).get("jobPostingInfo") or {}
            jd = strip_html(info.get("jobDescription") or "")
            locs = [info.get("location")] + list(
                info.get("additionalLocations") or [])
            meta = {"location": "; ".join(x for x in locs if x)}
            return ("ok", jd, meta) if jd else ("unknown", None, meta)
    except FetchError as e:
        if e.status in (404, 410):
            return ("gone", None, {})
        return ("unknown", None, {})
    except Exception:  # noqa: BLE001 — resolution is best-effort by design
        return ("unknown", None, {})
    return ("unknown", None, {})


_LDJSON = re.compile(
    r"<script[^>]+type=[\"']application/ld\+json[\"'][^>]*>(.*?)</script>",
    re.I | re.S)


def _jobposting_ld(html: str) -> dict | None:
    """First schema.org JobPosting node in the page's JSON-LD, walking
    @graph containers and lists. SEO keeps these present and complete on
    JS-rendered career pages whose visible DOM is soup to a tag stripper."""
    import json as _json
    for m in _LDJSON.finditer(html):
        try:
            data = _json.loads(m.group(1).strip())
        except ValueError:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
                continue
            if not isinstance(node, dict):
                continue
            types = node.get("@type")
            types = types if isinstance(types, list) else [types]
            if any(str(x) == "JobPosting" for x in types):
                return node
            stack.extend(v for v in node.values()
                         if isinstance(v, (dict, list)))
    return None


def _ld_location(node: dict) -> str:
    locs = node.get("jobLocation") or []
    locs = locs if isinstance(locs, list) else [locs]
    parts = []
    for l in locs:
        addr = (l or {}).get("address") or {}
        if isinstance(addr, str):
            parts.append(addr)
            continue
        seg = ", ".join(str(addr.get(k)) for k in
                        ("addressLocality", "addressRegion", "addressCountry")
                        if addr.get(k))
        if seg:
            parts.append(seg)
    return "; ".join(parts)


def _generic(url: str):
    status, text = _get_text(url)
    if status in (404, 410):
        return ("gone", None, {})
    if status != 200 or not text:
        return ("unknown", None, {})
    stripped = strip_html(text)
    low = stripped.lower()
    if any(m in low for m in GONE_MARKERS):
        return ("gone", None, {})
    # A JobPosting JSON-LD block beats the visible DOM: the Overview and
    # Application sections the operator sees are a JS app the stripper
    # reduces to soup, while the LD block carries the full description.
    node = _jobposting_ld(text)
    if node:
        desc = strip_html(str(node.get("description") or ""))
        meta = {k: v for k, v in {
            "location": _ld_location(node),
            "posted_at": str(node.get("datePosted") or "")[:20],
        }.items() if v}
        if len(desc) >= MIN_JD_CHARS:
            return ("ok", desc[:30000], meta)
    if len(stripped) >= MIN_JD_CHARS:
        return ("ok", stripped[:30000], {})
    return ("unknown", None, {})


def mark_dead(conn, posting_id: int, context: str) -> None:
    row = conn.execute("SELECT company_id, title, url FROM postings WHERE id=?",
                       (posting_id,)).fetchone()
    with conn:
        conn.execute("UPDATE postings SET closed_at=? WHERE id=?",
                     (db.now(), posting_id))
    db.record_event(conn, "posting_link_dead", posting_id=posting_id,
                    company_id=row["company_id"], title=row["title"],
                    url=row["url"], context=context)
    db.record_event(conn, "posting_closed", posting_id=posting_id,
                    company_id=row["company_id"], title=row["title"],
                    reason="dead_link")


def verify_links(conn, cap=40) -> dict:
    """Liveness-check surfaced postings (score >= 6, apply_now/judgment).

    A posting the user might click today must have been alive within the last
    VERIFY_FRESH_HOURS. Dead ones close with an event; live ones get stamped
    and, when the check happens to return a JD for a JD-less posting, we keep
    it — same request, free win.
    """
    from scout.judge.score import _ago
    rows = conn.execute("""
        SELECT p.id, p.url, p.jd_text FROM postings p
        JOIN scores s ON s.id = (SELECT MAX(id) FROM scores WHERE posting_id=p.id)
        WHERE p.closed_at IS NULL AND p.excluded_reason IS NULL
          AND s.score >= 6 AND s.verdict IN ('apply_now','judgment')
          AND (p.last_verified_at IS NULL OR p.last_verified_at < ?)
        ORDER BY s.score DESC, p.id LIMIT ?""",
        (_ago(VERIFY_FRESH_HOURS), cap)).fetchall()
    stats = {"checked": 0, "dead": 0, "jd_recovered": 0}
    for r in rows:
        status, jd = fetch_detail(r["url"])
        stats["checked"] += 1
        if status == "gone":
            mark_dead(conn, r["id"], context="verify")
            stats["dead"] += 1
            continue
        with conn:
            conn.execute("UPDATE postings SET last_verified_at=? WHERE id=?",
                         (db.now(), r["id"]))
            if status == "ok" and jd and not r["jd_text"]:
                conn.execute("UPDATE postings SET jd_text=?, jd_fetched_at=? "
                             "WHERE id=?", (jd, db.now(), r["id"]))
                stats["jd_recovered"] += 1
    if stats["dead"] or stats["jd_recovered"]:
        db.record_event(conn, "verify_links_run", **stats)
    return stats
