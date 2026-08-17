"""URL resolution: fetch the real JD behind any posting URL, and detect death.

Operator finding, 31 July: some surfaced postings link to pages that no longer
exist, and thousands of postings still say "JD not fetched". Both are the same
defect — the system never follows the URLs it stores. The resolver recognizes
the ATS from the URL shape, calls its public detail API (a 404 there IS the
dead-link signal), and falls back to fetching the page itself. Title-only is
never an acceptable end state: a posting that cannot yield a JD after repeated
attempts is visibly parked, not left masquerading as a 7.
"""
import json

import pytest

from scout import db
from scout.ingest import resolve
from scout.judge import score


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def seed(conn, url="https://job-boards.greenhouse.io/acme/jobs/123", jd=None,
         ats="simplify", title="Forward Deployed Engineer", score_val=None,
         location=None, ext="j1"):
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('Acme','acme','1',1)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, ?, 'http://feed')", (cid, ats)).lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "jd_text, first_seen, last_seen, posted_at, location) VALUES (?, ?, ?, "
        "?, ?, ?, ?, ?, ?, ?)",
        (bid, cid, ext, title, url, jd, db.now(), db.now(), db.now(),
         location)).lastrowid
    if score_val is not None:
        score._record(conn, pid, "judgment", score_val, rationale="r",
                      jd_present=bool(jd))
    conn.commit()
    return pid


# --- URL classification ----------------------------------------------------

@pytest.mark.parametrize("url,ats", [
    ("https://job-boards.greenhouse.io/silvus/jobs/4919020008", "greenhouse"),
    ("https://boards.greenhouse.io/clear/jobs/7901600", "greenhouse"),
    ("https://jobs.lever.co/weloglobal/405280a1-a7d7-4a50-a4a0-fbae40055b1f/apply", "lever"),
    ("https://jobs.lever.co/orb/2f233c29-a4c8-490e-be99-0feaae9b75dd", "lever"),
    ("https://jobs.ashbyhq.com/watney/8fb1615c-34bb-4d5c-92f1-abc", "ashby"),
    ("https://jobs.smartrecruiters.com/BoschGroup/744000131227160", "smartrecruiters"),
    ("https://marvell.wd1.myworkdayjobs.com/MarvellCareers2/job/Santa-Clara/PM_JR-123", "workday"),
    ("https://oclc.wd1.myworkdayjobs.com/en-US/OCLC_Careers/job/Dublin-OH/Analyst_R3", "workday"),
    ("https://jobs.apple.com/en-us/details/12345/pm", None),
    ("", None),
])
def test_classify(url, ats):
    got = resolve.classify(url)
    assert (got[0] if got else None) == ats


def test_classify_extracts_ids():
    kind, token, job = resolve.classify(
        "https://job-boards.greenhouse.io/silvus/jobs/4919020008")
    assert (token, job) == ("silvus", "4919020008")
    kind, token, job = resolve.classify(
        "https://jobs.lever.co/weloglobal/405280a1-a7d7-4a50-a4a0-fbae40055b1f/apply")
    assert token == "weloglobal" and job == "405280a1-a7d7-4a50-a4a0-fbae40055b1f"


# --- detail fetching -------------------------------------------------------

def test_greenhouse_detail_ok(monkeypatch):
    monkeypatch.setattr(resolve, "_get_json",
                        lambda url: {"content": "&lt;p&gt;Real JD text here&lt;/p&gt;"})
    status, jd = resolve.fetch_detail(
        "https://job-boards.greenhouse.io/silvus/jobs/491")
    assert status == "ok" and "Real JD text" in jd


def test_greenhouse_detail_gone(monkeypatch):
    from scout.ingest.base import FetchError
    def boom(url):
        raise FetchError("HTTP 404", status=404)
    monkeypatch.setattr(resolve, "_get_json", boom)
    status, jd = resolve.fetch_detail(
        "https://job-boards.greenhouse.io/silvus/jobs/491")
    assert status == "gone" and jd is None


def test_ashby_detail_matches_job_in_board(monkeypatch):
    monkeypatch.setattr(resolve, "_get_json", lambda url: {"jobs": [
        {"id": "aaa", "descriptionPlain": "Other role"},
        {"id": "8fb1615c", "descriptionPlain": "The FDE role JD"}]})
    status, jd = resolve.fetch_detail("https://jobs.ashbyhq.com/watney/8fb1615c")
    assert status == "ok" and jd == "The FDE role JD"
    status, jd = resolve.fetch_detail("https://jobs.ashbyhq.com/watney/0000dead")
    assert status == "gone", "board reachable but job absent means the job died"


