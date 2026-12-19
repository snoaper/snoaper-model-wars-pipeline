"""Checks how a run stopped mid-turn (20 minutes with no activity, its time limit, or a Codex error) is recorded:
Codex never reports its token totals then, so the figures are the engine's own count, there's nothing to cross-check,
and the run passes its checks before delete (so it's failed and cleaned up, not held).  Run: python3 tests/stopped_run_test.py"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-stopped-test-"))
os.environ["MWP_DATA"] = str(TMP / "data")
sys.path.insert(0, str(ROOT))
from mwp import package, run  # noqa: E402  (after MWP_DATA is set)

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


ENGINE = {"input_tokens": 3110164, "cached_input_tokens": 2666496, "output_tokens": 128327, "reasoning_output_tokens": 0}
NONE = {"input": None, "cached_input": None, "cache_write": 0, "output": None, "reasoning_output": None,
        "source": "Codex turn.completed usage", "total": None}
CODEX = dict(NONE, input=3110164, cached_input=2666496, output=128327, total=3238491)

# A finished turn: Codex's totals are compared with the engine's, as before
t, x = run.cross_check(dict(CODEX), ENGINE, finished=True)
check("a finished run keeps Codex's totals and they're compared", t == CODEX and x["matches"] is True, x)
t, x = run.cross_check(dict(CODEX, output=1), ENGINE, finished=True)
check("...and a difference is still caught", x["matches"] is False, x)
t, x = run.cross_check(dict(NONE), ENGINE, finished=True)
check("a finished run with no totals from Codex is still a mismatch", x["matches"] is False and t["input"] is None, x)

# Stopped mid-turn: no totals from Codex
t, x = run.cross_check(dict(NONE), ENGINE, finished=False)
check("a stopped run's figures are the engine's count",
      (t["input"], t["cached_input"], t["output"], t["total"]) == (3110164, 2666496, 128327, 3238491), t)
check("...saying where they came from", "engine's count" in t["source"] and run.STOPPED_NOTE in t["source"], t["source"])
check("...with nothing to compare, said so", x["matches"] is None and run.STOPPED_NOTE in x["note"]
      and x["engine_reported"] == ENGINE, x)
t, x = run.cross_check(dict(NONE), dict(ENGINE, input_tokens=None), finished=False)
check("a stopped run without an engine count either stays a mismatch", x["matches"] is False and t["input"] is None, x)


def record(status, tokens, cross):
    r = {}
    for keys in package.REQUIRED:
        node = r
        for k in keys[:-1]:
            node = node.setdefault(k, {})
        node[keys[-1]] = "x"
    r.update(status=status, tokens=tokens, token_cross_check=cross)
    r["timing"]["elapsed_seconds"] = 2976.3
    r["effort"]["verified"] = True
    r.setdefault("build", {})["file_count"] = 0
    r["isolation"] = {"selftest_passed": True, "first_request_cached_tokens": 0}
    return r


bundle = TMP / "bundle"
bundle.mkdir()
t, x = run.cross_check(dict(NONE), ENGINE, finished=False)
check("a stopped run passes its checks before delete, so it's failed and cleaned up, not held",
      package.validate(record("stalled", t, x), bundle) == [], package.validate(record("stalled", t, x), bundle))
check("a run held before this fix had these problems",
      len(package.validate(record("stalled", dict(NONE), {"engine_reported": ENGINE, "matches": False}), bundle)) == 5)
check("a complete run with nothing compared is still held",
      any("don't match" in p for p in package.validate(record("complete", t, x), bundle)))
t2, x2 = run.cross_check(dict(CODEX, output=1, total=3110165), ENGINE, finished=True)
check("a complete run whose totals differ from the engine's is still held",
      any("don't match" in p for p in package.validate(record("complete", t2, x2), bundle)))

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
