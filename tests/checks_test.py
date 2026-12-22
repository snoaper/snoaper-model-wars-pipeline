"""Checks the engineering rounds' checks (mwp/checks.py, mwp/checks/*.js, app/check.swift) against stand-in builds
in tests/check_pages/: a correct one must pass every check, and a wrong one (?wrong) must fail the checks it should.
The round scripts are the retired engineering checks in tests/check_pages/checks/ (no live round has checks since
20 December 2026). The multiplayer round's own checks are tested in the same way, in real rooms: the play-testing kit's
server has them, so that part is skipped where the kit isn't installed (./mw playtest install, or MWP_PLAYTEST_ROOT).
Serves the pages on 127.0.0.1 only. Needs this Mac's WebKit, like the screenshot tool.  Run: python3 tests/checks_test.py"""
import functools
import http.server
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from mwp import checks, playtest  # noqa: E402

LIVE = checks.DIR
checks.DIR = ROOT / "tests" / "check_pages" / "checks"

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(ROOT / "tests" / "check_pages")))
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_address[1]}/"

# round -> (how many checks, the checks a wrong build must fail: words from their names)
ROUNDS = {
    "ball-launcher-physics": (5, ["with air"]),
    "meshing-gears-3d": (6, ["the other way"]),
    "gravity-fed-planter-3d": (6, ["1.2 mm", "runs dry"]),
    "single-sheet-paper-bridge": (4, ["matches the beam calculation"]),
}

try:
    for rnd, (n, must_fail) in ROUNDS.items():
        good = checks.run(BASE + rnd + ".html", rnd)
        fails = [i for i in good.get("items", []) if not i["pass"]]
        check(f"{rnd}: a correct build passes all {n} checks", good.get("ok") and good["total"] == n and not fails,
              good.get("why") or [(i["name"], i["expected"], i["got"]) for i in fails] or good.get("total"))
        bad = checks.run(BASE + rnd + ".html?wrong", rnd)
        failed_names = [i["name"] for i in bad.get("items", []) if not i["pass"]]
        check(f"{rnd}: a wrong build fails the checks it should ({', '.join(must_fail)})",
              bad.get("ok") and all(any(w in f for f in failed_names) for w in must_fail) and bad["passed"] < bad["total"],
              bad.get("why") or failed_names)
    four = checks.run(BASE + "single-sheet-paper-bridge.html?four", "single-sheet-paper-bridge")
    four_failed = [i["name"] for i in four.get("items", []) if not i["pass"]]
    check("single-sheet-paper-bridge: a bridge of four sheets instead of five fails the sheet check and the 100 g check",
          four.get("ok") and any("five sheets" in f for f in four_failed) and any("100 g" in f for f in four_failed)
          and not any("matches the beam" in f for f in four_failed), four.get("why") or four_failed)
    gone = checks.run(BASE + "no-such-page.html", "ball-launcher-physics")
    check("a page without window.modelWars fails every check, saying so", gone.get("ok") and gone["passed"] == 0
          and gone["total"] == 5 and all("window.modelWars" in i["got"] for i in gone["items"]), gone)
    for rnd, (n, _) in ROUNDS.items():
        broken = checks.run(BASE + "broken.html", rnd)
        check(f"{rnd}: a build that throws still reports all {n} checks, all failed",
              broken.get("ok") and broken["total"] == n and broken["passed"] == 0
              and all(i["got"].startswith("error: ") for i in broken["items"]), broken.get("why") or broken.get("items"))
    check("a round without checks says so", not checks.run(BASE, "midnight-train-to-the-moon").get("ok"))
    # The tool's window is always under the others. Covered completely, WebKit used to give its page no frames, so a game
    # that moves as it draws stood still and failed. (Only a covered window tests this: run it with other windows open.)
    with tempfile.TemporaryDirectory(prefix="mwp-frames-") as d:
        js = Path(d) / "frames.js"
        js.write_text("let n = 0; requestAnimationFrame(function f() { n++; requestAnimationFrame(f); });\n"
                      "await new Promise((r) => setTimeout(r, 1500));\n"
                      "return JSON.stringify({frames: n, seen: document.visibilityState});")
        said = subprocess.run([str(checks.tool()), BASE + "broken.html", str(js), "0.5"], capture_output=True, text=True, timeout=90)
    drew = (json.loads(said.stdout.strip().splitlines()[-1]) if said.stdout.strip() else {}).get("result") or {}
    check("a page draws even while other windows cover the tool's own", drew.get("seen") == "visible" and drew.get("frames", 0) > 20,
          drew or said.stderr[-200:])
finally:
    server.shutdown()

# ---------- the multiplayer round, in real rooms ----------
ROUND = "impossible-world-multiplayer"
checks.DIR = LIVE
one, two = checks.address("https://x.example/run/", ROUND), checks.address("https://x.example/run/?day=2", ROUND)
check("its page is opened with a room of its own each time", one.startswith("https://x.example/run/?room=check-")
      and two.startswith("https://x.example/run/?day=2&room=check-") and one[-8:] != two[-8:], (one, two))
check("...and another round's page as it is", checks.address("https://x.example/run/", "one-prompt-youtube-games") == "https://x.example/run/")
tmp = Path(tempfile.mkdtemp(prefix="mwp-checks-test-"))
ready, why = playtest.ready()
if ready:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    for sub in ("workspace", "tmp"):
        (tmp / sub).mkdir()
    page = (ROOT / "tests" / "check_pages" / f"{ROUND}.html").read_text()
    for kind in ("good", "menu", "silent", "fragile"):
        (tmp / "workspace" / f"{kind}.html").write_text(page.replace('KIND = "good"', f'KIND = "{kind}"'))
    shutil.copyfile(ROOT / "site-worker" / "starters" / "rooms.js", tmp / "workspace" / "rooms.js")
    playtest.stage(tmp, ports=[port])
    try:
        said = subprocess.run([str(tmp / "tools" / "bin" / "playtest"), "serve"], capture_output=True, text=True, timeout=60,
                              env={"PATH": "/usr/bin:/bin", "HOME": str(tmp), "TMPDIR": str(tmp / "tmp") + "/"})
        base = said.stdout.split()[0]
        want = {"good": [], "menu": "all", "silent": ["told where", "reaches the second"], "fragile": ["when the second player leaves"]}
        for kind, words in want.items():
            got = checks.run(f"{base}{kind}.html", ROUND)
            lost = [i["name"] for i in got.get("items", []) if not i["pass"]]
            ok = got.get("ok") and got["total"] == 5 and (len(lost) == 5 if words == "all" else len(lost) == len(words)
                                                          and all(any(w in n for n in lost) for w in words))
            check(f"{ROUND}: " + {"good": "a build that shares its player passes all 5 checks",
                                  "menu": "one that waits for a click, for all its link says, fails them",
                                  "silent": "one that never says where its player is fails the two that need it",
                                  "fragile": "one that breaks when a player leaves fails that one"}[kind], ok,
                  got.get("why") or [(i["name"], i["got"]) for i in got["items"]])
    finally:
        playtest.stop(tmp)
        shutil.rmtree(tmp, ignore_errors=True)
else:
    print(f"skipped: the multiplayer round's checks in real rooms ({why})")

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