def test_generic_page_gone_markers(monkeypatch):
    monkeypatch.setattr(resolve, "_get_text",
                        lambda url: (200, "This job is no longer accepting applications."))
    status, jd = resolve.fetch_detail("https://jobs.example.com/x/123")
    assert status == "gone"


def test_generic_page_404(monkeypatch):
    monkeypatch.setattr(resolve, "_get_text", lambda url: (404, ""))
    assert resolve.fetch_detail("https://jobs.example.com/x/123")[0] == "gone"


def test_generic_page_with_substance_is_a_jd(monkeypatch):
    body = "Role overview. " + ("Responsibilities and requirements. " * 40)
    monkeypatch.setattr(resolve, "_get_text", lambda url: (200, body))
    status, jd = resolve.fetch_detail("https://jobs.example.com/x/123")
    assert status == "ok" and len(jd) > 400


def test_generic_thin_page_is_unknown(monkeypatch):
    monkeypatch.setattr(resolve, "_get_text", lambda url: (200, "Apply now"))
    assert resolve.fetch_detail("https://jobs.example.com/x/123")[0] == "unknown"


# --- pipeline wiring -------------------------------------------------------

def test_backfill_now_covers_aggregate_postings(conn, monkeypatch):
    from scout import cli
    pid = seed(conn, ats="simplify")
    monkeypatch.setattr(resolve, "fetch_detail_meta",
                        lambda url: ("ok", "Fetched aggregate JD, 2+ years sales", {}))
    n = cli._fetch_missing_jds(conn, cap=None)
    assert n == 1
    assert "aggregate JD" in conn.execute(
        "SELECT jd_text FROM postings WHERE id=?", (pid,)).fetchone()["jd_text"]


def test_dead_link_closes_the_posting(conn, monkeypatch):
    from scout import cli
    pid = seed(conn, score_val=7)
    monkeypatch.setattr(resolve, "fetch_detail_meta", lambda url: ("gone", None, {}))
    cli._fetch_missing_jds(conn, cap=None)
    row = conn.execute("SELECT closed_at FROM postings WHERE id=?", (pid,)).fetchone()
    assert row["closed_at"] is not None
    kinds = [r["kind"] for r in conn.execute("SELECT kind FROM events")]
    assert "posting_link_dead" in kinds


