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
from mwp import config, quiet, worker  # noqa: E402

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

# During a run: heavy pressure counts as disturbed, and enough of it voids the run
at(1)
check("moderate during a run is fine", quiet._power_reasons(config.QUIET) == [])
at(2)
check("heavy during a run is disturbed", quiet._power_reasons(config.QUIET) == ["heat (heavy thermal pressure)"])
w = quiet.RunWatch(interval_s=30, own=set, read_ps=lambda: "", read_gpu=dict)
w.look(now=1000)
for i in range(5):
    w._count(w.look(now=1030 + 30 * i))
s = w.summary()
check("five hot looks (2.5 min) make the run void", s["void"] and s["disturbed_seconds"] == 150, s)
check("the rule is in the record", s["rules"]["max_thermal_pressure"] == 1)
r = quiet.void_reason(s)
check("its reason says the Mac was too hot", r.startswith("void: this Mac was too hot during the run for 2.5 minutes "
                                                          "(heat (heavy thermal pressure) for 2.5 min)"), r)
mixed = dict(s, by=[{"what": "heat (heavy thermal pressure)", "seconds": 90}, {"what": "Blender on the CPU", "seconds": 60}])
check("heat and other work together say both", quiet.void_reason(mixed).startswith(
    "void: heat and other work on this Mac disturbed the run"), quiet.void_reason(mixed))
other = dict(s, by=[{"what": "Blender on the CPU", "seconds": 150}])
check("other work alone reads as before", quiet.void_reason(other).startswith(
    "void: other work on this Mac disturbed the run for 2.5 minutes"))

# This Mac, for real: the reading works here
quiet._sh, quiet.cpu_busy_pct, quiet.gpu_busy_pct, quiet.own_pids = real_sh, real_cpu, real_gpu, real_own
if sys.platform == "darwin":
    lvl = quiet.thermal_pressure()
    check("this Mac reports its thermal pressure", lvl in range(5), lvl)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
