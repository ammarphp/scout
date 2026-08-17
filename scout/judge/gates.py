"""Artifact gates: decisions rest on evidence in the JD, never on trust.

Two tiers, both enforced in code at record time:

Tier A — deterministic kill patterns over the FULL JD text. If one matches,
the verdict becomes killed regardless of what the model said, with the matched
sentence stored as evidence. The forcing case was J&J's TLDP: "must not require
sponsorship of an employment visa ... at the time of application or in the
future", missed by a narrower regex, hidden from the model by prompt
truncation, and scored 7/10 apply_now. Patterns here favor precision over
recall — a false kill is invisible to the user — but each phrasing that slips
through gets added with a regression test.

Tier B — model extraction claims (experience floor, cohort, domain gap) count
only when their verbatim quote is found in the JD. An unquoted or fabricated
claim is discarded and the conservative default applies. This is what ended
the degenerate run where 93% of the corpus was tagged cohort=2026 on no
evidence at all.
"""
import re

# --- Tier A ---------------------------------------------------------------

KILL_PATTERNS = {
    "no_sponsorship": [
        r"must not require sponsorship",
        r"not require (?:company |visa |employment[- ]visa )?sponsorship",
        r"without (?:the need for )?(?:visa |employment[- ]visa |current or future )*sponsorship",
        r"not eligible for (?:visa |employment[- ]visa |immigration )?sponsorship",
        r"unable to sponsor",
        r"will not sponsor",
        r"cannot sponsor",
        r"do(?:es)? not (?:offer|provide|support) (?:visa |employment[- ]visa |immigration )?sponsorship",
        r"sponsorship (?:is|will) not (?:be )?(?:available|offered|provided)",
        r"no (?:visa |employment[- ]visa )?sponsorship (?:is )?(?:available|offered|provided)",
        r"permanent(?:ly)? (?:work[- ])?authoriz\w+ to work[^.]{0,80}without sponsorship",
        r"(?:cpt|opt|stem opt)[^.]{0,120}do(?:es)? not meet the requirements",
        r"permanent work authorization that does not require sponsorship",
    ],
    "clearance": [
        r"active[^.\n]{0,40}clearance",
        r"must[^.\n]{0,40}(?:hold|possess|obtain|maintain)[^.\n]{0,60}clearance",
        r"security clearance (?:is )?required",
        r"clearance:? required",
        r"eligib\w+ (?:for|to obtain)[^.\n]{0,40}clearance",
    ],
    "itar_us_person": [
        r"must be a u\.?s\.? person",
        r"u\.?s\.? person(?:s)? (?:status )?(?:is |are )?required",
        r"itar[^.]{0,80}u\.?s\.? person",
        r"u\.?s\.? person as defined by (?:itar|ear|export)",
    ],
    "citizenship": [
        r"requires? u\.?s\.? citizenship",
        r"u\.?s\.? citizenship (?:is )?required",
        r"must be a u\.?s\.? citizen",
        r"citizenship required",
    ],
    "wrong_program": [
        # Degree-program-restricted cohorts he is not in (MBA-only programs).
        # "MBA preferred" and "MBA a plus" must never match.
        r"(?:current(?:ly)?(?: enrolled)?(?: in)?|open to current) (?:a )?(?:full[- ]time )?mba (?:student|candidate|program)",
        r"must be (?:currently )?enrolled in (?:a |an )?(?:full[- ]time )?mba",
        r"hiring mba (?:students|candidates)",
        r"mba (?:students|candidates) graduating",
    ],
    "phd_required": [
        r"ph\.?d\.?[^.]{0,40}(?:is )?required",
        r"must (?:have|hold) a ph\.?d",
        r"doctorate (?:degree )?(?:is )?required",
    ],
}

# Positive phrasings that must never trip the sponsorship gate. Checked around
# each match window to keep precision high.
_POSITIVE_NEARBY = re.compile(
    r"we (?:do )?sponsor|sponsorship (?:is )?available|will sponsor|"
    r"support(?:s)? (?:h-?1b|visa|green card)|benefit program|"
    r"management sponsorship|executive sponsorship", re.I)

_COMPILED = {gate: [re.compile(p, re.I) for p in pats]
             for gate, pats in KILL_PATTERNS.items()}


def _sentence_around(text: str, start: int, end: int) -> str:
    s = max(text.rfind(".", 0, start), text.rfind("\n", 0, start)) + 1
    e = text.find(".", end)
    e = e + 1 if e != -1 else min(len(text), end + 200)
    return text[s:e].strip()[:400]


def deterministic(jd: str) -> dict:
    """{gate_name: evidence_sentence} for every Tier A gate that fires.

    Runs over the FULL text — kill clauses live in end- and mid-JD boilerplate
    that prompt truncation omits by design.
    """
    found = {}
    if not jd:
        return found
    for gate, patterns in _COMPILED.items():
        for rx in patterns:
            m = rx.search(jd)
            if not m:
                continue
            window = jd[max(0, m.start() - 120):m.end() + 120]
            if gate == "no_sponsorship" and _POSITIVE_NEARBY.search(window) \
                    and not rx.search(_POSITIVE_NEARBY.sub("", window)):
                continue
            found[gate] = _sentence_around(jd, m.start(), m.end())
            break
    return found