def test_three_failed_attempts_parks_the_posting_visibly(conn, monkeypatch):
    from scout import cli
    pid = seed(conn, score_val=7)
    monkeypatch.setattr(resolve, "fetch_detail_meta", lambda url: ("unknown", None, {}))
    for _ in range(3):
        cli._fetch_missing_jds(conn, cap=None)
    row = conn.execute("SELECT jd_fetch_attempts FROM postings WHERE id=?",
                       (pid,)).fetchone()
    assert row["jd_fetch_attempts"] == 3
    latest = conn.execute("SELECT verdict, kill_reason FROM scores WHERE posting_id=? "
                          "ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    assert latest["verdict"] == "skip"
    assert latest["kill_reason"] == "jd_unavailable"


def test_parked_posting_is_not_retried_forever(conn, monkeypatch):
    from scout import cli
    seed(conn)
    calls = []
    monkeypatch.setattr(resolve, "fetch_detail_meta",
                        lambda url: calls.append(1) or ("unknown", None, {}))
    for _ in range(5):
        cli._fetch_missing_jds(conn, cap=None)
    assert len(calls) == 3, "after parking, stop spending requests on it"


def test_surfaced_uncurated_posting_is_backfilled_and_can_park(conn, monkeypatch):
    """The operator's exact case: a 7/10 FDE role at an aggregate-discovered
    company (tier NULL) whose JD cannot be resolved. The tier filter used to
    exclude it from the backfill entirely, so it could sit at 7 on title alone
    forever. Surfaced postings are in scope regardless of tier."""
    from scout import cli
    cid = conn.execute("INSERT INTO companies (name, slug, curated, tier) "
                       "VALUES ('Watney','watney',0,NULL)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (NULL, 'simplify', 'http://feed')").lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "first_seen, last_seen, posted_at) VALUES (?, ?, 'w1', "
        "'Deployment Strategist', 'https://x.example/j', ?, ?, ?)",
        (bid, cid, db.now(), db.now(), db.now())).lastrowid
    score._record(conn, pid, "judgment", 7, rationale="needs jd", jd_present=False)
    conn.commit()
    monkeypatch.setattr(resolve, "fetch_detail_meta", lambda url: ("unknown", None, {}))
    for _ in range(3):
        cli._fetch_missing_jds(conn, cap=None)
    latest = conn.execute("SELECT verdict, kill_reason FROM scores WHERE posting_id=? "
                          "ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
    assert latest["kill_reason"] == "jd_unavailable"


def test_parked_posting_requeues_if_jd_ever_arrives(conn):
    pid = seed(conn)
    score._record(conn, pid, "skip", kill_reason="jd_unavailable", jd_present=False)
    assert score.pending(conn) == []
    conn.execute("UPDATE postings SET jd_text='Late-arriving JD' WHERE id=?", (pid,))
    conn.commit()
    assert [r["id"] for r in score.pending(conn)] == [pid]


# --- liveness verification of surfaced postings ----------------------------

def test_verify_links_closes_dead_surfaced_postings(conn, monkeypatch):
    pid = seed(conn, jd="Has a JD already", score_val=8)
    monkeypatch.setattr(resolve, "fetch_detail_meta", lambda url: ("gone", None, {}))
    n = resolve.verify_links(conn, cap=10)
    assert n["checked"] == 1 and n["dead"] == 1
    assert conn.execute("SELECT closed_at FROM postings WHERE id=?",
                        (pid,)).fetchone()["closed_at"] is not None


def test_verify_links_stamps_and_skips_fresh(conn, monkeypatch):
    pid = seed(conn, jd="JD", score_val=8)
    monkeypatch.setattr(resolve, "fetch_detail_meta", lambda url: ("unknown", None, {}))
    resolve.verify_links(conn, cap=10)
    assert conn.execute("SELECT last_verified_at FROM postings WHERE id=?",
                        (pid,)).fetchone()["last_verified_at"] is not None
    calls = []
    monkeypatch.setattr(resolve, "fetch_detail_meta",
                        lambda url: calls.append(1) or ("unknown", None, {}))
    resolve.verify_links(conn, cap=10)
    assert not calls, "verified within the freshness window, do not re-check"


def test_verify_links_only_touches_surfaced(conn, monkeypatch):
    seed(conn, jd="JD", score_val=3)
    calls = []
    monkeypatch.setattr(resolve, "fetch_detail",
                        lambda url: calls.append(1) or ("gone", None))
    resolve.verify_links(conn, cap=10)
    assert not calls, "low-scored postings are not worth liveness requests"


def test_full_backfill_covers_every_tier(conn, monkeypatch):
    """A full-corpus run must not leave tier-3 and uncurated postings without
    JDs: the operator's rule is that no verdict rests on a title alone, and
    that applies to the whole in-scope corpus, not just the curated tiers."""
    from scout import cli
    cid3 = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                        "VALUES ('T3','t3','3',1)").lastrowid
    cidn = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                        "VALUES ('Agg','agg',NULL,0)").lastrowid
    for cid in (cid3, cidn):
        bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                           "VALUES (?, 'simplify', 'f')", (cid,)).lastrowid
        conn.execute(
            "INSERT INTO postings (board_id, company_id, external_id, title, url, "
            "first_seen, last_seen, posted_at) VALUES (?, ?, ?, 'Analyst', "
            "'https://x/j', ?, ?, ?)",
            (bid, cid, f"e{cid}", db.now(), db.now(), db.now()))
    conn.commit()
    monkeypatch.setattr(resolve, "fetch_detail_meta",
                            lambda url: ("ok", "Real JD", {}))
    n = cli._fetch_missing_jds(conn, cap=None, all_tiers=True)
    assert n == 2, "tier 3 and uncurated postings are in scope for a full run"


# --- junk refusal at the store boundary ------------------------------------

SOUP = ("window.dataLayer = window.dataLayer || []; function gtag() "
        "{ dataLayer.push(arguments); } var config = window.__APP__ || {}; "
        "cookie consent required. ") * 40


