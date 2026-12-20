"""Checks the Queue's search box: each space-separated word is matched on its own, anywhere in a box's visible
text, ignoring case; a box shows if it has any of them; * stands for any letters within a word. Runs the page's own
functions in JavaScriptCore.  Run: python3 tests/queue_search_test.py"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
html = (ROOT / "mwp" / "web" / "index.html").read_text()
js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))
funcs = "".join(re.search(rf"function {name}\(q\) \{{.*?\n\}}\n", js, re.S).group(0) for name in ("queueMatcher", "queueWords"))

CASES = [  # (search, a box's text, shows?)
    ("med*", "Medgemma2 26B · NVFP4 · High · One-Button 3D Game", True),
    ("med*", "Inkling-2-mini 26B-A5B · Two-Minute Orchestral Symphony", False),
    ("medgemma", "Medgemma2 26B · NVFP4", True),
    ("MEDGEMMA", "medgemma2", True),
    ("inkling bakery", "Mimo-v2.6 9B · Bakery", True),
    ("inkling bakery", "Inkling-2-mini 26B · Supermarket", True),
    ("inkling bakery", "Flint 40B · City Street", False),
    ("fl*t", "Flint 40B", True),
    ("fl*t", "fl at", False),          # * stays within a word
    ("#31", "Now · Job #31", True),
    ("(26b)", "Medgemma2 26B", False),  # brackets are plain characters, not a pattern
    ("26b", "Medgemma2 26B", True),
    ("c++ a.b", "uses c++", True),
    ("a.b", "axb", False),             # a dot is a dot
    ("   ", "anything", None),         # an empty search shows everything
]
script = funcs + "\nconst cases = " + json.dumps(CASES) + """;
for (const [q, text, want] of cases) { const re = queueMatcher(q); print(JSON.stringify([q, text, re ? re.test(text) : null])); }
print(JSON.stringify(["words", queueWords("zzzz"), queueWords("a b c")]));
"""
with tempfile.TemporaryDirectory() as d:
    f = Path(d) / "search.js"
    f.write_text(script)
    out = subprocess.run([JSC, str(f)], capture_output=True, text=True, timeout=60)
lines = [json.loads(l) for l in out.stdout.splitlines() if l.strip()]
passed = failed = 0
for (q, text, want), (_, _, got) in zip(CASES, lines):
    if got == want:
        passed += 1
        print(f"ok   {q!r} on {text!r}: {'shows' if got else 'hidden' if got is False else 'no search'}")
    else:
        failed += 1
        print(f"FAIL {q!r} on {text!r}: got {got}, want {want}")
words = lines[-1] if lines else None
ok = words == ["words", "“zzzz”", "“a”, “b” or “c”"]
print(("ok   " if ok else "FAIL ") + f"the no-match line names the words: {words}")
passed, failed = passed + ok, failed + (not ok) + (len(lines) != len(CASES) + 1) + (out.returncode != 0)
if out.returncode:
    print(out.stderr[:500])
print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
