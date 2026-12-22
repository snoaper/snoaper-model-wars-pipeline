"""Paths and settings for Snoaper Model Wars Pipeline.

Settings people change live in data/settings.json, which the dashboard's Settings panel writes (it never goes to
GitHub). Anything not set there takes the public default below. An MWP_* environment variable overrides both.
Secrets (the upload token, a Hugging Face token) are never in a file: they're in the macOS Keychain (mwp/keychain.py).
"""
import json
import os
import re
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent

# Where the pipeline keeps its own records: the outbox (bundles waiting for upload), logs, the ledger.
DATA = Path(os.environ.get("MWP_DATA", PROJECT / "data")).resolve()
OUTBOX = DATA / "outbox"
WRAPPED_RUNS = DATA / "wrapped-runs"   # private experiments, never in the upload queue
LOGS = DATA / "logs"
LEDGER = DATA / "ledger.jsonl"
CANARY_DIR = DATA / "canary"
SETTINGS_FILE = DATA / "settings.json"

# The public defaults: what someone who has just downloaded the pipeline gets. Uploading is off until they set up
# their own site (docs/UPLOAD.md); the round prompts come from snoaper.uk, so their runs can be compared with ours.
DEFAULT_SETTINGS = {
    "machine": "MAC-01",                    # this machine's name on result cards and in records
    "prompts_from": "https://snoaper.uk/model-wars/catalog.json",
    "publish": "off",                       # off (runs stay on this Mac), cloudflare (your own, set up in
                                            # Settings) or site (your own website's Worker, addresses below)
    "upload_on": False,
    "upload_endpoint": "",                  # e.g. https://example.com/api/model-wars/runs (the site's Worker)
    "upload_catalog": "",                   # the site's live catalog, to check a listed card shows
    "site_page": "",                        # the results page, linked from the dashboard
    "upload_token_sha256": "",              # the fingerprint of the upload token in the Keychain (never the token)
    "upload_token_set_at": "",
    "hf_token_set_at": "",
    "cloudflare_account_id": "",            # publish = cloudflare: the account the results site is on
    "cloudflare_url": "",                   # ...and its workers.dev address                  # when a Hugging Face token was put in the Keychain, if one was
    "codex": "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex",
    "claude_code": "",                      # Claude Code for Claude runs; empty: the newest the Claude app keeps
    "antigravity": "",                      # Antigravity CLI for Google runs; empty: the newest in data/engines
    "claude_signed_in_at": "",              # when Claude was signed in under Sign-ins (the sign-in is in the Keychain)
    "exo_app": "/Applications/EXO.app",
    "ollama_app": "/Applications/Ollama.app",
    "model_folder_limit_gb": 600,
    "daily_at": "06:00",
    "models_off": [],                       # models switched off in the dashboard's Models list: no longer worked on
    "usage_floor_chatgpt": 10,              # a frontier plan's models aren't used once less than this share of any of
    "usage_floor_claude": 10,               # its usage windows is left (percent; 0 uses all of it): its jobs wait
    "usage_floor_google": 10,               # until that window resets
    "accounts": {},                         # more accounts for a plan: {"chatgpt": ["chatgpt-2", ...]} (the first one is
                                            # the plan's own name and is always there)
    "account_labels": {},                   # {"chatgpt-2": "Work"}: names shown in Settings
    "usage_floors": {},                     # {"chatgpt-2": 10}: the floor of each account after the first
    "account_signed_in_at": {},             # {"claude-2": "2026-12-20T15:00:00"}: Claude's second and later sign-ins
    "only_when_quiet": True,                # a round starts only when the Mac has the GPU (and CPU) to itself, so its
                                            # timings are genuine. False: rounds run alongside other work, and their
                                            # record and card say the Mac was busy.
    "local_runs_on": True,                  # local models (Ollama, exo) run on this Mac's GPU. False: only frontier
                                            # models run (they think on their providers' servers, so the Mac stays
                                            # cool); local rounds wait in the queue until it's on again
    "intelligence_wrapper_on": False,       # the intelligence wrapper (a local model reviews its own build in a second
                                            # pass; trials stay on this Mac). Off: no job can use it, and its controls
                                            # are hidden. Switched on in Settings.
}
_LEGACY_UPLOAD = DATA / "upload.json"   # before 19 December 2026 the upload settings lived here


def settings():
    """The settings now: data/settings.json over the public defaults. Read fresh on each call, so a change made in
    the dashboard applies from the next run. A broken file falls back to the defaults rather than stopping runs."""
    s = dict(DEFAULT_SETTINGS)
    saved = None
    try:
        saved = json.loads(SETTINGS_FILE.read_text())
    except FileNotFoundError:
        saved = _from_legacy_upload()
    except ValueError:
        saved = None
    if isinstance(saved, dict):
        s.update({k: v for k, v in saved.items() if k in DEFAULT_SETTINGS})
        if "publish" not in saved and saved.get("upload_endpoint"):
            s["publish"] = "site"   # set up before the Publishing choice existed
    return s


