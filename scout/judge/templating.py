"""Prompt templating from the Candidate Pack.

Prompt files carry {{token}} placeholders instead of any personal text; every
judge call renders them from the loaded pack. Tokens are a fixed namespace —
an unknown {{...}} stays verbatim in the text so tests can catch it — and the
delimiters are double braces, which never occur in the prompts' JSON schema
examples.
"""
import re

from scout import candidate

_TOKEN = re.compile(r"\{\{([a-z_.]+)\}\}")


def context() -> dict:
    c = candidate.load()
    ident = (c.constraints or {}).get("identity", {})
    cohort = (c.constraints or {}).get("cohort", {})
    year = int(cohort.get("graduation_year", 0)) \
        if cohort.get("type") == "new_grad" else 0
    variants = "\n".join(f"  {v['id']}: {v.get('line', '')}"
                         for v in c.variants)
    return {
        "candidate.name": ident.get("name", "the candidate"),
        "candidate.subject": ident.get("subject", "they"),
        "candidate.object": ident.get("object", "them"),
        "candidate.possessive": ident.get("possessive", "their"),
        "candidate.affinities": ", ".join(
            ident.get("affinities", [])) or "shared school or city",
        "variants.block": variants,
        "variants.ids": "|".join(c.variant_ids()) or "NONE",
        "cohort.target": str(year or "none"),
        "cohort.prior": str(year - 1) if year else "none",
        "cohort.frame": _cohort_frame(cohort, year),
    }


def _cohort_frame(cohort: dict, year: int) -> str:
    if year:
        return (f"a graduating student available from mid-{year}; postings "
                f"aimed at the {year - 1} cohort want a seat filled a year "
                f"before availability")
    years = cohort.get("years")
    if years:
        return (f"an experienced professional with about {years} years; "
                f"graduating-cohort programs are the wrong cohort entirely")
    return "an active candidate; no graduating-cohort framing applies"


def render(text: str) -> str:
    ctx = context()
    return _TOKEN.sub(lambda m: ctx.get(m.group(1), m.group(0)), text)


def unresolved(text: str) -> list[str]:
    """Known-namespace tokens that failed to resolve — a render bug."""
    ctx = context()
    bad = []
    for m in _TOKEN.finditer(text):
        key = m.group(1)
        ns = key.split(".")[0]
        if ns in ("candidate", "variants", "cohort") and key not in ctx:
            bad.append(key)
    return bad
