"""Ollama engine control, for models exo can't run.

The pipeline starts its own Ollama server on its own port, separate from the Ollama app's server:
- its settings are fixed and recorded with every run (context length, one request at a time, one model at a time);
- it listens only on 127.0.0.1 and has Ollama's cloud features off, so a model can't web-search through it;
- nothing else uses it during a run;
- its on-disk conversation cache lives in a folder only it uses, which is emptied after every run.
Model files are shared with the Ollama app, and this server never prunes them.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

from .. import config, telemetry
from .base import EngineError

NAME = "ollama"
API = config.OLLAMA_API
PID_FILE = config.DATA / "ollama.pid"
LOG_FILE = config.LOGS / "ollama.log"
# Ollama 0.40 reports reasoning tokens as 0 even when the model reasons; they're counted in the output tokens.
REPORTS_REASONING_TOKENS = False


def settings():
    """The server's environment. Recorded with every run."""
    return {
        "OLLAMA_HOST": f"127.0.0.1:{config.OLLAMA_PORT}",
        "OLLAMA_MODELS": str(config.OLLAMA_MODELS),
        "OLLAMA_KV_CACHE_DIR": str(config.OLLAMA_KV_DIR),
        "OLLAMA_CONTEXT_LENGTH": str(config.OLLAMA_CONTEXT_LENGTH),
        "OLLAMA_NUM_PARALLEL": "1",
        "OLLAMA_MAX_LOADED_MODELS": "1",
        "OLLAMA_KEEP_ALIVE": "-1",   # the pipeline unloads explicitly; a long tool call mustn't unload the model
        "OLLAMA_NO_CLOUD": "1",      # no remote inference, web search or web fetch
        "OLLAMA_NOPRUNE": "1",       # never prune the model files shared with the Ollama app
    }


