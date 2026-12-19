"""The daily schedule: a launchd agent that runs `mw daily` at 06:00.

- If the Mac is asleep at 06:00, launchd runs the job as soon as it wakes.
- caffeinate keeps the Mac from idle-sleeping while the queue runs (on mains power it also stops system sleep).
- The job runs as an Interactive process: launchd throttles Background jobs, which would skew the timings.
- Output goes to data/logs/daily.log.
"""
import os
import plistlib
import subprocess
import sys
from pathlib import Path

from . import config

LABEL = "uk.snoaper.model-wars-pipeline"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _domain():
    return f"gui/{os.getuid()}"


def definition(hour=6, minute=0):
    return {
        "Label": LABEL,
        "ProgramArguments": ["/usr/bin/caffeinate", "-i", "-s", sys.executable, str(config.PROJECT / "mw"), "daily"],
        "WorkingDirectory": str(config.PROJECT),
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "StandardOutPath": str(config.LOGS / "daily.log"),
        "StandardErrorPath": str(config.LOGS / "daily.log"),
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_GB.UTF-8",
                                 "MWP_LAUNCHED_BY": f"launchd daily schedule ({hour:02d}:{minute:02d})"},
        "ProcessType": "Interactive",
        "RunAtLoad": False,
    }


def write(path, hour=6, minute=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        plistlib.dump(definition(hour, minute), f)
    lint = subprocess.run(["plutil", "-lint", str(path)], capture_output=True, text=True)
    if lint.returncode != 0:
        raise RuntimeError(lint.stdout + lint.stderr)
    return path


def install(hour=6, minute=0):
    config.ensure_dirs()
    subprocess.run(["launchctl", "bootout", f"{_domain()}/{LABEL}"], capture_output=True)
    write(PLIST, hour, minute)
    p = subprocess.run(["launchctl", "bootstrap", _domain(), str(PLIST)], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap failed: {p.stderr.strip()}")
    return status()


def remove():
    subprocess.run(["launchctl", "bootout", f"{_domain()}/{LABEL}"], capture_output=True)
    existed = PLIST.exists()
    PLIST.unlink(missing_ok=True)
    return existed


def status():
    if not PLIST.exists():
        return {"installed": False}
    with open(PLIST, "rb") as f:
        d = plistlib.load(f)
    p = subprocess.run(["launchctl", "print", f"{_domain()}/{LABEL}"], capture_output=True, text=True)
    info = {"installed": True, "loaded": p.returncode == 0, "plist": str(PLIST),
            "time": "{Hour:02d}:{Minute:02d}".format(**d["StartCalendarInterval"]),
            "runs_from": d.get("WorkingDirectory")}
    for line in p.stdout.splitlines():
        line = line.strip()
        for key in ("state", "runs", "last exit code"):
            if line.startswith(key + " ="):
                info[key.replace(" ", "_")] = line.split("=", 1)[1].strip()
    return info
