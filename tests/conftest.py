"""Every test runs against a pack: the strict fixture persona by default.

pack-strict (Sam Okafor, fictional) mirrors the constraint shape the suite
was written under — F-1, new-grad 2027, all kill gates active — so gate and
calibration semantics are unchanged. Tests for the other path opt into
candidate-example (US citizen, experienced) explicitly.
"""
import pathlib

import pytest

from scout import candidate

STRICT = pathlib.Path(__file__).parent / "fixtures" / "pack-strict"


@pytest.fixture(autouse=True)
def _default_pack(monkeypatch):
    monkeypatch.setenv("SCOUT_CANDIDATE_DIR", str(STRICT))
    candidate.reload()
    yield
    candidate.reload()
