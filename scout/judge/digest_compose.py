"""Optional narrative lead for the digest. Failure degrades to no narrative."""
from scout.judge import runner, schemas


def narrative(conn, digest_facts: dict) -> str | None:
    out = runner.run_prompt(conn, "digest", {"facts": digest_facts},
                            schemas.NARRATIVE)
    return out["narrative"] if out else None