def api(method, path, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                 headers={"content-type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        raise EngineError(f"ollama {method} {path} -> {e.code}: {e.read()[:500].decode('utf-8', 'replace')}")
    except urllib.error.URLError as e:
        raise EngineError(f"the pipeline's Ollama server is not reachable at {API}: {e.reason}")
    return json.loads(raw) if raw else None


def is_up():
    try:
        api("GET", "/api/version", timeout=3)
        return True
    except (EngineError, OSError):   # OSError: a server still starting (or stopping) that doesn't answer in time
        return False


def _read_pid():
    try:
        return int(PID_FILE.read_text().strip())
    except (FileNotFoundError, ValueError):
        return None


def started_by_mw():
    pid = _read_pid()
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


DEFAULT_CONTEXT = config.OLLAMA_CONTEXT_LENGTH
CONTEXT_FILE = config.DATA / "ollama-context.txt"


def server_context():
    """The context window the pipeline's running server was started with."""
    try:
        return int(CONTEXT_FILE.read_text().strip()) if started_by_mw() else None
    except (FileNotFoundError, ValueError):
        return DEFAULT_CONTEXT if started_by_mw() else None


def use_context(tokens=None, wait_s=30):
    """Run the next job at this context window (the default when None). The pipeline's own server is restarted if
    it's running at another one; the Ollama app's server is never touched."""
    tokens = int(tokens or DEFAULT_CONTEXT)
    config.OLLAMA_CONTEXT_LENGTH = tokens
    running = server_context()
    if running is not None and running != tokens:
        stop()
        t0 = time.time()
        while is_up() and time.time() - t0 < wait_s:
            time.sleep(0.5)
    return tokens


def start(wait_s=60):
    """Start the pipeline's Ollama server in the background, if it isn't already running."""
    if is_up():
        if not started_by_mw():
            raise EngineError(f"something else is already serving on port {config.OLLAMA_PORT}; "
                              "the pipeline needs that port for its own Ollama server")
        return {"started": False, "pid": _read_pid()}
    if not config.OLLAMA_BIN.exists():
        raise EngineError(f"Ollama is not installed at {config.OLLAMA_APP}")
    config.ensure_dirs()
    config.OLLAMA_KV_DIR.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("OLLAMA_")}
    env.update(settings())
    log = open(LOG_FILE, "ab")
    p = subprocess.Popen([str(config.OLLAMA_BIN), "serve"], env=env, stdout=log, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    PID_FILE.write_text(str(p.pid))
    CONTEXT_FILE.write_text(str(config.OLLAMA_CONTEXT_LENGTH))
    t0 = time.time()
    while time.time() - t0 < wait_s:
        if is_up():
            return {"started": True, "pid": p.pid}
        if p.poll() is not None:
            raise EngineError(f"Ollama exited with code {p.returncode}; see {LOG_FILE}")
        time.sleep(0.5)
    raise EngineError("the pipeline's Ollama server did not come up in time")


def stop():
    """Stop the pipeline's Ollama server (never the Ollama app's)."""
    pid = _read_pid()
    if not pid:
        return False
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    PID_FILE.unlink(missing_ok=True)
    return True


def version():
    try:
        return api("GET", "/api/version", timeout=5).get("version")
    except EngineError:
        return None


def loaded():
    return (api("GET", "/api/ps") or {}).get("models") or []


def free_memory_gb():
    return telemetry.available_memory_gb()


def canonical(model_id):
    """Ollama names without a tag mean ':latest'."""
    last = model_id.rsplit("/", 1)[-1]
    return model_id if ":" in last else model_id + ":latest"


def _parameters(text):
    out = {}
    for line in (text or "").splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2:
            k, v = parts[0], parts[1].strip().strip('"')
            try:
                v = float(v) if "." in v else int(v)
            except ValueError:
                pass
            out[k] = v
    return out


def efforts_for(capabilities):
    # Ollama accepts these effort levels for thinking models (its own Codex launcher offers up to xhigh for Qwen 4).
    return ["none", "low", "medium", "high", "xhigh"] if "thinking" in capabilities else ["none"]


def describe(model_id):
    """What the pipeline records about a model, in the same shape for every engine."""
    name = canonical(model_id)
    tags = {m["name"]: m for m in (api("GET", "/api/tags") or {}).get("models") or []}
    t = tags.get(name)
    if not t:
        return {"id": name, "known": False, "downloaded": False}
    s = api("POST", "/api/show", {"model": name})
    details = s.get("details") or {}
    info = s.get("model_info") or {}
    arch = info.get("general.architecture") or details.get("family")
    params = _parameters(s.get("parameters"))
    caps = s.get("capabilities") or []
    repo = name.split(":")[0]
    source = (f"https://{repo}" if repo.startswith("hf.co/") else
              f"https://ollama.com/{repo}" if "/" in repo else f"https://ollama.com/library/{name}")
    return {
        "id": name, "known": True, "downloaded": True,
        "name": name, "base_model": None, "family": details.get("family"), "architecture": arch,
        "parameter_size": details.get("parameter_size"), "quantization": details.get("quantization_level"),
        "format": details.get("format"), "runner": details.get("runner"),
        "storage_gb": round(t["size"] / 1e9, 1), "source": source,
        # The manifest digest pins every weight file of this exact build.
        "weights_fingerprint": t.get("digest"),
        "context_length_native": info.get(f"{arch}.context_length"),
        "context_length": int(params.get("num_ctx") or config.OLLAMA_CONTEXT_LENGTH),
        "sampling": {k: v for k, v in params.items() if k != "num_ctx"},
        "capabilities": caps, "efforts": efforts_for(caps),
    }


def is_downloaded(model_id):
    return describe(model_id).get("downloaded", False)


def download(model_id, on_progress=None):
    """Pull a model into the shared Ollama model store."""
    req = urllib.request.Request(API + "/api/pull", data=json.dumps({"model": model_id, "stream": True}).encode(),
                                 method="POST", headers={"content-type": "application/json"})
    last = None
    with urllib.request.urlopen(req, timeout=6 * 3600) as r:
        for line in r:
            ev = json.loads(line)
            if ev.get("error"):
                raise EngineError(f"pull of {model_id} failed: {ev['error']}")
            status = ev.get("status")
            if on_progress and status != last:
                on_progress({status})
                last = status
    return True


def _profile():
    try:
        return json.loads(config.MEMORY_PROFILE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def _profile_key(model):
    return f"ollama|{model['weights_fingerprint']}|{model['context_length']}"


def memory_needed_gb(model):
    """Memory the model takes once loaded: measured if it has been loaded before, otherwise its size on disk."""
    p = _profile().get(_profile_key(model))
    if p:
        return p["loaded_gb"], f"measured when loaded on {p['measured_at'][:10]}"
    return model["storage_gb"], "size on disk; not measured yet (mw model check --measure)"


def _save_profile(model, loaded_gb):
    p = _profile()
    p[_profile_key(model)] = {"model": model["id"], "loaded_gb": loaded_gb,
                              "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    config.MEMORY_PROFILE.write_text(json.dumps(p, indent=1))


def runner_processes():
    """Model runners started by the pipeline's server (the Ollama app's runners are left out)."""
    pid = _read_pid()
    if not pid:
        return []
    out = []
    p = subprocess.run(["ps", "-axo", "pid=,ppid=,rss=,command="], capture_output=True, text=True)
    for line in p.stdout.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) == 4 and int(parts[1]) == pid and " runner " in f" {parts[3]} ":
            out.append({"pid": int(parts[0]), "memory_gb": round(int(parts[2]) / 2**20, 1)})
    return out


def _kv_files():
    d = config.OLLAMA_KV_DIR
    return [p for p in d.rglob("*") if p.is_file()] if d.exists() else []


def clear_kv_cache(quiet_s=2, timeout_s=60):
    """Empty the pipeline's on-disk conversation cache, once nothing is still writing to it."""
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        files = _kv_files()
        newest = max((f.stat().st_mtime for f in files), default=0)
        if time.time() - newest >= quiet_s:
            break
        time.sleep(0.5)
    files = _kv_files()
    n, size = len(files), sum(f.stat().st_size for f in files)
    d = config.OLLAMA_KV_DIR
    if d.exists():
        for child in d.iterdir():
            shutil.rmtree(child) if child.is_dir() and not child.is_symlink() else child.unlink()
    time.sleep(1)
    left = _kv_files()
    if left:
        raise EngineError(f"Ollama's conversation cache wasn't empty after clearing: {len(left)} files")
    return {"files_deleted": n, "mb_deleted": round(size / 1e6, 1)}


def unload_all(timeout_s=180):
    """Unload every model, wait for its runner to exit, then empty the conversation cache."""
    t0 = time.time()
    for m in loaded():
        api("POST", "/api/generate", {"model": m["name"], "keep_alive": 0}, timeout=120)
    while time.time() - t0 < timeout_s:
        if not loaded() and not runner_processes():
            break
        time.sleep(1)
    else:
        raise EngineError(f"Ollama did not finish unloading: loaded {[m['name'] for m in loaded()]}, "
                          f"runners {runner_processes()}")
    kv = clear_kv_cache()
    return {"seconds": round(time.time() - t0, 2), "kv_cache_cleared": kv, "free_memory_gb_after": free_memory_gb()}


def _log_offset():
    return LOG_FILE.stat().st_size if LOG_FILE.exists() else 0


def load(model_id, model=None, timeout_s=900):
    """Load the model fresh. Returns placement details, the memory it took and the load time."""
    name = canonical(model_id)
    model = model or describe(name)
    offset = _log_offset()
    t0 = time.time()
    api("POST", "/api/generate", {"model": name, "keep_alive": -1}, timeout=timeout_s)
    load_s = round(time.time() - t0, 2)
    m = next((x for x in loaded() if x.get("name") == name), None)
    if not m:
        raise EngineError(f"{name} did not stay loaded")
    gb = round(m["size"] / 1e9, 1)
    _save_profile(model, gb)
    return {
        "nodes": 1, "world_size": 1, "tp_size": 1,
        "sharding_requested": None, "shard_type": None, "instance_meta": None,
        "memory_by_node_gb": {"local": gb},
        "memory_gb": gb, "memory_on_gpu_gb": round(m.get("size_vram", 0) / 1e9, 1),
        "context_length": m.get("context_length"), "runner": m.get("runner"),
        "load_seconds": load_s, "log_offset": offset,
    }


def speculative_stats(since_offset):
    """Speculative decoding as the server logged it since the model was loaded."""
    if not LOG_FILE.exists():
        return None
    with open(LOG_FILE, "rb") as f:
        f.seek(since_offset)
        text = f.read().decode("utf-8", "replace")
    draft = re.findall(r'msg="Draft model architecture" arch=(\S+)', text)
    drafted = accepted = 0
    for d, a in re.findall(r'msg="speculative decode stats".*? drafted=(\d+) accepted=(\d+)', text):
        drafted, accepted = drafted + int(d), accepted + int(a)
    if not draft and not drafted:
        return {"enabled": False}
    return {"enabled": True, "draft_model": draft[-1] if draft else None, "tokens_drafted": drafted,
            "tokens_accepted": accepted, "acceptance": round(accepted / drafted, 3) if drafted else None}


def record(placement, model):
    runner = placement.get("runner") or model.get("runner")
    return {
        "name": "ollama", "version": version(),
        "backend": {"mlx": "MLX", "llama": "llama.cpp", "llamacpp": "llama.cpp", "ollama": "Ollama engine"}.get(runner, runner),
        "nodes": 1, "tp_size": 1, "sharding_requested": None,
        "parallelism_note": "Ollama runs a model on one machine; it has no tensor parallelism across Macs",
        "context_length": placement.get("context_length"),
        "memory_gb": placement.get("memory_gb"), "memory_on_gpu_gb": placement.get("memory_on_gpu_gb"),
        "memory_by_node_gb": placement.get("memory_by_node_gb"),
        "speculative_decoding": speculative_stats(placement.get("log_offset", 0)),
        "server": "the pipeline's own Ollama server, separate from the Ollama app",
        "settings": settings(),
        "conversation_cache": "on disk in a folder only the pipeline's server uses; emptied before and after every run",
    }
