"""Cheap routing layer. Routes postings to scoring; never gates at curated Tier 1/2.

Doctrine: the title prefilter once silently killed "Associate Product Manager,
New Grad (2027 Start)" — the best-fit posting on the board. At curated Tier 1/2
(and watch) companies every non-obviously-senior posting reaches the scorer.
"""
import re

from scout import db

# Hard skip only on unambiguous seniority/irrelevance markers. "Staff" only
# counts as a level prefix ("Staff Product Manager"), never as the noun in
# "Member of Operations Staff". "Fellow" deliberately absent (Research Fellow
# and Fellows Programs are live targets).
SENIORITY_SKIP = re.compile(
    r"\b(principal|director|vp|vice president|head of|distinguished"
    r"|intern|internship|co-?op)\b"
    r"|\bstaff (software |hardware |ml |machine learning |data |product "
    r"|infrastructure |platform |research |security |site reliability )?"
    r"(engineer|engineering|scientist|manager|designer|researcher|architect)\b",
    re.I)

# Title families come from the pack's targets.toml: a matching title always
# survives the seniority/department filters and is never routed away unscored.
_families_cache: tuple = (None, [])


def family_res() -> list:
    global _families_cache
    from scout import candidate
    c = candidate.load()
    if _families_cache[0] is not id(c):
        pats = (c.targets or {}).get("title_families", [])
        _families_cache = (id(c), [re.compile(p, re.I) for p in pats])
    return _families_cache[1]

# Kill-doctrine phrase hints. Attached as context for the scorer; the scorer
# issues the verdict after reading the full JD.
KILL_HINTS = {
    "clearance": re.compile(
        r"\b(security clearance|ts/?sci|top secret|secret clearance|active clearance"
        r"|clearance (is )?required)\b", re.I),
    "itar_us_person": re.compile(
        r"\b(itar|ear99|export control(s|led)?|u\.?s\.? person(s|hood)?)\b", re.I),
    "citizenship": re.compile(
        r"\b(u\.?s\.?|american|united states) citizen(ship|s)?\b"
        r"|\bcitizenship (is )?required\b"
        r"|\bmust be a (u\.?s\.?|united states) citizen\b"
        r"|\b(green card|permanent resident) (holder|status) required\b", re.I),
    "no_sponsorship": re.compile(
        r"\b(unable to sponsor|cannot sponsor|will not sponsor|not able to sponsor"
        r"|without (the need for )?(visa )?sponsorship|no (visa )?sponsorship"
        r"|sponsorship is not available)\b", re.I),
    "phd_required": re.compile(r"\bph\.?d\.?( is)? required\b", re.I),
}


def title_matches_family(title: str) -> bool:
    return any(rx.search(title) for rx in family_res())


def kill_hints(text: str) -> list[str]:
    if not text:
        return []
    return [name for name, rx in KILL_HINTS.items() if rx.search(text)]


def route(conn, posting_row, company_row) -> str:
    title = posting_row["title"] or ""
    tier = company_row["tier"] if company_row else None
    curated = bool(company_row["curated"]) if company_row else False

    def skip(reason):
        db.record_event(conn, "prefilter_skip",
                        company_id=posting_row["company_id"],
                        posting_id=posting_row["id"], title=title, reason=reason)
        return "skip"

    if tier == "blocked":
        return skip("blocked_company")
    if SENIORITY_SKIP.search(title):
        return skip("seniority_marker")
    if curated and tier in ("1", "2", "watch"):
        return "score"
    if title_matches_family(title):
        return "score"
    return skip("no_title_family_match")
