"""Import the Role Survey xlsx: company tiers/theses + cycle-calendar deadlines."""
import re
from pathlib import Path

import openpyxl

from scout.importers.endpoints import upsert_company
from scout.ingest import slugify

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun",
     "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}

SKIP_COMPANY = re.compile(r"generally|at large tech|roles generally", re.I)


def _split_companies(cell: str) -> list[str]:
    cell = re.sub(r"\([^)]*\)", "", cell)          # drop parentheticals
    parts = re.split(r"\s*/\s*|\s*,\s*", cell)
    return [p.strip() for p in parts if p.strip()]


def _tier(cell: str):
    cell = (cell or "").strip().lower()
    if cell.startswith("tier"):
        return cell.split()[-1]
    if cell == "blocked":
        return "blocked"
    return None


def parse_deadline(text: str):
    m = re.search(r"by\s+(\d{1,2})\s+([A-Za-z]{3,9})\s+(\d{4})", text or "")
    if not m:
        return None
    day, mon, year = m.groups()
    month = MONTHS.get(mon[:3].lower())
    if not month:
        return None
    return f"{year}-{month:02d}-{int(day):02d}"


def import_survey(conn, path) -> dict:
    wb = openpyxl.load_workbook(Path(path), data_only=True)
    stats = {"companies": 0, "deadlines": 0}

    ws = wb["Role Survey"]
    rows = list(ws.iter_rows(values_only=True))
    header = rows[0]
    idx = {name: i for i, name in enumerate(header)}
    with conn:
        for row in rows[1:]:
            if not row or not row[idx["Company"]]:
                continue
            company_cell = str(row[idx["Company"]])
            if SKIP_COMPANY.search(company_cell):
                continue
            tier = _tier(str(row[idx["Tier"]] or ""))
            for name in _split_companies(company_cell):
                name = re.sub(r"\s+US$", "", name)
                slug = slugify(name)
                # Resolve through aliases so 'Strategy&' does not create a
                # second row under a differently-slugified name.
                alias = conn.execute(
                    "SELECT company_id FROM company_aliases WHERE alias_slug=?",
                    (slug,)).fetchone()
                if alias:
                    existing = conn.execute(
                        "SELECT slug FROM companies WHERE id=?",
                        (alias["company_id"],)).fetchone()
                    slug = existing["slug"]
                # The survey is the OLDER curation (27 Jul). It contributes
                # narrative only; universe.json owns tier and channel, so a
                # stale sheet can never demote a Tier-1 door or unblock a
                # doctrine-blocked company.
                known = conn.execute(
                    "SELECT tier FROM companies WHERE slug=?", (slug,)).fetchone()
                upsert_company(
                    conn, name, slug,
                    category=str(row[idx["Category"]] or "") or None,
                    tier=None if known and known["tier"] else tier,
                    sponsorship_evidence=str(row[idx["Sponsorship posture"]] or "") or None,
                    thesis=str(row[idx["Why this fits you"]] or "") or None,
                    curated=1, source="survey")
                stats["companies"] += 1

    if "Cycle Calendar" in wb.sheetnames:
        cal = wb["Cycle Calendar"]
        companies = conn.execute("SELECT id, name FROM companies").fetchall()
        with conn:
            for row in list(cal.iter_rows(values_only=True))[1:]:
                if not row or not row[1]:
                    continue
                window, what = str(row[1] or ""), str(row[2] or "")
                deadline = parse_deadline(window)
                if not deadline:
                    continue
                company_id = None
                for c in companies:
                    if c["name"].lower().split()[0] in what.lower():
                        company_id = c["id"]
                        break
                exists = conn.execute(
                    "SELECT id FROM applications WHERE deadline=? AND "
                    "(company_id IS ? OR company_id=?)",
                    (deadline, company_id, company_id)).fetchone()
                if not exists:
                    conn.execute(
                        "INSERT INTO applications (company_id, status, deadline, next_action) "
                        "VALUES (?, 'watching', ?, ?)", (company_id, deadline, what[:200]))
                    stats["deadlines"] += 1
    return stats
