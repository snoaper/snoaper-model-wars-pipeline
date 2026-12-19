"""The machine-quiet check: a job only starts when nothing else would skew its timings.

Checked before every queued job (and recorded with the run):
- on mains power, not in Low Power Mode, and not throttled for heat;
- the CPU is mostly idle and no single other process is busy;
- the GPU is mostly idle;
- no heavy work is running: test browsers, builds, other model servers (including a model loaded in the Ollama app).
Memory is checked separately for each job, because it depends on the model.
The pipeline's own processes (this worker, its exo and its Ollama server) are left out.
"""
import os
import re
import statistics
import subprocess
import time

from . import config

# Processes that mean other heavy work is going on, when they hold at least HEAVY_PROCESS_GB between them.
HEAVY_NAMES = [
    "Google Chrome for Testing", "Chromium", "chrome-headless-shell", "firefox", "WebKitWebProcess",
    "esbuild", "node", "bun", "deno", "vite", "webpack",
    "xcodebuild", "swift-frontend", "swift-build", "clang", "ld", "cargo", "rustc", "go", "gradle", "java",
    "ffmpeg", "HandBrake", "Blender", "Unity", "Unreal",
    "llama-server", "LM Studio", "lms", "ollama", "exo", "mlx", "python", "Python",
    "Docker", "com.docker", "qemu", "Virtualization", "UTM",
]


def _sh(args, timeout=30):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def _descendants(pids):
    """These processes and every process started under them."""
    rows = []
    for line in _sh(["ps", "-axo", "pid=,ppid="]).splitlines():
        parts = line.split()
        if len(parts) == 2:
            rows.append((int(parts[0]), int(parts[1])))
    out = set(p for p in pids if p)
    grew = True
    while grew:
        grew = False
        for pid, ppid in rows:
            if ppid in out and pid not in out:
                out.add(pid)
                grew = True
    return out


def own_pids():
    from .engines import exo, ollama
    roots = [os.getpid(), exo._read_pid(), ollama._read_pid()]
    return _descendants(roots)


def _app_name(command):
    """Group helpers under their app: '/Applications/Foo.app/.../Foo Helper (Renderer)' -> 'Foo'."""
    m = re.search(r"/([^/]+)\.app/", command)
    if m:
        return m.group(1)
    base = command.split(" -")[0].rsplit("/", 1)[-1].strip()
    return re.sub(r" Helper.*$", "", base)


def gpu_busy_pct(samples=5, gap_s=0.8):
    values = []
    for i in range(samples):
        m = re.search(r'"Device Utilization %"=(\d+)', _sh(["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"]))
        if m:
            values.append(int(m.group(1)))
        if i < samples - 1:
            time.sleep(gap_s)
    return (statistics.median(values), values) if values else (None, [])


def cpu_busy_pct():
    lines = [l for l in _sh(["top", "-l", "2", "-s", "2", "-n", "0"]).splitlines() if l.startswith("CPU usage")]
    m = re.search(r"([\d.]+)% idle", lines[-1]) if lines else None
    return round(100 - float(m.group(1)), 1) if m else None


def check(t=None):
    """Returns {"quiet": bool, "reasons": [...], "measurements": {...}}."""
    t = t or config.QUIET
    reasons, m = [], {"checked_at": time.strftime("%Y-%m-%dT%H:%M:%S")}

    batt = _sh(["pmset", "-g", "batt"])
    m["power_source"] = "AC" if "AC Power" in batt else "battery" if "Battery Power" in batt else "unknown"
    if t["require_ac_power"] and m["power_source"] == "battery":
        reasons.append("running on battery, which can slow the Mac down")
    lpm = re.search(r"lowpowermode\s+(\d)", _sh(["pmset", "-g"]))
    m["low_power_mode"] = bool(int(lpm.group(1))) if lpm else False
    if m["low_power_mode"]:
        reasons.append("Low Power Mode is on")
    therm = _sh(["pmset", "-g", "therm"])
    lim = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", therm)
    m["cpu_speed_limit_pct"] = int(lim.group(1)) if lim else 100
    if m["cpu_speed_limit_pct"] < 100:
        reasons.append(f"the CPU is throttled for heat ({m['cpu_speed_limit_pct']}% speed)")

    m["cpu_busy_pct"] = cpu_busy_pct()
    if m["cpu_busy_pct"] is not None and m["cpu_busy_pct"] > t["max_cpu_busy_pct"]:
        reasons.append(f"the CPU is {m['cpu_busy_pct']}% busy (limit {t['max_cpu_busy_pct']}%)")
    m["gpu_busy_pct"], m["gpu_samples"] = gpu_busy_pct()
    if m["gpu_busy_pct"] is not None and m["gpu_busy_pct"] > t["max_gpu_busy_pct"]:
        reasons.append(f"the GPU is {m['gpu_busy_pct']}% busy (limit {t['max_gpu_busy_pct']}%)")

    mine = own_pids()
    by_app, busy = {}, []
    for line in _sh(["ps", "-axo", "pid=,%cpu=,rss=,command="]).splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) < 4 or int(parts[0]) in mine:
            continue
        cpu, gb, name = float(parts[1]), int(parts[2]) / 2**20, _app_name(parts[3])
        a = by_app.setdefault(name, {"memory_gb": 0.0, "cpu_pct": 0.0})
        a["memory_gb"] += gb
        a["cpu_pct"] += cpu
        if cpu > t["max_process_cpu_pct"] and name not in ("WindowServer", "kernel_task"):
            busy.append(f"{name} ({cpu:.0f}% CPU)")
    heavy = []
    for name, a in by_app.items():
        if a["memory_gb"] >= t["heavy_process_gb"] and any(
                name == h or name.startswith(h + " ") or name.lower() == h.lower() for h in HEAVY_NAMES):
            heavy.append(f"{name} ({a['memory_gb']:.1f} GB)")
    m["heavy_processes"] = sorted(heavy)
    m["busy_processes"] = sorted(busy)
    if heavy:
        reasons.append("other heavy work is running: " + ", ".join(sorted(heavy)))
    if busy:
        reasons.append("another process is busy: " + ", ".join(sorted(busy)))
    m["thresholds"] = dict(t)
    return {"quiet": not reasons, "reasons": reasons, "measurements": m}
