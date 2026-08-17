"""Discover live ATS boards for curated companies by probing token patterns."""
from scout.importers.endpoints import board_endpoint, ensure_board
from scout.ingest import base

# Hand-tuned extra token guesses for companies whose slug differs from their
# ATS token. Probing validates live, so wrong guesses cost one 404.
ALIASES = {
    "scale-ai": ["scaleai"],
    "figure": ["figureai"],
    "ayar-labs": ["ayarlabs", "ayar-labs"],
    "base-power": ["basepower", "base-power-company", "base"],
    "crusoe": ["crusoe", "crusoeenergy"],
    "thinking-machines": ["thinkingmachines", "thinking-machines-lab", "thinking-machines"],
    "reflection-ai": ["reflectionai", "reflection-ai", "reflection"],
    "d-matrix": ["dmatrix", "d-matrix"],
    "hrt": ["wehrtyou", "hudson-river-trading"],
    "commonwealth-fusion": ["cfsenergy", "commonwealthfusionsystems"],
    "ey-parthenon": [],
    "google-deepmind": ["deepmind"],
    "physical-intelligence": ["physicalintelligence"],
    "periodic-labs": ["periodic-labs", "periodiclabs"],
    "together-ai": ["togetherai", "together"],
    "fireworks-ai": ["fireworksai", "fireworks"],
    "emerald-ai": ["emeraldai", "emerald-ai"],
    "astera-labs": ["asteralabs", "astera"],
    "lam-research": ["lamresearch"],
    "applied-intuition": ["appliedintuition"],
    "vast-data": ["vastdata", "vast"],
    "pure-storage": ["purestorage"],
    "lila-sciences": ["lilasciences", "lila"],
    "radical-ai": ["radicalai", "radical-ai"],
    "isomorphic-labs": ["isomorphiclabs", "isomorphic"],
}

PROBE_ATSES = ("greenhouse", "lever", "ashby", "smartrecruiters")


def _candidates(slug: str) -> list[str]:
    cands = [slug, slug.replace("-", ""), slug.replace("-", "_")]
    cands.extend(ALIASES.get(slug, []))
    seen, out = set(), []
    for c in cands:
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def _looks_live(ats: str, data) -> bool:
    if data is None:
        return False
    if ats == "greenhouse":
        return bool(data.get("jobs"))
    if ats == "lever":
        return isinstance(data, list) and bool(data)
    if ats == "ashby":
        return bool(data.get("jobs"))
    if ats == "smartrecruiters":
        return bool(data.get("content"))
    return False


def _payload_text(ats: str, data) -> str:
    """Company-identifying text from the board payload."""
    parts = []
    if ats == "lever":
        jobs = data[:6]
        parts += [j.get("hostedUrl", "") for j in jobs]
        parts += [(j.get("descriptionPlain") or "")[:600] for j in jobs]
    elif ats == "smartrecruiters":
        jobs = data.get("content", [])[:6]
        parts += [(j.get("company") or {}).get("name", "") for j in jobs]
        parts += [(j.get("name") or "") for j in jobs]
    else:
        parts.append(data.get("name") or data.get("organizationName") or "")
        jobs = data.get("jobs", [])[:6]
        parts += [j.get("absolute_url") or j.get("jobUrl") or "" for j in jobs]
        parts += [(j.get("content") or j.get("descriptionPlain") or "")[:600]
                  for j in jobs]
    return " ".join(p for p in parts if p).lower()


def _tokens(name: str) -> set[str]:
    import re
    stop = {"the", "group", "inc", "llc", "ltd", "corp", "corporation", "company",
            "technologies", "technology", "labs", "lab", "ai", "systems",
            "semiconductor", "semiconductors", "energy", "consulting"}
    return {t for t in re.split(r"[^a-z0-9]+", name.lower()) if t and t not in stop}


def verify_identity(company, ats: str, data) -> bool:
    """A live board is not proof of the RIGHT company. Require the payload to
    mention a distinctive token from the company name."""
    text = _payload_text(ats, data)
    if not text:
        return False
    toks = _tokens(company["name"])
    if not toks:
        return False
    return any(t in text for t in toks if len(t) > 2)


def probe_company(conn, company) -> bool:
    """Try to find a live, identity-verified board. Returns True on first hit."""
    for ats in PROBE_ATSES:
        for token in _candidates(company["slug"]):
            endpoint, params = board_endpoint(ats, token=token)
            try:
                data, _ = base.http_get_json(endpoint)
            except base.FetchError:
                continue
            except Exception:
                continue
            if not _looks_live(ats, data):
                continue
            if not verify_identity(company, ats, data):
                from scout import db
                db.record_event(conn, "probe_rejected", company_id=company["id"],
                                ats=ats, endpoint=endpoint,
                                reason="payload did not mention the company name")
                continue
            with conn:
                ensure_board(conn, company["id"], ats, endpoint, params)
            return True
    return False


def probe_all(conn, limit=None) -> dict:
    rows = conn.execute(
        "SELECT c.* FROM companies c WHERE c.curated=1 AND c.status='active' "
        "AND (c.tier IS NULL OR c.tier != 'blocked') "
        "AND NOT EXISTS (SELECT 1 FROM boards b WHERE b.company_id=c.id) "
        "ORDER BY CASE c.tier WHEN '1' THEN 0 WHEN '2' THEN 1 WHEN 'watch' THEN 2 "
        "ELSE 3 END, c.id").fetchall()
    if limit:
        rows = rows[:limit]
    found, missed = [], []
    for c in rows:
        (found if probe_company(conn, c) else missed).append(c["slug"])
    return {"found": found, "missed": missed}