def _from_legacy_upload():
    try:
        old = json.loads(_LEGACY_UPLOAD.read_text())
    except (FileNotFoundError, ValueError):
        return None
    if not old.get("endpoint"):
        return None
    return {"upload_on": True, "upload_endpoint": old["endpoint"], "upload_catalog": old.get("catalog_url") or "",
            "upload_token_sha256": old.get("token_sha256") or "", "upload_token_set_at": old.get("token_made_at") or ""}


def save_settings(changes):
    """Merge changes into data/settings.json (only known keys) and return the new settings."""
    s = settings()
    s.update({k: v for k, v in changes.items() if k in DEFAULT_SETTINGS})
    keep = {k: v for k, v in s.items() if v != DEFAULT_SETTINGS[k] or k in ("upload_on",)}
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SETTINGS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(keep, indent=2) + "\n")
    os.replace(tmp, SETTINGS_FILE)
    return settings()


_S = settings()
MACHINE = os.environ.get("MWP_MACHINE") or _S["machine"]

# Where each run's sandbox lives while it runs. Everything under a run's folder is deleted after the run.
RUN_ROOT = Path(os.path.realpath(os.environ.get("MWP_RUN_ROOT", "/private/tmp/mwp-runs")))

ISOLATION_BLOCK = PROJECT / "isolation-block.txt"
CODEX_MODEL_TEMPLATE = PROJECT / "mwp" / "codex_model_template.json"

# Harness: Codex CLI. By default, the one that ships inside the ChatGPT app.
if os.environ.get("MWP_CODEX_APP"):
    CODEX_BIN = Path(os.environ["MWP_CODEX_APP"]) / "CodexCLI.app" / "Contents" / "MacOS" / "codex"
else:
    CODEX_BIN = Path(os.environ.get("MWP_CODEX") or _S["codex"])
# The folder the sandbox may read Codex from: the ChatGPT app's codex-cli folder, or the folder holding the program.
_codex_real = Path(os.path.realpath(CODEX_BIN))
CODEX_APP = next((p for p in _codex_real.parents if p.name == "codex-cli"), _codex_real.parent)
CODEX_TOOLS_PATH = CODEX_APP / "codex-path" if (CODEX_APP / "codex-path").is_dir() else _codex_real.parent

# Engine: exo.
EXO_APP = Path(os.environ.get("MWP_EXO_APP") or _S["exo_app"])
EXO_BIN = EXO_APP / "Contents" / "Resources" / "exo" / "exo"
EXO_API = os.environ.get("MWP_EXO_API", "http://127.0.0.1:52415")

# Engine: Ollama. The pipeline runs its own Ollama server, separate from the Ollama app's server, so its settings
# are fixed and recorded, nothing else shares it during a run, and its conversation cache is the pipeline's alone.
OLLAMA_APP = Path(os.environ.get("MWP_OLLAMA_APP") or _S["ollama_app"])
OLLAMA_BIN = OLLAMA_APP / "Contents" / "Resources" / "ollama"
OLLAMA_PORT = int(os.environ.get("MWP_OLLAMA_PORT", "11435"))
OLLAMA_API = f"http://127.0.0.1:{OLLAMA_PORT}"
OLLAMA_APP_PORT = 11434  # the Ollama app's own server: never used by the pipeline, and blocked inside the sandbox
# Model files are shared with the Ollama app (read-only use; the pipeline server never prunes them).
OLLAMA_MODELS = Path(os.environ.get("MWP_OLLAMA_MODELS", Path.home() / ".ollama" / "models"))
# Ollama's MLX runner keeps conversation caches on disk. The pipeline's go here and are deleted after every run.
OLLAMA_KV_DIR = DATA / "ollama-kv-cache"
OLLAMA_CONTEXT_LENGTH = int(os.environ.get("MWP_OLLAMA_CONTEXT_LENGTH", "131072"))

# Architectures the installed exo can't run yet. Models built on them go to Ollama instead.
EXO_UNSUPPORTED_ARCHITECTURES = {
    "qwen4_moe": "exo 1.0.71 and mlx-lm don't support Qwen 4 yet (exo issue opened 17 December 2026)",
    "muse_glimmer": "exo 1.0.71's MLX doesn't support Muse Glimmer yet: its runner stops with \"Model type muse_glimmer "
                    "not supported\" (20 December 2026)",
}

# Measured memory use of each model once loaded, so the memory check doesn't rely on its size on disk.
MEMORY_PROFILE = DATA / "memory-profile.json"

