"""Checks the Models list's Sort by and search: each model carries its size (the build discovery picked, or for one
too big for this Mac the size of its smallest 4-bit build) and the effort its rounds run at; the page sorts by release
date, size, effort or name, with models that have no value last either way; the search uses the Queue search's rules.
Runs the page's own sort in JavaScriptCore.  Run: python3 tests/models_sort_test.py"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-models-sort-test-"))
os.environ["MWP_DATA"] = str(TMP / "data")
sys.path.insert(0, str(ROOT))
from mwp import config, dashboard, discover, queue  # noqa: E402

config.ensure_dirs()
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok or not detail else f": {detail}"))


# --- what the server sends: size and effort
discover.save("small-one", released="2026-12-10", rank=1, status="queued", engine="ollama", model_id="small-one:8b",
              size_gb=5.2, effort="high", capabilities=["completion", "tools"])
discover.save("too-big", released="2026-12-12", rank=2, status="skipped", engine=None, model_id=None, size_gb=None,
              detail="too big for this Mac: its smallest 4-bit build is 232.3 GB; up to 37.5 GB fits",
              capabilities=["completion", "tools"])
discover.save("cloud-only", released="2026-12-11", rank=3, status="skipped", detail="it only runs in Ollama's cloud",
              capabilities=["completion", "tools"])
discover.save("scorer", released="2026-12-09", rank=4, status="skipped", detail="not an LLM", capabilities=["embedding"])
smoke = ROOT / "prompts" / "smoke-counter.md"
rounds = sorted((ROOT / "prompts" / "site").glob("*.md"))[:3]
for p, e in zip(rounds, ("xhigh", "medium", "xhigh")):
    queue.add("gpt-test", str(p), e, engine="chatgpt", released="2026-12-08")
queue.add("gpt-test", str(smoke), "low", engine="chatgpt", source="discovery test: gpt-test")
ms = {m["key"]: m for m in dashboard.models_list()["models"]}
check("a model's size is the build discovery picked", ms["small-one"]["size_gb"] == 5.2)
check("one too big for this Mac: the size of its smallest 4-bit build", ms["too-big"]["size_gb"] == 232.3, ms["too-big"])
check("no size when none is known", ms["cloud-only"]["size_gb"] is None)
check("a model's effort is discovery's for its rounds", ms["small-one"]["effort"] == "high")
gpt = next(m for m in ms.values() if m["model_id"] == "gpt-test")
check("...or the effort most of its rounds run at (its test task not counted)", gpt["effort"] == "xhigh", gpt)
check("a hosted model has no size", gpt["size_gb"] is None)
check("a model that can't do rounds has no effort", ms["scorer"]["effort"] is None and not ms["scorer"]["kind"]["rounds"])

# --- the page's own sort
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
html = (ROOT / "mwp" / "web" / "index.html").read_text()
js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))
consts = "".join(re.search(rf"const {n} = .*?;\n", js, re.S).group(0) for n in ("MOD_SORTS", "EFFORT_RANK"))
fn = re.search(r"function sortModels\(rows, how\) \{.*?\n\}\n", js, re.S).group(0)
M = [{"key": "a", "name": "Alpha", "released": "2026-12-01", "size_gb": 19.3, "effort": "high"},
     {"key": "b", "name": "beta", "released": "2026-12-19", "size_gb": 5.2, "effort": "xhigh"},
     {"key": "c", "name": "Gamma", "released": "2026-11-20", "size_gb": None, "effort": "medium"},
     {"key": "d", "name": "Delta", "released": None, "size_gb": 232.3, "effort": None},
     {"key": "e", "name": "Echo", "released": "2026-12-19", "size_gb": 40.0, "effort": "none"}]
script = consts + fn + "\nconst M = " + json.dumps(M) + """;
for (const how of Object.keys(MOD_SORTS).concat(["nonsense"])) print(JSON.stringify([how, sortModels(M.map((m, i) => [m, i]), how).map(([m]) => m.key).join("")]));
"""
with tempfile.TemporaryDirectory() as d:
    f = Path(d) / "sort.js"
    f.write_text(script)
    r = subprocess.run([JSC, str(f)], capture_output=True, text=True, timeout=60)
got = dict(json.loads(line) for line in r.stdout.splitlines() if line.startswith("["))
check("the page's sort runs", r.returncode == 0 and got, r.stderr[:300])
want = {"newest": "beacd",      # same day: by name; no release date last
        "oldest": "cabed",      # no release date last, either way
        "big": "deabc",         # no size last
        "small": "baedc",
        "effort_hi": "baced",   # no reasoning is the lowest effort; no effort last
        "effort_lo": "ecabd",
        "name": "abdec",
        "nonsense": "beacd"}    # an unknown choice sorts newest first
for how, order in want.items():
    check(f"sort: {how}", got.get(how) == order, got.get(how))

# --- the page's controls
check("the Models list has a search box and a Sort by menu", 'id="m-find"' in html and 'id="m-sort"' in html)
check("the search uses the Queue search's rules", "queueMatcher(i ? i.value" in html and "boxText(li)" in html)
check("the choice of sort is remembered", 'localStorage.setItem("mw-msort"' in html)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
