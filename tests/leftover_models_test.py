"""Checks that no model stays loaded between runs: a run whose checks fail keeps its sandbox for inspection but still
unloads its model, and a worker that finds no job fits in memory first unloads any model left in its own engines
(never your own Ollama app's). No engine is started.  Run: python3 tests/leftover_models_test.py"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-leftover-test-"))
os.environ["MWP_DATA"] = str(TMP / "data")
sys.path.insert(0, str(ROOT))
from mwp import config, worker  # noqa: E402

config.ensure_dirs()
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok or not detail else f": {detail}"))


class Fake:
    def __init__(self, up=True, ours=True, models=(), instances=None, procs=()):
        self.up, self.ours, self.models, self.instances, self.procs, self.unloads = up, ours, list(models), instances, list(procs), 0

    def is_up(self): return self.up
    def started_by_mw(self): return self.ours
    def loaded(self): return self.models
    def state(self, what): return self.instances if what == "instances" else None
    def model_processes(self): return self.procs

    def unload_all(self):
        self.unloads += 1
        self.models, self.instances, self.procs = [], None, []


real = worker.ENGINES
exo, oll = Fake(instances={"35b0": {}}, procs=[{"pid": 1, "memory_gb": 15.9}]), Fake(models=[])
worker.ENGINES = {"exo": exo, "ollama": oll}
said = []
check("a model left loaded in exo is unloaded", worker.free_leftovers(said.append) == ["exo"] and exo.unloads == 1)
check("...and an engine with nothing loaded is left alone", oll.unloads == 0)
check("nothing left: nothing to do", worker.free_leftovers(said.append) == [] and exo.unloads == 1)
exo2 = Fake(instances={}, procs=[{"pid": 2, "memory_gb": 16.0}])   # exo's runner list can be wrong: its process counts
worker.ENGINES = {"exo": exo2, "ollama": Fake(up=False)}
check("an exo runner still holding memory counts, even with no instance listed", worker.free_leftovers(said.append) == ["exo"])
mine = Fake(ours=False, models=[{"name": "llama"}])
worker.ENGINES = {"ollama": mine}
check("your own Ollama app's models are never touched", worker.free_leftovers(said.append) == [] and mine.unloads == 0)
ours = Fake(models=[{"name": "muse-glimmer-1.5:30b-nvfp4"}])
worker.ENGINES = {"ollama": ours}
check("the pipeline's own Ollama is cleared too", worker.free_leftovers(said.append) == ["ollama"] and ours.unloads == 1)


class Broken(Fake):
    def unload_all(self): raise RuntimeError("exo did not finish unloading")


worker.ENGINES = {"exo": Broken(instances={"x": {}})}
said.clear()
check("an unload that fails is said, and doesn't stop the worker",
      worker.free_leftovers(said.append) == [] and "couldn't unload exo" in said[0], said)
worker.ENGINES = real

# the worker uses it before waiting for memory
src = (ROOT / "mwp" / "worker.py").read_text()
wait = src.index('summary["stopped_because"] = "not enough free memory for any queued job"')
check("the worker clears leftovers before it waits for memory", 0 < wait - src.rindex("free_leftovers(log)", 0, wait) < 400)

# a run whose checks fail keeps its sandbox but unloads its model
body = (ROOT / "mwp" / "run.py").read_text()
i = body.index('"validation failed; the sandbox is kept for inspection"')
check("a run that keeps its sandbox still unloads its model", "eng.unload_all()" in body[i:i + 600]
      and 'record["purge"]["model_unloaded"]' in body[i:i + 800])

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
