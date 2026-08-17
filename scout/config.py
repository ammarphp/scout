"""Runtime config: ~/.scout/env (KEY=VALUE, chmod 600) loaded lazily."""
import os
from pathlib import Path

ENV_PATH = Path("~/.scout/env").expanduser()
_loaded = False


def load_env() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    if not ENV_PATH.exists():
        return
    for line in ENV_PATH.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def get(key: str, default=None):
    load_env()
    return os.environ.get(key, default)
