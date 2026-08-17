"""Experience-aware score calibration, read from the Candidate Pack.

Scores are capped by what the posting actually asks for relative to the
candidate's declared market position, and the caps are enforced in code at
record time — the blind-score incident proved that a cap living only in a
prompt is a suggestion, not a rule.

Everything tunable lives in the pack's calibration.json (caps and the
experience-model paragraph the scorer reasons from) and constraints.toml
(cohort type and year). Code changes should never be needed for a career
change: raise the 2-4 year caps after a first job, bump graduation_year for
a later cohort, or switch cohort.type to "experienced" and the new-grad
frame turns off entirely.
"""
import json
from pathlib import Path

from scout import candidate as _candidate

CONFIG_PATH = Path(__file__).parent.parent.parent / "seeds" / "calibration.json"

DEFAULTS = {
    "experience_model": "",
    "caps": {
        "cohort_match": 10,        # explicitly his graduation cohort
        "junior": 8,               # generic 0-2 years / unstated
        "unverified": 7,           # the model did not report a floor at all
        "years_2_4_commercial": 7,
        "years_2_4_technical": 6,  # mixed counts as technical
        "years_5_plus": 6,
        "wrong_cohort": 6,         # 2026 grads / immediate fill
        "domain_gap_moderate": 7,
        "domain_gap_large": 5,
    },
    # Tier, channel and the operator thesis are the operator's own enthusiasm;
    # feeding them to the scorer let them inflate scores ("tier-1 company whose
    # thesis maps directly onto the CV"). Blind by default. Sponsorship posture
    # stays visible because it is a structural fact, not a prior.
    "company_context_in_scoring": False,
}

_cfg = None
_cfg_pack = None


def config() -> dict:
    global _cfg, _cfg_pack
    # keyed to the loaded pack: switching packs (tests, re-onboarding)
    # invalidates automatically
    current = id(_candidate.load())
    if _cfg_pack != current:
        _cfg = None
        _cfg_pack = current
    if _cfg is None:
        cfg = json.loads(json.dumps(DEFAULTS))  # deep copy
        # the pack is the authority; the legacy seeds file remains as a
        # fallback layer for installs mid-migration
        overrides = []
        if CONFIG_PATH.exists():
            try:
                overrides.append(json.loads(CONFIG_PATH.read_text()))
            except (OSError, json.JSONDecodeError):
                pass
        overrides.append(_candidate.load().calibration)
        for override in overrides:
            for key, value in override.items():
                if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                    cfg[key].update(value)
                else:
                    cfg[key] = value
        _cfg = cfg
    return _cfg


def reload_config() -> dict:
    global _cfg
    _cfg = None
    return config()


def experience_model() -> str:
    return config()["experience_model"]


def cohort() -> dict:
    return (_candidate.load().constraints or {}).get("cohort", {})


def grad_year() -> int:
    """The cohort year that may score a 10; 0 when not a new grad."""
    c = cohort()
    if c.get("type") != "new_grad":
        return 0
    return int(c.get("graduation_year", 0))


def company_blind() -> bool:
    return not config().get("company_context_in_scoring", False)


def compute_cap(fields: dict) -> tuple[int, list[str]]:
    """Return (cap, rules_fired) for one posting's extracted fields.

    Fields (all optional; absence is treated conservatively):
      experience_floor: none | 0-2 | 2-4 | 5+ | unstated
      experience_kind:  commercial | technical | mixed | na
      cohort_target:    2026 | 2027 | both | none
      domain_gap:       none | moderate | large
    """
    caps = config()["caps"]
    fields = fields or {}
    # "unstated" means the model looked and found no floor. A MISSING key means
    # it did not answer, which is weaker evidence and gets a stricter cap:
    # absent evidence is not evidence of absence.
    unverified = not fields.get("experience_floor")
    floor = fields.get("experience_floor") or "unstated"
    kind = fields.get("experience_kind") or "na"
    cohort = fields.get("cohort_target") or "none"
    gap = fields.get("domain_gap") or "none"

    year = str(grad_year() or "")
    # An experienced candidate matches no graduating cohort: any verified
    # cohort-targeted posting is the wrong cohort for them.
    cohort_match = bool(year) and (cohort == year or cohort == "both")

    applicable: list[tuple[int, str]] = []
    if cohort not in ("none",) and not cohort_match:
        applicable.append((caps["wrong_cohort"], "wrong_cohort"))
    if floor in ("none", "0-2", "unstated"):
        if cohort_match:
            applicable.append((caps["cohort_match"], "cohort_match"))
        else:
            applicable.append((caps["junior"], "junior"))
    elif floor == "2-4":
        if kind == "commercial":
            applicable.append((caps["years_2_4_commercial"], "years_2_4_commercial"))
        else:
            applicable.append((caps["years_2_4_technical"], "years_2_4_technical"))
    elif floor == "5+":
        applicable.append((caps["years_5_plus"], "years_5_plus"))
    if gap == "moderate":
        applicable.append((caps["domain_gap_moderate"], "domain_gap_moderate"))
    elif gap == "large":
        applicable.append((caps["domain_gap_large"], "domain_gap_large"))

    if unverified:
        applicable.append((caps["unverified"], "unverified_extraction"))
    if not applicable:
        applicable.append((caps["junior"], "junior"))
    cap = min(c for c, _ in applicable)
    rules = [name for c, name in applicable if c == cap]
    return cap, rules
