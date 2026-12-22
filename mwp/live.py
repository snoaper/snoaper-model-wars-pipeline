"""The run in progress, as the dashboard shows it: data/live.json, rewritten every two seconds.

It holds the job, the model and engine, the step the run is on, and live measurements: tokens read and written,
generation speed (now, lowest, highest), the API-equivalent cost so far, memory (model and context), and GPU and
CPU use with their peaks. Nothing here may break a run: every failure is swallowed, and the dashboard shows less.
"""
import json
import os
import re
import subprocess
import threading
import time

from . import config

PATH = config.DATA / "live.json"
SECOND = config.DATA / "live-2.json"   # the run beside it, when a round allows two frontier models at once (slots.py)
MINE = PATH if config.SLOT == 1 else SECOND
# Setup (the run folder, a clean engine) takes about a second and counts as part of loading the model (decided
# 19 December), so the strip has 7 steps. The wipe is last: a run is listed, then deleted (decided 21 December).
# A step a run doesn't take (a run that isn't sent) is in "marks": {step: [class, label]}.
STEPS = ["loaded", "sandbox", "building", "checks", "upload", "listed", "wipe"]
EVERY_S = 2.0

_state = {}
_lock = threading.Lock()
_sampler = None


def _write():
    try:
        MINE.parent.mkdir(parents=True, exist_ok=True)
        tmp = MINE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_state, default=str))
        os.replace(tmp, MINE)
    except Exception:
        pass


def begin(**info):
    """A new run: forget the last one."""
    global _state
    try:
        stop_watching()
        with _lock:
            _state = {"started_at": time.time(), "step": "loaded", "steps": STEPS, "peaks": {}, **info}
            _state["updated_at"] = time.time()
            _write()
    except Exception:
        pass


def update(**fields):
    try:
        with _lock:
            if not _state:
                return
            _state.update(fields)
            _state["updated_at"] = time.time()
            _write()
    except Exception:
        pass


def step(name, **fields):
    update(step=name, **fields)


def activity(seen, source, attempts, sent, next_at, interval):
    """The sampler publishes the same progress clock and reminder state as the running watchdog."""
    with _lock:
        if _state.get("step") == "building":
            _state["last_activity"] = seen
            _state["nudges"] = {"attempts": attempts, "sent": sent, "limit": config.IDLE_NUDGES,
                                "source": source, "next_at": next_at, "interval_seconds": interval}


def end(outcome, detail=None, job_id=None):
    """The run is over: keep its last numbers for the dashboard, with how it ended. With job_id, only if the live
    file is that job's (a job stopped before its run began leaves the last run's record alone)."""
    try:
        stop_watching()
        if not _state or (job_id is not None and _state.get("job_id") != job_id) or _state.get("step") == "done":
            return
        update(step="done", reached=_state.get("step"), outcome=outcome, outcome_detail=detail, ended_at=time.time())
        with _lock:
            snapshot = dict(_state)
        keep_figures(snapshot)
    except Exception:
        pass


def figures(s):
    """A run's final figures, the Arena's six boxes, for the History: what the live record measured."""
    if not s or not s.get("run_id") or not s.get("building_started"):
        return None
    mem, peaks, sp = s.get("memory") or {}, s.get("peaks") or {}, s.get("speed") or {}
    peak, model_gb = peaks.get("memory_gb"), mem.get("model_gb")
    elapsed = s.get("elapsed_seconds")
    if elapsed is None and s.get("ended_at"):
        elapsed = round(s["ended_at"] - s["building_started"], 1)
    return {"elapsed_seconds": elapsed, "tokens": s.get("tokens"),
            "speed": {"lowest": sp.get("lowest"), "highest": sp.get("highest")},
            "cost_usd": s.get("cost_usd"),
            "memory": {"peak_gb": peak, "model_gb": model_gb,
                       "context_gb": round(max(peak - model_gb, 0), 1) if peak is not None and model_gb is not None else None},
            "gpu_peak_pct": peaks.get("gpu_pct"), "cpu_peak_pct": peaks.get("cpu_pct")}


def keep_figures(s, source="live record"):
    """Write the run's final figures to the ledger, since its own files are deleted once the site has them."""
    try:
        f = figures(s)
        if f:
            with open(config.LEDGER, "a") as fh:
                fh.write(json.dumps({"event": "figures", "run_id": s["run_id"], "job_id": s.get("job_id"),
                                     "source": source, **f}, default=str) + "\n")
    except Exception:
        pass


def mark_ended(outcome, detail=None):
    """End the live records from another process, when the runs' own processes are gone (the dashboard's emergency
    stop). Does nothing for a record that has already ended."""
    for path in (PATH, SECOND):
        try:
            s = read(path)
            if not s or s.get("step") == "done":
                continue
            s.update(step="done", reached=s.get("step"), outcome=outcome, outcome_detail=detail, ended_at=time.time(),
                     updated_at=time.time())
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(s, default=str))
            os.replace(tmp, path)
        except Exception:
            pass


