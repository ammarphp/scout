import json
from pathlib import Path

from scout.ingest import ADAPTERS
from scout.ingest import (ashby, eightfold, greenhouse, jibe, lever, simplify,
                          smartrecruiters, workday)
from scout.models import Posting

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIX / f"{name}.json").read_text())


def assert_postings_valid(postings):
    assert postings
    for p in postings:
        assert isinstance(p, Posting)
        assert p.external_id and p.title and p.url


def test_registry_covers_all_ats():
    assert set(ADAPTERS) == {
        "greenhouse", "lever", "ashby", "workday", "eightfold",
        "smartrecruiters", "simplify", "jsonfeed", "jibe",
    }
    for mod in ADAPTERS.values():
        assert callable(mod.fetch)


def test_greenhouse_parse():
    ps = greenhouse.parse(load("greenhouse"))
    assert_postings_valid(ps)
    assert len(ps) == 4
    assert ps[0].external_id == "5101378008"
    assert ps[0].title == "Account Executive, Public Sector"
    assert ps[0].location == "Sydney, Australia"
    assert ps[0].url.startswith("https://job-boards.greenhouse.io/anthropic/jobs/")
    assert ps[0].description  # content=true fixture carries JD html


def test_lever_parse():
    ps = lever.parse(load("lever"))
    assert_postings_valid(ps)
    assert len(ps) == 4
    assert ps[0].title == "Administrative Business Partner"
    assert ps[0].location == "London, United Kingdom"
    assert ps[0].url.startswith("https://jobs.lever.co/palantir/")


def test_ashby_parse():
    ps = ashby.parse(load("ashby"))
    assert_postings_valid(ps)
    assert len(ps) == 4
    assert ps[0].title == "Technical Program Manager, Compute Infrastructure"
    assert ps[0].location == "San Francisco"


def test_workday_parse_joins_url():
    ps = workday.parse(load("workday"), public_base="https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite")
    assert_postings_valid(ps)
    assert ps[0].external_id == "JR2022101"
    assert ps[0].url.startswith(
        "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/")
    assert ps[0].location == "3 Locations"


def test_eightfold_parse():
    ps = eightfold.parse(load("eightfold"))
    assert_postings_valid(ps)
    assert ps[0].external_id == "127001"
    assert ps[0].title == "BU Analyst - Catalyst Rotation Program"
    assert "rotations" in ps[0].description


def test_jibe_parse():
    ps = jibe.parse(load("jibe"), public_base="https://careers.amd.com/careers-home/jobs")
    assert_postings_valid(ps)
    assert len(ps) == 3
    assert ps[0].external_id == "88725"
    assert ps[0].title == "Test Engineer"
    assert ps[0].url == "https://careers.amd.com/careers-home/jobs/88725"
    assert ps[0].description  # listing carries full JD


def test_smartrecruiters_parse():
    ps = smartrecruiters.parse(load("smartrecruiters"), company="Visa")
    assert_postings_valid(ps)
    assert ps[0].title == "Sr. Manager"
    assert ps[0].url == "https://jobs.smartrecruiters.com/Visa/744000133907678"
    assert ps[0].location == "Austin"


def test_simplify_parse_filters_inactive_and_carries_company():
    raw = load("simplify")
    ps = simplify.parse(raw)
    active_ids = {r["id"] for r in raw if r["active"]}
    assert {p.external_id for p in ps} == active_ids
    for p in ps:
        assert p.company_name
    inactive = [r["id"] for r in raw if not r["active"]]
    assert all(p.external_id not in inactive for p in ps)


def test_simplify_parse_carries_sponsorship_hint():
    raw = [{
        "id": "x1", "title": "Strategy Analyst", "company_name": "Acme",
        "url": "https://example.com/x1", "active": True,
        "locations": ["NYC"], "sponsorship": "Does Not Offer Sponsorship",
        "source": "Simplify", "date_posted": 1753600000,
    }]
    ps = simplify.parse(raw)
    assert ps[0].raw["sponsorship"] == "Does Not Offer Sponsorship"
