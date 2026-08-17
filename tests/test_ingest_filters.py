"""Ingest-time filters: cut the corpus before anything is paid to read it.

Half the corpus is a handful of very large orgs, and most of that is either in
a country he cannot work in, in a back-office function, or a senior specialist
seat. None of it needs a model to adjudicate. The guards that matter are the
false-positive ones: a filter that drops the wrong posting is the founding
trauma repeating, so every rule here has a "must be kept" test beside it.
"""
import pytest

from scout import db
from scout.ingest import filters


# --- location -------------------------------------------------------------

@pytest.mark.parametrize("loc", [
    "San Francisco", "San Francisco, CA", "San Francisco, California",
    "US, CA, Santa Clara", "Austin, TX", "NYC", "New York, NY",
    "United States", "Remote", "Remote - US", "Bellevue, WA",
    "Boise, ID", "Philadelphia, PA", "Santa Clara, CA - US",
])
def test_us_locations_kept(loc):
    assert filters.location_verdict(loc) is None, loc


@pytest.mark.parametrize("loc", [
    "2 Locations", "3 Locations", "", "Multiple Locations", "Global",
])
def test_ambiguous_locations_kept(loc):
    """Unknown is not the same as foreign. Workday hides multi-site reqs
    behind '2 Locations', and dropping those would be silent data loss."""
    assert filters.location_verdict(loc) is None, loc


@pytest.mark.parametrize("loc", [
    "Bangalore, India", "Shenzhen, China", "Tokyo, Japan", "Singapore",
    "Hsinchu, Taiwan", "Munich, Germany", "Sydney, Australia",
    "Toronto, Canada", "Tel Aviv, Israel", "Sao Paulo, Brazil",
])
def test_foreign_locations_excluded(loc):
    assert filters.location_verdict(loc) == "location", loc


def test_multi_location_including_us_is_kept():
    """One US option is enough: he can take the US posting."""
    assert filters.location_verdict("London, UK; San Francisco, CA") is None
    assert filters.location_verdict("Bangalore, India or Austin, TX") is None


@pytest.mark.parametrize("loc", [
    "New York, San Francisco, Seattle, or Remote (US/Canada)",
    "US-Remote; US-Chicago; US-Atlanta; Canada-Toronto",
    "Toronto, New York, San Francisco",
    "Dallas, Texas; San Francisco, California; Vancouver, Canada",
    "London, UK; Ontario, CAN; Remote-Friendly, United States",
])
def test_real_multi_site_strings_with_a_us_option_are_kept(loc):
    """Verbatim from live boards. Each names a US office, so each is takeable."""
    assert filters.location_verdict(loc) is None, loc


@pytest.mark.parametrize("loc", [
    "Remote - India", "Canada, Remote", "Remote - Germany", "Remote - Mexico",
    "Finland; Remote - Denmark; Stockholm, Sweden",
    "EMEA; Germany; London, United Kingdom; Paris, France",
])
def test_remote_does_not_rescue_a_foreign_posting(loc):
    """'Remote' used to match anywhere in the string, so 'Remote - India'
    passed. Classification is per segment for exactly this reason."""
    assert filters.location_verdict(loc) == "location", loc


@pytest.mark.parametrize("loc", [
    "Milan, Italy", "Lausanne, Switzerland", "Batu Kawan", "Kfar Saba",
    "Ho Chi Minh", "Doha, Qatar", "Hong Kong", "Zurich",
])
def test_substring_traps_do_not_admit_foreign_cities(loc):
    """'la' is inside Milan, 'usa' is inside Lausanne. Short forms are matched
    as whole tokens, and unrecognised places lose under us_only."""
    assert filters.location_verdict(loc) == "location", loc


@pytest.mark.parametrize("loc", ["SF", "LA", "US", "Virtual US", "Bay Area",
                                 "Houston, TX", "Atlanta, GA", "Milpitas"])
def test_us_shorthand_kept(loc):
    assert filters.location_verdict(loc) is None, loc


def test_us_only_can_be_disabled(monkeypatch):
    monkeypatch.setitem(filters.config(), "us_only", False)
    assert filters.location_verdict("Batu Kawan") is None


def test_uk_kept_when_configured():
    """GovAI sponsors UK visas, so the UK route stays reachable by config."""
    assert filters.location_verdict("London, UK") == "location"
    assert filters.location_verdict("London, UK", extra_allow=["london"]) is None


# --- department -----------------------------------------------------------

@pytest.mark.parametrize("dept", [
    "People", "Human Resources", "Legal", "Facilities", "Workplace",
    "Corporate IT", "Payroll", "Recruiting", "Talent Acquisition",
])
def test_back_office_departments_excluded(dept):
    assert filters.department_verdict(dept) == "department", dept


@pytest.mark.parametrize("dept", [
    "Finance", "Strategic Finance", "Sales", "Go To Market", "Product",
    "Business Operations", "Engineering", "AI/ML/Data", "Research",
    "Marketing", "Professional Services Operations",
])
def test_plausible_departments_kept(dept):
    """Strategic Finance, GTM and Sales all hide real targets, so the
    department list stays narrow on purpose."""
    assert filters.department_verdict(dept) is None, dept


@pytest.mark.parametrize("title,dept", [
    ("Sr. Product Manager - DC GPU", "Information Technology"),
    ("Senior Product Manager, Supply Chain", "Information Technology"),
    ("Deployment Strategist", "IT"),
])
def test_target_title_overrides_a_mis_tagged_department(title, dept):
    """Live data: AMD files a GPU product role under Information Technology,
    and CoreWeave files most of its product org there. A department label is
    weak evidence and never outranks a target title."""
    assert filters.verdict(title=title, location="Austin, TX",
                           department=dept) is None