def test_generic_soup_is_refused_as_junk(monkeypatch):
    """The Amazon regression at its root: a JS-heavy page passed the length
    bar and 19KB of scripts got stored as a JD. Junk must never be 'ok'."""
    monkeypatch.setattr(resolve, "_get_text", lambda url: (200, SOUP))
    status, jd = resolve.fetch_detail("https://jobs.example.com/en/job/123")
    assert status == "junk" and jd is None


def test_backfill_does_not_store_junk(monkeypatch, tmp_path):
    from scout import cli, db
    conn = db.connect(tmp_path / "scout.db")
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('A','a','1',1)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, 'workday', 'e')", (cid,)).lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "first_seen, last_seen) VALUES (?, ?, 'j1', 'PM', "
        "'https://jobs.example.com/en/job/123', ?, ?)",
        (bid, cid, db.now(), db.now())).lastrowid
    conn.commit()
    monkeypatch.setattr(resolve, "_get_text", lambda url: (200, SOUP))
    cli._fetch_missing_jds(conn, cap=10, all_tiers=True)
    row = conn.execute("SELECT jd_text, jd_fetch_attempts FROM postings "
                       "WHERE id=?", (pid,)).fetchone()
    assert row["jd_text"] is None, "soup must never be stored as a JD"
    assert row["jd_fetch_attempts"] == 1, "a junk fetch burns an attempt"


# --- extraction v2: JSON-LD JobPosting, meta, and the Overview-page gap ----

LD_DESC = ("<p>Overview</p><p>We build energy systems. Responsibilities: "
           "own utility partnerships end to end. Qualifications: 0-2 years, "
           "curiosity, rigor. What you'll do: deploy with customers. </p>" * 8)


def _ld_page(payload):
    return ("<html><head><script type=\"application/ld+json\">" + payload +
            "</script></head><body><div id='app'>window.dataLayer = "
            "window.dataLayer || []; function gtag(){dataLayer.push(arguments);}"
            "</div></body></html>")


def test_jsonld_jobposting_rescues_a_js_page(monkeypatch):
    """The operator's Overview/Application pages: the visible DOM is a JS app
    (pure soup to a stripper), but a schema.org JobPosting block carries the
    full description. It must win before the whole-page strip."""
    import json as j
    page = _ld_page(j.dumps({"@type": "JobPosting", "title": "Utility Partner",
                             "description": LD_DESC,
                             "datePosted": "2026-08-10",
                             "jobLocation": {"@type": "Place", "address": {
                                 "addressLocality": "Austin",
                                 "addressRegion": "TX",
                                 "addressCountry": "US"}}}))
    monkeypatch.setattr(resolve, "_get_text", lambda url: (200, page))
    status, jd, meta = resolve.fetch_detail_meta("https://jobs.x.com/j/1")
    assert status == "ok"
    assert "utility partnerships" in jd and "<p>" not in jd
    assert meta.get("posted_at", "").startswith("2026-08-10")
    assert "Austin" in meta.get("location", "")


def test_jsonld_graph_nesting_is_walked(monkeypatch):
    import json as j
    page = _ld_page(j.dumps({"@context": "https://schema.org", "@graph": [
        {"@type": "Organization", "name": "X"},
        {"@type": "JobPosting", "description": LD_DESC}]}))
    monkeypatch.setattr(resolve, "_get_text", lambda url: (200, page))
    status, jd = resolve.fetch_detail("https://jobs.x.com/j/2")
    assert status == "ok" and "utility partnerships" in jd


def test_jsonld_thin_description_falls_through(monkeypatch):
    import json as j
    page = _ld_page(j.dumps({"@type": "JobPosting", "description": "Short."}))
    monkeypatch.setattr(resolve, "_get_text", lambda url: (200, page))
    status, jd = resolve.fetch_detail("https://jobs.x.com/j/3")
    assert status in ("unknown", "junk"), "a thin LD block must not count"


def test_workday_detail_carries_real_locations(monkeypatch):
    monkeypatch.setattr(resolve, "_get_json", lambda url: {
        "jobPostingInfo": {"jobDescription": "<p>" + ("Real JD text. "
                           "Qualifications: rigor. Responsibilities: own it. "
                           * 40) + "</p>",
                           "location": "Santa Clara, CA",
                           "additionalLocations": ["Munich, Germany"],
                           "startDate": "2026-09-01"}})
    status, jd, meta = resolve.fetch_detail_meta(
        "https://nvidia.wd5.myworkdayjobs.com/en-US/Site/job/Solutions-Arch_JR1")
    assert status == "ok"
    assert meta["location"] == "Santa Clara, CA; Munich, Germany"


