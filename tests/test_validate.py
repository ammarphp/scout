"""scout validate: a pack is checked before it is trusted.

The onboarding contract: every problem is named with its file and fix, exit
code 0 clean / 1 problems, and the example pack must validate clean forever.
"""
import pathlib
import shutil

import pytest

from scout import candidate
from scout.candidate import validate_pack

EXAMPLE = pathlib.Path(__file__).parent.parent / "candidate-example"


@pytest.fixture
def pack(tmp_path, monkeypatch):
    dst = tmp_path / "pack"
    shutil.copytree(EXAMPLE, dst)
    monkeypatch.setenv("SCOUT_CANDIDATE_DIR", str(dst))
    candidate.reload()
    yield dst
    candidate.reload()


def test_example_pack_validates_clean(pack):
    assert validate_pack() == []


def test_missing_identity_name_is_reported(pack):
    t = (pack / "constraints.toml").read_text()
    (pack / "constraints.toml").write_text(
        t.replace('name = "Alex Rivera"', ""))
    candidate.reload()
    probs = validate_pack()
    assert any("identity" in p and "name" in p for p in probs)


def test_no_variants_is_reported(pack):
    (pack / "variants.toml").write_text("# none\n")
    candidate.reload()
    probs = validate_pack()
    assert any("variants" in p for p in probs)


def test_bad_title_family_regex_is_reported(pack):
    (pack / "targets.toml").write_text(
        'title_families = ["product (analyst"]\n')
    candidate.reload()
    probs = validate_pack()
    assert any("targets.toml" in p and "regex" in p.lower() for p in probs)


def test_new_grad_without_year_is_reported(pack):
    t = (pack / "constraints.toml").read_text()
    t = t.replace('type = "experienced"', 'type = "new_grad"')
    t = t.replace("years = 3", "")
    (pack / "constraints.toml").write_text(t)
    candidate.reload()
    probs = validate_pack()
    assert any("graduation_year" in p for p in probs)


def test_thin_profile_is_reported(pack):
    (pack / "profile.md").write_text("I want a job.")
    candidate.reload()
    probs = validate_pack()
    assert any("profile.md" in p for p in probs)


def test_unknown_calibration_cap_is_reported(pack):
    import json
    cfg = json.loads((pack / "calibration.json").read_text())
    cfg["caps"]["made_up_cap"] = 9
    (pack / "calibration.json").write_text(json.dumps(cfg))
    candidate.reload()
    probs = validate_pack()
    assert any("made_up_cap" in p for p in probs)
