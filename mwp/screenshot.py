"""Screenshots of builds, for their cards on the Model Wars page (asked for 19 December).

The picture is taken from the build's public play address once it's uploaded and read back, so it shows exactly
what a visitor gets. app/snap.swift does the work: it opens the page in a WebKit view nobody sees, waits 4 seconds,
and if the page is still one flat colour (a game waiting for a key) it presses Space and Enter, clicks the middle,
and tries once more. The picture is 960 × 540, like the site's own thumbnails, and is stored beside the build as
_mwp-screenshot.jpg, so the play address serves it and the card can show it. The build itself is never changed.
"""
import json
import subprocess
import tempfile
from pathlib import Path

from . import config

SRC = config.PROJECT / "app" / "snap.swift"
BIN = config.DATA / "bin" / "mw-snap"
NAME = "_mwp-screenshot.jpg"


def tool():
    """The compiled tool, built again whenever its source is newer."""
    if not BIN.exists() or BIN.stat().st_mtime < SRC.stat().st_mtime:
        BIN.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["/usr/bin/swiftc", "-O", "-o", str(BIN), str(SRC), "-framework", "Cocoa",
                            "-framework", "WebKit"], capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise RuntimeError("couldn't build the screenshot tool: " + (r.stderr or r.stdout)[-400:])
    return BIN


def take(url):
    """(jpeg bytes, info) or (None, info with "why")."""
    try:
        exe = tool()
    except Exception as e:
        return None, {"ok": False, "why": str(e)}
    with tempfile.TemporaryDirectory(prefix="mwp-snap-") as d:
        out = Path(d) / "shot.jpg"
        try:
            r = subprocess.run([str(exe), url, str(out)], capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:
            return None, {"ok": False, "why": "the screenshot tool took over 2 minutes"}
        try:
            info = json.loads((r.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            info = {"ok": False, "why": ((r.stderr or r.stdout or "").strip()[-300:] or f"exit {r.returncode}")}
        if not info.get("ok") or not out.exists():
            info["ok"] = False
            return None, info
        return out.read_bytes(), info


def run_root(play_url, run_id):
    """The run's own address on the play site (the part before any page name), ending in /."""
    i = play_url.find(run_id)
    if i < 0:
        raise ValueError(f"{play_url} isn't this run's play address")
    return play_url[: i + len(run_id)] + "/"
