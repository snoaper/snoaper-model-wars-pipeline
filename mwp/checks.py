"""Round checks: for rounds whose prompt gives inputs and asks for results that can be worked out (the engineering
rounds), the pipeline checks each build before its card is listed, and the card says how many checks passed.

No round has checks now: on 20 December 2026 the engineering prompts became open briefs that name no window.modelWars
functions, so their checks were retired. They're kept in tests/check_pages/checks/, where tests/checks_test.py runs
them to test this machinery. A round that names such functions again gets mwp/checks/<round>.js.

A round's checks are mwp/checks/<round>.js, after mwp/checks/common.js. app/check.swift opens the build's public
play address in a WebKit view nobody sees, lets it settle, and runs the script inside the page, where it drives the
page's own controls and its window.modelWars functions (the prompt names them), works out the right answers itself,
and compares. Each check gives its name, pass or fail, what was expected and what the page gave. Never fatal: if the
checks can't run, the card is listed without them, with the reason kept.
"""
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

from . import config

DIR = Path(__file__).resolve().parent / "checks"
COMMON = DIR / "common.js"
SRC = config.PROJECT / "app" / "check.swift"
BIN = config.DATA / "bin" / "mw-check"


def has(round_id):
    return bool(round_id) and round_id != "common" and (DIR / f"{round_id}.js").is_file()


def script(round_id):
    return COMMON.read_text() + "\n" + (DIR / f"{round_id}.js").read_text()


def version(round_id):
    """A short fingerprint of the round's checks, kept on the card so a result says which checks it passed."""
    return hashlib.sha256(script(round_id).encode()).hexdigest()[:12]


def tool():
    """The compiled tool, built again whenever its source is newer."""
    if not BIN.exists() or BIN.stat().st_mtime < SRC.stat().st_mtime:
        BIN.parent.mkdir(parents=True, exist_ok=True)
        r = subprocess.run(["/usr/bin/swiftc", "-O", "-o", str(BIN), str(SRC), "-framework", "Cocoa",
                            "-framework", "WebKit"], capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise RuntimeError("couldn't build the check tool: " + (r.stderr or r.stdout)[-400:])
    return BIN


def run(url, round_id):
    """{"ok": True, "passed", "total", "items": [{name, pass, expected, got}], "version"} or {"ok": False, "why"}."""
    if not has(round_id):
        return {"ok": False, "why": f"the round {round_id} has no checks"}
    try:
        exe = tool()
    except Exception as e:
        return {"ok": False, "why": str(e)}
    with tempfile.TemporaryDirectory(prefix="mwp-check-") as d:
        js = Path(d) / "check.js"
        js.write_text(script(round_id))
        try:
            r = subprocess.run([str(exe), url, str(js)], capture_output=True, text=True, timeout=180)
        except subprocess.TimeoutExpired:
            return {"ok": False, "why": "the checks took over 3 minutes"}
    try:
        out = json.loads((r.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "why": ((r.stderr or r.stdout or "").strip()[-300:] or f"exit {r.returncode}")}
    res = out.get("result") if out.get("ok") else None
    if not isinstance(res, dict) or not isinstance(res.get("items"), list):
        return {"ok": False, "why": out.get("why") or "the checks returned nothing"}
    items = [{"name": str(i.get("name", ""))[:160], "pass": bool(i.get("pass")), "expected": str(i.get("expected", ""))[:80],
              "got": str(i.get("got", ""))[:80]} for i in res["items"][:20] if isinstance(i, dict)]
    return {"ok": True, "passed": sum(i["pass"] for i in items), "total": len(items), "items": items,
            "version": version(round_id)}


def card(result):
    """What the card keeps: {"passed", "total", "items", "version"}."""
    return {k: result[k] for k in ("passed", "total", "items", "version")}
