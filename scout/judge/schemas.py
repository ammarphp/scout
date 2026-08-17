"""Minimal JSON-schema-ish validation for judge outputs. No external deps."""


class SchemaError(ValueError):
    pass


TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
         "array": list, "object": dict}


def validate(obj, schema, path="$"):
    if schema.get("nullable") and obj is None:
        return
    t = schema.get("type")
    if t:
        py = TYPES[t]
        if not isinstance(obj, py) or (t == "integer" and isinstance(obj, bool)):
            raise SchemaError(f"{path}: expected {t}, got {type(obj).__name__}")
    if "enum" in schema and obj not in schema["enum"]:
        raise SchemaError(f"{path}: {obj!r} not in {schema['enum']}")
    if t == "integer" or t == "number":
        if "minimum" in schema and obj < schema["minimum"]:
            raise SchemaError(f"{path}: {obj} < {schema['minimum']}")
        if "maximum" in schema and obj > schema["maximum"]:
            raise SchemaError(f"{path}: {obj} > {schema['maximum']}")
    if t == "object":
        for key in schema.get("required", []):
            if key not in obj:
                raise SchemaError(f"{path}: missing required key {key!r}")
        for key, sub in schema.get("properties", {}).items():
            if key in obj:
                validate(obj[key], sub, f"{path}.{key}")
    if t == "array" and "items" in schema:
        for i, item in enumerate(obj):
            validate(item, schema["items"], f"{path}[{i}]")


SCORE = {
    "type": "object",
    # Only the load-bearing fields are required. Everything else is requested
    # firmly in the prompt and defaulted on absence, because a whole JD read is
    # far too expensive to discard over a missing convenience field: live runs
    # lost 10 reads to an omitted 'lead_bullets' and 9 to 'experience_floor'.
    # Missing extraction degrades to the stricter 'unverified' cap instead.
    "required": ["score", "verdict", "rationale"],
    "properties": {
        "score": {"type": "integer", "minimum": 0, "maximum": 10, "nullable": True},
        "verdict": {"type": "string",
                    "enum": ["apply_now", "judgment", "skip", "killed"]},
        "kill_reason": {"type": "string", "nullable": True},
        "kill_evidence": {"type": "string", "nullable": True},
        "resume_variant": {"type": "string", "nullable": True,
                           "nullable": True},  # validated against the
                           # pack's variants at record time, not here
        "rationale": {"type": "string"},
        "lead_bullets": {"type": "array", "items": {"type": "string"}},
        "deadline_date": {"type": "string", "nullable": True},
        "experience_floor": {"type": "string",
                             "enum": ["none", "0-2", "2-4", "5+", "unstated"]},
        "experience_kind": {"type": "string",
                            "enum": ["commercial", "technical", "mixed", "na"]},
        "cohort_target": {"type": "string",
                          "enum": ["2026", "2027", "both", "none"]},
        "domain_gap": {"type": "string", "enum": ["none", "moderate", "large"]},
        "floor_evidence": {"type": "string", "nullable": True},
        "gap_evidence": {"type": "string", "nullable": True},
        "cohort_evidence": {"type": "string", "nullable": True},
    },
}

ENRICH = {
    "type": "object",
    "required": ["dossier_md", "sponsorship", "channel", "sources"],
    "properties": {
        "dossier_md": {"type": "string"},
        "sponsorship": {"type": "string",
                        "enum": ["sponsors", "conditional", "blocked", "unknown"]},
        "funding": {"type": "string", "nullable": True},
        "team_size": {"type": "string", "nullable": True},
        "channel": {"type": "string",
                    "enum": ["portal", "apply_note", "cold", "network", "watch"]},
        "triggers": {"type": "string", "nullable": True},
        "sources": {"type": "array", "items": {"type": "string"}},
    },
}

DISCOVER = {
    "type": "object",
    "required": ["proposals"],
    "properties": {
        "proposals": {"type": "array", "items": {
            "type": "object",
            "required": ["name", "category", "suggested_tier", "channel", "evidence"],
            "properties": {
                "name": {"type": "string"},
                "category": {"type": "string"},
                "suggested_tier": {"type": "string",
                                   "enum": ["1", "2", "3", "watch"]},
                "channel": {"type": "string",
                            "enum": ["portal", "apply_note", "cold", "network", "watch"]},
                "evidence": {"type": "string"},
                "sources": {"type": "array", "items": {"type": "string"},
                            "nullable": True},
            },
        }},
    },
}

BRIEF = {
    "type": "object",
    "required": ["brief_md", "contacts"],
    "properties": {
        "brief_md": {"type": "string"},
        "contacts": {"type": "array", "items": {
            "type": "object",
            "required": ["name"],
            "properties": {
                "name": {"type": "string"},
                "title": {"type": "string", "nullable": True},
                "affinities": {"type": "string", "nullable": True},
                "email_pattern": {"type": "string", "nullable": True},
                "source_urls": {"type": "array", "items": {"type": "string"},
                                "nullable": True},
            },
        }},
    },
}

TRIGGERS = {
    "type": "object",
    "required": ["fired"],
    "properties": {
        "fired": {"type": "array", "items": {
            "type": "object",
            "required": ["company_slug", "text"],
            "properties": {
                "company_slug": {"type": "string"},
                "text": {"type": "string"},
                "sources": {"type": "array", "items": {"type": "string"},
                            "nullable": True},
            },
        }},
    },
}

NARRATIVE = {
    "type": "object",
    "required": ["narrative"],
    "properties": {"narrative": {"type": "string"}},
}