def read(path=None):
    try:
        return json.loads((path or PATH).read_text())
    except Exception:
        return None


# ---------- measurements ----------

def gpu_pct():
    try:
        out = subprocess.run(["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"], capture_output=True,
                             text=True, timeout=5).stdout
        m = re.search(r'"Device Utilization %"=(\d+)', out)
        return int(m.group(1)) if m else None
    except Exception:
        return None


def cpu_pct():
    """All processes' CPU use, as a share of every core."""
    try:
        out = subprocess.run(["ps", "-A", "-o", "%cpu="], capture_output=True, text=True, timeout=5).stdout
        total = sum(float(x) for x in out.split() if x.replace(".", "", 1).isdigit())
        return round(min(total / (os.cpu_count() or 1), 100))
    except Exception:
        return None


def engine_memory_gb(engine_name):
    """Memory the engine holds for the loaded model, weights and context together."""
    if engine_name not in ("exo", "ollama"):
        return None   # a frontier model: its memory is on the provider's servers
    try:
        if engine_name == "ollama":
            from .engines import ollama
            return round(sum(m.get("size") or 0 for m in ollama.loaded()) / 1e9, 1) or None
        from .engines import exo
        # The process's physical footprint: MLX keeps weights and context in GPU memory, which the resident size
        # (ps rss) doesn't count.
        return round(sum(footprint_bytes(p["pid"]) for p in exo.model_processes()) / 1e9, 1) or None
    except Exception:
        return None


def footprint_bytes(pid):
    p = subprocess.run(["/usr/bin/footprint", "-p", str(pid), "-f", "bytes"], capture_output=True, text=True, timeout=10)
    m = re.search(r"Footprint:\s*(\d+)\s*B", p.stdout)
    return int(m.group(1)) if m else 0


class _Sampler(threading.Thread):
    def __init__(self, proxy, engine_name, weights_gb, cost_fn):
        super().__init__(daemon=True)
        self.proxy, self.engine_name, self.weights_gb, self.cost_fn = proxy, engine_name, weights_gb, cost_fn
        self.baseline_gb = None
        self.stopping = threading.Event()

    def run(self):
        n = 0
        while not self.stopping.is_set():
            try:
                self.sample(n)
            except Exception:
                pass
            n += 1
            self.stopping.wait(EVERY_S)

    def sample(self, n):
        lv = self.proxy.live()
        fields = {"tokens": {"input": lv["input"], "output": lv["output"], "total": lv["total"]},
                  "speed": {"now": lv["speed_now"], "lowest": lv["speed_lowest"], "highest": lv["speed_highest"]},
                  "streaming": lv["streaming"], "requests": lv["requests"]}
        if lv.get("agents"):   # a team round: how many helpers it has started, and how many are working now
            fields["agents"] = dict(_state.get("agents") or {}, **lv["agents"])
        if n % 5 == 0 and self.cost_fn:
            try:
                fields["cost_usd"] = self.cost_fn({"input_tokens": lv["input"], "cached_input_tokens": lv["cached_input"],
                                                   "output_tokens": lv["output"]}).get("api_equivalent_usd")
            except Exception:
                pass
        if n % 2 == 0:
            total = engine_memory_gb(self.engine_name)
            if total:
                # The model's share: its weights on disk, or what the engine held when the build began if that's
                # less (a download can carry parts that aren't loaded, such as a draft model or vision weights).
                # Anything above that is the context: the KV cache and working buffers.
                if self.baseline_gb is None:
                    self.baseline_gb = total
                model_gb = min(self.weights_gb or total, self.baseline_gb, total)
                fields["memory"] = {"total_gb": total, "model_gb": round(model_gb, 1),
                                    "context_gb": round(max(total - model_gb, 0), 1)}
        g, c = gpu_pct(), cpu_pct()
        fields["gpu_pct"], fields["cpu_pct"] = g, c
        with _lock:
            peaks = _state.setdefault("peaks", {})
            for key, v in (("gpu_pct", g), ("cpu_pct", c), ("memory_gb", (fields.get("memory") or {}).get("total_gb"))):
                if v is not None and v > (peaks.get(key) or 0):
                    peaks[key] = v
        update(**fields)


def watch(proxy, engine_name, weights_gb, cost_fn):
    """Measure the run every two seconds until stop_watching()."""
    global _sampler
    try:
        stop_watching()
        _sampler = _Sampler(proxy, engine_name, weights_gb, cost_fn)
        _sampler.start()
    except Exception:
        pass


def stop_watching():
    global _sampler
    s, _sampler = _sampler, None
    if s:
        s.stopping.set()
        s.join(timeout=10)
