"""The dashboard: a live web page for the pipeline, served only on this Mac (127.0.0.1).

  GET  /                        the page (mwp/web/index.html)
  GET  /api/state               everything the page shows, as JSON
  POST /api/jobs/<id>/move      {"where": "top" | "up" | "down" | "bottom"}
  POST /api/jobs/<id>/context   {"tokens": 65536}                  (Ollama jobs only)
  POST /api/jobs/<id>/wrapper   {"enabled": true | false}          (one waiting local round)
  POST /api/jobs/<id>/wrapped-copy         queue a completed round again with the intelligence wrapper
  POST /api/jobs/<id>/remove-wrapped-copy  remove just that copy while it is still waiting
  POST /api/jobs/<id>/reveal-wrapped       select the local trial's source.zip in Finder
  POST /api/jobs/<id>/retry     put a finished job back at the top of the queue
  POST /api/models/delete       {"engine": "ollama" | "exo", "id": "..."}
  POST /api/worker/start        the Start button: run the queue now (mw worker), the next job first
  POST /api/worker/stop-after   {"on": true | false}: finish the running job, then stop
  POST /api/worker/emergency-stop   stop now; the job goes to History as stopped, and Retry puts it first in line

Every action needs the header X-MWP-Dashboard: 1 and a JSON body, so no other web page can trigger one, and the
server answers only requests addressed to 127.0.0.1 or localhost on its own port.
"""
import hashlib
import http.server
import json
import os
import re
import sys
import shutil
import socketserver
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

from . import config, listing, live, models, queue, worker
from .run import load_prompt

PORT = int(os.environ.get("MWP_DASHBOARD_PORT", "8787"))
PAGE = Path(__file__).parent / "web" / "index.html"
def folder_limit_gb():
    return float(os.environ.get("MWP_MODEL_FOLDER_LIMIT_GB") or config.settings()["model_folder_limit_gb"])
EXO_MODELS = Path.home() / ".exo" / "models"
EFFORTS = {"none": "No reasoning", "minimal": "Minimal", "low": "Low", "medium": "Medium", "high": "High",
           "xhigh": "Extra high", "max": "Max"}
EFFORT_ORDER = {e: i for i, e in enumerate(EFFORTS)}
CONTEXTS = [32768, 65536, 131072, 262144]

# Build milestones, as in PLAN.md.
MILESTONES = [
    {"name": "Single run", "state": "done", "note": "Done 18 Dec"},
    {"name": "Ollama engine", "state": "done", "note": "Done 18 Dec"},
    {"name": "Upload to snoaper.uk", "state": "done", "note": "Done 19 Dec"},
    {"name": "Queue and schedule", "state": "done", "note": "Done 19 Dec"},
    {"name": "Model discovery", "state": "done", "note": "Done 19 Dec"},
    {"name": "Prompt pusher", "state": "next", "note": "Next"},
    {"name": "Two Macs", "state": "later", "note": "March"},
]

_cache = {}
_cache_lock = threading.Lock()


def cached(key, ttl, fn):
    """fn's result, reused for ttl seconds."""
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    try:
        value = fn()
    except Exception as e:  # a slow or missing source shows as missing, never as a broken page
        value = {"error": str(e)}
    with _cache_lock:
        _cache[key] = (now, value)
    return value


# ---------- small helpers ----------

def ctx_label(tokens):
    """32768 → 32K (a local engine's power of two); 272000 → 272K and 1000000 → 1M (a provider's round number)."""
    if not tokens:
        return None
    n = int(tokens)
    if n % 1000 == 0:
        return f"{n / 1e6:g}M" if n % 1_000_000 == 0 else f"{n // 1000}K"
    k = n / 1024
    return f"{k / 1024:g}M" if n % (1024 * 1024) == 0 else f"{k:g}K"


