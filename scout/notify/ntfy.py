"""Phone push via ntfy.sh. Credential-free; topic is the secret."""
import urllib.request

from scout import config
from scout.ingest.base import _CTX  # reuse certifi context


def _post(topic: str, title: str, body: str, url: str | None) -> bool:
    headers = {"Title": title.encode("ascii", "ignore").decode()}
    if url:
        headers["Click"] = url
    req = urllib.request.Request(
        f"https://ntfy.sh/{topic}", data=body.encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15, context=_CTX):
            return True
    except OSError:
        return False


def push(title: str, body: str, url: str | None = None, conn=None,
         dedupe_key: str | None = None) -> bool:
    """Send a push and record the outcome.

    dedupe_key identifies the ITEM, not the notification subject. Keying off the
    title made the dedupe a no-op, because every RED push shares one subject.
    """
    topic = config.get("SCOUT_NTFY_TOPIC")
    ok = bool(topic) and _post(topic, title, body, url)
    if conn is not None:
        from scout import db
        db.record_event(conn, "alert_sent" if ok else "alert_failed",
                        channel="ntfy", title=title[:120], body=body[:160],
                        dedupe_key=dedupe_key,
                        reason=None if ok else ("no topic configured" if not topic
                                                else "post failed"))
    return ok
