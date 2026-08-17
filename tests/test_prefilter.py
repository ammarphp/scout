import pytest

from scout import db, prefilter


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def company(conn, tier, curated=1, slug="acme"):
    cid = conn.execute(
        "INSERT INTO companies (name, slug, tier, curated) VALUES (?, ?, ?, ?)",
        (slug, slug, tier, curated)).lastrowid
    return conn.execute("SELECT * FROM companies WHERE id=?", (cid,)).fetchone()


def posting(conn, comp, title):
    bid = conn.execute(
        "INSERT INTO boards (company_id, ats, endpoint) VALUES (?, 'greenhouse', 'x')",
        (comp["id"],)).lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, first_seen, last_seen) "
        "VALUES (?, ?, ?, ?, 'u', 't', 't')", (bid, comp["id"], title, title)).lastrowid
    return conn.execute("SELECT * FROM postings WHERE id=?", (pid,)).fetchone()


def test_golden_apm_new_grad_reaches_scoring_at_tier1(conn):
    comp = company(conn, "1")
    p = posting(conn, comp, "Associate Product Manager, New Grad (2027 Start)")
    assert prefilter.route(conn, p, comp) == "score"


def test_odd_title_at_tier1_still_scores(conn):
    comp = company(conn, "1")
    p = posting(conn, comp, "Genie Wrangler, Platform")
    assert prefilter.route(conn, p, comp) == "score"


def test_staff_engineer_skipped_with_event(conn):
    comp = company(conn, "1")
    p = posting(conn, comp, "Staff Software Engineer, Inference")
    assert prefilter.route(conn, p, comp) == "skip"
    row = conn.execute("SELECT * FROM events WHERE kind='prefilter_skip'").fetchone()
    assert row is not None


def test_senior_title_not_auto_skipped_at_tier1(conn):
    comp = company(conn, "1")
    p = posting(conn, comp, "Senior Deployment Strategist")
    assert prefilter.route(conn, p, comp) == "score"


def test_intern_skipped(conn):
    comp = company(conn, "2")
    p = posting(conn, comp, "Software Engineering Intern, Summer 2027")
    assert prefilter.route(conn, p, comp) == "skip"


def test_blocked_company_skips_everything(conn):
    comp = company(conn, "blocked", slug="anduril")
    p = posting(conn, comp, "Associate Product Manager, New Grad")
    assert prefilter.route(conn, p, comp) == "skip"


def test_uncurated_routes_by_title_family(conn):
    comp = company(conn, None, curated=0, slug="zeta")
    hit = posting(conn, comp, "Strategy & Operations Analyst")
    miss = posting(conn, comp, "Field Service Technician")
    assert prefilter.route(conn, hit, comp) == "score"
    assert prefilter.route(conn, miss, comp) == "skip"


def test_member_of_staff_family_matches(conn):
    comp = company(conn, None, curated=0, slug="lab")
    p = posting(conn, comp, "Member of Operations Staff")
    assert prefilter.route(conn, p, comp) == "score"


def test_staff_level_prefix_still_skipped(conn):
    comp = company(conn, None, curated=0, slug="lab2")
    p = posting(conn, comp, "Staff Product Manager, Platform")
    assert prefilter.route(conn, p, comp) == "skip"


def test_research_fellow_not_skipped(conn):
    comp = company(conn, "2", slug="govai")
    p = posting(conn, comp, "Research Fellow")
    assert prefilter.route(conn, p, comp) == "score"


def test_kill_hints_detects_doctrine_phrases():
    jd = ("Active TS/SCI clearance required. This position is subject to ITAR "
          "and requires U.S. person status. We are unable to sponsor visas; "
          "applicants must be authorized to work without sponsorship. PhD required.")
    hints = prefilter.kill_hints(jd)
    assert {"clearance", "itar_us_person", "no_sponsorship", "phd_required"} <= set(hints)


def test_kill_hints_clean_jd_empty():
    assert prefilter.kill_hints("We welcome all backgrounds. Visa sponsorship available.") == []
