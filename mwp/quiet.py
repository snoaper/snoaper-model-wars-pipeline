"""The machine-quiet check: a job only starts when nothing else would skew its timings.

Checked before every queued job (and recorded with the run):
- on mains power, not in Low Power Mode, and not too hot (macOS's thermal pressure no higher than moderate);
- the CPU is mostly idle and no single other process is busy;
- the GPU is mostly idle;
- no heavy work is running: test browsers, builds, other model servers (including a model loaded in the Ollama app).
Memory is checked separately for each job, because it depends on the model.
The pipeline's own processes (this worker, its exo and its Ollama server) are left out.
"""
import json
import os
import plistlib
import re
import statistics
import subprocess
import threading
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


# macOS's thermal pressure levels (OSThermalNotification.h), as its notify key reports them on a Mac
THERMAL_NAMES = ["normal", "moderate", "heavy", "trapping", "sleeping"]
HEAT = ("heat", "throttled for heat")   # how heat reasons start, in RunWatch's looks
ACTIVE = None   # the RunWatch of the local run building now, if any: its heat stop ends that run
REST_FILE = config.DATA / "heat-rest.json"   # present: the Mac is resting after a hot run (see resting())


def thermal_pressure():
    """macOS's own heat reading, the one apps are told about: 0 normal, 1 moderate, 2 heavy, 3 trapping, 4 sleeping.
    None if it can't be read. Apple Silicon Macs never report pmset's CPU speed limit, so this is the heat reading
    that works on them (checked on this M5 Max on 21 December 2026)."""
    m = re.search(r"thermalpressurelevel\s+(\d+)", _sh(["/usr/bin/notifyutil", "-g",
                                                         "com.apple.system.thermalpressurelevel"], timeout=5))
    return int(m.group(1)) if m else None


def thermal_name(level):
    return THERMAL_NAMES[level] if level is not None and 0 <= level < len(THERMAL_NAMES) else f"level {level}"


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
    hot = m["cpu_speed_limit_pct"] < 100   # Intel Macs report this; Apple Silicon ones don't
    if hot:
        reasons.append(f"the CPU is throttled for heat ({m['cpu_speed_limit_pct']}% speed)")
    m["thermal_pressure"] = lvl = thermal_pressure()
    m["thermal_pressure_name"] = None if lvl is None else thermal_name(lvl)
    if lvl is not None and lvl > t["max_thermal_pressure"]:
        hot = True
        reasons.append(f"the Mac is too hot ({thermal_name(lvl)} thermal pressure); a round waits until it has cooled "
                       f"to {thermal_name(t['max_thermal_pressure'])}")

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
    return {"quiet": not reasons, "too_hot": hot, "reasons": reasons, "measurements": m}


def gpu_time_by_pid():
    """Each process's GPU time so far, {pid: (nanoseconds, name)}, from the GPU driver's own accounting of its clients."""
    try:
        raw = subprocess.run(["ioreg", "-a", "-r", "-c", "AGXDeviceUserClient", "-l"], capture_output=True,
                             timeout=20).stdout
        items = plistlib.loads(raw) if raw else []
    except Exception:
        return {}
    out = {}
    for it in items if isinstance(items, list) else []:
        m = re.match(r"pid (\d+), (.*)", str(it.get("IOUserClientCreator", "")))
        if not m:
            continue
        ns = sum(int(u.get("accumulatedGPUTime") or 0) for u in it.get("AppUsage") or [] if isinstance(u, dict))
        pid = int(m.group(1))
        out[pid] = (out.get(pid, (0, ""))[0] + ns, m.group(2))
    return out


def _power_reasons(t):
    """Power and heat: the part of the quiet check that holds whatever else is running."""
    out = []
    if t["require_ac_power"] and "Battery Power" in _sh(["pmset", "-g", "batt"]):
        out.append("on battery")
    lpm = re.search(r"lowpowermode\s+(\d)", _sh(["pmset", "-g"]))
    if lpm and int(lpm.group(1)):
        out.append("Low Power Mode")
    lim = re.search(r"CPU_Speed_Limit\s*=\s*(\d+)", _sh(["pmset", "-g", "therm"]))
    if lim and int(lim.group(1)) < 100:
        out.append("throttled for heat")
    return out


def stop_reason():
    """For codex.run: "too hot" once the building local run's watch has seen macOS's heat warning, else None."""
    w = ACTIVE
    return "too hot" if w is not None and w.heat_stop else None


