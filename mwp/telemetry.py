"""Facts about the build machine and its state when a run starts."""
import json
import platform
import subprocess


def _sh(args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=60).stdout.strip()
    except Exception:
        return ""


def machine():
    hw = {}
    try:
        hw = json.loads(_sh(["system_profiler", "-json", "SPHardwareDataType"]))["SPHardwareDataType"][0]
    except Exception:
        pass
    gpu_cores = None
    try:
        for d in json.loads(_sh(["system_profiler", "-json", "SPDisplaysDataType"]))["SPDisplaysDataType"]:
            if d.get("sppci_cores"):
                gpu_cores = int(d["sppci_cores"])
    except Exception:
        pass
    mem_bytes = int(_sh(["sysctl", "-n", "hw.memsize"]) or 0)
    chip = hw.get("chip_type") or _sh(["sysctl", "-n", "machdep.cpu.brand_string"])
    mem_gb = round(mem_bytes / 2**30)
    model_name = hw.get("machine_name") or "Mac"
    return {
        "label": f"{model_name} ({chip.replace('Apple ', '')}, {mem_gb} GB)",
        "model_name": model_name,
        "model_identifier": hw.get("machine_model") or _sh(["sysctl", "-n", "hw.model"]),
        "chip": chip,
        "cpu_cores": int(_sh(["sysctl", "-n", "hw.ncpu"]) or 0),
        "cpu_cores_detail": hw.get("number_processors"),
        "gpu_cores": gpu_cores,
        "memory_gb": mem_gb,
        "macos_version": platform.mac_ver()[0],
        "macos_build": _sh(["sw_vers", "-buildVersion"]),
    }


def busiest_processes(n=8):
    """The processes using the most memory at the start of the run (name and size only)."""
    out = []
    for line in _sh(["ps", "-axo", "rss=,comm="]).splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            out.append((int(parts[0]), parts[1].rsplit("/", 1)[-1]))
    merged = {}
    for rss, name in out:
        merged[name] = merged.get(name, 0) + rss
    top = sorted(merged.items(), key=lambda kv: -kv[1])[:n]
    return [{"process": name, "memory_gb": round(rss / 2**20, 1)} for name, rss in top]


def load_average():
    try:
        return [round(x, 2) for x in __import__("os").getloadavg()]
    except OSError:
        return None


def available_memory_gb():
    """Memory that can be used without swapping: free, inactive and speculative pages (what exo also reports)."""
    out = _sh(["vm_stat"]) or ""
    import re
    m = re.search(r"page size of (\d+)", out)
    if not m:
        return 0.0
    page = int(m.group(1))

    def pages(label):
        x = re.search(label + r":\s+(\d+)", out)
        return int(x.group(1)) if x else 0
    return round((pages("Pages free") + pages("Pages inactive") + pages("Pages speculative")) * page / 1e9, 1)
