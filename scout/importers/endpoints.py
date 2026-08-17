"""Build ATS endpoints from tokens/hosts."""
import json


def board_endpoint(ats, token=None, host=None, tenant=None, site=None):
    """Return (endpoint, params_json_or_None)."""
    if ats == "greenhouse":
        return f"https://api.greenhouse.io/v1/boards/{token}/embed/jobs", None
    if ats == "lever":
        return f"https://api.lever.co/v0/postings/{token}?mode=json", None
    if ats == "ashby":
        return f"https://api.ashbyhq.com/posting-api/job-board/{token}", None
    if ats == "workday":
        endpoint = f"https://{host}/wday/cxs/{tenant}/{site}/jobs"
        params = {"public_base": f"https://{host}/en-US/{site}",
                  "limit": 20, "max_pages": 40, "search_texts": [""]}
        return endpoint, json.dumps(params)
    if ats == "eightfold":
        return (f"https://{token}.eightfold.ai/api/apply/v2/jobs"
                f"?domain={token}.com&num=100"), None
    if ats == "jibe":
        # token = careers host, e.g. "careers.amd.com"; public pages under /careers-home/jobs
        return (f"https://{token}/api/jobs",
                json.dumps({"public_base": f"https://{token}/careers-home/jobs"}))
    if ats == "smartrecruiters":
        return (f"https://api.smartrecruiters.com/v1/companies/{token}/postings",
                json.dumps({"company": token}))
    raise ValueError(f"unknown ats {ats}")


def upsert_company(conn, name, slug, **fields):
    """Insert or enrich a company; non-null new values win."""
    cols = ["category", "tier", "channel", "sponsorship", "sponsorship_evidence",
            "hq", "funding", "team_size", "thesis", "triggers", "curated", "source"]
    values = {k: fields.get(k) for k in cols}
    updates = [f"{c}=COALESCE(excluded.{c}, companies.{c})"
               for c in cols if c != "curated"]
    # curated is a promotion, never a demotion: an aggregate-born company must
    # become curated when a seed or an approved discovery claims it.
    updates.append("curated=MAX(companies.curated, COALESCE(excluded.curated, 0))")
    conn.execute(
        f"""INSERT INTO companies (name, slug, {', '.join(cols)})
            VALUES (?, ?, {', '.join('?' for _ in cols)})
            ON CONFLICT(slug) DO UPDATE SET
            {', '.join(updates)},
            updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')""",
        (name, slug, *[values[c] for c in cols]))
    return conn.execute("SELECT id FROM companies WHERE slug=?", (slug,)).fetchone()["id"]


def ensure_board(conn, company_id, ats, endpoint, params_json=None):
    row = conn.execute(
        "SELECT id FROM boards WHERE endpoint=?", (endpoint,)).fetchone()
    if row:
        return row["id"]
    return conn.execute(
        "INSERT INTO boards (company_id, ats, endpoint, params_json) VALUES (?, ?, ?, ?)",
        (company_id, ats, endpoint, params_json)).lastrowid
