"""Settings > Run local models on this Mac: on by default; off, local rounds wait and only frontier ones run.

python3 tests/local_pause_test.py
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMP = tempfile.TemporaryDirectory(prefix="mwp-local-pause-")
os.environ.update(MWP_DATA=str(Path(TEMP.name) / "data"), MWP_RUN_ROOT=str(Path(TEMP.name) / "runs"))
sys.path.insert(0, str(ROOT))
from mwp import config, dashboard, queue, worker  # noqa: E402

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
PROMPT.write_text("---\nid: pause-round\ncategory: games\ntitle: Pause round\n---\nMake a tiny game.\n")
jobs = {}
for model, engine in (("muse:30b", "ollama"), ("big:70b", "exo"), ("any:8b", "auto"),
                      ("gpt-6.3-astra", "chatgpt"), ("claude-opus-5-5", "claude")):
    jid, why = queue.add(model, PROMPT, "high", engine=engine)
    check(f"{engine} job queued", jid is not None, why)
    jobs[engine] = jid

check("on by default", config.DEFAULT_SETTINGS["local_runs_on"] is True and not queue.local_paused())
ready = worker.hold_local(queue.ready())
check("on: every round is worked on", {j["id"] for j in ready} == set(jobs.values()), ready)
check("ollama, exo and auto are local; chatgpt and claude aren't",
      [queue.local({"engine": e}) for e in ("ollama", "exo", "auto", "chatgpt", "claude", "google")]
      == [True, True, True, False, False, False])

ok, out = dashboard.save_settings({"local_runs_on": "off"})
check("Settings refuses anything but on or off", ok is False, out)
ok, out = dashboard.save_settings({"local_runs_on": False})
check("Settings switches local models off", ok is True and queue.local_paused(), out)
ready = worker.hold_local(queue.ready())
check("off: only the frontier rounds are worked on", {j["id"] for j in ready} == {jobs["chatgpt"], jobs["claude"]},
      [j["id"] for j in ready])
for engine in ("ollama", "exo", "auto"):
    j = queue.get(jobs[engine])
    check(f"off: the {engine} round waits, saying why", j["status"] in queue.READY and j["detail"] == queue.LOCAL_OFF,
          (j["status"], j["detail"]))
check("off: a frontier round's reason is left alone", queue.get(jobs["chatgpt"])["detail"] != queue.LOCAL_OFF)

for jid in (jobs["chatgpt"], jobs["claude"]):
    queue.finish(jid, "done", "finished")
check("off, frontier rounds done: nothing left for the worker", worker.hold_local(queue.ready()) == [])

dashboard.save_settings({"local_runs_on": True})
ready = worker.hold_local(queue.ready())
check("on again: the local rounds are back", {j["id"] for j in ready} == {jobs["ollama"], jobs["exo"], jobs["auto"]})
check("on again: Queue no longer says they're paused",
      all(queue.get(jobs[e])["detail"] != queue.LOCAL_OFF and queue.get(jobs[e])["status"] == "queued"
          for e in ("ollama", "exo", "auto")))
# A note left from before (say, the switch was turned on by hand in settings.json): the worker drops it too.
queue.wait(jobs["ollama"], queue.LOCAL_OFF)
ready = worker.hold_local(queue.ready())
check("a stale paused note: the worker clears it and still runs the round",
      jobs["ollama"] in {j["id"] for j in ready} and queue.get(jobs["ollama"])["detail"] is None)
check("on again: settings.json keeps no entry for the default", "local_runs_on" not in
      (config.SETTINGS_FILE.read_text() if config.SETTINGS_FILE.exists() else ""))

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
