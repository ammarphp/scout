"""Prompts carry no person; the pack fills them in per call."""
import pathlib

import pytest

from scout import candidate
from scout.judge import templating

PROMPTS = sorted((pathlib.Path(__file__).parent.parent / "prompts").glob("*.md"))
EXAMPLE = pathlib.Path(__file__).parent.parent / "candidate-example"


def test_no_prompt_carries_personal_text():
    for p in PROMPTS:
        text = p.read_text()
        for term in ("Ammar", "Buraak", "Penn", "F-1", " his ", " he ",
                     "SEMI", "STRAT", "MACRO", "2027", "2026"):
            assert term not in text, f"{p.name} still carries {term!r}"


def test_render_fills_identity_and_variants():
    rendered = templating.render(
        "Judge for {{candidate.name}} ({{candidate.subject}}/"
        "{{candidate.possessive}}). Variants:\n{{variants.block}}\n"
        "enum: {{variants.ids}}; cohort {{cohort.target}}/{{cohort.prior}}")
    assert "Sam Okafor" in rendered
    assert "they/their" in rendered
    assert "FDE:" in rendered and "STRAT" in rendered
    assert "2027" in rendered and "2026" in rendered


def test_every_prompt_renders_clean_for_both_personas(monkeypatch):
    for pack_env in (None, str(EXAMPLE)):
        if pack_env:
            monkeypatch.setenv("SCOUT_CANDIDATE_DIR", pack_env)
            candidate.reload()
        for p in PROMPTS:
            rendered = templating.render(p.read_text())
            assert not templating.unresolved(rendered), p.name
            assert "{{candidate" not in rendered, p.name
        candidate.reload()


def test_experienced_persona_gets_experienced_cohort_frame(monkeypatch):
    monkeypatch.setenv("SCOUT_CANDIDATE_DIR", str(EXAMPLE))
    candidate.reload()
    ctx = templating.context()
    assert ctx["cohort.target"] == "none"
    assert "experienced professional" in ctx["cohort.frame"]
    assert "Alex Rivera" == ctx["candidate.name"]
