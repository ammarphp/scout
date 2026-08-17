"""Alias table so aggregate feeds resolve onto curated companies.

Without these, 'Micron Technology' from an aggregate creates a shadow company
with no tier and no thesis, and its postings bypass curated routing entirely.
"""
from scout.ingest import normalize_name, slugify

ALIASES = {
    "micron": ["Micron Technology", "Micron Technology Inc"],
    "amd": ["Advanced Micro Devices", "AMD Inc"],
    "nvidia": ["NVIDIA Corporation", "Nvidia Corp"],
    "texas-instruments": ["Texas Instruments Incorporated", "TI"],
    "scale-ai": ["Scale", "Scale AI Inc"],
    "databricks": ["Databricks Inc"],
    "palantir": ["Palantir Technologies"],
    "openai": ["OpenAI Inc", "Open AI"],
    "anthropic": ["Anthropic PBC"],
    "stripe": ["Stripe Inc"],
    "figure": ["Figure AI", "Figure Robotics"],
    "physical-intelligence": ["Physical Intelligence Inc"],
    "periodic-labs": ["Periodic Labs Inc", "Periodic"],
    "base-power": ["Base Power Company", "Base"],
    "crusoe": ["Crusoe Energy", "Crusoe Energy Systems"],
    "ayar-labs": ["Ayar Labs Inc"],
    "lightmatter": ["Lightmatter Inc"],
    "d-matrix": ["dMatrix", "d Matrix"],
    "applied-materials": ["Applied Materials Inc"],
    "analog-devices": ["Analog Devices Inc", "ADI"],
    "commonwealth-fusion": ["Commonwealth Fusion Systems", "CFS"],
    "google-deepmind": ["DeepMind", "Google DeepMind Technologies"],
    "bridgewater": ["Bridgewater Associates"],
    "mckinsey": ["McKinsey & Company", "McKinsey and Company"],
    "bcg": ["Boston Consulting Group", "The Boston Consulting Group"],
    "bain": ["Bain & Company", "Bain and Company"],
    "ey-parthenon": ["EY Parthenon", "Ernst & Young Parthenon"],
    "lek": ["L.E.K.", "LEK Consulting"],
    "oliver-wyman": ["Oliver Wyman Group"],
    "hrt": ["Hudson River Trading"],
    "jane-street": ["Jane Street Capital"],
    "point72": ["Point72 Asset Management", "Cubist"],
    "thinking-machines": ["Thinking Machines Lab"],
    "reflection-ai": ["Reflection"],
    "emerald-ai": ["Emerald AI Inc"],
    "lila-sciences": ["Lila Sciences Inc"],
    "sk-hynix": ["SK hynix", "SK Hynix America"],
    "samsung-semiconductor": ["Samsung Semiconductor Inc", "Samsung Electronics"],
    "oracle-oci": ["Oracle", "Oracle Cloud"],
    "arista": ["Arista Networks Inc"],
}


def load_aliases(conn) -> int:
    n = 0
    with conn:
        for slug, names in ALIASES.items():
            row = conn.execute("SELECT id FROM companies WHERE slug=?",
                               (slug,)).fetchone()
            if not row:
                continue
            variants = set()
            for name in names:
                variants.add(slugify(name))
                variants.add(normalize_name(name))
            variants.discard(slug)
            for alias in variants:
                if not alias:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO company_aliases (alias_slug, company_id) "
                    "VALUES (?, ?)", (alias, row["id"]))
                n += 1
    return n
