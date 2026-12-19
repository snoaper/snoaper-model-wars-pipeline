"""Checks the engineering rounds' checks (mwp/checks.py, mwp/checks/*.js, app/check.swift) against stand-in builds
in tests/check_pages/: a correct one must pass every check, and a wrong one (?wrong) must fail the checks it should.
The round scripts are the retired engineering checks in tests/check_pages/checks/ (no live round has checks since
20 December 2026). Serves the pages on 127.0.0.1 only. Needs this Mac's WebKit, like the screenshot tool.  Run: python3 tests/checks_test.py"""
import functools
import http.server
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from mwp import checks  # noqa: E402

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
finally:
    server.shutdown()

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