def test_placeholder_location_is_refined_and_readjudicated(conn, monkeypatch):
    """NVIDIA JR2022441-class fix: the list payload said "2 Locations", the
    detail payload knew it meant France. Truth must land AND the location
    filter must re-run on it."""
    from scout import cli
    pid = seed(conn, location="2 Locations")
    monkeypatch.setattr(resolve, "fetch_detail_meta", lambda url: (
        "ok", "Real JD. Qualifications: rigor. " * 40,
        {"location": "France, Courbevoie"}))
    cli._fetch_missing_jds(conn, cap=None, all_tiers=True)
    row = conn.execute("SELECT location, excluded_reason FROM postings "
                       "WHERE id=?", (pid,)).fetchone()
    assert row["location"] == "France, Courbevoie"
    assert row["excluded_reason"] == "location"


def test_real_location_is_never_overwritten(conn, monkeypatch):
    from scout import cli
    pid = seed(conn, location="Austin, TX")
    monkeypatch.setattr(resolve, "fetch_detail_meta", lambda url: (
        "ok", "Real JD. Qualifications: rigor. " * 40,
        {"location": "Somewhere Else"}))
    cli._fetch_missing_jds(conn, cap=None, all_tiers=True)
    assert conn.execute("SELECT location FROM postings WHERE id=?",
                        (pid,)).fetchone()["location"] == "Austin, TX"


def test_fetch_time_budget_stops_the_pass(conn, monkeypatch):
    """An exhausted budget must stop cleanly mid-drain; the rest is next
    poll's work, and the coverage invariant is what watches the remainder."""
    from scout import cli
    first = seed(conn, ext="budget0")
    bid, cid = conn.execute(
        "SELECT board_id, company_id FROM postings WHERE id=?",
        (first,)).fetchone()
    for i in range(1, 30):
        conn.execute(
            "INSERT INTO postings (board_id, company_id, external_id, title, "
            "url, first_seen, last_seen, posted_at) VALUES (?, ?, ?, 'A', "
            "'https://x/j', ?, ?, ?)",
            (bid, cid, f"budget{i}", db.now(), db.now(), db.now()))
    conn.commit()
    calls = []
    monkeypatch.setattr(resolve, "fetch_detail_meta",
                        lambda url: calls.append(1) or ("unknown", None, {}))
    cli._fetch_missing_jds(conn, cap=None, all_tiers=True, time_budget_s=1e-9)
    assert len(calls) == 0, "an already-exhausted budget fetches nothing"
    cli._fetch_missing_jds(conn, cap=None, all_tiers=True, time_budget_s=None)
    assert len(calls) >= 30, "no budget means drain everything"


# --- greenhouse embed/gh_jid URL shapes -----------------------------------

def test_gh_jid_and_embed_urls_canonicalize(conn):
    """The Databricks pair: a databricks.com?gh_jid= page and a greenhouse
    embed/job_app?token= form page both hide the same greenhouse job id.
    With a greenhouse board known for the company, both canonicalize to the
    boards API URL that returns the real JD."""
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('Databricks','databricks','1',1)").lastrowid
    conn.execute("INSERT INTO boards (company_id, ats, endpoint) VALUES "
                 "(?, 'greenhouse', "
                 "'https://boards-api.greenhouse.io/v1/boards/databricks/jobs')",
                 (cid,))
    conn.commit()
    for url in ("https://databricks.com/company/careers/x/job?gh_jid=7586263002",
                "https://boards.greenhouse.io/embed/job_app?token=7586263002"):
        canon = resolve.canonicalize_url(conn, cid, url)
        assert canon == ("https://job-boards.greenhouse.io/databricks/jobs/"
                         "7586263002"), url
    assert resolve.classify(canon) == ("greenhouse", "databricks", "7586263002")


def test_canonicalize_without_greenhouse_board_is_identity(conn):
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('X','x','3',0)").lastrowid
    conn.commit()
    url = "https://x.com/job?gh_jid=123"
    assert resolve.canonicalize_url(conn, cid, url) == url
