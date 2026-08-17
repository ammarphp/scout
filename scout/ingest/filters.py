"""Ingest-time filters, applied before anything is paid to read a posting.

Half the corpus comes from a handful of very large orgs, and most of that is
unusable for structural reasons a model should never be asked to adjudicate: a
Bangalore req cannot be taken on US work authorization, an HR business partner
seat is not a target, and a Senior Hardware Engineer is not a new-grad role.

Three rules, deliberately narrow, each with an escape hatch:
  location            keep US, remote, and anything ambiguous. Unknown is not
                      foreign: Workday hides multi-site reqs behind "2
                      Locations", and dropping those would be silent loss.
  department          only unmistakable back office. Finance, Sales and GTM
                      stay, because strategic finance and solutions roles are
                      live targets hiding inside them.
  senior_specialist   "Senior" only counts when attached to a specialist
                      function. "Senior Analyst" survives; "Senior Software
                      Engineer" does not.

Excluded postings are still stored, with the reason recorded, so closure
detection keeps working and every decision is auditable and reversible.
Tune the lists in seeds/filters.json without touching this file.
"""
import json
import re
from pathlib import Path

CONFIG_PATH = Path(__file__).parent.parent.parent / "seeds" / "filters.json"

DEFAULTS = {
    "enabled": ["location", "department", "senior_specialist"],
    # US only. Anything not recognised as US, remote or genuinely ambiguous is
    # excluded. Set false to fall back to denylist-only matching.
    "us_only": True,
    "allow_locations": [
        "united states", "remote", "anywhere",
        "san francisco", "new york", "nyc", "seattle", "austin", "boston",
        "chicago", "santa clara", "san jose", "mountain view", "palo alto",
        "bellevue", "denver", "atlanta", "philadelphia", "los angeles",
        "washington", "boise", "dallas", "houston", "phoenix", "portland",
        "miami", "sunnyvale", "menlo park", "redmond", "folsom", "hillsboro",
        "durham", "raleigh", "salt lake", "san diego", "pittsburgh",
        "westport", "detroit", "minneapolis", "nashville", "charlotte",
        "california", "texas", "new jersey", "virginia", "maryland",
        "arizona", "oregon", "utah", "idaho", "georgia", "florida",
        "minnesota", "michigan", "ohio", "carolina", "colorado",
        "massachusetts", "pennsylvania", "illinois", "connecticut",
        "new hampshire", "new mexico", "nevada", "wisconsin", "indiana",
        "missouri", "tennessee", "alabama", "oklahoma", "kansas", "iowa",
        "arkansas", "louisiana", "kentucky", "mississippi", "nebraska",
        "hawaii", "alaska", "montana", "wyoming", "vermont", "maine",
        "rhode island", "delaware", "west virginia", "north dakota",
        "south dakota",
        # bare metro and shorthand forms seen in live payloads
        "bay area", "silicon valley", "milpitas", "irvine",
        "tampa", "orlando", "sacramento", "fremont", "san mateo", "burlingame",
        "cupertino", "campbell", "berkeley", "oakland", "emeryville",
        "richardson", "plano", "frisco", "round rock", "cedar park",
        "arlington", "alexandria", "reston", "herndon", "mclean", "bethesda",
        "cambridge, ma", "somerville", "waltham", "burlington, ma", "andover",
        "hopkinton", "marlborough", "chandler", "tempe", "mesa", "tucson",
        "albuquerque", "colorado springs", "fort collins", "longmont",
        "boulder", "provo", "lehi", "american fork", "meridian", "nampa",
        "spokane", "tacoma", "kirkland", "everett", "vancouver, wa",
        "beaverton", "aloha", "corvallis", "eugene", "ann arbor", "troy",
        "columbus", "dublin, oh", "hillsboro, or", "santa cruz",
        "san luis obispo", "thousand oaks", "carlsbad", "poway", "el segundo",
        "santa monica", "culver city", "pasadena", "long beach",
        "north america", "virtual us", "us remote", "remote us", "u.s. remote",
        "united states of america", "stateside",
    ],
    "deny_locations": [
        "india", "bangalore", "bengaluru", "hyderabad", "pune", "chennai",
        "noida", "gurgaon", "gurugram", "mumbai", "delhi", "china",
        "shanghai", "beijing", "shenzhen", "suzhou", "chengdu", "taiwan",
        "taipei", "hsinchu", "japan", "tokyo", "osaka", "korea", "seoul",
        "singapore", "malaysia", "penang", "kuala lumpur", "vietnam",
        "hanoi", "philippines", "manila", "israel", "tel aviv", "haifa",
        "germany", "munich", "berlin", "hamburg", "france", "paris",
        "grenoble", "ireland", "dublin", "netherlands", "amsterdam",
        "eindhoven", "poland", "warsaw", "krakow", "gdansk", "spain",
        "madrid", "barcelona", "italy", "milan", "rome", "sweden",
        "stockholm", "switzerland", "zurich", "geneva", "canada", "toronto",
        "vancouver", "ottawa", "montreal", "waterloo", "australia", "sydney",
        "melbourne", "brazil", "sao paulo", "mexico", "guadalajara",
        "costa rica", "egypt", "cairo", "dubai", "uae", "abu dhabi",
        "saudi", "riyadh", "turkey", "istanbul", "romania", "bucharest",
        "hungary", "budapest", "czech", "prague", "brno", "austria",
        "vienna", "belgium", "brussels", "denmark", "copenhagen", "norway",
        "oslo", "finland", "helsinki", "portugal", "lisbon", "porto",
        "greece", "athens", "thailand", "bangkok", "indonesia", "jakarta",
        "new zealand", "auckland", "south africa", "cape town", "nigeria",
        "lagos", "kenya", "nairobi", "argentina", "buenos aires", "chile",
        "santiago", "colombia", "bogota", "peru", "lima", "ukraine", "kyiv",
        "serbia", "belgrade", "bulgaria", "sofia", "lithuania", "vilnius",
        "estonia", "tallinn", "latvia", "riga", "scotland", "edinburgh",
        "glasgow", "manchester", "bristol", "united kingdom", "london",
    ],
    "deny_departments": [
        "people", "people operations", "human resources", "hr", "legal",
        "facilities", "workplace", "workplace operations", "corporate it",
        "information technology", "it operations", "it", "payroll",
        "accounting", "physical security", "real estate", "internal audit",
        "tax", "employee experience", "talent acquisition", "recruiting",
        "talent", "benefits", "compensation", "office management",
        "environmental health", "ehs", "safety",
    ],
    "senior_functions": [
        "engineer", "engineering", "scientist", "architect", "developer",
        "designer", "technician", "administrator", "specialist", "counsel",
        "accountant", "attorney", "nurse", "therapist", "electrician",
    ],
}

