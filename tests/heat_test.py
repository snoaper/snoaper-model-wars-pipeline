"""The heat check: macOS's thermal pressure reading holds a round on a hot Mac, and heat during a run voids it.

python3 tests/heat_test.py
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMP = tempfile.TemporaryDirectory(prefix="mwp-heat-")
os.environ.update(MWP_DATA=str(Path(TEMP.name) / "data"), MWP_RUN_ROOT=str(Path(TEMP.name) / "runs"))
sys.path.insert(0, str(ROOT))
from mwp import config, queue, quiet, run, worker  # noqa: E402

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {detail}")


# A stand-in Mac: what each command would print
FAKE = {"batt": "Now drawing from 'AC Power'\n", "pmset": " lowpowermode         0\n",
        "therm": "Note: No thermal warning level has been recorded\nNote: No CPU power status has been recorded\n",
        "notify": "com.apple.system.thermalpressurelevel 0\n", "ps": "1 1.0 10000 /usr/libexec/quiet\n"}


def fake_sh(args, timeout=30):
    if args[0].endswith("notifyutil"):
        return FAKE["notify"]
    if args[:3] == ["pmset", "-g", "batt"]:
        return FAKE["batt"]
    if args[:3] == ["pmset", "-g", "therm"]:
        return FAKE["therm"]
    if args[:2] == ["pmset", "-g"]:
        return FAKE["pmset"]
    if args[0] == "ps":
        return FAKE["ps"]
    return ""


real_sh, real_cpu, real_gpu, real_own = quiet._sh, quiet.cpu_busy_pct, quiet.gpu_busy_pct, quiet.own_pids
quiet._sh, quiet.cpu_busy_pct, quiet.gpu_busy_pct, quiet.own_pids = fake_sh, lambda: 3.0, lambda: (2.0, 5), set


def at(level):
    FAKE["notify"] = f"com.apple.system.thermalpressurelevel {level}\n"


# Reading it
at(0)
check("normal reads as 0", quiet.thermal_pressure() == 0 and quiet.thermal_name(0) == "normal")
at(2)
check("heavy reads as 2", quiet.thermal_pressure() == 2 and quiet.thermal_name(2) == "heavy")
FAKE["notify"] = "notifyutil: something went wrong\n"
check("an unreadable answer is None, not a guess", quiet.thermal_pressure() is None)
check("the rule allows moderate, no hotter", config.QUIET["max_thermal_pressure"] == 1)

# Before a round: normal and moderate start; heavy and hotter wait
for level, name in ((0, "normal"), (1, "moderate")):
    at(level)
    q = quiet.check()
    check(f"{name}: the Mac is quiet", q["quiet"] and not q["too_hot"], q["reasons"])
    check(f"{name}: the reading is recorded", q["measurements"]["thermal_pressure"] == level
          and q["measurements"]["thermal_pressure_name"] == name)
for level, name in ((2, "heavy"), (3, "trapping"), (4, "sleeping")):
    at(level)
    q = quiet.check()
    check(f"{name}: the round waits", not q["quiet"] and q["too_hot"]
          and any("too hot" in r and name in r for r in q["reasons"]), q["reasons"])
FAKE["notify"] = ""
q = quiet.check()
check("no reading: the round isn't held for heat", q["quiet"] and not q["too_hot"]
      and q["measurements"]["thermal_pressure"] is None, q)
at(0)
FAKE["therm"] = "CPU_Scheduler_Limit = 100\nCPU_Available_CPUs = 8\nCPU_Speed_Limit = 70\n"
q = quiet.check()
check("an Intel Mac's speed limit still counts as heat", q["too_hot"] and not q["quiet"], q["reasons"])
FAKE["therm"] = "Note: No CPU power status has been recorded\n"

# A hot Mac holds the round even when Settings let rounds share the Mac
hot = {"quiet": False, "too_hot": True, "reasons": ["the Mac is too hot"]}
busy = {"quiet": False, "too_hot": False, "reasons": ["the GPU is 80% busy"]}
calm = {"quiet": True, "too_hot": False, "reasons": []}
check("quiet: no wait", not worker.must_wait(calm, False, False))
check("busy, Settings say wait: waits", worker.must_wait(busy, False, False))
check("busy, Settings let it share: runs", not worker.must_wait(busy, True, False))
check("hot, Settings say wait: waits", worker.must_wait(hot, False, False))
check("hot, Settings let it share: still waits", worker.must_wait(hot, True, False))
check("hot, --skip-quiet by hand: runs", not worker.must_wait(hot, True, True))

# During a run: heavy is how this Mac runs a long round, so it's counted but doesn't disturb the run
at(2)
check("heavy during a run isn't a disturbance", quiet._power_reasons(config.QUIET) == [])
levels = iter([2] * 7)
w = quiet.RunWatch(interval_s=30, own=set, read_ps=lambda: "", read_gpu=dict, read_heat=lambda: next(levels))
w.started_at = 1000
w.look(now=1000)
for i in range(6):
    w._count(w.look(now=1030 + 30 * i))
s = w.summary()
check("three minutes at heavy: the run stands", not s["void"] and s["disturbed_seconds"] == 0, s)
check("its heat is recorded", s["heat"]["minutes_at"] == {"heavy": 3.0} and s["heat"]["heavy_minutes"] == 3.0
      and s["heat"]["stopped"] is None, s["heat"])
check("the rules are in the record", s["rules"]["max_thermal_pressure"] == 1 and s["rules"]["stop_thermal_pressure"] == 3)

# macOS's own warning (trapping or sleeping) stops the run at once
levels = iter([1, 1, 2, 3, 3])
w = quiet.RunWatch(interval_s=30, own=set, read_ps=lambda: "", read_gpu=dict, read_heat=lambda: next(levels))
w.started_at = 1000
quiet.ACTIVE = w
w.look(now=1000)
w._count(w.look(now=1030))
check("moderate and heavy: no stop", quiet.stop_reason() is None and w.heat_stop is None)
w._count(w.look(now=1060))
w._count(w.look(now=1090))
check("trapping: the run is told to stop", quiet.stop_reason() == "too hot" and w.heat_stop["level"] == "trapping")
s = w.summary()
check("a heat stop makes the run void, however short", s["void"] and s["heat"]["stopped"]["after_minutes"] == 1.5, s)
r = quiet.void_reason(s)
check("its reason says macOS warned", r.startswith("void: this Mac reached trapping heat, macOS's own warning, so the "
                                                    "run was stopped after 1.5 minutes"), r)
w.stop()
check("once stopped, no run is watched", quiet.ACTIVE is None and quiet.stop_reason() is None)
mixed = dict(s, heat=None, by=[{"what": "throttled for heat", "seconds": 90}, {"what": "Blender on the CPU", "seconds": 60}])
check("Intel throttling and other work together say both", quiet.void_reason(mixed).startswith(
    "void: heat and other work on this Mac disturbed the run"), quiet.void_reason(mixed))
other = dict(s, heat=None, disturbed_seconds=150, by=[{"what": "Blender on the CPU", "seconds": 150}])
check("other work alone reads as before", quiet.void_reason(other).startswith(
    "void: other work on this Mac disturbed the run for 2.5 minutes"))

# A heat stop is void even with "Only run when this Mac has the GPU to itself" off, and for a pipeline test
config.save_settings({"only_when_quiet": False})
rec = {}
status, detail = run.apply_disturbance(rec, "failed", "stopped at macOS's heat warning", dict(s), "test")
check("heat stop: void whatever the settings", status == "void" and "macOS's own warning" in detail, (status, detail))
status, _ = run.apply_disturbance({}, "complete", None, dict(s, heat={"stopped": None}, void=True), "round")
check("other disturbances still don't void with the setting off", status == "complete")
config.save_settings({"only_when_quiet": True})

# The rest after a hot run
check("no rest due at first", quiet.resting(read_heat=lambda: 2) is None)
check("an hour at heavy: no rest", quiet.note_heat({"heat": {"heavy_minutes": 60, "stopped": None}}, "r1") is None
      and not quiet.REST_FILE.exists())
why = quiet.note_heat({"heat": {"heavy_minutes": 95.5, "stopped": None}}, "r2")
check("over an hour at heavy: a rest", why == "run r2 spent 95.5 minutes at heavy heat" and quiet.REST_FILE.exists(), why)
t0 = __import__("json").loads(quiet.REST_FILE.read_text())["since"]
r = quiet.resting(now=t0 + 60, read_heat=lambda: 1)
check("still moderate: local rounds wait", r and "resting after a hot run" in r and "now moderate" in r, r)
check("normal: the rest's clock starts", quiet.resting(now=t0 + 120, read_heat=lambda: 0) is not None)
check("10 minutes normal: still resting", quiet.resting(now=t0 + 720, read_heat=lambda: 0) is not None)
check("warm again: the clock starts over", quiet.resting(now=t0 + 780, read_heat=lambda: 1) is not None
      and quiet.resting(now=t0 + 840 + 14 * 60, read_heat=lambda: 0) is not None)
check("15 minutes normal in a row: the rest is over", quiet.resting(now=t0 + 840 + 30 * 60, read_heat=lambda: 0) is None
      and not quiet.REST_FILE.exists())
quiet.note_heat({"heat": {"heavy_minutes": 1, "stopped": {"level": "trapping", "at": 0, "after_minutes": 1}}}, "r3")
t0 = __import__("json").loads(quiet.REST_FILE.read_text())["since"]
check("a heat stop earns a rest too", quiet.resting(now=t0 + 10, read_heat=lambda: 2) is not None)
check("the rest never lasts over an hour", quiet.resting(now=t0 + 3601, read_heat=lambda: 2) is None)

# While it rests, local rounds wait and frontier ones go on
PROMPT = Path(TEMP.name) / "round.md"
PROMPT.write_text("---\nid: heat-round\ncategory: games\ntitle: Heat round\n---\nMake a tiny game.\n")
local_job, _ = queue.add("muse:30b", PROMPT, "high", engine="ollama")
cloud_job, _ = queue.add("gpt-6.3-astra", PROMPT, "high", engine="chatgpt")
quiet.note_heat({"heat": {"heavy_minutes": 80, "stopped": None}}, "r4")
real_tp = quiet.thermal_pressure
quiet.thermal_pressure = lambda: 1
jobs, why = worker.hold_for_rest(queue.ready())
check("resting: only the frontier round goes on", [j["id"] for j in jobs] == [cloud_job] and why, (jobs, why))
check("resting: the local round says why", queue.get(local_job)["detail"] == why)
quiet.REST_FILE.unlink()
jobs, why = worker.hold_for_rest(queue.ready())
check("rested: both go on", {j["id"] for j in jobs} == {local_job, cloud_job} and why is None)
quiet.thermal_pressure = real_tp

# This Mac, for real: the reading works here
quiet._sh, quiet.cpu_busy_pct, quiet.gpu_busy_pct, quiet.own_pids = real_sh, real_cpu, real_gpu, real_own
if sys.platform == "darwin":
    lvl = quiet.thermal_pressure()
    check("this Mac reports its thermal pressure", lvl in range(5), lvl)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
