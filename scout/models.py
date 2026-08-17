"""Shared dataclasses."""
from dataclasses import dataclass, field


@dataclass
class Posting:
    external_id: str
    title: str
    location: str = ""
    url: str = ""
    description: str = ""
    company_name: str = ""   # aggregates only; curated boards attribute via board.company_id
    raw: dict = field(default_factory=dict)


class TruncatableList(list):
    """A posting list that knows whether the fetch was complete.

    poll_board skips closure detection when truncated is True, so a paginated
    or rate-limited partial fetch can never mass-manufacture false closures.
    """

    def __init__(self, items, truncated=False):
        super().__init__(items)
        self.truncated = truncated