# --- seniority ------------------------------------------------------------

@pytest.mark.parametrize("title", [
    "Senior Software Engineer", "Sr. Hardware Engineer",
    "Senior Research Scientist", "Senior Commercial Counsel", "Sr. Accountant",
    "Senior Mechanical Product Engineer", "Sr. Silicon Design Engineer",
    "Senior Software Engineer, SOC Design Methodology",
])
def test_senior_specialist_excluded(title):
    assert filters.title_verdict(title) == "senior_specialist", title


@pytest.mark.parametrize("title", [
    "Senior Analyst, Strategy", "Senior Associate, Business Operations",
    "Deployment Strategist", "Associate Product Manager, New Grad (2027 Start)",
    "Business Unit Analyst", "Member of Operations Staff",
    "Senior Deployment Strategist", "Chief of Staff",
    # These caught a real false positive on live data: "engineer" made the
    # seniority rule fire on his single best-matching role family.
    "Sr. Forward Deployed Engineer (FDE) - Financial Services",
    "Senior Forward Deployed Engineer",
    "Sr. Product Manager, Data Engineering",
    "Senior Solutions Engineer, Strategy & Operations",
])
def test_target_titles_kept(title):
    """A target title family always beats the seniority rule. The judge can
    still call it a stretch, but with the JD in front of it."""
    assert filters.title_verdict(title) is None, title


# --- the composite --------------------------------------------------------

def test_golden_apm_survives_every_filter():
    assert filters.verdict(
        title="Associate Product Manager, New Grad (2027 Start)",
        location="San Francisco, CA", department="Product") is None


def test_composite_reports_first_reason():
    assert filters.verdict(title="Senior Software Engineer",
                           location="Bangalore, India",
                           department="Engineering") == "location"


# --- storage and reversibility --------------------------------------------

@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def test_excluded_postings_are_stored_not_dropped(conn, monkeypatch):
    """Excluded postings still need a row: closure detection reads the whole
    seen-set, and a silent drop would be unauditable."""
    import types
    from scout import ingest
    from scout.models import Posting
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('AMD','amd','1',1)").lastrowid
    conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                 "VALUES (?, 'fake', 'http://x')", (cid,))
    mod = types.SimpleNamespace()
    mod.fetch = lambda b: ([
        Posting(external_id="j1", title="Test Engineer", url="u",
                location="Bangalore, India"),
        Posting(external_id="j2", title="Product Manager", url="u",
                location="Austin, TX"),
    ], None)
    monkeypatch.setitem(ingest.ADAPTERS, "fake", mod)
    ingest.run_poll(conn)
    rows = {r["external_id"]: r for r in
            conn.execute("SELECT external_id, excluded_reason FROM postings")}
    assert len(rows) == 2, "both stored"
    assert rows["j1"]["excluded_reason"] == "location"
    assert rows["j2"]["excluded_reason"] is None


def test_excluded_postings_never_reach_scoring(conn):
    from scout.judge import score
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('AMD','amd','1',1)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, 'jibe', 'e')", (cid,)).lastrowid
    kept = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "first_seen, last_seen) VALUES (?, ?, 'a', 'Product Manager', 'u', ?, ?)",
        (bid, cid, db.now(), db.now())).lastrowid
    conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "first_seen, last_seen, excluded_reason) VALUES (?, ?, 'b', 'Test Eng', "
        "'u', ?, ?, 'location')", (bid, cid, db.now(), db.now()))
    conn.commit()
    assert [r["id"] for r in score.pending(conn)] == [kept]


def test_exclusions_are_reversible(conn):
    from scout.judge import score
    cid = conn.execute("INSERT INTO companies (name, slug, tier, curated) "
                       "VALUES ('AMD','amd','1',1)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, 'jibe', 'e')", (cid,)).lastrowid
    pid = conn.execute(
        "INSERT INTO postings (board_id, company_id, external_id, title, url, "
        "first_seen, last_seen, excluded_reason) VALUES (?, ?, 'b', 'PM', 'u', "
        "?, ?, 'senior_specialist')", (bid, cid, db.now(), db.now())).lastrowid
    conn.commit()
    assert score.pending(conn) == []
    assert filters.unexclude(conn, reason="senior_specialist") == 1
    assert [r["id"] for r in score.pending(conn)] == [pid]


def test_backfill_applies_to_existing_rows(conn):
    cid = conn.execute("INSERT INTO companies (name, slug, curated) "
                       "VALUES ('AMD','amd',1)").lastrowid
    bid = conn.execute("INSERT INTO boards (company_id, ats, endpoint) "
                       "VALUES (?, 'jibe', 'e')", (cid,)).lastrowid
    for i, (title, loc) in enumerate([("Test Engineer", "Hyderabad, India"),
                                      ("Product Manager", "Austin, TX")]):
        conn.execute(
            "INSERT INTO postings (board_id, company_id, external_id, title, url, "
            "location, first_seen, last_seen) VALUES (?, ?, ?, ?, 'u', ?, ?, ?)",
            (bid, cid, f"j{i}", title, loc, db.now(), db.now()))
    conn.commit()
    stats = filters.backfill(conn)
    assert stats["location"] == 1
    kept = conn.execute(
        "SELECT COUNT(*) c FROM postings WHERE excluded_reason IS NULL"
    ).fetchone()["c"]
    assert kept == 1