# Two frontier models may build a round at the same time when the round allows it (slots.py). The second run is a
# process of its own, in slot 2, with ports of its own.
SLOT = 2 if os.environ.get("MWP_SLOT") == "2" else 1
# How often the worker looks for a second run to start beside the one that's building.
BESIDE_LOOK_S = float(os.environ.get("MWP_BESIDE_LOOK_S", "20"))

# The run talks to the engine only through this local proxy, which records every request.
PROXY_PORT = int(os.environ.get("MWP_PROXY_PORT", "52416")) + (SLOT - 1)

# Local ports a model may use to serve and test its own build inside the sandbox.
DEV_PORTS = [p + (SLOT - 1) for p in (3000, 4173, 5000, 5173, 8000, 8080, 8888)]

# A run starts only if free memory covers the model plus this much working room.
MEMORY_HEADROOM_GB = float(os.environ.get("MWP_MEMORY_HEADROOM_GB", "6"))
# Every run is stopped after RUN_TIME_LIMIT_MIN minutes in all (from 20 December 2026; before that runs had no total
# limit, and one reply ran on for six hours). A job's own --timeout can only make the limit shorter.
# Space the nudges evenly across a quiet spell, then give the last one time to reach the model.
RUN_TIME_LIMIT_MIN = int(os.environ.get("MWP_RUN_TIME_LIMIT_MIN", "180"))
DEFAULT_TIMEOUT_MIN = 0
IDLE_STOP_MIN = float(os.environ.get("MWP_IDLE_STOP_MIN", "20"))
IDLE_NUDGES = 4
FINAL_NUDGE_GRACE_S = 30
EXIT_WAIT_S = 30   # how long Codex gets to close once its turn is over, before what's left of it is stopped

# The machine-quiet check (mwp/quiet.py). A queued job waits until all of these hold.
QUIET = {
    "require_ac_power": True,
    "max_cpu_busy_pct": float(os.environ.get("MWP_QUIET_MAX_CPU", "25")),   # of all cores together
    "max_gpu_busy_pct": float(os.environ.get("MWP_QUIET_MAX_GPU", "15")),
    "max_process_cpu_pct": 80,   # any one other process (100 = one full core)
    "heavy_process_gb": 2.0,     # test browsers, builds or model servers holding this much memory
    "max_gpu_other_pct": 10,     # during a run: the GPU time other processes may take (the run's own is left out)
    "max_thermal_pressure": 1,   # macOS's heat reading: 0 normal, 1 moderate, 2 heavy, 3 trapping, 4 sleeping. Above
                                 # this a round waits for the Mac to cool before it starts
    "stop_thermal_pressure": 3,  # at this (trapping: macOS's own warning) a local run is stopped at once and redone
                                 # once the Mac has cooled. Heavy alone is how this Mac runs a long local round
}
# While a local run builds, the Mac is looked at every RUN_WATCH_S seconds (quiet.RunWatch). If other work disturbed it
# for VOID_AFTER_MIN minutes in all, the run's timings don't stand: it's void, nothing is sent, and it's redone first in
# line without using up an attempt (decided 20 December 2026). After MAX_VOIDS voids in a row it waits in History.
RUN_WATCH_S = int(os.environ.get("MWP_RUN_WATCH_S", "30"))
VOID_AFTER_MIN = float(os.environ.get("MWP_VOID_AFTER_MIN", "2"))
MAX_VOIDS = int(os.environ.get("MWP_MAX_VOIDS", "3"))
# Heat (decided 21 December 2026): after a local run that spent more than HEAT_REST_AFTER_MIN minutes at heavy thermal
# pressure or hotter, or one stopped at macOS's heat warning, local rounds wait until the Mac has been at normal for
# HEAT_REST_MIN minutes in a row (HEAT_REST_MAX_MIN at most). Frontier rounds carry on meanwhile.
HEAT_REST_AFTER_MIN = float(os.environ.get("MWP_HEAT_REST_AFTER_MIN", "60"))
HEAT_REST_MIN = float(os.environ.get("MWP_HEAT_REST_MIN", "15"))
HEAT_REST_MAX_MIN = float(os.environ.get("MWP_HEAT_REST_MAX_MIN", "60"))
# How long the worker keeps waiting for a quiet machine before leaving the rest for the next day, and how often it
# looks again.
WORKER_WAIT_MIN = int(os.environ.get("MWP_WORKER_WAIT_MIN", "180"))
WORKER_RECHECK_S = int(os.environ.get("MWP_WORKER_RECHECK_S", "300"))

SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def ensure_dirs():
    for d in (DATA, OUTBOX, LOGS, CANARY_DIR, RUN_ROOT):
        d.mkdir(parents=True, exist_ok=True)
