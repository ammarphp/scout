"""HTTP plumbing for pollers. Stdlib + certifi only."""
import json
import ssl
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

try:
    import certifi
    _CTX = ssl.create_default_context(cafile=certifi.where())
except ImportError:  # pragma: no cover
    _CTX = ssl.create_default_context()

USER_AGENT = "scout/1.0 (personal job search)"
TIMEOUT = 20
MIN_INTERVAL = 1.0  # seconds between requests to the same host

_last_hit: dict[str, float] = {}


class FetchError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


def _throttle(url: str) -> None:
    host = urlparse(url).netloc
    wait = _last_hit.get(host, 0) + MIN_INTERVAL - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_hit[host] = time.monotonic()


def _request(url: str, data=None, headers=None, etag=None):
    _throttle(url)
    h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if etag:
        h["If-None-Match"] = etag
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=_CTX) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return json.loads(body), resp.headers.get("ETag")
    except urllib.error.HTTPError as e:
        if e.code == 304:
            return None, etag  # unchanged
        raise FetchError(f"HTTP {e.code} for {url}", status=e.code) from e
    except urllib.error.URLError as e:
        raise FetchError(f"network error for {url}: {e.reason}") from e
    except json.JSONDecodeError as e:
        raise FetchError(f"bad JSON from {url}: {e}") from e


def http_get_json(url: str, headers=None, etag=None):
    """Return (parsed_json, etag). parsed_json is None on 304."""
    return _request(url, headers=headers, etag=etag)


def http_post_json(url: str, body: dict, headers=None):
    h = {"Content-Type": "application/json"}
    h.update(headers or {})
    data = json.dumps(body).encode()
    parsed, _ = _request(url, data=data, headers=h)
    return parsed


def strip_html(text: str) -> str:
    """Cheap tag stripper for JD text storage.

    Unescapes BEFORE stripping (Greenhouse returns HTML-escaped markup, so
    stripping first would leave every tag intact), then repeats once for
    double-escaped payloads.
    """
    import html
    import re
    if not text:
        return ""
    for _ in range(2):
        if "&lt;" not in text and "&amp;" not in text and "&gt;" not in text:
            break
        text = html.unescape(text)
    text = re.sub(r"<(br|/p|/li|/div|/h[1-6])[^>]*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"[ \t]+", " ", text).strip()
