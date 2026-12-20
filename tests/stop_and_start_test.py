"""Checks the dashboard's Emergency stop, Retry and Start: an emergency stop puts the stopped job in History (not
back in the queue), Retry there puts it first in line, and Start just runs the queue (mw worker, not mw daily).
Nothing real is stopped or started: a stand-in process plays the run.  Run: python3 tests/stop_and_start_test.py"""
import contextlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-stop-test-"))
os.environ["MWP_DATA"] = str(TMP / "data")
sys.path.insert(0, str(ROOT))
from mwp import config, dashboard, live, queue, worker  # noqa: E402  (after MWP_DATA is set)

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


config.ensure_dirs()
prompt = TMP / "round.md"
prompt.write_text("---\nid: test-round\ntitle: Test round\n---\nMake a thing.\n")
first, _ = queue.add("model-a", prompt, "high")
second, _ = queue.add("model-b", prompt, "high")
queue.update(first, event="started", status="running", attempts=1)
live.begin(job_id=first, run_id="run-1", model="Model A", model_id="model-a", quantization=None, effort="high",
           context_tokens=None, engine={"name": "ollama"}, round_title="Test round", round=None, kind="benchmark",
           task="Make a thing.", device="test")

# ---- Emergency stop, with a stand-in process as the run ----
stand_in = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
real = (worker.status, worker.recover, worker.run_lock, worker.notify)
worker.status = lambda: {"running": True, "pid": stand_in.pid, "button_pid": None}
worker.recover = lambda log=None: {"jobs_requeued": [first], "jobs_failed": []}
worker.run_lock = lambda **kw: contextlib.nullcontext(True)
worker.notify = lambda text: None
try:
    ok, out = worker.emergency_stop(log=lambda m: None)
finally:
    worker.status, worker.recover, worker.run_lock, worker.notify = real
stand_in.wait(timeout=10)
check("an emergency stop stops the run", ok and stand_in.returncode is not None, out)
j = queue.get(first)
check("...and puts its job in History as stopped, not back in the queue",
      j["status"] == "stopped" and "Retry" in (j["detail"] or "") and j["finished_at"], dict(j))
check("...without using up an attempt", j["attempts"] == 0, j["attempts"])
ready = [r["id"] for r in queue.jobs(queue.READY)]
check("the next job in the queue is the one after it", ready == [second], ready)

titles, ledger = dashboard.prompt_titles(), dashboard.read_ledger()
row = next((h for h in dashboard.history(titles, ledger) if h["job_id"] == first), None)
check("History shows it as Stopped, with Retry", row and row["chip"] == "Stopped" and row["can_retry"], row)
job, arena = dashboard.running_view(titles)
check("the steps and the Arena clear after an emergency stop", job is None and arena is None, arena)

# ---- a finished run moves to History: the middle goes empty until the next job starts ----
from mwp import live  # noqa: E402
live.begin(job_id=first, run_id="finished-run", model="m", effort="high", task="Make a thing.")
live.end("listed", "uploaded, verified and listed", job_id=first)
job, arena = dashboard.running_view(titles)
check("...the run had reached the dashboard while it ran", (live.read() or {}).get("step") == "done")
check("the steps and the Arena clear once a run has finished and nothing else runs", job is None and arena is None, arena)

# ---- Retry puts it first in line, with the round's current wording ----
prompt.write_text("---\nid: test-round\ntitle: Test round\n---\nMake a better thing.\n")
again, why = queue.retry(first, top=True)
ready = [r for r in queue.jobs(queue.READY)]
order = sorted(ready, key=lambda r: (-r["priority"], r["id"]))
check("Retry puts the stopped job back in the queue, first in line",
      again == first and order and order[0]["id"] == first, (why, [(r["id"], r["priority"]) for r in order]))
check("...with the round's current wording", "better thing" in queue.get(first)["prompt_text"])

# ---- Start runs the queue, not the daily routine ----
seen = {}


class FakePopen:
    def __init__(self, argv, **kw):
        seen["argv"] = argv
        self.pid = 999999

    def wait(self):
        return 0


real_popen, real_status = worker.subprocess.Popen, worker.status
worker.subprocess.Popen = FakePopen
worker.status = lambda: {"running": False, "pid": None, "button_pid": None}
try:
    ok, pid = worker.start_from_button()
finally:
    worker.subprocess.Popen, worker.status = real_popen, real_status
    worker.RUN_BUTTON.unlink(missing_ok=True)
argv = seen.get("argv") or []
check("Start runs the queue (mw worker), the next job first", ok and argv[-1] == "worker" and "daily" not in argv, argv)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
