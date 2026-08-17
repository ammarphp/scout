"""Company merging: real, idempotent code rather than one-off SQL.

Shadow duplicates keep appearing whenever an aggregate feed names a company
slightly differently, so the merge has to be a repeatable operation with an
ongoing detector, not a manual repair.
"""
from scout import db
from scout.ingest import normalize_name

CHILD_TABLES = ("postings", "applications", "contacts", "dossiers", "boards")


def merge_company(conn, keep_id: int, drop_id: int) -> bool:
    """Re-point everything owned by drop_id at keep_id, alias the old slug, and
    delete the duplicate. Safe to call twice."""
    if keep_id == drop_id:
        return False
    drop = conn.execute("SELECT * FROM companies WHERE id=?", (drop_id,)).fetchone()
    keep = conn.execute("SELECT * FROM companies WHERE id=?", (keep_id,)).fetchone()
    if drop is None or keep is None:
        return False
    with conn:
        for table in CHILD_TABLES:
            conn.execute(f"UPDATE {table} SET company_id=? WHERE company_id=?",
                         (keep_id, drop_id))
        conn.execute("UPDATE company_aliases SET company_id=? WHERE company_id=?",
                     (keep_id, drop_id))
        conn.execute("INSERT OR IGNORE INTO company_aliases (alias_slug, company_id) "
                     "VALUES (?, ?)", (drop["slug"], keep_id))
        norm = normalize_name(drop["name"])
        if norm and norm != keep["slug"]:
            conn.execute("INSERT OR IGNORE INTO company_aliases "
                         "(alias_slug, company_id) VALUES (?, ?)", (norm, keep_id))
        conn.execute("DELETE FROM companies WHERE id=?", (drop_id,))
    db.record_event(conn, "company_merged", company_id=keep_id,
                    merged_name=drop["name"], merged_slug=drop["slug"])
    return True


def find_duplicates(conn) -> list[tuple[int, int]]:
    """(keep_id, drop_id) pairs where an uncurated row shadows a curated one."""
    curated = {}
    for r in conn.execute("SELECT id, name, slug FROM companies WHERE curated=1"):
        curated.setdefault(normalize_name(r["name"]), r["id"])
        curated.setdefault(r["slug"], r["id"])
    pairs = []
    for r in conn.execute("SELECT id, name, slug FROM companies WHERE curated=0"):
        target = curated.get(normalize_name(r["name"])) or curated.get(r["slug"])
        if target and target != r["id"]:
            pairs.append((target, r["id"]))
    return pairs


def sweep(conn) -> int:
    """Merge every detected duplicate. Run from the weekly job."""
    n = 0
    for keep_id, drop_id in find_duplicates(conn):
        if merge_company(conn, keep_id, drop_id):
            n += 1
    return n
