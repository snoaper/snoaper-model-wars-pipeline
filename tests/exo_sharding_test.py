"""Checks exo's placement: Tensor sharding when exo can split a model's tensors, else Pipeline (on one Mac the same
single-device run), with which one was used recorded. Uses stand-in exo answers; no exo needed.
Run: python3 tests/exo_sharding_test.py"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ["MWP_DATA"] = tempfile.mkdtemp(prefix="mwp-exo-test-")
sys.path.insert(0, str(ROOT))
from mwp.engines import exo  # noqa: E402
from mwp.engines.exo import EngineError  # noqa: E402

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok or not detail else f": {detail}"))


def preview(sharding, error=None, meta="MlxRing"):
    shard = {sharding + "ShardMetadata": {"worldSize": 1}}
    return {"sharding": sharding, "instance_meta": meta, "error": error, "memory_delta_by_node": {"n1": 19.5e9},
            "instance": {"MlxRingInstance": {"instanceId": "i1", "shardAssignments": {
                "runnerToShard": {"r1": shard}, "nodeToRunner": {"n1": "r1"}}}}}


NO_TP = "Requested Tensor sharding but this model does not support tensor parallelism: m"
answers = {}
exo.previews = lambda model_id: answers[model_id]
answers["both"] = [preview("Pipeline"), preview("Tensor")]
answers["pipeline-only"] = [preview("Tensor", NO_TP), preview("Pipeline")]
answers["neither"] = [preview("Tensor", NO_TP), preview("Pipeline", "not enough memory")]

check("a model exo can split gets Tensor sharding", exo.placement_preview("both")["sharding"] == "Tensor")
check("one it can't split gets Pipeline sharding", exo.placement_preview("pipeline-only")["sharding"] == "Pipeline")
try:
    exo.placement_preview("neither")
    check("one it can't place at all is refused", False)
except EngineError as e:
    check("one it can't place at all is refused, with both reasons", "tensor parallelism" in str(e) and "memory" in str(e), e)
try:
    exo.placement_preview("pipeline-only", "Tensor")
    check("asking for Tensor by name still means Tensor", False)
except EngineError:
    check("asking for Tensor by name still means Tensor", True)

posted = []
exo.api = lambda method, path, body=None, **k: posted.append((method, path)) or {}
exo.state = lambda what: {"runners": {"r1": {"RunnerReady": {}}}}.get(what)
p = exo.load("pipeline-only")
check("loading it records Pipeline sharding and no tensor parallelism",
      p["sharding_requested"] == "Pipeline" and p["tp_size"] == 1 and p["nodes"] == 1, p)
check("...with a note saying why", p["sharding_note"] == exo.PIPELINE_NOTE)
p = exo.load("both")
check("a model exo can split loads with Tensor sharding and no note",
      p["sharding_requested"] == "Tensor" and p["sharding_note"] is None, p)
check("load made an instance each time", [x for x in posted if x == ("POST", "/instance")] == [("POST", "/instance")] * 2)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
