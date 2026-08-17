"""The Candidate Pack: one directory owns everything personal.

The engine reads a person only through scout.candidate.load(); no module
carries embedded personal text. A missing or broken pack fails loudly with
the exact file named, and the shipped example persona must boot everything.
"""
import pathlib
import shutil

import pytest

from scout import candidate

EXAMPLE = pathlib.Path(__file__).parent.parent / "candidate-example"


@pytest.fixture
def pack(tmp_path, monkeypatch):
    dst = tmp_path / "pack"
    shutil.copytree(EXAMPLE, dst)
    monkeypatch.setenv("SCOUT_CANDIDATE_DIR", str(dst))
    candidate.reload()
    yield dst
    candidate.reload()


def test_example_pack_loads_completely(pack):
    c = candidate.load()
    assert len(c.profile) > 500
    assert len(c.profile_redacted) > 100
    assert c.constraints["needs_sponsorship"] is False
    assert c.constraints["cohort"]["type"] == "experienced"
    assert c.variant_ids(), "example must define at least one resume variant"
    assert c.targets["title_families"], "example must define title families"
    assert (pack / "universe.json").exists()


def test_missing_pack_names_the_example(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_CANDIDATE_DIR", str(tmp_path / "nope"))
    candidate.reload()
    with pytest.raises(candidate.CandidateError) as e:
        candidate.load()
    assert "candidate-example" in str(e.value)


def test_missing_required_file_is_named(pack, monkeypatch):
    (pack / "constraints.toml").unlink()
    candidate.reload()
    with pytest.raises(candidate.CandidateError) as e:
        candidate.load()
    assert "constraints.toml" in str(e.value)


def test_broken_toml_is_named(pack):
    (pack / "constraints.toml").write_text("needs_sponsorship = ")
    candidate.reload()
    with pytest.raises(candidate.CandidateError) as e:
        candidate.load()
    assert "constraints.toml" in str(e.value)


def test_load_is_cached_until_reload(pack):
    c1 = candidate.load()
    (pack / "profile.md").write_text("changed " * 100)
    assert candidate.load() is c1
    candidate.reload()
    assert candidate.load().profile.startswith("changed")