def when(text_or_ts):
    """'19 Dec · 11:38' from an ISO time (local, or Z for UTC) or a Unix time."""
    try:
        if isinstance(text_or_ts, (int, float)):
            t = time.localtime(text_or_ts)
        else:
            s = str(text_or_ts)
            if s.endswith("Z"):
                import calendar
                t = time.localtime(calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")))
            else:
                t = time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")
        return time.strftime("%-d %b · %H:%M", t)
    except Exception:
        return ""


def sort_key(text_or_ts):
    try:
        if isinstance(text_or_ts, (int, float)):
            return float(text_or_ts)
        s = str(text_or_ts)
        import calendar
        if s.endswith("Z"):
            return float(calendar.timegm(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S")))
        return time.mktime(time.strptime(s[:19], "%Y-%m-%dT%H:%M:%S"))
    except Exception:
        return 0.0


HOSTED = ("chatgpt", "claude", "google")


def engine_of(model_id, engine):
    if engine in ("exo", "ollama") or engine in HOSTED:
        return engine
    from .engines import looks_like_ollama_name
    return "ollama" if looks_like_ollama_name(model_id) else "exo"


def read_ledger():
    try:
        return [json.loads(l) for l in config.LEDGER.read_text().splitlines() if l.strip()]
    except FileNotFoundError:
        return []


# ---------- the machine, engines, upload and schedule ----------

def machine():
    def get():
        from . import telemetry
        m = telemetry.machine()
        chip = (m.get("chip") or "").replace("Apple ", "")
        detail = " · ".join(x for x in (
            f"{m['cpu_cores']}-core CPU" if m.get("cpu_cores") else None,
            f"{m['gpu_cores']}-core GPU" if m.get("gpu_cores") else None,
            f"{m['memory_gb']} GB unified memory" if m.get("memory_gb") else None) if x)
        return {"tag": listing.MACHINE, "name": f"{m.get('model_name') or 'Mac'} · {chip}".strip(" ·"), "detail": detail,
                "memory_gb": m.get("memory_gb")}
    return cached("machine", 3600, get)


def engines_info():
    def get():
        from .engines import exo, ollama
        from . import codex
        out = {}
        try:
            v = re.search(r"(\d+\.\d+(?:\.\d+)?)", codex.version() or "")
            out["codex"] = v.group(1) if v else None
        except Exception:
            out["codex"] = None
        for name, mod in (("exo", exo), ("ollama", ollama)):
            try:
                out[name] = mod.version()
            except Exception:
                out[name] = None
        return out
    return cached("engines", 300, get)


def upload_info():
    def get():
        from . import upload
        ok, why = upload.configured()
        page = config.settings()["site_page"].strip()
        return {"ok": ok, "why": why, "on": upload.settings()["on"], "waiting": len(upload.pending()),
                "site_page": page, "site_name": re.sub(r"^https?://(www\.)?", "", page).rstrip("/")}
    return cached("upload", 30, get)


# ---------- settings (the Settings panel) ----------

URL_FIELDS = ("prompts_from", "upload_endpoint", "upload_catalog", "site_page")
PATH_FIELDS = ("codex", "exo_app", "ollama_app")
MACHINE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,23}")


def settings_view():
    """Everything the Settings panel shows. Secrets are never included: only whether each is set, and the upload
    token's fingerprint."""
    from . import keychain, upload
    st = config.settings()
    u = upload.settings()
    up_set = upload.has_token()
    return {
        "settings": {k: v for k, v in st.items() if k not in ("upload_token_sha256", "upload_token_set_at",
                                                               "hf_token_set_at")},
        "defaults": config.DEFAULT_SETTINGS,
        "upload_token": {"set": up_set, "for": u["keychain_account"] if u["address"] else None,
                         "fingerprint": st["upload_token_sha256"] if up_set else None,
                         "set_at": st["upload_token_set_at"] if up_set else None},
        "hf_token": {"set": keychain.has(keychain.HF_SERVICE, keychain.HF_ACCOUNT), "set_at": st["hf_token_set_at"]},
        "frontier": frontier_view(),
        "schedule_installed": bool(schedule_info().get("installed")),
    }


def frontier_view():
    """The ChatGPT, Claude and Google sign-ins: whether each is signed in (checked at most every 20 seconds) and any
    sign-in under way. No secret is ever included."""
    from . import frontier
    ids = [a["id"] for p in frontier.PROVIDERS for a in frontier.accounts(p)]
    with _cache_lock:
        hit = _cache.get("frontier")
        if hit and any((frontier.session(a) or {}).get("ended", 0) >= hit[0] for a in ids):
            _cache.pop("frontier", None)   # a sign-in ended since the last check: check again, or it would look undone
    st = cached("frontier", 20, lambda: {p: frontier.status(p) for p in frontier.PROVIDERS})
    if "error" in st:
        return {}
    return {p: dict(st[p], session=frontier.session(p),
                    accounts=[dict(a, session=frontier.session(a["id"])) for a in st[p].get("accounts") or []])
            for p in frontier.PROVIDERS}


def usage_view(fresh=False):
    """Each signed-in account's usage and what it has left, and the tokens the pipeline's runs used on it."""
    from . import keychain, usage
    signed = {a["id"]: bool(a.get("signed_in")) for f in frontier_view().values() for a in f.get("accounts") or []}
    return usage.view(signed, keychain.has(keychain.HF_SERVICE, keychain.HF_ACCOUNT), fresh=fresh)


def frontier_action(account, what, body):
    """A sign-in action for one account (a plan's name is its first account), or "add" for a plan: make a place for
    another account and start its sign-in."""
    from . import frontier, usage
    if not frontier.is_account(account):
        return False, "unknown account"
    provider = frontier.provider_of(account)
    if what == "add":
        if account != provider:
            return False, "add an account to a plan"
        new, why = frontier.add_account(provider, body.get("label"))
        if not new:
            return False, why
        ok, why = frontier.sign_in(new)
        if not ok:
            frontier.remove_account(new)   # nothing signed in there yet: don't leave an empty account behind
    elif account not in [a["id"] for a in frontier.accounts(provider)]:
        return False, "unknown account"
    elif what == "sign-in":
        ok, why = frontier.sign_in(account)
    elif what == "code":
        ok, why = frontier.send_code(account, body.get("code"))
    elif what == "cancel":
        ok, why = frontier.cancel(account)
    elif what == "rename":
        ok, why = frontier.rename_account(account, body.get("label"))
    elif what == "remove":
        ok, why = frontier.remove_account(account)
        usage.forget(account)
    else:
        ok, why = frontier.sign_out(account)
        usage.forget(account)
    with _cache_lock:
        _cache.pop("frontier", None)
    return (True, settings_view()) if ok else (False, why)


def _check_url(name, v):
    if not v:
        return None
    if re.fullmatch(r"https://[^\s/$.?#][^\s]*", v) or re.fullmatch(r"http://(127\.0\.0\.1|localhost)(:\d+)?(/\S*)?", v):
        return None
    return f"{name}: use a full https:// address"


def save_settings(body):
    """Check and save what the panel sent. Returns (ok, error or the new view)."""
    labels = {"machine": "Machine name", "prompts_from": "Prompts from", "upload_endpoint": "Upload address",
              "upload_catalog": "Site catalog", "site_page": "Results page", "codex": "Codex CLI",
              "exo_app": "exo app", "ollama_app": "Ollama app", "model_folder_limit_gb": "Model folder limit",
              "daily_at": "Daily start time", "upload_on": "Upload", "publish": "Publishing",
              "only_when_quiet": "Only run when this Mac has the GPU to itself",
              "intelligence_wrapper_on": "Intelligence wrapper",
              "local_runs_on": "Run local models on this Mac",
              "usage_floor_chatgpt": "ChatGPT: keep at least", "usage_floor_claude": "Claude: keep at least",
              "usage_floor_google": "Google: keep at least", "usage_floors": "Keep at least"}
    unknown = [k for k in body if k not in labels]
    if unknown:
        return False, "can't change " + ", ".join(sorted(unknown))
    ch = {}
    for k, v in body.items():
        if k in ("upload_on", "only_when_quiet", "intelligence_wrapper_on", "local_runs_on"):
            if not isinstance(v, bool):
                return False, f"{labels[k]}: on or off"
            ch[k] = v
        elif k == "publish":
            if v not in ("off", "cloudflare", "site"):
                return False, "Publishing: off, cloudflare or site"
            ch[k] = v
        elif k == "usage_floors":
            from . import frontier
            if not isinstance(v, dict):
                return False, "Keep at least: a percentage for each account"
            added = {a["id"] for p in frontier.PROVIDERS for a in frontier.accounts(p) if not a["first"]}
            floors = dict(config.settings().get("usage_floors") or {})
            for acct, pct in v.items():
                if acct not in added:
                    return False, f"Keep at least: no account {acct}"
                try:
                    pct = float(pct)
                except (TypeError, ValueError):
                    return False, "Keep at least: a percentage"
                if not 0 <= pct <= 90 or pct != int(pct):
                    return False, "Keep at least: a whole percentage from 0 to 90"
                floors[acct] = int(pct)
            ch[k] = floors
        elif k.startswith("usage_floor_"):
            try:
                v = float(v)
            except (TypeError, ValueError):
                return False, f"{labels[k]}: a percentage"
            if not 0 <= v <= 90 or v != int(v):
                return False, f"{labels[k]}: a whole percentage from 0 to 90"
            ch[k] = int(v)
        elif k == "model_folder_limit_gb":
            try:
                v = float(v)
            except (TypeError, ValueError):
                return False, "Model folder limit: a number of GB"
            if not 10 <= v <= 100000:
                return False, "Model folder limit: between 10 and 100,000 GB"
            ch[k] = int(v) if v == int(v) else v
        else:
            if not isinstance(v, str):
                return False, f"{labels[k]}: text, please"
            v = v.strip()
            if k in URL_FIELDS:
                err = _check_url(labels[k], v)
                if err:
                    return False, err
                if k == "prompts_from" and not v:
                    return False, "Prompts from: an address is needed"
            elif k in PATH_FIELDS:
                if not v.startswith("/") or not os.path.exists(v):
                    return False, f"{labels[k]}: nothing found at {v or '(empty)'}"
            elif k == "machine":
                if not MACHINE_NAME.fullmatch(v):
                    return False, "Machine name: up to 24 letters, digits, spaces, dots, dashes or underscores"
            elif k == "daily_at":
                if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", v):
                    return False, "Daily start time: HH:MM, for example 06:00"
            ch[k] = v
    before = config.settings()
    if ch.get("publish") and ch["publish"] != before["publish"]:
        # Changing where results go starts with uploading off: "cloudflare" turns it on in its own last step, and
        # "site" with its own switch. Your own Cloudflare's addresses come back when you pick it again.
        ch["upload_on"] = False if ch["publish"] != "site" else bool(ch.get("upload_on"))
        url = before["cloudflare_url"]
        if ch["publish"] == "cloudflare" and url:
            from . import cloudflare
            ch.update(upload_endpoint=url + cloudflare.API_PATH, upload_catalog=url + cloudflare.CATALOG_PATH,
                      site_page=url + "/")
    after = dict(before, **ch)
    if after["upload_on"] and not (after["upload_endpoint"] and after["upload_catalog"]):
        return False, "To turn uploading on, fill in the upload address and the site catalog"
    config.save_settings(ch)
    if ch.get("local_runs_on") is True:
        queue.unwait(queue.LOCAL_OFF)   # Queue stops saying local rounds are paused at once, worker running or not
    if ch.get("daily_at") and ch["daily_at"] != before["daily_at"] and schedule_info().get("installed"):
        from . import schedule
        h, m = (int(x) for x in ch["daily_at"].split(":"))
        schedule.install(h, m)
    for k in ("upload", "schedule"):
        _cache.pop(k, None)
    return True, settings_view()


def token_action(which, body):
    """Make, add or remove a sign-in. Returns (ok, error or the new view, plus the fingerprint for a new upload
    token). Secrets are never sent back."""
    from . import keychain, upload
    try:
        if which == "upload":
            if body.get("make"):
                fp = upload.set_token(replace=bool(body.get("replace")))
            elif isinstance(body.get("token"), str):
                fp = upload.use_token(body["token"])
            else:
                return False, "say make: true, or give a token"
            _cache.pop("upload", None)
            return True, dict(settings_view(), fingerprint=fp)
        if which == "hf":
            if body.get("remove"):
                keychain.remove(keychain.HF_SERVICE, keychain.HF_ACCOUNT)
                config.save_settings({"hf_token_set_at": ""})
            elif isinstance(body.get("token"), str):
                keychain.put(keychain.HF_SERVICE, keychain.HF_ACCOUNT, body["token"])
                config.save_settings({"hf_token_set_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
            else:
                return False, "give a token, or remove: true"
            return True, settings_view()
    except (upload.UploadError, keychain.KeychainError) as e:
        return False, str(e)
    return False, "not found"


def schedule_info():
    def get():
        from . import schedule
        st = schedule.status()
        return {"installed": st.get("installed"), "time": st.get("time"), "loaded": st.get("loaded")}
    return cached("schedule", 60, get)


# ---------- prompts and models ----------

def prompt_titles():
    """Round and prompt titles from the prompt files, so jobs and history show names, not ids."""
    def get():
        out = {}
        for p in (config.PROJECT / "prompts").rglob("*.md"):
            try:
                meta, _ = load_prompt(p)
            except Exception:
                continue
            title = meta.get("title") or meta["id"]
            out[meta["id"]] = title
            if meta.get("round") and meta.get("kind") != "follow-up":   # a follow-up names the round it adds to
                out["round:" + meta["round"]] = title
        return out
    return cached("prompts", 120, get)


def _ollama_manifest(model_id):
    from .engines import ollama
    name = ollama.canonical(model_id)
    repo, tag = name.rsplit(":", 1)
    if repo.startswith("hf.co/"):
        path = config.OLLAMA_MODELS / "manifests" / "hf.co" / repo[len("hf.co/"):] / tag
    elif "/" in repo:
        path = config.OLLAMA_MODELS / "manifests" / "registry.ollama.ai" / repo / tag
    else:
        path = config.OLLAMA_MODELS / "manifests" / "registry.ollama.ai" / "library" / repo / tag
    return name, path


def _dir_gb(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return round(total / 1e9, 1)


def model_info(model_id, engine):
    """What the dashboard shows about a model, read from disk only (no engine needs to be running)."""
    def get():
        info = {"id": model_id, "engine": engine, "on_mac": False, "size_gb": None, "quant": None, "need_gb": None}
        if engine in HOSTED:
            from .engines import hosted
            m = next((m for m in hosted.models(engine) if m["id"] == model_id), {})
            info.update(hosted=True, display=m.get("name") or model_id, context=m.get("context_length"),
                        where=hosted.PROVIDER_SERVERS[engine])
            return info
        if engine == "ollama":
            name, path = _ollama_manifest(model_id)
            info["id"] = name
            if path.exists():
                raw = path.read_bytes()
                man = json.loads(raw)
                info["on_mac"] = True
                info["size_gb"] = round(sum(l.get("size", 0) for l in man.get("layers", [])) / 1e9, 1)
                try:
                    cfg = man.get("config", {}).get("digest", "").replace(":", "-")
                    conf = json.loads((config.OLLAMA_MODELS / "blobs" / cfg).read_text())
                    info["quant"] = conf.get("file_type")
                except Exception:
                    pass
                info["fingerprint"] = "sha256:" + hashlib.sha256(raw).hexdigest()
            if not info["quant"]:
                info["quant"] = known_quant("ollama", name)
            info["display"] = listing.display_name({"id": name, "name": name, "quantization": info["quant"]})
        else:
            d = EXO_MODELS / model_id.replace("/", "--")
            info["context"] = exo_context(d)
            if d.exists() and any(d.glob("*.safetensors")):
                info["on_mac"] = True
                info["size_gb"] = _dir_gb(d)
                try:
                    q = (json.loads((d / "config.json").read_text()).get("quantization") or {}).get("bits")
                    info["quant"] = f"{q}bit" if q else None
                except Exception:
                    pass
            if not info["quant"]:
                m = re.search(r"-(\d+bit)$", model_id, re.I)
                info["quant"] = m.group(1) if m else None
            info["display"] = listing.display_name({"id": model_id, "name": model_id.split("/")[-1],
                                                    "quantization": info["quant"]})
        return info
    return cached("model:" + engine + ":" + model_id, 20, get)


def known_quant(engine, model_id):
    """Quantisation for a model whose files don't say: from earlier runs, else from the pipeline's own Ollama
    server when it's running (never the Ollama app's server)."""
    for l in reversed(read_ledger()):
        if l.get("model_id") == model_id and l.get("engine") == engine and l.get("quantization"):
            return l["quantization"]
    if engine == "ollama":
        try:
            from .engines import ollama
            if ollama.started_by_mw() and ollama.is_up():
                return ollama.describe(model_id).get("quantization")
        except Exception:
            pass
    return None


def exo_context(model_dir):
    try:
        c = json.loads((model_dir / "config.json").read_text())
        return c.get("max_position_embeddings") or (c.get("text_config") or {}).get("max_position_embeddings")
    except Exception:
        return None


def memory_needed(info, context):
    """Memory a job will need: measured before at this context, else the size on disk, plus working room."""
    try:
        prof = json.loads(config.MEMORY_PROFILE.read_text())
    except Exception:
        prof = {}
    gb = None
    if info["engine"] == "ollama" and info.get("fingerprint"):
        hit = prof.get(f"ollama|{info['fingerprint'].split(':', 1)[1]}|{context}")
        gb = (hit or {}).get("loaded_gb") if isinstance(hit, dict) else hit
    if gb is None:
        gb = info.get("size_gb")
    return round(gb + config.MEMORY_HEADROOM_GB, 1) if gb else None


def default_context(engine):
    if engine == "ollama":
        from .engines import ollama
        return ollama.DEFAULT_CONTEXT
    return 131072


# ---------- the queue, history and totals ----------

def job_view(j, titles):
    engine = engine_of(j["model"], j["engine"])
    info = model_info(j["model"], engine)
    context = (j["context"] or default_context(engine)) if engine == "ollama" else (info.get("context") or 131072)
    return {
        "id": j["id"], "model": info["display"], "model_id": j["model"], "engine": engine,
        "effort": EFFORTS.get(j["effort"], j["effort"].title()), "context": context, "context_label": ctx_label(context),
        "round_title": titles.get(j["prompt_id"]) or j["prompt_id"], "status": j["status"], "detail": j["detail"],
        "on_mac": info["on_mac"], "size_gb": info["size_gb"],
        "need_gb": None if info.get("hosted") else memory_needed(info, context),
        "hosted": bool(info.get("hosted")), "runs_on": info.get("where"),
        "context_editable": engine == "ollama" and j["status"] in queue.READY and not j["wrapper_of"],
        "intelligence_wrapper": bool(j["intelligence_wrapper"]), "wrapper_of": j["wrapper_of"],
        "wrapper_editable": (queue.can_wrap(j) and j["status"] in queue.READY and not j["wrapper_of"]
                             and (bool(j["intelligence_wrapper"]) or queue.wrapper_on())),   # off: only switching it off
        "released": j["released"], "found_by": discovery_role(j["source"]),
    }


def discovery_role(source):
    """How model discovery queued a job: "test", "first look", "round", or None for a job queued by hand."""
    source = source or ""
    if source.startswith("discovery test: "):
        return "test"
    if source.startswith("discovery: "):
        return "first look" if source.endswith("(first look)") else "round"
    return None


def discovery_view():
    def get():
        from . import discover
        rows = []
        for r in discover.models()[:30]:
            rows.append({"key": r["key"], "released": r["released"], "status": r["status"], "detail": r["detail"],
                         "engine": r["engine"], "model_id": r["model_id"], "size_gb": r["size_gb"]})
        return {"models": rows, "days": discover.DISCOVER_DAYS, "per_day": discover.NEW_PER_DAY}
    try:
        return cached("discovery", 15, get)
    except Exception as e:
        return {"models": [], "error": f"{type(e).__name__}: {e}"}


def waiting_jobs(titles):
    out = []
    jobs = queue.waiting_order()
    retried = {}
    for j in jobs:
        ev = [e for e in queue.events(j["id"], limit=20) if e["event"] == "retry"]
        if ev:
            retried[j["id"]] = (ev[0]["detail"] or "").replace("was ", "")
    switched_off = models.checker()
    jobs = [j for j in jobs if not switched_off(j)] + [j for j in jobs if switched_off(j)]   # switched off: at the end
    live = sum(1 for j in jobs if not switched_off(j))
    next_up = jobs[0]["id"] if live else None
    for pos, j in enumerate(jobs, 1):
        v = job_view(j, titles)
        off = switched_off(j)
        v.update({"pos": pos, "first": pos == 1, "last": pos == live, "retry_of": retried.get(j["id"]),
                  "off": off,
                  "chip": ("Switched off" if off else "Waiting" if j["status"] == "waiting"
                           else "Downloads first" if not v["on_mac"] else "Next up" if j["id"] == next_up else "Queued")})
        out.append(v)
    return out


def _json_list(text):
    try:
        v = json.loads(text) if text else []
    except ValueError:
        return []
    return v if isinstance(v, list) else []


def models_list():
    """The Models list: every model discovery found or a job names, newest release first, each with its switch and
    its type (discover.kind: LLM, Audio, Image, Video, Decision or Embedding), its size (the build discovery picked,
    the copy on this Mac, or for one too big for this Mac the size of its smallest 4-bit build; none for hosted models)
    and the effort its rounds run at, so the page can sort by them."""
    from . import discover
    switched = models.off()
    names = {}
    rows = {}
    for r in discover.models():
        rows[r["key"]] = {"key": r["key"], "model_id": r["model_id"], "engine": r["engine"], "released": r["released"],
                          "size_gb": r["size_gb"], "found": True, "status": r["status"], "detail": r["detail"],
                          "kind": discover.kind(_json_list(r["capabilities"]), r.get("description")),
                          "waiting": 0, "running": 0, "done": 0, "failed": 0, "effort": r["effort"], "_efforts": []}
        if r["model_id"]:
            names[r["model_id"]] = r["key"]
    for j in queue.jobs(limit=5000):
        k = models.key_of(j, names)
        row = rows.setdefault(k, {"key": k, "model_id": j["model"], "engine": engine_of(j["model"], j["engine"]),
                                  "released": j["released"], "size_gb": None, "found": False, "status": None,
                                  "detail": None, "waiting": 0, "running": 0, "done": 0, "failed": 0,
                                  # queued by hand: it runs in Codex, so it's an LLM; what else it reads isn't known
                                  "kind": {"type": "LLM", "reads": None, "makes": "text and code", "rounds": True},
                                  "effort": None, "_efforts": []})
        if (j["source"] or "").startswith("discovery test: "):
            continue   # the pipeline's own test task, not a round
        row.setdefault("_efforts", []).append(j["effort"])
        st = j["status"]
        bucket = "waiting" if st in queue.READY else "running" if st == "running" else "done" if st == "done" else \
            "failed" if st in ("failed", "blocked", "held", "stalled", "stopped") else None
        if bucket:
            row[bucket] += 1
        row["released"] = row["released"] or j["released"]
    out = []
    for row in rows.values():
        if row["model_id"]:
            info = model_info(row["model_id"], row["engine"] or engine_of(row["model_id"], "auto"))
            row["name"] = info["display"]
            if row["size_gb"] is None and row["engine"] not in HOSTED:
                row["size_gb"] = info.get("size_gb")
        else:
            row["name"] = row["key"]
        if row["size_gb"] is None and row["status"] == "skipped" and "too big" in (row["detail"] or ""):
            m = re.search(r"(\d+(?:\.\d+)?) GB", row["detail"])   # "its smallest 4-bit build is 53.0 GB"
            row["size_gb"] = float(m.group(1)) if m else None
        efforts = [e for e in row.pop("_efforts", []) if e]
        if efforts:   # the effort most of its rounds run at
            row["effort"] = max(set(efforts), key=lambda e: (efforts.count(e), EFFORT_ORDER.get(e, -1)))
        if not (row.get("kind") or {}).get("rounds", True):
            row["effort"] = None
        row["on"] = row["key"] not in switched and (row["model_id"] or "") not in switched
        out.append(row)
    out.sort(key=lambda r: r["name"].lower())
    out.sort(key=lambda r: r["released"] or "", reverse=True)   # newest release first (sorts are stable)
    out.sort(key=lambda r: not r["released"])                  # then models with no release date
    return {"models": out, "off": sorted(switched)}


def wrapped_zip(run_id, bundle):
    """Only a regular archive in the run's expected folder. Neither the browser nor the build chooses a path."""
    if not isinstance(run_id, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", run_id):
        return None
    root = config.WRAPPED_RUNS
    folder = root / run_id
    archive = folder / "source.zip"
    if bundle != str(folder):
        return None
    try:
        if not any(p.is_symlink() for p in (root, folder, archive)) and archive.is_file() and archive.resolve() == archive:
            return archive
    except (OSError, RuntimeError):
        pass
    return None


def wrapped_job_zip(j):
    if j and j["intelligence_wrapper"] and j["status"] == "done" and j["result"] == "complete":
        return wrapped_zip(j["run_id"], j["bundle"])
    return None


# History sends every finished run (up to this many), so its search box can find old ones too.
HISTORY_MAX = 1000


def history(titles, ledger):
    receipts = {l["run_id"]: l for l in ledger if l.get("event") == "uploaded"}
    facts = {l["run_id"]: l for l in ledger if l.get("event") == "facts"}
    for l in ledger:
        if l.get("event") == "title" and l["run_id"] in facts:
            facts[l["run_id"]] = {**facts[l["run_id"]], "title": l["title"]}
        elif l.get("event") == "title":
            facts[l["run_id"]] = {"title": l["title"]}
    runs = {l["run_id"]: l for l in ledger if "event" not in l and l.get("run_id")}
    later = priced_later(ledger)
    figs = {}
    for l in ledger:   # a later line adds to an earlier one (e.g. speeds worked out afterwards)
        if l.get("event") == "figures":
            figs[l["run_id"]] = {**figs.get(l["run_id"], {}), **{k: v for k, v in l.items() if v is not None}}
    out, seen = [], set()

    def six(run_id, f):
        """The Arena's six boxes for a finished run: tokens, time and cost from the run's record (exact), the rest
        from what was measured while it ran (None where it wasn't recorded: runs before 19 December)."""
        g = figs.get(run_id) or {}
        t = f.get("tokens") or g.get("tokens") or {}
        sp, mem = g.get("speed") or {}, g.get("memory") or {}
        return {"elapsed_seconds": f.get("elapsed_seconds") or g.get("elapsed_seconds"),
                "tokens": {"input": t.get("input"), "output": t.get("output"), "total": t.get("total")},
                "speed_lowest": sp.get("lowest"), "speed_highest": sp.get("highest"),
                "cost_usd": next((c for c in (f.get("cost_usd"), g.get("cost_usd"), (later.get(run_id) or {}).get("cost_usd"))
                                  if c is not None), None),
                "cost_note": None if f.get("cost_usd") is not None or g.get("cost_usd") is not None
                else (later.get(run_id) or {}).get("price_basis"),
                "price_source": (f.get("price_source") if f.get("cost_usd") is not None or g.get("cost_usd") is not None
                                 else (later.get(run_id) or {}).get("price_source")),
                "memory_peak_gb": mem.get("peak_gb"), "memory_model_gb": mem.get("model_gb"),
                "memory_context_gb": mem.get("context_gb"),
                "gpu_peak_pct": g.get("gpu_peak_pct"), "cpu_peak_pct": g.get("cpu_peak_pct")}

    def sent_state(upload_text, receipt):
        u = upload_text or ""
        if receipt and receipt.get("listed"):
            return "Listed", "green"
        if receipt or u.startswith("uploaded"):
            return "Stored", "grey"
        if u.startswith("waiting in the outbox"):
            return "Waiting to send", "amber"
        if u.startswith("upload failed"):
            return "Send failed", "red"
        if "pipeline test" in u:
            return "Test", "grey"
        return "Done", "grey"

    # A new model's test that failed on one engine, then passed with its other build (discovery tries exo first, then
    # Ollama): the failure is settled, so it says where the model passed and offers no Retry.
    passed_tests = {}
    for j in queue.jobs(("done",), limit=5000):   # newest first: the latest pass per model
        if j["prompt_kind"] == "test" and (j["source"] or "").startswith("discovery test:"):
            passed_tests.setdefault(j["source"], j)

    copies = queue.wrapped_copies()
    wrap_on = queue.wrapper_on()   # the Settings switch: off hides Queue with wrapper
    switched_off = models.checker()
    for j in queue.jobs(("done", "failed", "held", "blocked", "stopped"), limit=HISTORY_MAX):
        v = job_view(j, titles)
        run_id = j["run_id"]
        seen.add(run_id)
        receipt = receipts.get(run_id)
        f = {**(runs.get(run_id) or {}), **(facts.get(run_id) or {})}
        archive = wrapped_job_zip(j)
        if j["status"] == "done" and v["intelligence_wrapper"]:
            chip, tone, note = "Local only", "blue", None if archive else "The local archive is unavailable."
        elif j["status"] == "done":
            chip, tone = sent_state(j["upload"], receipt)
            note = None if tone in ("green", "grey") else j["upload"]
        elif j["status"] == "failed" and j["result"] == "void":
            chip, tone, note = "Void", "amber", j["detail"]
        else:
            chip, tone = {"failed": ("Failed", "red"), "held": ("Held", "amber"), "blocked": ("Blocked", "amber"),
                          "stopped": ("Stopped", "grey")}[j["status"]]
            note = j["detail"]
        passed = passed_tests.get(j["source"]) if j["status"] != "done" and j["prompt_kind"] == "test" else None
        settled = bool(passed and passed["id"] > j["id"])   # (not "later": six() reads that name for costs)
        if settled:
            name = ENGINE_NAMES.get(passed["engine"], passed["engine"])
            before = re.sub(r"\s*Its Ollama build needs Ollama [\d.]+; this Mac has [\d.]+\.?", "", j["detail"] or "")
            chip, tone = f"Passed on {name}", "green"
            note = (f"Tested again on {name} (job #{passed['id']}), which passed: its rounds run on {name}. "
                    f"This first test, on {ENGINE_NAMES.get(j['engine'], j['engine'])}: {before}").strip()
        out.append({
            "job_id": j["id"], "run_id": run_id, "when": when(j["finished_at"]), "t": sort_key(j["finished_at"]),
            "title": _title(receipt, f),
            "model": v["model"], "effort": v["effort"], "context_label": v["context_label"], "engine": v["engine"],
            "round_title": v["round_title"], "chip": chip, "tone": tone, "note": note,
            "play_url": (receipt or {}).get("play_url"),
            "intelligence_wrapper": v["intelligence_wrapper"], "wrapper_of": v["wrapper_of"],
            "can_reveal_wrapped": bool(archive),
            "wrapped_copy": copies.get(j["id"]),
            "can_queue_wrapped_copy": (wrap_on and j["status"] == "done" and queue.can_wrap(j) and not v["intelligence_wrapper"]
                                       and j["id"] not in copies and not switched_off(j)),
            "can_retry": j["status"] in ("failed", "held", "blocked", "stopped") and not settled,
            "tokens": (f.get("tokens") or {}).get("total"), "cost_usd": f.get("cost_usd"),
            "figures": six(run_id, f) if run_id else None,
            "agents": f.get("agents"),
        })
    # Void runs (other work on the Mac disturbed them) whose job went back in the queue to be redone: one row each.
    for run_id, l in runs.items():
        if run_id in seen or l.get("status") != "void":
            continue
        seen.add(run_id)
        j = queue.get(l["job_id"]) if l.get("job_id") else None
        v = job_view(j, titles) if j else {}
        f = {**l, **(facts.get(run_id) or {})}
        out.append({
            "job_id": l.get("job_id"), "run_id": run_id, "when": when(l.get("at")), "t": sort_key(l.get("at")),
            "title": None, "model": v.get("model") or f.get("model"), "effort": v.get("effort"),
            "context_label": v.get("context_label") or ctx_label(f.get("context_tokens")),
            "engine": v.get("engine") or f.get("engine"), "round_title": v.get("round_title") or f.get("round_title"),
            "chip": "Void · redone", "tone": "amber", "note": l.get("status_detail"), "play_url": None,
            "intelligence_wrapper": bool(f.get("intelligence_wrapper")), "wrapper_of": f.get("wrapper_of"),
            "can_retry": False, "tokens": (f.get("tokens") or {}).get("total"), "cost_usd": f.get("cost_usd"),
            "figures": six(run_id, f),
        })
    # Local-only trials made by hand (mw run) have neither a job nor an upload receipt.
    for run_id, f in runs.items():
        if (run_id in seen or f.get("job_id") or not f.get("intelligence_wrapper") or f.get("status") != "complete"
                or not f.get("validated") or not f.get("purged")):
            continue
        seen.add(run_id)
        archive = wrapped_zip(run_id, f.get("bundle"))
        out.append({
            "job_id": None, "run_id": run_id, "when": when(f.get("at")), "t": sort_key(f.get("at")),
            "title": None, "model": f.get("model"), "effort": EFFORTS.get(f.get("effort"), f.get("effort")),
            "context_label": ctx_label(f.get("context_tokens")), "engine": f.get("engine"),
            "round_title": f.get("round_title") or f.get("prompt_id"), "chip": "Local only", "tone": "blue",
            "note": str(archive) if archive else "The local archive is unavailable.",
            "play_url": None, "can_retry": False, "intelligence_wrapper": True,
            "tokens": (f.get("tokens") or {}).get("total"), "cost_usd": f.get("cost_usd"), "figures": six(run_id, f),
        })
    # Runs made by hand (mw run), which have no job.
    for run_id, receipt in receipts.items():
        if run_id in seen:
            continue
        f = {**(runs.get(run_id) or {}), **(facts.get(run_id) or {})}
        listed_round = (receipt.get("listed") or {}).get("round")
        out.append({
            "job_id": None, "run_id": run_id, "when": when(receipt.get("verified_at")), "t": sort_key(receipt.get("verified_at")),
            "title": _title(receipt, f),
            "model": f.get("model") or run_id.split("-", 2)[-1], "effort": EFFORTS.get(f.get("effort"), f.get("effort")),
            "context_label": ctx_label(f.get("context_tokens")), "engine": f.get("engine"),
            "round_title": titles.get("round:" + listed_round) if listed_round else (f.get("round_title") or "Pipeline prompt"),
            "chip": "Listed" if listed_round else "Stored", "tone": "green" if listed_round else "grey", "note": None,
            "play_url": receipt.get("play_url"), "can_retry": False,
            "intelligence_wrapper": bool(f.get("intelligence_wrapper")),
            "tokens": (f.get("tokens") or {}).get("total"), "cost_usd": f.get("cost_usd"),
            "figures": six(run_id, f),
        })
    out.sort(key=lambda h: -h["t"])
    return out[:HISTORY_MAX]


def _title(receipt, facts):
    """The build's own title (a game's name), from the upload receipt."""
    r = receipt or {}
    return r.get("title") or (r.get("listed") or {}).get("title") or facts.get("title")


ENGINE_NAMES = {"ollama": "Ollama", "exo": "exo", "chatgpt": "ChatGPT", "claude": "Claude", "google": "Google"}


def priced_later(ledger):
    """Costs found after a run for runs that had none ("priced" lines). They only fill a missing cost; a cost the
    run recorded is never replaced."""
    return {l["run_id"]: l for l in ledger if l.get("event") == "priced" and l.get("cost_usd") is not None}


def lifetime(ledger):
    """Totals per device over every run that really ran (pipeline tests and runs that never started left out)."""
    later = priced_later(ledger)
    rows = {}
    for l in ledger:
        if l.get("event") == "facts":
            rows[l["run_id"]] = l
        elif "event" not in l and l.get("tokens") and l["run_id"] not in rows:
            rows[l["run_id"]] = l
    devices = {}
    for r in rows.values():
        if r.get("kind") == "test" or r.get("status") in (None, "blocked", "error"):
            continue
        t = r.get("tokens") or {}
        d = devices.setdefault(r.get("device") or listing.MACHINE,
                               {"jobs": 0, "input": 0, "output": 0, "total": 0, "cost_usd": 0.0, "since": None})
        d["jobs"] += 1
        d["input"] += t.get("input") or 0
        d["output"] += t.get("output") or 0
        d["total"] += t.get("total") or 0
        cost = r.get("cost_usd") if r.get("cost_usd") is not None else (later.get(r.get("run_id")) or {}).get("cost_usd")
        d["cost_usd"] = round(d["cost_usd"] + (cost or 0), 4)
        at = r.get("at") or r.get("verified_at")
        if at and (not d["since"] or at < d["since"]):
            d["since"] = at
    all_ = {k: sum(d[k] for d in devices.values()) for k in ("jobs", "input", "output", "total")}
    all_["cost_usd"] = round(sum(d["cost_usd"] for d in devices.values()), 4)
    since = min((d["since"] for d in devices.values() if d["since"]), default=None)
    try:
        prices = json.loads((config.DATA / "devices.json").read_text())
    except Exception:
        prices = {}
    return {"devices": [{"tag": k, **v, "price_usd": (prices.get(k) or {}).get("price_usd")} for k, v in sorted(devices.items())],
            "all": all_, "since": time.strftime("%-d %b %Y", time.strptime(since[:10], "%Y-%m-%d")) if since else None}


def backfill(log=print):
    """Add facts lines to the ledger for runs from before the ledger kept them: from run records still on this Mac,
    or, for runs already sent, from the site's copy. Each run is done once."""
    from . import upload
    from .run import ledger_facts
    ledger = read_ledger()
    have = {l["run_id"] for l in ledger if l.get("event") == "facts" or ("event" not in l and l.get("tokens"))}
    runs = {l["run_id"]: l for l in ledger if "event" not in l and l.get("run_id")}
    sent = {l["run_id"] for l in ledger if l.get("event") == "uploaded"}
    local = {}
    for p in config.DATA.glob("*/*/run.json"):
        local.setdefault(p.parent.name, p)
    added = []
    for run_id in list(runs) + sorted(sent - set(runs)):
        if run_id in have or run_id in added:
            continue
        record = None
        if run_id in local:
            record = json.loads(local[run_id].read_text())
        elif run_id in sent:
            try:
                _, body = upload._request(upload.settings(), "GET", "/" + upload._q(run_id), timeout=60)
                record = json.loads(body)
                record = record.get("run") or record if isinstance(record, dict) else None
            except Exception as e:
                log(f"{run_id}: couldn't read the site's copy ({e})")
        if not record or record.get("run_id") not in (None, run_id):
            continue
        line = {"event": "facts", "run_id": run_id, "status": record.get("status") or (runs.get(run_id) or {}).get("status"),
                "at": (runs.get(run_id) or {}).get("at") or (record.get("timing") or {}).get("finished_at"),
                "backfilled": True, **ledger_facts(record)}
        with open(config.LEDGER, "a") as f:
            f.write(json.dumps(line) + "\n")
        added.append(run_id)
        log(f"{run_id}: {line['kind']}, {line['tokens']['total']} tokens, ${line['cost_usd']}")
    # Titles for builds sent before receipts kept them: read once from the build's public page.
    titled = {l["run_id"] for l in read_ledger() if l.get("event") == "title"}
    for l in ledger:
        if l.get("event") != "uploaded" or l["run_id"] in titled or _title(l, {}) or not l.get("play_url"):
            continue
        try:
            status, body, _ = upload._public(l["play_url"], timeout=20)
            m = re.search(r"<title[^>]*>(.*?)</title>", body.decode("utf-8", "replace"), re.I | re.S) if status == 200 else None
            title = __import__("html").unescape(m.group(1)).strip()[:120] if m else None
        except Exception:
            title = None
        if title:
            with open(config.LEDGER, "a") as f:
                f.write(json.dumps({"event": "title", "run_id": l["run_id"], "title": title, "from": "play page"}) + "\n")
            log(f"{l['run_id']}: title {title!r}")
    # Figures (the Arena's six boxes) for runs from before the ledger kept them. The last run's are still in the
    # live record. For older ones only the output speeds can be worked out again, from the run's request log, the
    # same way the live record does (each request's output tokens over its streaming time); memory, GPU and CPU
    # weren't kept, so they stay "not recorded".
    ledger = read_ledger()
    have = {l["run_id"] for l in ledger if l.get("event") == "figures"}
    lv = live.read()
    if lv and lv.get("step") == "done" and lv.get("run_id") and lv["run_id"] not in have:
        live.keep_figures(lv, source="live record (kept afterwards)")
        have.add(lv["run_id"])
        log(f"{lv['run_id']}: figures from the live record")
    local_req = {p.parent.name: p for p in config.DATA.glob("*/*/requests.jsonl")}
    benchmark = {l["run_id"] for l in ledger if l.get("run_id") and l.get("kind") == "benchmark"
                 and (l.get("event") == "facts" or "event" not in l)}
    for run_id in sorted(benchmark - have):
        text = None
        if run_id in local_req:
            text = local_req[run_id].read_text()
        elif run_id in sent:
            try:
                _, body = upload._request(upload.settings(), "GET", f"/{upload._q(run_id)}/files/requests.jsonl", timeout=60)
                text = body.decode("utf-8", "replace")
            except Exception as e:
                log(f"{run_id}: couldn't read its request log from the site ({e})")
        if text is None:
            continue
        rates = []
        for line in text.splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get("path") != "/v1/responses" or not r.get("usage"):
                continue
            # From the raw timings, not the logged rate: logs from before 20 December 2026 timed a reply only to its
            # last streamed piece, which overstated the speed. Now: output tokens from the first piece to the end.
            out = r["usage"].get("output_tokens") or 0
            span = (r.get("t_end") or 0) - (r.get("t_first_delta") or r.get("t_end") or 0)
            rate = round(out / span, 1) if out >= 20 and span >= 1 else None
            if rate:
                rates.append(rate)
        with open(config.LEDGER, "a") as f:
            f.write(json.dumps({"event": "figures", "run_id": run_id, "source": "request log (worked out afterwards)",
                                "speed": {"lowest": min(rates) if rates else None, "highest": max(rates) if rates else None},
                                "not_recorded": ["memory", "gpu", "cpu"]}) + "\n")
        log(f"{run_id}: output speed {min(rates) if rates else '-'}–{max(rates) if rates else '-'} tok/s from its request log")
    return added


# ---------- the model folder ----------

def model_folder(titles, ledger):
    def get():
        jobs = queue.jobs(limit=500)
        wanted = {}
        for j in jobs:
            key = (engine_of(j["model"], j["engine"]), j["model"])
            wanted.setdefault(key, []).append(j)
        for l in ledger:
            if l.get("model_id") and l.get("engine") in ("exo", "ollama"):
                wanted.setdefault((l["engine"], l["model_id"]), [])
        if EXO_MODELS.exists():
            for d in EXO_MODELS.iterdir():
                if d.is_dir() and d.name != "caches" and "--" in d.name:
                    wanted.setdefault(("exo", d.name.replace("--", "/", 1)), [])
        rows, seen = [], set()
        for (engine, model_id), js in wanted.items():
            if engine in HOSTED:
                continue   # nothing of a frontier model is kept on this Mac
            info = model_info(model_id, engine)
            key = (engine, info["id"])
            if key in seen:
                continue
            seen.add(key)
            running = [j for j in js if j["status"] == "running"]
            waiting = sorted((j for j in js if j["status"] in queue.READY), key=lambda j: j["id"])
            finished = [j["finished_at"] for j in js if j["finished_at"]] + \
                       [l.get("at") for l in ledger if l.get("model_id") in (model_id, info["id"]) and l.get("at")]
            last = max(finished, key=sort_key) if finished else None
            if running:
                status, tone = f"In use · job #{running[0]['id']}", "blue"
            elif waiting and info["on_mac"]:
                status, tone = f"Kept · job #{waiting[0]['id']} needs it", "blue"
            elif waiting:
                status, tone = f"Downloads before job #{waiting[0]['id']}", "amber"
            else:
                status, tone = "No queued job needs it", "grey"
            if not info["on_mac"] and not waiting:
                continue
            rows.append({"engine": engine, "id": info["id"], "model": info["display"], "size_gb": info["size_gb"],
                         "on_mac": info["on_mac"], "last_used": when(last) if last else "never",
                         "status": status, "tone": tone,
                         "can_delete": info["on_mac"] and not running and not waiting,
                         "delete_note": ("Your Ollama app uses the same model folder, so it loses this model too."
                                         if engine == "ollama" else None)})
        rows.sort(key=lambda r: (not r["on_mac"], -(r["size_gb"] or 0)))
        used = {e: round(sum(r["size_gb"] or 0 for r in rows if r["engine"] == e and r["on_mac"]), 1) for e in ("ollama", "exo")}
        disk = shutil.disk_usage(str(Path.home()))
        return {"rows": rows, "used_gb": round(used["ollama"] + used["exo"], 1), "by_engine": used,
                "limit_gb": folder_limit_gb(), "disk_free_gb": round(disk.free / 1e9, 1),
                "where": {"ollama": str(config.OLLAMA_MODELS).replace(str(Path.home()), "~"),
                          "exo": str(EXO_MODELS).replace(str(Path.home()), "~")}}
    return cached("folder", 15, get)


# ---------- the run in progress ----------

def running_views(titles):
    """[(the running job, its Arena)], and the same for a second frontier run beside it (worker.Beside) when there is
    one. While only the second one is left, it takes the first one's place on the page."""
    lives = [live.read() or {}, live.read(live.SECOND) or {}]
    jobs = sorted(queue.jobs(("running",), limit=2), key=lambda j: j["id"])

    def record_of(j):
        """0 or 1: the live record this job's run is writing (the newer one, if both name it), or None before it has."""
        mine = [(lv.get("started_at") or 0, i) for i, lv in enumerate(lives)
                if lv.get("job_id") == j["id"] and lv.get("step") != "done"]
        return max(mine)[1] if mine else None
    at = {j["id"]: record_of(j) for j in jobs}
    jobs.sort(key=lambda j: 0 if at[j["id"]] is None else at[j["id"]])
    if not jobs:
        return [_arena(None, lives[0], titles)]
    return [_arena(j, lives[at[j["id"]] or 0], titles) for j in jobs]


def running_view(titles):
    return running_views(titles)[0]


def _arena(run, lv, titles):
    """(the running job as the page shows it, its Arena), from the job's row and its live record."""
    job = job_view(run, titles) if run else None
    if job and lv.get("job_id") not in (None, job["id"]):
        lv = {}
    if not job and (lv.get("step") == "done" or lv.get("outcome") == "stopped"):
        lv = {}   # a finished (or emergency-stopped) run has moved to History: the steps and the Arena go empty
                  # until the next job starts
    arena = None
    if lv:
        eng = lv.get("engine") or {}
        arena = {k: lv.get(k) for k in ("job_id", "run_id", "model", "effort", "round_title", "task", "step", "steps",
                                        "started_at", "building_started", "tokens", "speed", "cost_usd", "memory",
                                        "gpu_pct", "cpu_pct", "peaks", "last_activity", "nudges", "streaming", "outcome", "reached",
                                        "outcome_detail", "ended_at", "status", "elapsed_seconds", "sandbox_checks",
                                        "updated_at", "price_source", "intelligence_wrapper", "wrapper_stage",
                                        "agents", "limit_minutes")}
        arena["priced"] = None if "cost_usd" not in lv else lv["cost_usd"] is not None
        if lv.get("step") == "done" and lv.get("cost_usd") is None:   # a price found after the run fills the gap
            later = priced_later(read_ledger()).get(lv.get("run_id"))
            if later:
                arena.update(cost_usd=later["cost_usd"], priced=True, priced_later=True,
                             price_source=later.get("price_source"))
        arena["effort_label"] = EFFORTS.get(lv.get("effort"), lv.get("effort"))
        arena["context_label"] = ctx_label(lv.get("context_tokens"))
        arena["engine"] = {"name": eng.get("name"), "version": eng.get("version"), "backend": eng.get("backend")}
        arena["live"] = bool(job) and lv.get("step") != "done"
    return job, arena


def state():
    """Everything the page shows. Each part is read on its own: a part that fails is left empty and named in
    "errors" (the folder and discovery panels show it), so one broken part can't stop the dashboard loading. The app
    waits for this call to answer before it shows the page."""
    errors = {}

    def part(name, fn, empty):
        try:
            return fn()
        except Exception as e:
            errors[name] = f"{type(e).__name__}: {e}"
            print(f"dashboard: couldn't read {name}: {errors[name]}", file=sys.stderr, flush=True)
            return empty(errors[name]) if callable(empty) else empty

    titles = part("prompts", prompt_titles, {})
    ledger = part("ledger", read_ledger, [])
    views = part("running", lambda: running_views(titles), [(None, None)])
    job, arena = views[0]
    now = time.time()
    out = {
        "now": now, "machine": part("machine", machine, {}), "engines": part("engines", engines_info, {}),
        "upload": part("upload", upload_info, {}), "schedule": part("schedule", schedule_info, {}),
        "milestones": MILESTONES, "running": job, "arena": arena,
        "beside": {"running": views[1][0], "arena": views[1][1]} if len(views) > 1 else None,
        "waiting": part("waiting", lambda: waiting_jobs(titles), []),
        "history": part("history", lambda: history(titles, ledger), []), "lifetime": part("lifetime", lambda: lifetime(ledger), {}),
        "folder": part("folder", lambda: model_folder(titles, ledger), lambda e: {"error": e}),
        "discovery": part("discovery", discovery_view, lambda e: {"error": e}),
        "intelligence_wrapper_on": part("wrapper switch", queue.wrapper_on, False),
        "idle_stop_min": config.IDLE_STOP_MIN, "worker": part("worker", worker.status, {}), "project": str(config.PROJECT), "data": str(config.DATA), "contexts": [{"tokens": c, "label": ctx_label(c)} for c in CONTEXTS],
    }
    if errors:
        out["errors"] = errors
    return out


# ---------- actions ----------

def delete_model(engine, model_id):
    """Delete a model the queue doesn't need. Ollama deletes through the pipeline's own server, which keeps files
    another model shares; exo's model folder is removed, and only inside ~/.exo/models."""
    for j in queue.jobs(queue.OPEN, limit=500):
        if engine_of(j["model"], j["engine"]) == engine and model_info(j["model"], engine)["id"] == model_info(model_id, engine)["id"]:
            return False, f"job #{j['id']} needs this model"
    if engine == "ollama":
        from .engines import ollama
        if not ollama.is_up():
            ollama.start()
        ollama.api("DELETE", "/api/delete", {"model": ollama.canonical(model_id)})
    elif engine == "exo":
        from .engines import exo
        target = (EXO_MODELS / model_id.replace("/", "--")).resolve()
        if target.parent != EXO_MODELS.resolve() or not target.is_dir():
            return False, "that isn't a model folder inside ~/.exo/models"
        if exo.model_processes():
            return False, "exo has a model loaded; try again when no run is using it"
        shutil.rmtree(target)
    else:
        return False, "unknown engine"
    with _cache_lock:
        for k in [k for k in _cache if k.startswith("model:") or k == "folder"]:
            _cache.pop(k, None)
    return True, None


_stop_lock = threading.Lock()


def act(path, body):
    m = re.fullmatch(r"/api/jobs/(\d{1,19})/(move|context|retry|wrapper|wrapped-copy|remove-wrapped-copy|reveal-wrapped)", path)
    if m:
        jid, what = int(m.group(1)), m.group(2)
        if not 0 < jid < 2**63:
            return 400, {"error": "Invalid job number"}
        if what == "move":
            ok, why = queue.move(jid, body.get("where"), skip=models.checker())
        elif what == "context":
            j = queue.get(jid)
            if not j or engine_of(j["model"], j["engine"]) != "ollama":
                return 400, {"error": "only Ollama jobs can change context; exo uses the model's own"}
            tokens = int(body.get("tokens") or 0)
            if tokens not in CONTEXTS:
                return 400, {"error": f"choose one of {CONTEXTS}"}
            ok, why = queue.set_context(jid, tokens)
        elif what == "wrapper":
            if not isinstance(body.get("enabled"), bool):
                return 400, {"error": "Choose true or false for enabled"}
            ok, why = queue.set_intelligence_wrapper(jid, body["enabled"])
        elif what == "wrapped-copy":
            ok, why = queue.queue_wrapped_copy(jid)
            if ok:
                return 200, {"ok": True, "job_id": ok}
        elif what == "remove-wrapped-copy":
            ok, why = queue.cancel_wrapped_copy(jid)
        elif what == "reveal-wrapped":
            if body:
                return 400, {"error": "The job number alone identifies the archive"}
            archive = wrapped_job_zip(queue.get(jid))
            if not archive:
                return 409, {"error": "There is no completed local trial archive for this job"}
            try:
                subprocess.run(["/usr/bin/open", "-R", str(archive)], check=True, timeout=5)
            except (OSError, subprocess.SubprocessError):
                return 409, {"error": "Finder could not show the local archive"}
            return 200, {"ok": True}
        else:
            ok, why = queue.retry(jid, top=True)
        return (200, {"ok": True}) if ok else (409, {"error": why})
    if path == "/api/settings":
        ok, out = save_settings(body)
        return (200, out) if ok else (400, {"error": out})
    if path == "/api/publish/step":
        from . import cloudflare
        ok, why = cloudflare.start(body.get("step"))
        return (200, {"ok": True}) if ok else (409, {"error": why})
    if path == "/api/publish/account":
        from . import cloudflare
        ok, why = cloudflare.pick_account(str(body.get("id") or ""))
        return (200, cloudflare.status()) if ok else (400, {"error": why})
    m = re.fullmatch(r"/api/frontier/((?:chatgpt|claude|google)(?:-[2-9])?)/(sign-in|code|cancel|sign-out|add|rename|remove)",
                     path)
    if m:
        ok, out = frontier_action(m.group(1), m.group(2), body)
        return (200, out) if ok else (409, {"error": out})
    m = re.fullmatch(r"/api/settings/(upload|hf)-token", path)
    if m:
        ok, out = token_action(m.group(1), body)
        if m.group(1) == "hf":
            from . import usage
            usage.forget("huggingface")   # the account it reads may have changed
        return (200, out) if ok else (400, {"error": out})
    if path == "/api/models/switch":
        try:
            moved = models.switch(body.get("key"), body.get("on"))
        except ValueError as e:
            return 400, {"error": str(e)}
        with _cache_lock:
            _cache.clear()   # the queue and discovery views show the switch at once
        return 200, dict(models_list(), moved=moved)
    if path == "/api/models/delete":
        ok, why = delete_model(body.get("engine"), body.get("id") or "")
        return (200, {"ok": True}) if ok else (409, {"error": why})
    if path == "/api/worker/start":
        ok, why = worker.start_from_button()
        return (200, {"ok": True, "pid": why}) if ok else (409, {"error": why})
    if path == "/api/worker/stop-after":
        if not isinstance(body.get("on"), bool):
            return 400, {"error": "say on: true or false"}
        ok, why = worker.set_stop_after(body["on"])
        return (200, {"ok": True}) if ok else (409, {"error": why})
    if path == "/api/worker/emergency-stop":
        with _stop_lock:   # one at a time; a second press while one runs waits for it
            ok, why = worker.emergency_stop(log=lambda m: None)
        return (200, {"ok": True, **why}) if ok else (409, {"error": why})
    return 404, {"error": "not found"}


# ---------- the server ----------

class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "ModelWarsDashboard"

    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(data)))
        self.send_header("cache-control", "no-store")
        self.send_header("x-content-type-options", "nosniff")
        self.send_header("referrer-policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def _host_ok(self):
        host = (self.headers.get("host") or "").lower()
        return host in (f"127.0.0.1:{self.server.server_address[1]}", f"localhost:{self.server.server_address[1]}")

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "forbidden"})
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        if path == "/api/state":
            try:
                return self._send(200, state())
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        if path == "/api/settings":
            try:
                return self._send(200, settings_view())
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        if path == "/api/usage":
            try:
                return self._send(200, usage_view(fresh="fresh=1" in self.path))
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        if path == "/api/models":
            try:
                return self._send(200, models_list())
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        if path == "/api/setup-prompt":
            from . import setup_prompts
            mode = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("for", [""])[0]
            if mode not in setup_prompts.FILES:
                return self._send(400, {"error": "say which: off, cloudflare or site"})
            try:
                text = setup_prompts.prompt(mode, f"http://127.0.0.1:{self.server.server_address[1]}")
                return self._send(200, {"for": mode, "text": text})
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        if path == "/api/publish":
            from . import cloudflare
            try:
                return self._send(200, cloudflare.status(fresh="fresh=1" in self.path))
            except Exception as e:
                return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok() or self.headers.get("x-mwp-dashboard") != "1" \
                or not (self.headers.get("content-type") or "").startswith("application/json"):
            return self._send(403, {"error": "forbidden"})
        n = int(self.headers.get("content-length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}") if n <= 10000 else None
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self._send(400, {"error": "the body must be a JSON object"})
        try:
            code, out = act(self.path.split("?")[0], body)
        except Exception as e:
            code, out = 500, {"error": f"{type(e).__name__}: {e}"}
        return self._send(code, out)


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve(port=PORT, log=print):
    srv = Server(("127.0.0.1", port), Handler)
    threading.Thread(target=machine, daemon=True).start()  # the hardware lookup is slow; start it now
    log(f"Model Wars dashboard: http://127.0.0.1:{port}/")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
