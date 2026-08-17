"""The setup interview: resume in, validated pack out."""
import json
import pathlib

import pytest

from scout import candidate, onboard
from scout.judge import runner

RESUME = """Jordan Lee — jordan@example.com
Product Analyst, SaaSCo (2023-2026): owned activation metrics, ran the
experiment review, built a self-serve dashboard cutting ad-hoc asks 50%.
BS Statistics, State University, 2023. SQL, dbt, Python.
"""

DRAFT = {
    "profile_md": ("# Candidate profile: Jordan Lee\n\n"
                   + "Jordan Lee is a product analyst with three years of "
                     "commercial experience owning activation metrics and "
                     "experiment review at a SaaS company. " * 8
                   + "\n\n## Scoring calibration\nScore against this "
                     "candidate honestly.\n\n## Claim boundaries\nNo "
                     "invented facts."),
    "constraints": {
        "needs_sponsorship": False, "us_citizen": True, "us_person": True,
        "has_phd": False, "security_clearance": "none",
        "enrolled_program": "none",
        "identity": {"name": "Jordan Lee", "subject": "they",
                     "object": "them", "possessive": "their",
                     "affinities": ["State University"]},
        "cohort": {"type": "experienced", "graduation_year": None,
                   "years": 3},
        "locations": {"us_only": True, "allow": ["remote"]},
    },
    "targets": {"title_families": ["product analyst", "analytics engineer"]},
    "variants": [{"id": "ANALYST", "line": "Metrics ownership first."}],
    "questions": ["Are you open to hybrid roles outside your city?"],
}


def test_interview_writes_a_validating_pack(tmp_path, monkeypatch):
    calls = []

    def fake_call(name, context, schema, tools=(), doctrine=None,
                  model=None, render=True):
        calls.append((name, render))
        if name == "onboard_draft":
            assert "Jordan Lee" in json.dumps(context)
            return DRAFT, {"prompt_name": name, "ok": True, "seconds": 1}
        refined = json.loads(json.dumps(DRAFT))
        refined["constraints"]["locations"]["allow"] = ["remote", "chicago"]
        refined["questions"] = []
        return refined, {"prompt_name": name, "ok": True, "seconds": 1}

    monkeypatch.setattr(onboard.runner, "call", fake_call)
    resume = tmp_path / "resume.txt"
    resume.write_text(RESUME)
    dest = tmp_path / "pack"
    monkeypatch.setenv("SCOUT_CANDIDATE_DIR", str(dest))
    candidate.reload()
    problems = onboard.interview(resume, dest,
                                 ask=lambda q: "yes, chicago works",
                                 say=lambda *a: None)
    assert problems == []
    assert [c[0] for c in calls] == ["onboard_draft", "onboard_refine"]
    assert all(r is False for _, r in calls), "onboarding must not render"
    c = candidate.load()
    assert c.constraints["identity"]["name"] == "Jordan Lee"
    assert "chicago" in c.constraints["locations"]["allow"]
    assert c.variant_ids() == ["ANALYST"]
    assert (dest / "calibration.json").exists(), "engine files copied"


def test_interview_refuses_to_overwrite_a_pack(tmp_path, monkeypatch):
    dest = tmp_path / "pack"
    dest.mkdir()
    (dest / "profile.md").write_text("existing")
    with pytest.raises(candidate.CandidateError):
        onboard.write_pack(DRAFT, dest)
    assert (dest / "profile.md").read_text() == "existing"


def test_skipped_answers_skip_the_refine_call(tmp_path, monkeypatch):
    calls = []

    def fake_call(name, *a, **k):
        calls.append(name)
        return DRAFT, {"prompt_name": name, "ok": True, "seconds": 1}

    monkeypatch.setattr(onboard.runner, "call", fake_call)
    resume = tmp_path / "resume.txt"
    resume.write_text(RESUME)
    dest = tmp_path / "pack"
    monkeypatch.setenv("SCOUT_CANDIDATE_DIR", str(dest))
    candidate.reload()
    onboard.interview(resume, dest, ask=lambda q: "",
                      say=lambda *a: None)
    assert calls == ["onboard_draft"], "no answers, no refine spend"