# --- Tier B ---------------------------------------------------------------

_WS = re.compile(r"\s+")


def _norm(text: str) -> str:
    return _WS.sub(" ", (text or "").lower()).strip()


def quote_in_jd(quote: str, jd: str) -> bool:
    """Whitespace- and case-insensitive verbatim containment."""
    q = _norm(quote)
    return bool(q) and len(q) >= 8 and q in _norm(jd)


# Claims that trigger a cap must carry a quote; these are the field->evidence
# pairings and the token the quote itself must plausibly contain.
CLAIM_TOKENS = {
    "experience_floor": {"2-4": ("year", "experience"),
                         "5+": ("year", "experience", "senior")},
}


def cohort_tokens(claim: str) -> tuple:
    """Quote tokens for a claimed cohort, derived from the pack's year.

    A claimed target-cohort quote must contain the year itself; a
    prior/other cohort may also evidence itself with immediacy language
    ("immediate start"). "both" needs either year.
    """
    from scout.judge import calibration
    target = str(calibration.grad_year() or "")
    if claim == "both":
        years = tuple(x for x in (target, _prior(target)) if x)
        return years or ("20",)
    if claim == target:
        return (target,)
    return (claim, "immediate", "asap") if claim.isdigit() else (claim,)


def _prior(year: str) -> str:
    return str(int(year) - 1) if year.isdigit() and year != "0" else ""


def verify_claims(fields: dict, jd: str) -> tuple[dict, list[str]]:
    """Return (verified_fields, rejected_claims).

    A cap-triggering claim without a JD-verifiable quote is dropped to its
    conservative default: cohort 'none', floor None (which the calibration
    layer treats as unverified). Claims that do not tighten anything
    (cohort 'none', floor '0-2'/'none'/'unstated') pass through untouched.
    """
    fields = dict(fields or {})
    rejected = []

    cohort = fields.get("cohort_target")
    # BOTH directions need evidence. A tightening claim (2026) fabricated costs
    # a good posting its score; a RELAXING claim (his own cohort, cap 10)
    # fabricated is how an Amazon MBA program scored 9/10 off page soup.
    if cohort and cohort not in ("none",):
        quote = fields.get("cohort_evidence") or ""
        tokens = cohort_tokens(cohort)
        if not (quote_in_jd(quote, jd)
                and any(t in quote.lower() for t in tokens)):
            rejected.append(f"cohort_target={cohort}")
            fields["cohort_target"] = None  # unverified, not asserted-absent

    floor = fields.get("experience_floor")
    if floor in ("2-4", "5+"):
        quote = fields.get("floor_evidence") or ""
        tokens = CLAIM_TOKENS["experience_floor"][floor]
        if not (quote_in_jd(quote, jd)
                and any(t in quote.lower() for t in tokens)):
            rejected.append(f"experience_floor={floor}")
            fields["experience_floor"] = None

    return fields, rejected


# --- Tier B for kills ------------------------------------------------------

# A model-asserted kill_reason must carry a verbatim JD quote whose text
# plausibly belongs to that reason. The forcing case: NVIDIA's Solutions
# Architect Graduate Program (JR2022440) was recorded killed/no_sponsorship
# while its JD contained no sponsorship language at all — the model inferred
# a Munich work-permit problem and laundered it into a hard kill.
KILL_TOKENS = {
    "no_sponsorship": ("sponsor", "visa", "authoriz", "work permit"),
    "clearance": ("clearance",),
    "itar_us_person": ("itar", "u.s. person", "us person", "export"),
    "citizenship": ("citizen",),
    "phd_required": ("phd", "ph.d", "doctor"),
    "wrong_program": ("mba", "enrolled", "student"),
    "wrong_cohort": ("2026", "graduat", "immediate"),
}


def verify_kill(reason: str, evidence: str, jd: str, fired: dict) -> bool:
    """A kill verdict is admissible iff a Tier A gate fired for the reason,
    or the model supplied a verbatim quote containing a reason token.
    Reasons outside KILL_TOKENS (e.g. jd_unavailable, stale_posting) are
    engine-issued, not model claims, and pass through."""
    if reason in (fired or {}):
        return True
    if reason not in KILL_TOKENS:
        return True
    quote = evidence or ""
    return (quote_in_jd(quote, jd)
            and any(t in quote.lower() for t in KILL_TOKENS[reason]))


# --- the switchboard: which patterns KILL for this candidate ---------------

def active_gates(constraints: dict) -> set[str]:
    """Kill-gate set derived from the pack's declared constraints.

    Every pattern in KILL_PATTERNS is always DETECTED; this decides which
    ones kill versus flag. The original hard-coded set assumed an F-1
    new-grad: for a citizen those same patterns are informational.
    """
    c = constraints or {}
    active = set()
    if c.get("needs_sponsorship", True):
        active.add("no_sponsorship")
    if not c.get("us_citizen", False):
        active.add("citizenship")
    if not c.get("us_person", False):
        active.add("itar_us_person")
    if not c.get("has_phd", False):
        active.add("phd_required")
    if str(c.get("security_clearance", "none")).lower() in ("none", ""):
        active.add("clearance")
    if str(c.get("enrolled_program", "none")).lower() != "mba":
        active.add("wrong_program")
    return active
