"""The Candidate Pack loader: the only door between a person and the engine.

Everything about the candidate — narrative profile, constraints, calibration,
targets, resume variants, universe, doctrine — lives in one directory. The
engine reads it exclusively through load(); no module embeds personal text.
Point SCOUT_CANDIDATE_DIR at a pack, or keep the default `candidate/` next to
the repo root. The shipped `candidate-example/` persona boots the whole
system and doubles as the documentation for every file.
"""
import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).parent.parent
DEFAULT_DIR = REPO_ROOT / "candidate"
EXAMPLE_DIR = REPO_ROOT / "candidate-example"

REQUIRED = ("profile.md", "constraints.toml", "targets.toml",
            "variants.toml", "calibration.json")
OPTIONAL = ("profile_redacted.md", "doctrine.toml", "universe.json")


class CandidateError(RuntimeError):
    """A pack problem the user must fix; the message names the file."""


@dataclass
class Candidate:
    root: Path
    profile: str
    profile_redacted: str
    constraints: dict
    calibration: dict
    targets: dict
    variants: list = field(default_factory=list)
    doctrine: dict = field(default_factory=dict)

    def variant_ids(self) -> list[str]:
        return [v["id"] for v in self.variants if v.get("id")]

    @property
    def universe_path(self) -> Path:
        return self.root / "universe.json"


_cache: dict = {}


def pack_dir() -> Path:
    return Path(os.environ.get("SCOUT_CANDIDATE_DIR") or DEFAULT_DIR)


def reload() -> None:
    _cache.clear()


def load() -> Candidate:
    if "c" in _cache:
        return _cache["c"]
    root = pack_dir()
    if not root.is_dir():
        raise CandidateError(
            f"no candidate pack at {root}. Copy candidate-example/ to "
            f"candidate/ (or set SCOUT_CANDIDATE_DIR) and edit it: the "
            f"example is a complete, working persona.")
    missing = [f for f in REQUIRED if not (root / f).exists()]
    if missing:
        raise CandidateError(
            f"candidate pack at {root} is missing: {', '.join(missing)}. "
            f"See candidate-example/ for a working copy of each.")
    c = Candidate(
        root=root,
        profile=(root / "profile.md").read_text(),
        profile_redacted=_read(root, "profile_redacted.md", ""),
        constraints=_toml(root / "constraints.toml"),
        calibration=_json(root / "calibration.json"),
        targets=_toml(root / "targets.toml"),
        variants=_toml(root / "variants.toml").get("variant", []),
        doctrine=(_toml(root / "doctrine.toml")
                  if (root / "doctrine.toml").exists() else {}),
    )
    _cache["c"] = c
    return c


def _read(root: Path, name: str, default: str) -> str:
    p = root / name
    return p.read_text() if p.exists() else default


def _toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as e:
        raise CandidateError(f"{path.name} is not valid TOML: {e}") from e


def _json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as e:
        raise CandidateError(f"{path.name} is not valid JSON: {e}") from e


KNOWN_CAPS = {"cohort_match", "junior", "unverified", "years_2_4_commercial",
              "years_2_4_technical", "years_5_plus", "wrong_cohort",
              "domain_gap_moderate", "domain_gap_large"}


def validate_pack() -> list[str]:
    """Every problem named with its file and its fix. Empty means clean."""
    import re
    probs = []
    try:
        c = load()
    except CandidateError as e:
        return [str(e)]
    ident = (c.constraints or {}).get("identity", {})
    if not ident.get("name"):
        probs.append("constraints.toml [identity]: add name = \"...\" — "
                     "prompts address the candidate by it")
    for k in ("subject", "object", "possessive"):
        if not ident.get(k):
            probs.append(f"constraints.toml [identity]: add {k} — pronoun "
                         f"used in every scoring prompt")
    cohort = (c.constraints or {}).get("cohort", {})
    if cohort.get("type") == "new_grad" and not cohort.get("graduation_year"):
        probs.append("constraints.toml [cohort]: new_grad needs "
                     "graduation_year — cohort scoring keys off it")
    if cohort.get("type") not in ("new_grad", "experienced"):
        probs.append("constraints.toml [cohort]: type must be new_grad or "
                     "experienced")
    if not c.variant_ids():
        probs.append("variants.toml: define at least one [[variant]] with an "
                     "id — every scored role is assigned one")
    for pat in (c.targets or {}).get("title_families", []):
        try:
            re.compile(pat)
        except re.error as e:
            probs.append(f"targets.toml: bad regex {pat!r} ({e})")
    if not (c.targets or {}).get("title_families"):
        probs.append("targets.toml: title_families is empty — nothing would "
                     "survive routing at uncurated companies")
    if len(c.profile.split()) < 120:
        probs.append("profile.md: under ~120 words; the scorer reasons "
                     "against this text and needs real substance (history, "
                     "strengths, wants, calibration)")
    unknown = set((c.calibration.get("caps") or {})) - KNOWN_CAPS
    for cap in sorted(unknown):
        probs.append(f"calibration.json: unknown cap {cap!r} (known: "
                     f"{', '.join(sorted(KNOWN_CAPS))})")
    return probs