def note_heat(summary, run_id):
    """After a local run: more than HEAT_REST_AFTER_MIN minutes at heavy or hotter, or a stop at macOS's heat warning,
    earns the Mac a rest before the next local round (see resting()). Returns the rest's reason, or None."""
    h = (summary or {}).get("heat") or {}
    if h.get("stopped"):
        why = f"run {run_id} was stopped at {h['stopped']['level']} heat"
    elif (h.get("heavy_minutes") or 0) > config.HEAT_REST_AFTER_MIN:
        why = f"run {run_id} spent {h['heavy_minutes']:g} minutes at heavy heat"
    else:
        return None
    REST_FILE.parent.mkdir(parents=True, exist_ok=True)
    REST_FILE.write_text(json.dumps({"run_id": run_id, "why": why, "since": time.time(), "normal_since": None}) + "\n")
    return why


def resting(now=None, read_heat=None):
    """While the Mac rests after a hot run, the reason local rounds wait; None when no rest is due. The rest ends once
    the Mac has read normal for HEAT_REST_MIN minutes in a row (as seen at each check), or after HEAT_REST_MAX_MIN."""
    try:
        r = json.loads(REST_FILE.read_text())
    except (OSError, ValueError):
        return None
    now = now or time.time()
    level = (read_heat or thermal_pressure)()
    r["normal_since"] = (r.get("normal_since") or now) if level == 0 else None
    if ((r["normal_since"] and now - r["normal_since"] >= config.HEAT_REST_MIN * 60)
            or now - r.get("since", now) >= config.HEAT_REST_MAX_MIN * 60):
        REST_FILE.unlink(missing_ok=True)
        return None
    REST_FILE.write_text(json.dumps(r) + "\n")
    return (f"the Mac is resting after a hot run ({r.get('why')}): local rounds wait until it has read normal for "
            f"{config.HEAT_REST_MIN:g} minutes (now {thermal_name(level)})")


