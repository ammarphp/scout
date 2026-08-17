"""Candidate profile access: a thin door to the Candidate Pack.

No personal text lives here. The narrative the scorer reasons against is the
pack's profile.md; the redacted variant is what web-research prompts may see.
"""
from scout import candidate


def load() -> str:
    return candidate.load().profile


def load_redacted() -> str:
    return candidate.load().profile_redacted
