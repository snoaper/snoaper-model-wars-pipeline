"""exo engine control: start it, download models, load a model fresh for each run, unload it afterwards."""
import hashlib
import json
import os
import plistlib
import signal
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from pathlib import Path

from .. import config
from .base import EngineError

NAME = "exo"
API = config.EXO_API
PID_FILE = config.DATA / "exo.pid"
REPORTS_REASONING_TOKENS = True


def api(method, path, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(config.EXO_API + path, data=data, method=method,
                                 headers={"content-type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raise EngineError(f"exo {method} {path} -> {e.code}: {e.read()[:500].decode('utf-8', 'replace')}")
    except urllib.error.URLError as e:
        raise EngineError(f"exo is not reachable at {config.EXO_API}: {e.reason}")
    return json.loads(raw, strict=False) if raw else None


def is_up():
    try:
        api("GET", "/node_id", timeout=3)
        return True
    except EngineError:
        return False


def start(wait_s=90):
    """Start the headless exo server in the background, if it isn't already running."""
    if is_up():
        return {"started": False, "pid": _read_pid()}
    if not config.EXO_BIN.exists():
        raise EngineError(f"exo is not installed at {config.EXO_APP}")
    config.ensure_dirs()
    log = open(config.LOGS / "exo.log", "ab")
    env = dict(os.environ)
    from .. import keychain
    hf = keychain.hf_token()   # set in Settings, for models that need a Hugging Face account to download
    if hf:
        env["HF_TOKEN"] = hf
    p = subprocess.Popen([str(config.EXO_BIN)], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True, env=env)
    PID_FILE.write_text(str(p.pid))
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if is_up():
            _wait_for_download_index()
            return {"started": True, "pid": p.pid}
        if p.poll() is not None:
            raise EngineError(f"exo exited with code {p.returncode}; see {config.LOGS / 'exo.log'}")
        time.sleep(1)
    raise EngineError("exo did not come up in time")


def _wait_for_download_index(timeout_s=60, settle_s=3):
    """exo fills in its list of models already on disk over the first few seconds after it starts (0, 36, 82, 120
    entries…). Until it's complete a downloaded model can look missing, so wait until the list stops growing."""
    t0 = time.time()
    last, since = -1, time.time()
    while time.time() - t0 < timeout_s:
        try:
            n = sum(len(v) for v in (state("downloads") or {}).values())
        except EngineError:
            n = -1
        if n != last:
            last, since = n, time.time()
        elif n > 0 and time.time() - since >= settle_s:
            return round(time.time() - t0, 1)
        time.sleep(1)
    return None


def stop():
    """Stop exo, but only if this pipeline started it."""
    pid = _read_pid()
    if not pid:
        return False
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    PID_FILE.unlink(missing_ok=True)
    return True


def _read_pid():
    try:
        return int(PID_FILE.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def version():
    try:
        with open(config.EXO_APP / "Contents" / "Info.plist", "rb") as f:
            info = plistlib.load(f)
        return info.get("CFBundleShortVersionString")
    except FileNotFoundError:
        return None


def state(path=""):
    return api("GET", "/state" + (f"/{path}" if path else ""))


def nodes():
    """The machines in the exo cluster, with memory and Thunderbolt/RDMA details."""
    s = state()
    out = []
    for node_id, mem in (s.get("nodeMemory") or {}).items():
        out.append({
            "node_id": node_id,
            "ram_total_gb": round(mem["ramTotal"]["inBytes"] / 1e9, 1),
            "ram_available_gb": round(mem["ramAvailable"]["inBytes"] / 1e9, 1),
            "rdma_enabled": ((s.get("nodeRdmaCtl") or {}).get(node_id) or {}).get("enabled"),
            "thunderbolt": [i.get("linkSpeed") for i in ((s.get("nodeThunderbolt") or {}).get(node_id) or {}).get("interfaces", [])],
            "identity": (s.get("nodeIdentities") or {}).get(node_id),
        })
    return out


def free_memory_gb():
    ns = nodes()
    return min(n["ram_available_gb"] for n in ns) if ns else 0.0


def model_card(model_id):
    for m in api("GET", "/models")["data"]:
        if m["id"] == model_id:
            return m
    return None


def add_model(model_id):
    return api("POST", "/models/add", {"model_id": model_id}, timeout=120)


def _download_entries(model_id):
    out = []
    for node_id, lst in (state("downloads") or {}).items():
        for e in lst:
            (kind, v), = e.items()
            shard = list(v["shardMetadata"].values())[0]
            if shard["modelCard"]["modelId"] == model_id:
                out.append((node_id, kind, v))
    return out


def is_downloaded(model_id):
    entries = _download_entries(model_id)
    return bool(entries) and all(kind == "DownloadCompleted" for _, kind, _ in entries)


def download(model_id, on_progress=None, timeout_s=6 * 3600):
    """Download a model's weights to every node, using a whole-model placement."""
    if is_downloaded(model_id):
        return True
    if not model_card(model_id):
        add_model(model_id)
    preview = placement_preview(model_id)
    inst = list(preview["instance"].values())[0]
    for runner_id, shard in inst["shardAssignments"]["runnerToShard"].items():
        node_id = next(n for n, r in inst["shardAssignments"]["nodeToRunner"].items() if r == runner_id)
        api("POST", "/download/start", {"targetNodeId": node_id, "shardMetadata": shard})
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        entries = _download_entries(model_id)
        kinds = {k for _, k, _ in entries}
        if entries and kinds == {"DownloadCompleted"}:
            return True
        if "DownloadFailed" in kinds:
            raise EngineError(f"download of {model_id} failed")
        if on_progress:
            on_progress(kinds)
        time.sleep(10)
    raise EngineError(f"download of {model_id} timed out")


def previews(model_id):
    d = api("GET", "/instance/previews?" + urllib.parse.urlencode({"model_id": model_id}), timeout=120)
    return d.get("previews", d) if isinstance(d, dict) else d


def _pick_preview(model_id, sharding, ps=None):
    ps = previews(model_id) if ps is None else ps
    for meta in ("MlxRing", "MlxJaccl"):
        for p in ps:
            if p["sharding"] == sharding and p["instance_meta"] == meta and not p["error"]:
                return p
    errors = sorted({p["error"] for p in ps if p["error"]})
    raise EngineError(f"exo can't place {model_id} with {sharding} sharding: {'; '.join(errors)}")


# Tensor sharding first: with two Macs it splits each layer across both (tensor parallel), and runs started now are
# placed the way they will be then. A model whose tensors exo can't split (it says "this model does not support tensor
# parallelism") is placed with Pipeline sharding instead: on one Mac that's the same single-device run, and with two it
# puts some layers on each. Each run records which it got (sharding_requested, tp_size).
SHARDINGS = ("Tensor", "Pipeline")
PIPELINE_NOTE = ("exo can't split this model's tensors, so it's placed with pipeline sharding: on one Mac that's the "
                 "same single-device run, and across Macs it would put some layers on each rather than share every layer")


def placement_preview(model_id, sharding=None):
    """The placement exo offers: the sharding asked for, or else the first of SHARDINGS that exo can place."""
    ps = previews(model_id)
    if sharding:
        return _pick_preview(model_id, sharding, ps)
    errors = []
    for s in SHARDINGS:
        try:
            return _pick_preview(model_id, s, ps)
        except EngineError as e:
            errors.append(str(e))
    raise EngineError("; ".join(errors))


def supports_tensor(model_id):
    try:
        _pick_preview(model_id, "Tensor")
        return True, None
    except EngineError as e:
        return False, str(e)


def model_processes(min_gb=1.5):
    """exo processes holding a model in memory. exo 1.0.71's runner states can't be trusted (a stopped runner can
    stay listed as "ShuttingDown" or even "Ready"), so the pipeline checks the processes themselves."""
    out = []
    p = subprocess.run(["ps", "-axo", "pid=,rss=,command="], capture_output=True, text=True)
    for line in p.stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3 and parts[2].startswith(str(config.EXO_BIN)):
            gb = int(parts[1]) / 2**20
            if gb >= min_gb:
                out.append({"pid": int(parts[0]), "memory_gb": round(gb, 1)})
    return out


def unload_all(timeout_s=180):
    """Remove every loaded model and wait until its process has exited, so no cache from an earlier run survives."""
    for iid in list((state("instances") or {}).keys()):
        api("DELETE", f"/instance/{iid}")
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        if not state("instances") and not model_processes():
            return {"seconds": round(time.time() - t0, 2), "free_memory_gb_after": free_memory_gb()}
        time.sleep(1)
    raise EngineError(f"exo did not finish unloading: instances {list((state('instances') or {}).keys())}, "
                      f"model processes {model_processes()}")


def load(model_id, model=None, sharding=None, timeout_s=900):
    """Load the model fresh, with a new instance. Returns placement details and the load time. With no sharding
    given: Tensor, or Pipeline for a model whose tensors exo can't split (placement_preview)."""
    preview = placement_preview(model_id, sharding)
    sharding = preview["sharding"]
    inst_kind, inst = list(preview["instance"].items())[0]
    t0 = time.time()
    api("POST", "/instance", {"instance": preview["instance"]})
    runner_ids = list(inst["shardAssignments"]["runnerToShard"].keys())
    while time.time() - t0 < timeout_s:
        runners = state("runners") or {}
        kinds = [list((runners.get(r) or {"Pending": {}}).keys())[0] for r in runner_ids]
        if all(k == "RunnerReady" for k in kinds):
            break
        if any("Fail" in k for k in kinds):
            raise EngineError(f"exo runner failed while loading {model_id}: {kinds}")
        time.sleep(1)
    else:
        raise EngineError(f"{model_id} did not load within {timeout_s}s")
    shards = list(inst["shardAssignments"]["runnerToShard"].values())
    world_size = list(shards[0].values())[0]["worldSize"] if shards else 1
    return {
        "instance_id": inst["instanceId"],
        "instance_kind": inst_kind,
        "sharding_requested": sharding,
        "shard_type": list(shards[0].keys())[0] if shards else None,
        "instance_meta": preview["instance_meta"],
        "nodes": len(inst["shardAssignments"]["nodeToRunner"]),
        "world_size": world_size,
        "tp_size": world_size if sharding == "Tensor" else 1,
        "sharding_note": None if sharding == "Tensor" else PIPELINE_NOTE,
        "memory_by_node_gb": {k: round(v / 1e9, 1) for k, v in (preview["memory_delta_by_node"] or {}).items()},
        "load_seconds": round(time.time() - t0, 2),
    }


def _weights_fingerprint(model_id):
    d = Path.home() / ".exo" / "models" / model_id.replace("/", "--")
    h = hashlib.sha256()
    found = False
    for name in ("config.json", "model.safetensors.index.json"):
        p = d / name
        if p.exists():
            h.update(p.read_bytes())
            found = True
    return h.hexdigest() if found else None


def describe(model_id):
    """What the pipeline records about a model, in the same shape for every engine."""
    card = model_card(model_id)
    if not card:
        return {"id": model_id, "known": False, "downloaded": False}
    caps = card.get("capabilities") or []
    return {
        "id": model_id, "known": True, "downloaded": is_downloaded(model_id),
        "name": card.get("name") or model_id, "base_model": card.get("base_model"), "family": card.get("family"),
        "architecture": None, "quantization": card.get("quantization"), "format": "MLX safetensors",
        "storage_gb": round(card["storage_size_megabytes"] / 1000, 1),
        "source": f"https://huggingface.co/{card.get('hugging_face_id') or model_id}",
        "weights_fingerprint": _weights_fingerprint(model_id),
        "context_length": card.get("context_length") or 131072,
        "capabilities": caps,
        "efforts": ["none", "low", "medium", "high"] if "thinking_toggle" in caps else ["low", "medium", "high"],
    }


def memory_needed_gb(model):
    return model["storage_gb"], "size on disk (MLX weights load whole)"


def record(placement, model):
    ns = nodes()
    return {"name": "exo", "version": version(), "backend": "MLX", "nodes": placement["nodes"],
            "tp_size": placement["tp_size"], "sharding_requested": placement["sharding_requested"],
            "shard_type": placement["shard_type"], "instance_meta": placement["instance_meta"],
            "rdma_enabled": all(n.get("rdma_enabled") for n in ns) if ns else None,
            "memory_by_node_gb": placement["memory_by_node_gb"]}
