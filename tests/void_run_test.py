"""Checks that other work on the Mac can't slow a run unseen: while a local run builds, the Mac is looked at every 30
seconds; if other work disturbed it for 2 minutes in all, the run is void, nothing is sent, and it's redone first in
line without using up an attempt (three voids in a row, and it waits in History). Also checks the generation speed
is worked out from the engine's tokens over the time they took.  Run: python3 tests/void_run_test.py"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-void-test-"))
os.environ["MWP_DATA"] = str(TMP / "data")
sys.path.insert(0, str(ROOT))
from mwp import config, dashboard, live, queue, quiet, worker  # noqa: E402  (after MWP_DATA is set)
from mwp.proxy import EngineProxy  # noqa: E402

config.ensure_dirs()
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


OWN = {100, 101}   # the run's engine and its sandbox
QUIET_PS = ("100 400.0 900000 /Applications/Ollama.app/Contents/Resources/ollama runner\n"
            "101 90.0 100000 /usr/bin/python3 build.py\n"
            "300 2.0 200000 /Applications/Notes.app/Contents/MacOS/Notes\n")


def watch(ps, gpu_steps, power=()):
    steps = iter(gpu_steps)
    return quiet.RunWatch(interval_s=30, own=lambda: OWN, read_ps=lambda: ps, read_gpu=lambda: next(steps),
                          read_power=lambda: list(power))


# --- one look at the Mac
w = watch(QUIET_PS, [{100: (0, "ollama"), 300: (0, "Notes")}, {100: (29e9, "ollama"), 300: (0.3e9, "Notes")}])
w.look(now=1000)
check("the run's own engine and sandbox don't count, however busy", w.look(now=1030) == [])

busy_ps = QUIET_PS + "400 95.0 300000 /Applications/Blender.app/Contents/MacOS/Blender -b\n"
w = watch(busy_ps, [{}, {}])
w.look(now=1000)
check("another program over a full core disturbs the run", w.look(now=1030) == ["Blender on the CPU"], w.look)

w = watch(QUIET_PS, [{300: (0, "Game")}, {300: (6e9, "Game")}])
w.look(now=1000)
check("another program taking 20% of the GPU disturbs it", w.look(now=1030) == ["Game on the GPU"])
w = watch(QUIET_PS, [{300: (0, "Game")}, {300: (1.5e9, "Game")}])
w.look(now=1000)
check("...but 5% doesn't", w.look(now=1030) == [])

heavy = QUIET_PS + "500 3.0 3500000 /Applications/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing\n"
w = watch(heavy, [{}, {}])
w.look(now=1000)
check("other heavy work disturbs it, as in the check before a run", w.look(now=1030) == ["Google Chrome for Testing (heavy work)"])

many = QUIET_PS + "".join(f"{600 + i} 70.0 1000 /usr/local/bin/worker{i}\n" for i in range(12))
w = watch(many, [{}, {}])
w.look(now=1000)
w.cores = 18
check("many programs together over a quarter of the CPU disturb it", "other work on the CPU" in w.look(now=1030))

w = watch(QUIET_PS, [{}, {}], power=["on battery"])
w.look(now=1000)
check("running on battery disturbs it", w.look(now=1030) == ["on battery"])

# --- the summary: void after 2 minutes in all
w = quiet.RunWatch(interval_s=30, own=lambda: OWN, void_after_min=2)
for reasons in [[], ["Blender on the CPU"], [], ["Blender on the CPU"], ["Game on the GPU"], []]:
    w._count(reasons)
s = w.summary()
check("90 seconds disturbed in all isn't void", s["disturbed_seconds"] == 90 and s["void"] is False, s)
w._count(["Blender on the CPU"])
s = w.summary()
check("2 minutes in all is void", s["disturbed_seconds"] == 120 and s["void"] is True, s)
check("...and says what did it, worst first", s["by"][0] == {"what": "Blender on the CPU", "seconds": 90}, s["by"])
r = quiet.void_reason(s)
check("the reason reads plainly", r.startswith("void: other work on this Mac disturbed the run for 2 minutes (Blender on "
                                               "the CPU for 1.5 min") and "redone first in line" in r, r)
check("a run nothing disturbed isn't void", quiet.RunWatch(interval_s=30).summary()["void"] is False)

# --- the watch runs on its own while the run builds
seen = []
w = quiet.RunWatch(interval_s=0.2, own=lambda: OWN, read_ps=lambda: busy_ps, read_gpu=dict, read_power=list)
w.start()
time.sleep(1.1)
s = w.stop()
check("the watch looks again and again until the run ends", s["looks"] >= 3 and s["disturbed_looks"] == s["looks"], s)
check("the real readings work on this Mac", isinstance(quiet.gpu_time_by_pid(), dict)
      and isinstance(quiet._power_reasons(config.QUIET), list))

# --- the worker redoes a void run first in line, without using up an attempt
prompt = ROOT / "prompts" / "site" / "bakery-digital-twin.md"
first, _ = queue.add("void-test-model", str(prompt), "high", engine="ollama")
other, _ = queue.add("void-test-model", str(ROOT / "prompts" / "site" / "ball-launcher-physics.md"), "high",
                     engine="ollama")
queue.move(other, "top")
reason = quiet.void_reason(s if s["void"] else dict(s, disturbed_seconds=120, by=[{"what": "Blender on the CPU",
                                                                                   "seconds": 120}]))
VOID = {"status": "void", "status_detail": reason, "validation": {"passed": True}, "purge": {"done": True}}
worker.run_job = lambda *a, **k: (dict(VOID), TMP)
worker.notify = lambda *a, **k: None
said = []
job = queue.get(first)
out = worker.run_one(job, None, log=said.append)
j = queue.get(first)
check("a void run is put back in the queue", out == "void" and j["status"] == "queued", (out, j["status"]))
check("...first in line", queue.waiting_order()[0]["id"] == first, [x["id"] for x in queue.waiting_order()])
check("...without using up an attempt", j["attempts"] == 0, j["attempts"])
check("...and its job says why", j["detail"].startswith("redoing it: void: other work"), j["detail"])
check("one void so far", worker.voids_in_a_row(first) == 1)
worker.run_one(queue.get(first), None, log=said.append)
check("two in a row", worker.voids_in_a_row(first) == 2 and queue.get(first)["status"] == "queued")
out = worker.run_one(queue.get(first), None, log=said.append)
j = queue.get(first)
check("the third void in a row waits in History instead", out == "failed" and j["status"] == "failed"
      and j["result"] == "void", (out, j["status"], j["result"]))
check("...saying so", "Void 3 times in a row, so it waits here" in j["detail"]
      and "redone first in line" not in j["detail"], j["detail"])
queue.retry(first, top=True)
check("Retry starts the count again", worker.voids_in_a_row(first) == 0)

# --- History shows each void run, and the job that waits
ledger = [{"run_id": "20261220-130000-ollama-void-test-model-high", "job_id": first, "status": "void",
           "status_detail": reason, "at": "2026-12-20T13:00:00.000Z", "model": "Void Test", "tokens": {"total": 5000}}]
rows = dashboard.history({}, ledger)
row = next((h for h in rows if h["run_id"] == ledger[0]["run_id"]), None)
check("a void run has its own row in History", row and row["chip"] == "Void · redone" and row["tone"] == "amber", row)
check("...with the reason", row and row["note"] == reason)
check("...and no Retry (it's already being redone)", row and row["can_retry"] is False)
queue.finish(other, "failed", "void: other work ...; Void 3 times in a row, so it waits here", result="void")
rows = dashboard.history({}, [])
row = next((h for h in rows if h["job_id"] == other), None)
check("a job void three times shows as Void, with Retry", row and row["chip"] == "Void" and row["can_retry"], row)

# --- a new model's test that failed on one engine and passed on its other build: settled, no Retry
smoke = ROOT / "prompts" / "smoke-counter.md"
t1, _ = queue.add("mlx-community/Glimmer-Test-4bit", str(smoke), "high", engine="exo", source="discovery test: glimmer-test")
queue.finish(t1, "failed", 'exo 1.0.71 can\'t run Glimmer: its runner stops. Its Ollama build needs Ollama 0.40.25; '
             'this Mac has 0.40.24. Nothing was sent', result="failed")
t3, _ = queue.add("mlx-community/Other-Test-4bit", str(smoke), "high", engine="exo", source="discovery test: other-test")
queue.finish(t3, "held", "total tokens is not above zero")
row = next((h for h in dashboard.history({}, []) if h["job_id"] == t1), None)
check("a failed test with no later pass stays Failed, with Retry", row and row["chip"] == "Failed" and row["can_retry"], row)
t2, _ = queue.add("glimmer-test:30b-nvfp4", str(smoke), "high", engine="ollama", source="discovery test: glimmer-test")
queue.finish(t2, "done", "complete; not uploaded (pipeline test)", upload="not uploaded (pipeline test)",
             run_id="20261220-145114-ollama-glimmer-test-high")
queue.update(t1, run_id="20261220-142203-exo-glimmer-test-high")   # runs that really ran: History reads their figures
rows = dashboard.history({}, [])
row = next((h for h in rows if h["job_id"] == t1), None)
check("once its Ollama build passes, the failed test says so", row and row["chip"] == "Passed on Ollama"
      and row["tone"] == "green" and f"job #{t2}" in row["note"], row)
check("...without the Ollama version that's no longer true", row and "0.40.24" not in row["note"]
      and "can't run Glimmer" in row["note"], row and row["note"])
check("...and no Retry", row and row["can_retry"] is False)
row3 = next((h for h in rows if h["job_id"] == t3), None)
check("another model's test isn't touched", row3 and row3["chip"] == "Held" and row3["can_retry"], row3)

# --- one broken part of the dashboard's state doesn't stop the rest (the app waits for this call before it shows
# the page: on 20 December a History bug left it showing "The dashboard is taking a long time to start")
real_history = dashboard.history
dashboard.history = lambda t, l: (_ for _ in ()).throw(AttributeError("'NoneType' object has no attribute 'get'"))
st = dashboard.state()
check("the state call still answers when History breaks", st["history"] == [] and "AttributeError" in st["errors"]["history"]
      and "waiting" in st and "lifetime" in st, st.get("errors"))
dashboard.history = real_history
check("...and with nothing broken there are no errors", "errors" not in dashboard.state())

# --- the runner's own use of it (the part that went wrong at first: inside run_job, `quiet` is the quiet check it
# was given, so run_job must reach the watch only through these module-level helpers)
import ast  # noqa: E402
from mwp import run  # noqa: E402
tree = ast.parse((ROOT / "mwp" / "run.py").read_text())
fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "run_job")
bad = [n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name)
       and n.value.id == "quiet"]
check("run_job never uses the quiet module by name (its quiet parameter hides it)", not bad, bad)
w = run.start_watch(hosted=False)
check("a local run gets a watch, and it starts", isinstance(w, quiet.RunWatch) and w._thread is not None)
s2 = w.stop()
check("...and stops with a summary", "void" in s2 and s2["looks"] >= 0, s2)
check("a hosted run gets none", run.start_watch(hosted=True) is None)
rec = {}
void_sum = dict(s2, void=True, disturbed_seconds=150, by=[{"what": "Blender on the CPU", "seconds": 150}])
st = run.apply_disturbance(rec, "complete", None, void_sum, "benchmark")
check("a disturbed run is recorded as void, with what it would have been", st[0] == "void"
      and rec["status_before_void"] == {"status": "complete", "detail": None} and rec["disturbance"]["applies"], (st, rec))
rec = {}
check("an undisturbed run keeps its outcome", run.apply_disturbance(rec, "complete", None, dict(s2, void=False),
                                                                    "benchmark") == ("complete", None)
      and rec["disturbance"]["void"] is False)
check("a hosted run (no watch) keeps its outcome", run.apply_disturbance({}, "failed", "x", None, "benchmark") == ("failed", "x"))
check("a pipeline test is never void", run.apply_disturbance({}, "complete", None, dict(void_sum), "test")[0] == "complete")
config.save_settings({**config.settings(), "only_when_quiet": False}) if hasattr(config, "save_settings") else None
if hasattr(config, "save_settings"):
    rec = {}
    check("with the quiet rule off, a disturbance is recorded but doesn't void the run",
          run.apply_disturbance(rec, "complete", None, dict(void_sum), "benchmark")[0] == "complete"
          and rec["disturbance"]["applies"] is False)
    config.save_settings({**config.settings(), "only_when_quiet": True})

# --- generation speed
p = EngineProxy("http://127.0.0.1:9/v1", 0, "m", TMP / "r.jsonl", TMP / "f.json")
p.records = [{"path": "/v1/responses", "usage": {"input_tokens": 1000, "output_tokens": 89}, "deltas": 9,
              "generation_tokens_per_s": 60.0}]
p._active = [{"deltas": 1400, "t_first_delta": 100.0, "t_last_delta": 110.0}]
lv = p.live()
check("a streaming reply counts one token a piece, not another reply's tokens per piece",
      lv["output"] == 89 + 1400, lv["output"])
check("...so its live speed is pieces a second (140), not ten times that", lv["speed_now"] == 140.0, lv["speed_now"])
src = (ROOT / "mwp" / "proxy.py").read_text()
check("a finished reply's speed runs to the end of the reply, not its last streamed piece",
      'span = rec["t_end"] - rec.get("t_first_delta", rec["t_end"])' in src)

import json  # noqa: E402
rid = "20261219-120000-ollama-speed-test-model-high"
(config.DATA / "outbox" / rid).mkdir(parents=True, exist_ok=True)
(config.DATA / "outbox" / rid / "requests.jsonl").write_text(json.dumps(
    {"path": "/v1/responses", "status": 200, "usage": {"output_tokens": 1000}, "deltas": 30, "t_first_delta": 100.0,
     "t_last_delta": 101.0, "t_end": 110.0, "generation_tokens_per_s": 1000.0}) + "\n")
with open(config.LEDGER, "a") as fh:
    fh.write(json.dumps({"event": "facts", "run_id": rid, "kind": "benchmark", "status": "complete"}) + "\n")
dashboard.backfill(log=lambda *a: None)
got = [l for l in dashboard.read_ledger() if l.get("event") == "figures" and l["run_id"] == rid]
check("a speed worked out afterwards uses the reply's whole time, not the rate an older log recorded",
      got and got[-1]["speed"] == {"lowest": 100.0, "highest": 100.0}, got)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