_STATE_RE = re.compile(
    r",\s*(al|ak|az|ar|ca|co|ct|de|fl|ga|hi|id|il|in|ia|ks|ky|la|me|md|ma|mi|"
    r"mn|ms|mo|mt|ne|nv|nh|nj|nm|ny|nc|nd|oh|ok|or|pa|ri|sc|sd|tn|tx|ut|vt|va|"
    r"wa|wv|wi|wy|dc)\b", re.I)
_UNKNOWN_RE = re.compile(r"^\s*(\d+\s+locations?|multiple locations?|various|"
                         r"global|worldwide|flexible|n/?a|tbd|location|-+|"
                         r"unspecified|not specified)\s*$", re.I)

# Short forms are matched as whole tokens, never as substrings: "la" is inside
# "Milan" and "us" is inside "Houston", so substring matching would wrongly
# admit foreign cities.
SHORT_US = {"us", "usa", "u.s.", "u.s", "u.s.a", "u.s.a.", "sf", "la", "nyc",
            "dc", "bay area", "socal", "norcal", "conus", "novi", "usa "}


def _short_token_match(text: str) -> bool:
    parts = [p.strip() for p in re.split(r"[,/|;()]| - | or ", text) if p.strip()]
    return any(p in SHORT_US for p in parts + [text.strip()])