class RunWatch:
    """Watches the Mac while a run builds, so other work can't slow a run unseen. Every interval_s it notes what
    everything other than the run (its sandbox, its engine, this pipeline) is doing, by the quiet check's rules: a
    look counts as disturbed when the Mac is on battery, in Low Power Mode or throttled for heat (Intel); when another
    process is over max_process_cpu_pct, or other processes together are over max_cpu_busy_pct of all cores; when
    other heavy work is running; or when other processes took over max_gpu_other_pct of the GPU since the last look.
    summary() says for how long it was disturbed, by what, and whether that makes the run void.

    Each look also reads macOS's thermal pressure and counts the time at each level. Heavy is how this Mac runs a long
    local round, so it doesn't disturb the run; at stop_thermal_pressure (trapping, macOS's own warning) heat_stop is
    set, stop_reason() then ends the run at once, and it's void and redone once the Mac has cooled."""

    def __init__(self, interval_s=None, t=None, own=None, void_after_min=None, read_gpu=None, read_ps=None,
                 read_power=None, read_heat=None):
        self.interval_s = interval_s or config.RUN_WATCH_S
        self.t = t or config.QUIET
        self.own = own or own_pids
        self.void_after_s = (config.VOID_AFTER_MIN if void_after_min is None else void_after_min) * 60
        self.read_gpu, self.read_ps = read_gpu or gpu_time_by_pid, read_ps or (lambda: _sh(["ps", "-axo",
                                                                                             "pid=,%cpu=,rss=,command="]))
        self.read_power = read_power or (lambda: _power_reasons(self.t))
        self.read_heat = read_heat or thermal_pressure
        self.heat_looks = {}   # thermal pressure level -> looks
        self.heat_stop = None  # {"level", "at"} once macOS's heat warning was seen
        self._heat = None
        self.cores = os.cpu_count() or 1
        self.samples = self.disturbed = 0
        self.counts = {}
        self.started_at = self.ended_at = None
        self._gpu = None
        self._stop = threading.Event()
        self._thread = None

    def look(self, now=None):
        """One look. Returns what disturbed the Mac since the last one (empty when nothing did)."""
        now = now or time.time()
        try:
            self._heat = self.read_heat()
        except Exception:
            self._heat = None
        if (self._heat is not None and self._heat >= self.t.get("stop_thermal_pressure", 3)
                and self.heat_stop is None):
            self.heat_stop = {"level": thermal_name(self._heat), "at": now}
        mine = self.own()
        reasons = list(self.read_power())
        by_app, total = {}, 0.0
        for line in self.read_ps().splitlines():
            parts = line.strip().split(None, 3)
            if len(parts) < 4 or not parts[0].isdigit() or int(parts[0]) in mine:
                continue
            cpu, gb, name = float(parts[1]), int(parts[2]) / 2**20, _app_name(parts[3])
            a = by_app.setdefault(name, {"memory_gb": 0.0, "cpu_pct": 0.0})
            a["memory_gb"] += gb
            a["cpu_pct"] += cpu
            total += cpu
        for name, a in sorted(by_app.items()):
            if a["cpu_pct"] > self.t["max_process_cpu_pct"] and name not in ("WindowServer", "kernel_task"):
                reasons.append(f"{name} on the CPU")
            if a["memory_gb"] >= self.t["heavy_process_gb"] and any(
                    name == h or name.startswith(h + " ") or name.lower() == h.lower() for h in HEAVY_NAMES):
                reasons.append(f"{name} (heavy work)")
        if total / self.cores > self.t["max_cpu_busy_pct"]:
            reasons.append("other work on the CPU")
        gpu = self.read_gpu()
        if self._gpu is not None:
            then, before = self._gpu
            span = max(now - then, 1e-6)
            for pid, (ns, name) in gpu.items():
                if pid in mine:
                    continue
                pct = (ns - before.get(pid, (0, ""))[0]) / (span * 1e9) * 100
                if pct > self.t["max_gpu_other_pct"]:
                    reasons.append(f"{name} on the GPU")
        self._gpu = (now, gpu)
        return reasons

    def _count(self, reasons):
        self.samples += 1
        if self._heat is not None:
            self.heat_looks[self._heat] = self.heat_looks.get(self._heat, 0) + 1
        if reasons:
            self.disturbed += 1
            for r in reasons:
                self.counts[r] = self.counts.get(r, 0) + 1

    def start(self):
        global ACTIVE
        ACTIVE = self
        self.started_at = time.time()
        try:
            self.look()   # the first look only sets the GPU baseline; it's not counted
        except Exception:
            pass

        def loop():
            while not self._stop.wait(self.interval_s):
                try:
                    self._count(self.look())
                except Exception:
                    pass
        self._thread = threading.Thread(target=loop, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        global ACTIVE
        if ACTIVE is self:
            ACTIVE = None
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)
        self.ended_at = time.time()
        return self.summary()

    def summary(self):
        seconds = self.disturbed * self.interval_s
        worst = sorted(self.counts.items(), key=lambda kv: -kv[1])
        stopped = None
        if self.heat_stop:
            stopped = dict(self.heat_stop, after_minutes=round((self.heat_stop["at"] - self.started_at) / 60, 1)
                           if self.started_at else None)
        heat = {"minutes_at": {thermal_name(k): round(n * self.interval_s / 60, 1) for k, n in sorted(self.heat_looks.items())},
                "heavy_minutes": round(sum(n for k, n in self.heat_looks.items() if k >= 2) * self.interval_s / 60, 1),
                "stopped": stopped}
        return {"interval_seconds": self.interval_s, "looks": self.samples, "disturbed_looks": self.disturbed,
                "disturbed_seconds": seconds, "void_after_seconds": self.void_after_s,
                "by": [{"what": what, "seconds": n * self.interval_s} for what, n in worst],
                "void": (self.disturbed > 0 and seconds >= self.void_after_s) or bool(stopped), "heat": heat,
                "rules": {k: self.t.get(k) for k in ("max_process_cpu_pct", "max_cpu_busy_pct", "heavy_process_gb",
                                                     "max_gpu_other_pct", "require_ac_power", "max_thermal_pressure",
                                                     "stop_thermal_pressure")}}


def void_reason(summary):
    """The plain reason a disturbed run is void, for its job and History."""
    stopped = (summary.get("heat") or {}).get("stopped")
    if stopped:
        after = f" after {stopped['after_minutes']:g} minutes" if stopped.get("after_minutes") is not None else ""
        return (f"void: this Mac reached {stopped['level']} heat, macOS's own warning, so the run was stopped{after}; "
                "nothing was sent, and it's redone first in line once the Mac has cooled")
    mins = summary["disturbed_seconds"] / 60
    what = ", ".join(f"{b['what']} for {b['seconds'] / 60:g} min" for b in summary["by"][:3])
    heat = [b for b in summary["by"] if b["what"].startswith(HEAT)]
    cause = ("other work on this Mac disturbed the run" if not heat
             else "this Mac was too hot during the run" if len(heat) == len(summary["by"])
             else "heat and other work on this Mac disturbed the run")
    return (f"void: {cause} for {mins:g} minutes ({what}), so its timings don't stand; nothing was sent, and it's "
            "redone first in line")

