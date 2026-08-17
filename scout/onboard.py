"""Resume-to-pack onboarding: the setup interview.

`scout init --interview --resume resume.txt` is the distance between "my
friend has a resume" and "the system runs for them": the judge drafts the
pack from the resume, asks only the questions the resume cannot answer,
applies the answers, validates, and points at the next command. Without
this, the pack is a blank page and nobody finishes setup.
"""
import json
from pathlib import Path

from scout import candidate
from scout.judge import runner

DRAFT_SCHEMA = {
    "type": "object",
    "required": ["profile_md", "constraints", "targets", "variants",
                 "questions"],
    "properties": {
        "profile_md": {"type": "string"},
        "constraints": {"type": "object"},
        "targets": {"type": "object"},
        "variants": {"type": "array"},
        "questions": {"type": "array"},
    },
}

MAX_RESUME_CHARS = 60_000


def draft(resume_text: str) -> dict | None:
    out, telemetry = runner.call(
        "onboard_draft", {"resume": resume_text[:MAX_RESUME_CHARS]},
        DRAFT_SCHEMA, render=False)
    return out


def refine(pack_draft: dict, answers: list[dict]) -> dict | None:
    out, telemetry = runner.call(
        "onboard_refine", {"draft": pack_draft, "answers": answers},
        DRAFT_SCHEMA, render=False)
    return out


def write_pack(data: dict, dest: Path) -> None:
    """Materialize a drafted pack as files. Existing files are refused."""
    dest.mkdir(parents=True, exist_ok=True)
    if (dest / "profile.md").exists():
        raise candidate.CandidateError(
            f"{dest}/profile.md already exists; move it aside before "
            f"re-running the interview.")
    (dest / "profile.md").write_text(data["profile_md"].strip() + "\n")
    (dest / "profile_redacted.md").write_text(_redact(data) + "\n")
    (dest / "constraints.toml").write_text(_constraints_toml(
        data.get("constraints", {})))
    fams = (data.get("targets") or {}).get("title_families", [])
    (dest / "targets.toml").write_text(
        "# Title families: regex patterns; a matching title always survives\n"
        "# the seniority and department filters.\n"
        "title_families = [\n"
        + "".join(f"  {json.dumps(f)},\n" for f in fams) + "]\n")
    variants = data.get("variants") or []
    out = ["# Resume variants: the documents you actually maintain.", ""]
    for v in variants:
        out += ["[[variant]]", f"id = {json.dumps(v.get('id', 'MAIN'))}",
                f"line = {json.dumps(v.get('line', ''))}", ""]
    (dest / "variants.toml").write_text("\n".join(out))
    example = candidate.EXAMPLE_DIR
    for name in ("calibration.json", "doctrine.toml", "universe.json"):
        if not (dest / name).exists():
            (dest / name).write_text((example / name).read_text())


def _redact(data: dict) -> str:
    """A safe one-paragraph variant for web-research prompts: role shape and
    wants only — no name, no status, no employer names."""
    cons = data.get("constraints", {})
    cohort = cons.get("cohort", {})
    frame = (f"graduating {cohort.get('graduation_year')}"
             if cohort.get("type") == "new_grad"
             else f"about {cohort.get('years', '?')} years of experience")
    fams = (data.get("targets") or {}).get("title_families", [])[:4]
    wants = ", ".join(f.replace("\\b", "") for f in fams) or "generalist roles"
    return (f"A candidate with {frame}, US-based, targeting: {wants}. "
            f"Details on request.")


def _constraints_toml(c: dict) -> str:
    ident = c.get("identity", {})
    cohort = c.get("cohort", {})
    locs = c.get("locations", {})

    def b(key, default):
        return str(bool(c.get(key, default))).lower()

    lines = [
        "# The gate switchboard: which deterministic kill patterns apply to",
        "# YOU. Every pattern is always detected; these decide kill vs flag.",
        "",
        f"needs_sponsorship = {b('needs_sponsorship', True)}",
        f"us_citizen = {b('us_citizen', False)}",
        f"us_person = {b('us_person', False)}",
        f"has_phd = {b('has_phd', False)}",
        f"security_clearance = {json.dumps(c.get('security_clearance', 'none'))}",
        f"enrolled_program = {json.dumps(c.get('enrolled_program', 'none'))}",
        "",
        "[identity]",
        f"name = {json.dumps(ident.get('name', ''))}",
        f"subject = {json.dumps(ident.get('subject', 'they'))}",
        f"object = {json.dumps(ident.get('object', 'them'))}",
        f"possessive = {json.dumps(ident.get('possessive', 'their'))}",
        f"affinities = {json.dumps(ident.get('affinities', []))}",
        "",
        "[cohort]",
        f"type = {json.dumps(cohort.get('type', 'experienced'))}",
    ]
    if cohort.get("graduation_year"):
        lines.append(f"graduation_year = {int(cohort['graduation_year'])}")
    if cohort.get("years") is not None:
        lines.append(f"years = {int(cohort['years'])}")
    lines += [
        "",
        "[locations]",
        f"us_only = {str(bool(locs.get('us_only', True))).lower()}",
        f"allow = {json.dumps(locs.get('allow', []))}",
    ]
    return "\n".join(lines) + "\n"


def interview(resume_path: Path, dest: Path, ask=input,
              say=print) -> list[str]:
    """The full flow. Returns validate_pack()'s problem list (empty=clean)."""
    resume = Path(resume_path).read_text(errors="replace")
    say(f"reading resume ({len(resume)} chars) and drafting your pack...")
    d = draft(resume)
    if d is None:
        raise RuntimeError("the drafting call failed; check `claude` auth "
                           "and re-run — nothing was written")
    questions = d.get("questions") or []
    answers = []
    if questions:
        say(f"\n{len(questions)} questions the resume could not answer "
            f"(enter to skip any):")
        for q in questions:
            a = ask(f"  {q}\n  > ")
            if a and a.strip():
                answers.append({"question": q, "answer": a.strip()})
    if answers:
        say("applying your answers...")
        refined = refine(d, answers)
        d = refined or d
    write_pack(d, dest)
    candidate.reload()
    problems = candidate.validate_pack()
    if problems:
        say("\npack written with issues to fix by hand:")
        for p in problems:
            say(f"  - {p}")
    else:
        say(f"\npack written to {dest} and validates clean.")
        say("next: review each file (they are yours to edit), then run:")
        say("  python3 -m scout.cli seed --probe   # load your universe")
        say("  python3 -m scout.cli poll           # first real cycle")
    return problems