_cfg = None
_cfg_pack = None

def config() -> dict:
    global _cfg, _cfg_pack
    from scout import candidate
    current = id(candidate.load())
    if _cfg_pack != current:
        _cfg = None
        _cfg_pack = current
    if _cfg is None:
        cfg = dict(DEFAULTS)
        if CONFIG_PATH.exists():
            try:
                cfg.update(json.loads(CONFIG_PATH.read_text()))
            except (OSError, json.JSONDecodeError):
                pass
        from scout import candidate
        locs = (candidate.load().constraints or {}).get("locations", {})
        # allow/deny EXTEND the built-in geographic vocabulary (that is how
        # "add london to allow" opens the UK later); policy keys replace.
        for key, cfg_key in (("allow", "allow_locations"),
                             ("deny", "deny_locations"),
                             ("deny_departments", "deny_departments"),
                             ("senior_functions", "senior_functions")):
            extra = [x for x in locs.get(key, [])
                     if x not in cfg.get(cfg_key, [])]
            cfg[cfg_key] = list(cfg.get(cfg_key, [])) + extra
        if "us_only" in locs:
            cfg["us_only"] = locs["us_only"]
        _cfg = cfg
    return _cfg


def reload_config() -> dict:
    global _cfg
    _cfg = None
    return config()


def _enabled(rule: str) -> bool:
    return rule in config().get("enabled", [])


def location_verdict(location: str, extra_allow=None) -> str | None:
    """None to keep. 'location' to exclude.

    Order matters: any US signal wins, because a multi-site req that includes
    a US office is takeable, and a genuinely unknown string is never treated as
    foreign.

    In us_only mode (the default) anything left unrecognised after that is
    excluded. A permissive fallback leaked 451 postings from Batu Kawan, Kfar
    Saba, Ho Chi Minh and Doha simply because those cities were not on a list.
    """
    if not _enabled("location"):
        return None
    text = (location or "").lower().strip()
    if not text or _UNKNOWN_RE.match(text):
        return None                       # unknown is not foreign

    # Classify each segment independently. A whole-string match let "remote"
    # rescue "Remote - India" and "Canada, Remote", because the word appeared
    # somewhere in the string. Multi-site reqs are common and one US option is
    # enough, so the question is per segment, not per string.
    allow = [a for a in list(config()["allow_locations"]) + list(extra_allow or [])
             if a not in ("remote", "anywhere")]
    deny = config()["deny_locations"]
    segments = [s.strip() for s in re.split(r"[;/|]|,\s*(?=remote)", text) if s.strip()]

    has_us = has_foreign = False
    for seg in segments:
        seg_us = (any(a in seg for a in allow) or _STATE_RE.search(seg)
                  or _short_token_match(seg))
        seg_foreign = any(d in seg for d in deny)
        if seg_us and not seg_foreign:
            has_us = True
        elif seg_us and seg_foreign:
            has_us = True                 # e.g. "London, UK; San Francisco, CA"
        elif seg_foreign:
            has_foreign = True

    if has_us:
        return None
    if has_foreign:
        return "location"
    # No country signal either way. Bare "remote" or "anywhere" is almost always
    # US-scoped on a US company's board, so keep it.
    if re.search(r"\b(remote|anywhere|distributed)\b", text):
        return None
    if config().get("us_only", True):
        return "location"                 # default deny: unrecognised is not US
    return None


def department_verdict(department: str, title: str = None) -> str | None:
    """Exclude unmistakable back-office departments, unless the title says
    otherwise.

    Employers mis-tag constantly: AMD files "Sr. Product Manager - DC GPU"
    under Information Technology, and CoreWeave files most of its product org
    there too. A department label is weak evidence, so a target title family
    always overrides it.
    """
    if not _enabled("department") or not department:
        return None
    text = department.lower().strip()
    text = re.split(r"\s*[-/&,(]", text)[0].strip()
    if text not in config()["deny_departments"]:
        return None
    if title:
        from scout import prefilter
        if prefilter.title_matches_family(title):
            return None
    return "department"


