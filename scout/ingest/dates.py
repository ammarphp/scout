"""Extract when a posting was actually advertised, per ATS.

first_seen answers "when did scout notice this", which is the wrong question
for age: everything in a fresh install was first seen today. Only the ATS
payload knows how old the advert really is.
"""
import re
from datetime import datetime, timedelta, timezone

# Which raw field carries the date, how it is encoded, and what it MEANS.
#
# The third element is the semantics, and it matters more than it looks.
# 'posted' is when the advert went up. 'updated' is when it was last edited,
# which Greenhouse and Eightfold bump on every trivial change: treating that as
# a posting date makes a six-month-old req look like it went up this morning.
# An 'updated' date is a reliable UPPER bound on age (not touched in 90 days
# means certainly stale) but is never proof of freshness.
FIELDS = {
    "greenhouse": ("updated_at", "iso", "updated"),
    "lever": ("createdAt", "epoch_ms", "posted"),
    "ashby": ("publishedAt", "iso", "posted"),
    "eightfold": ("t_update", "epoch_s", "updated"),
    "jibe": ("posted_date", "iso", "posted"),
    "simplify": ("date_posted", "epoch_s", "posted"),
    "smartrecruiters": ("releasedDate", "iso", "posted"),
    "workday": ("postedOn", "relative", "posted"),
}


def date_kind(ats: str) -> str | None:
    spec = FIELDS.get(ats)
    return spec[2] if spec else None

_REL = re.compile(r"(\d+)\s*\+?\s*(day|week|month|hour)s?\s*ago", re.I)


def _fmt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value):
    text = str(value).strip().replace("Z", "+00:00")
    # '+0000' without a colon is not ISO-8601 as fromisoformat wants it
    text = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", text)
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _parse_relative(value):
    """Workday reports 'Posted 4 Days Ago', 'Posted Today', 'Posted 30+ Days Ago'."""
    text = str(value).strip().lower()
    now = datetime.now(timezone.utc)
    if "today" in text or "just posted" in text:
        return now
    if "yesterday" in text:
        return now - timedelta(days=1)
    m = _REL.search(text)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    delta = {"hour": timedelta(hours=n), "day": timedelta(days=n),
             "week": timedelta(weeks=n), "month": timedelta(days=30 * n)}[unit]
    return now - delta


def parse_posted(raw: dict, ats: str) -> str | None:
    """Return an ISO-Z timestamp for when the posting went up, or None."""
    spec = FIELDS.get(ats)
    if not spec or not isinstance(raw, dict):
        return None
    field, kind, _semantics = spec
    value = raw.get(field)
    if value in (None, "", 0):
        return None
    try:
        if kind == "iso":
            return _fmt(_parse_iso(value))
        if kind == "epoch_ms":
            return _fmt(datetime.fromtimestamp(float(value) / 1000, timezone.utc))
        if kind == "epoch_s":
            return _fmt(datetime.fromtimestamp(float(value), timezone.utc))
        if kind == "relative":
            dt = _parse_relative(value)
            return _fmt(dt) if dt else None
    except (ValueError, TypeError, OSError, OverflowError, KeyError):
        return None
    return None
