"""launchd agents: poll, digest, weekly, monthly, serve."""
import subprocess
import sys
from pathlib import Path

AGENT_DIR = Path("~/Library/LaunchAgents").expanduser()


def app_id() -> str:
    """launchd label prefix; override with SCOUT_APP_ID for an existing
    install whose agents were registered under another id."""
    from scout import config
    return config.get("SCOUT_APP_ID", "com.scout.agent")

REPO = Path(__file__).parent.parent.parent
LOG_DIR = Path("~/.scout/logs").expanduser()
PATH_ENV = "/usr/local/bin:/usr/bin:/bin:/opt/homebrew/bin:" + str(
    Path("~/.local/bin").expanduser())

PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{label}</string>
  <key>ProgramArguments</key>
  <array>{args}</array>
  <key>WorkingDirectory</key><string>{repo}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>{path}</string>
    <key>PYTHONPATH</key><string>{repo}</string>
  </dict>
  <key>StandardOutPath</key><string>{log}/{name}.log</string>
  <key>StandardErrorPath</key><string>{log}/{name}.err.log</string>
{schedule}
</dict>
</plist>
"""


def _cal(entries):
    items = "".join(
        "<dict>" + "".join(f"<key>{k}</key><integer>{v}</integer>"
                           for k, v in e.items()) + "</dict>"
        for e in entries)
    return f"  <key>StartCalendarInterval</key>\n  <array>{items}</array>"


JOBS = {
    # RunAtLoad gives a catch-up poll at boot/login, so a machine that was shut
    # overnight does not simply lose the missed firings.
    "poll": (["poll", "--notify", "--lock-wait", "900"],
             _cal([{"Hour": h, "Minute": 5} for h in (7, 10, 13, 16, 19, 22)])
             + "\n  <key>RunAtLoad</key><true/>"),
    "digest": (["digest"], _cal([{"Hour": 7, "Minute": 45}])),
    "weekly": (["weekly"], _cal([{"Weekday": 0, "Hour": 18, "Minute": 0}])),
    "monthly": (["monthly"], _cal([{"Day": 1, "Hour": 9, "Minute": 0}])),
    "doctor": (["doctor", "--notify"], _cal([{"Hour": 8, "Minute": 30}])),
    "serve": (["serve"], "  <key>KeepAlive</key><true/>\n  <key>RunAtLoad</key><true/>"),
}


def plist_for(name) -> str:
    cmd, schedule = JOBS[name]
    args = "".join(f"<string>{a}</string>" for a in
                   [sys.executable, "-m", "scout.cli", *cmd])
    return PLIST.format(label=f"{app_id()}.{name}", args=args, repo=REPO,
                        path=PATH_ENV, log=LOG_DIR, name=name, schedule=schedule)


def install() -> list[str]:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    AGENT_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    for name in JOBS:
        path = AGENT_DIR / f"{app_id()}.{name}.plist"
        path.write_text(plist_for(name))
        subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
        result = subprocess.run(["launchctl", "load", str(path)],
                                capture_output=True, text=True)
        out.append(f"{name}: {'loaded' if result.returncode == 0 else result.stderr.strip()}")
    return out


def uninstall() -> list[str]:
    out = []
    for name in JOBS:
        path = AGENT_DIR / f"{app_id()}.{name}.plist"
        if path.exists():
            subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
            path.unlink()
            out.append(f"{name}: removed")
    return out


def status() -> str:
    import shutil
    if not shutil.which("launchctl"):
        return "not macOS: schedule with cron (SETUP.md step 4)"
    result = subprocess.run(["launchctl", "list"], capture_output=True, text=True)
    lines = [l for l in result.stdout.splitlines() if app_id() in l]
    return "\n".join(lines) or "no scout agents loaded"
