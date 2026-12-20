"""The intelligence wrapper's Settings switch: off by default, and while it's off nothing can use the wrapper.

python3 tests/wrapper_switch_test.py
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMP = tempfile.TemporaryDirectory(prefix="mwp-wrapper-switch-")
os.environ.update(MWP_DATA=str(Path(TEMP.name) / "data"), MWP_RUN_ROOT=str(Path(TEMP.name) / "runs"))
sys.path.insert(0, str(ROOT))
from mwp import config, dashboard, queue, run  # noqa: E402

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {detail}")


PROMPT = Path(TEMP.name) / "round.md"
PROMPT.write_text("---\nid: switch-round\ncategory: games\ntitle: Switch round\n---\nMake a tiny game.\n")


def add(model, wrapped):
    return queue.add(model, PROMPT, "high", engine="ollama", intelligence_wrapper=wrapped)


# Off by default
check("off in the defaults", config.DEFAULT_SETTINGS["intelligence_wrapper_on"] is False)
check("off in a fresh install's settings", config.settings()["intelligence_wrapper_on"] is False)
check("wrapper_on() says off", queue.wrapper_on() is False)

# While off: nothing can be queued with it, switched on for a job, or copied from History
jid, why = add("m-off:1b", True)
check("queue add with the wrapper is refused", jid is None and why == queue.WRAPPER_OFF, why)
plain, why = add("m-plain:1b", False)
check("a normal job still queues", plain is not None, why)
_, why = queue.set_intelligence_wrapper(plain, True)
check("switching it on for a waiting job is refused", why == queue.WRAPPER_OFF, why)
queue.finish(plain, "done", "finished")
_, why = queue.queue_wrapped_copy(plain)
check("Queue with wrapper from History is refused", why == queue.WRAPPER_OFF, why)
try:
    run.run_job("m-off:1b", str(PROMPT), "high", engine="ollama", intelligence_wrapper=True)
    check("a wrapped run by hand is refused", False, "it started")
except run.RunBlocked as e:
    check("a wrapped run by hand is refused", "switched off in Settings" in str(e), str(e))

# The dashboard: the state says off, and no control offers it
waiting, _ = add("m-wait:1b", False)
views = {j["id"]: j for j in dashboard.waiting_jobs({})}
check("a waiting local job's wrapper isn't editable", views[waiting]["wrapper_editable"] is False, views[waiting])
check("History offers no Queue with wrapper",
      not any(h.get("can_queue_wrapped_copy") for h in dashboard.history({}, [])))
check("the state reports the switch", dashboard.state()["intelligence_wrapper_on"] is False)

# Settings: the panel can switch it, and only with true or false
ok, out = dashboard.save_settings({"intelligence_wrapper_on": "yes"})
check("Settings refuses anything but on or off", ok is False, out)
ok, out = dashboard.save_settings({"intelligence_wrapper_on": True})
check("Settings switches it on", ok is True and queue.wrapper_on() is True, out)

# On: the same job can now take the wrapper, and the page offers it
_, why = queue.set_intelligence_wrapper(waiting, True)
check("on: a waiting job takes the wrapper", why is None, why)
views = {j["id"]: j for j in dashboard.waiting_jobs({})}
check("on: its tick box shows", views[waiting]["wrapper_editable"] is True and views[waiting]["intelligence_wrapper"])

# Switched off again: the job keeps its choice but waits, and it can still be switched off for that job
dashboard.save_settings({"intelligence_wrapper_on": False})
views = {j["id"]: j for j in dashboard.waiting_jobs({})}
check("off again: a job that has it can still untick it", views[waiting]["wrapper_editable"] is True)
_, why = queue.set_intelligence_wrapper(waiting, False)
check("off again: unticking works", why is None and not queue.get(waiting)["intelligence_wrapper"], why)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