def title_verdict(title: str) -> str | None:
    """Exclude 'Senior <specialist function>', but never a target family.

    Live data caught the failure this guard exists for: "Sr. Forward Deployed
    Engineer" contains 'engineer' and was being cut, despite forward-deployed
    work being the single best-matching category on the whole profile. A title
    that names a target family always survives to be read properly, where the
    judge can call it a stretch with the JD actually in front of it.
    """
    if not _enabled("senior_specialist") or not title:
        return None
    text = title.lower()
    if not re.search(r"\b(senior|sr\.?)\b", text):
        return None
    from scout import prefilter
    if prefilter.title_matches_family(title):
        return None
    funcs = config()["senior_functions"]
    return "senior_specialist" if any(
        re.search(rf"\b{re.escape(f)}s?\b", text) for f in funcs) else None


def verdict(title=None, location=None, department=None,
            extra_allow=None) -> str | None:
    """First matching exclusion reason, or None to keep."""
    return (location_verdict(location, extra_allow)
            or department_verdict(department, title)
            or title_verdict(title))


def department_of(raw: dict, ats: str) -> str | None:
    """Pull a department/team label out of an ATS payload where one exists."""
    if not isinstance(raw, dict):
        return None
    if ats == "greenhouse":
        ds = raw.get("departments") or []
        return ds[0].get("name") if ds and isinstance(ds[0], dict) else None
    if ats == "lever":
        return raw.get("team")
    if ats == "ashby":
        return raw.get("department") or raw.get("team")
    if ats == "jibe":
        cat = raw.get("category")
        if isinstance(cat, list) and cat:
            return str(cat[0]).strip()
        return cat
    if ats == "smartrecruiters":
        d = raw.get("department")
        return None if d in (None, "Not specified (default)") else d
    if ats == "simplify":
        return raw.get("category")
    return None


def posting_verdict(posting, ats: str) -> str | None:
    return verdict(title=posting.title, location=posting.location,
                   department=department_of(posting.raw or {}, ats))


def backfill(conn) -> dict:
    """Apply the filters to postings already stored. Returns counts by reason."""
    from scout import db
    rows = conn.execute("""
        SELECT p.id, p.title, p.location, p.raw_json, b.ats
        FROM postings p JOIN boards b ON b.id = p.board_id
        WHERE p.closed_at IS NULL AND p.excluded_reason IS NULL""").fetchall()
    stats = {}
    with conn:
        for r in rows:
            try:
                raw = json.loads(r["raw_json"] or "{}")
            except json.JSONDecodeError:
                raw = {}
            reason = verdict(title=r["title"], location=r["location"],
                             department=department_of(raw, r["ats"]))
            if not reason:
                continue
            conn.execute("UPDATE postings SET excluded_reason=? WHERE id=?",
                         (reason, r["id"]))
            stats[reason] = stats.get(reason, 0) + 1
    if stats:
        db.record_event(conn, "ingest_filter_backfill", **stats)
    return stats


def unexclude(conn, reason=None, posting_id=None) -> int:
    """Reverse exclusions, by reason or for one posting."""
    from scout import db
    if posting_id:
        cur = conn.execute(
            "UPDATE postings SET excluded_reason=NULL WHERE id=? "
            "AND excluded_reason IS NOT NULL", (posting_id,))
    else:
        cur = conn.execute(
            "UPDATE postings SET excluded_reason=NULL WHERE excluded_reason=?",
            (reason,))
    conn.commit()
    if cur.rowcount:
        db.record_event(conn, "ingest_filter_undone", reason=reason,
                        posting_id=posting_id, count=cur.rowcount)
    return cur.rowcount


def counts(conn) -> dict:
    return {r["excluded_reason"]: r["c"] for r in conn.execute(
        "SELECT excluded_reason, COUNT(*) c FROM postings "
        "WHERE closed_at IS NULL AND excluded_reason IS NOT NULL "
        "GROUP BY excluded_reason ORDER BY c DESC")}
