import json
from pathlib import Path

import pytest

from scout import db
from scout.importers import rolewatch_config, survey_xlsx, universe, watchlist_md

IMP = Path(__file__).parent / "fixtures" / "import"
def _big_universe(tmp_path):
    """A synthetic 160-company universe: the at-scale seeding contract
    without anyone's real search in the repo."""
    import json as _json
    comps = [{"name": f"Co {i}", "slug": f"co-{i}",
              "tier": ["1", "2", "3"][i % 3],
              "thesis": f"thesis {i}",
              "ats": "greenhouse", "token": f"co{i}"}
             for i in range(160)]
    path = tmp_path / "universe.json"
    path.write_text(_json.dumps({"companies": comps}))
    return path


def _survey_file():
    """The operator's real survey workbook; never ships in the mirror."""
    found = next(IMP.glob("*Role_Survey*.xlsx"), None)
    if found is None:
        pytest.skip("no local survey workbook (public mirror)")
    return found


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "scout.db")


def test_config_import_creates_boards_and_companies(conn):
    n = rolewatch_config.import_config(conn, IMP / "config.json")
    assert n == 18
    boards = conn.execute("SELECT * FROM boards").fetchall()
    assert len(boards) == 18
    gh = conn.execute(
        "SELECT * FROM boards b JOIN companies c ON b.company_id=c.id "
        "WHERE c.slug='anthropic'").fetchone()
    assert gh["ats"] == "greenhouse"
    assert gh["endpoint"] == "https://api.greenhouse.io/v1/boards/anthropic/embed/jobs"
    wd = conn.execute(
        "SELECT * FROM boards b JOIN companies c ON b.company_id=c.id "
        "WHERE c.slug='nvidia'").fetchone()
    assert wd["ats"] == "workday"
    assert wd["endpoint"] == ("https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/"
                              "NVIDIAExternalCareerSite/jobs")
    params = json.loads(wd["params_json"])
    assert params["public_base"] == ("https://nvidia.wd5.myworkdayjobs.com/en-US/"
                                     "NVIDIAExternalCareerSite")


def test_config_import_idempotent(conn):
    rolewatch_config.import_config(conn, IMP / "config.json")
    rolewatch_config.import_config(conn, IMP / "config.json")
    assert conn.execute("SELECT COUNT(*) c FROM boards").fetchone()["c"] == 18


def test_survey_import_tiers_and_deadlines(conn):
    stats = survey_xlsx.import_survey(conn, _survey_file())
    assert stats["companies"] >= 40
    amd = conn.execute("SELECT * FROM companies WHERE slug='amd'").fetchone()
    assert amd["tier"] == "1"
    assert amd["thesis"]
    anduril = conn.execute("SELECT * FROM companies WHERE slug='anduril'").fetchone()
    assert anduril["tier"] == "blocked"
    qcom = conn.execute("SELECT * FROM companies WHERE slug='qualcomm'").fetchone()
    assert qcom is not None  # multi-company cells split
    mck = conn.execute(
        "SELECT a.* FROM applications a JOIN companies c ON a.company_id=c.id "
        "WHERE c.slug='mckinsey'").fetchone()
    assert mck["deadline"] == "2026-08-11"


def test_watchlist_import_channels(conn):
    n = watchlist_md.import_watchlist(conn, IMP / "speculative-watchlist.md")
    assert n >= 20
    nd = conn.execute(
        "SELECT * FROM companies WHERE slug='nimbus-dynamics'").fetchone()
    assert nd["channel"] == "cold"
    assert nd["funding"]
    qf = conn.execute(
        "SELECT * FROM companies WHERE slug='quanta-forge'").fetchone()
    assert qf["channel"] == "apply_note"
    hm = conn.execute(
        "SELECT * FROM companies WHERE slug='helios-motion'").fetchone()
    assert hm["channel"] == "watch"


def test_universe_seed_loads_at_scale(conn, tmp_path):
    n = universe.load_universe(conn, _big_universe(tmp_path))
    assert n >= 150
    first = conn.execute("SELECT * FROM companies WHERE slug='co-0'").fetchone()
    assert first["tier"] == "1"
    last = conn.execute("SELECT * FROM companies WHERE slug='co-159'").fetchone()
    assert last is not None
    tiers = {r["tier"] for r in conn.execute("SELECT tier FROM companies")}
    assert tiers == {"1", "2", "3"}


def test_probe_creates_board_on_first_live_hit(conn, monkeypatch):
    from scout.importers import probe

    cid = conn.execute(
        "INSERT INTO companies (name, slug, curated) VALUES ('Groq', 'groq', 1)").lastrowid
    comp = conn.execute("SELECT * FROM companies WHERE id=?", (cid,)).fetchone()

    def fake_get(url, headers=None, etag=None):
        if "greenhouse" in url and "/groq/" in url:
            return {"name": "Groq", "jobs": [
                {"id": 1, "title": "BizOps Analyst",
                 "absolute_url": "https://boards.greenhouse.io/groq/jobs/1",
                 "content": "Groq is hiring for GroqCloud."}]}, None
        from scout.ingest.base import FetchError
        raise FetchError("404", status=404)

    monkeypatch.setattr("scout.ingest.base.http_get_json", fake_get)
    assert probe.probe_company(conn, comp) is True
    board = conn.execute("SELECT * FROM boards WHERE company_id=?", (cid,)).fetchone()
    assert board["ats"] == "greenhouse"
    assert "groq" in board["endpoint"]


def test_full_seed_idempotent(conn, tmp_path):
    universe.load_universe(conn, _big_universe(tmp_path))
    rolewatch_config.import_config(conn, IMP / "config.json")
    survey_xlsx.import_survey(conn, _survey_file())
    watchlist_md.import_watchlist(conn, IMP / "speculative-watchlist.md")
    c1 = conn.execute("SELECT COUNT(*) c FROM companies").fetchone()["c"]
    b1 = conn.execute("SELECT COUNT(*) c FROM boards").fetchone()["c"]
    universe.load_universe(conn, _big_universe(tmp_path))
    rolewatch_config.import_config(conn, IMP / "config.json")
    survey_xlsx.import_survey(conn, _survey_file())
    watchlist_md.import_watchlist(conn, IMP / "speculative-watchlist.md")
    assert conn.execute("SELECT COUNT(*) c FROM companies").fetchone()["c"] == c1
    assert conn.execute("SELECT COUNT(*) c FROM boards").fetchone()["c"] == b1
