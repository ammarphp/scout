"""Native macOS notification banner fallback."""
import subprocess


def banner(title: str, body: str) -> bool:
    script = 'display notification "{}" with title "{}"'.format(
        body.replace('"', "'")[:200], title.replace('"', "'")[:60])
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10)
        return True
    except OSError:
        return False
