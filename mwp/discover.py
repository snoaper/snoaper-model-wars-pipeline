"""Model discovery: every morning in `mw daily`, or by hand with `mw discover`.

1. Find. Ollama's library lists every model, newest first (sorted by when each was added), a page at a time. A
   model added in the last DISCOVER_DAYS days (about six months) that discovery hasn't settled yet is a candidate,
   whatever sort it is. Its release date is when it was added to Ollama's library: the page shows only each model's
   last update, so the date is the earliest update among it and every model above it, which were all added after it.
   Each model gets a type (kind()): an LLM, a speech, image or video maker, a decision model or an embedding model.
2. Skip what can't run here, with the reason: models that aren't LLMs (they can't write a round's code), that only
   run in Ollama's cloud, that can't call tools, or whose smallest 4-bit build doesn't fit in this Mac's memory.
3. Pick a build: the largest size that fits; at about the same size, an MLX build (NVFP4, MXFP4) before a 4-bit GGUF.
   If Hugging Face's mlx-community has a 4-bit MLX build of the same model and size, exo runs that instead (exo is
   preferred, because it can split a model across Macs), unless exo can't run its architecture. The Ollama build is
   kept as the fallback.
4. A build that needs a newer Ollama than this Mac has waits, and is checked again each morning; the next newest
   model goes ahead. So does one that doesn't fit in what's left of the model folder.
5. Download it, then put a short test task (prompts/smoke-counter.md: create index.html, list it, reply DONE; never
   uploaded) at the top of the queue, at the effort its rounds will use.
6. When the test is done (on_job_finished, which the worker calls after every job): it passed if the run completed,
   created index.html (so its tool calls worked), reported its tokens and got the effort it was sent. Then every
   round is queued: the first look (two rounds per category: those with the most results on snoaper.uk, on a tie
   the newer round) goes to the front, newest release first; the other rounds join the back of the queue. If the
   test failed on exo, the Ollama build is downloaded and tested; if that passes, exo is noted as unable to run that
   architecture. If it failed on Ollama, the model is marked failed, with the reason, and no rounds are queued.

A model that was already run by hand isn't tested again: its finished job stands in for the test, and its other
rounds are queued with the same build, engine and effort.

At most NEW_PER_DAY new models start their test each morning, so one morning can't fill the queue for a week; the
rest wait for later mornings, newest first. Everything is kept in the `models` table of data/queue.db.

Frontier models (frontier_daily) are found the same way, for each plan signed in under Settings > Sign-ins: the
models its CLI offers (Codex's catalog for ChatGPT; OpenRouter's Anthropic list for Claude), released in the last
DISCOVER_DAYS days, newest first, with release dates from OpenRouter. Nothing is downloaded: each gets the same test
task, then its rounds, on its provider's servers. Their key in the models table is "<plan>:<model id>", and up to
NEW_PER_DAY start their test each morning per plan. Google waits until Antigravity runs are built.
"""
import datetime as dt
import html
import json
import os
import re
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config, queue
from . import models as switches   # the Models list's on/off switches (discover.models() is this file's own)

DISCOVER_DAYS = int(os.environ.get("MWP_DISCOVER_DAYS", "183"))   # about six months
LIBRARY_PAGES = 30              # at most this many pages of Ollama's library (20 models a page) are read
NEW_PER_DAY = int(os.environ.get("MWP_NEW_MODELS_PER_DAY", "2"))
MACOS_RESERVE_GB = 8            # left for macOS and the apps, on top of the run's own working room
OLLAMA_SITE = os.environ.get("MWP_OLLAMA_SITE", "https://ollama.com")
OLLAMA_REGISTRY = os.environ.get("MWP_OLLAMA_REGISTRY", "https://registry.ollama.ai")
HF = os.environ.get("MWP_HF_SITE", "https://huggingface.co")
SMOKE_PROMPT = config.PROJECT / "prompts" / "smoke-counter.md"
SITE_PROMPTS = config.PROJECT / "prompts" / "site"
EXO_FAILED = config.DATA / "exo-failed-architectures.json"
SMOKE_PRIORITY = 1_000_000_000  # a test task goes ahead of everything
SMOKE_TIMEOUT_MIN = 30
FIRST_LOOKS_PER_CATEGORY = 2
TEST_SOURCE = "discovery test: "
UA = {"user-agent": "model-wars-pipeline (+https://github.com/snoaper/snoaper-model-wars-pipeline)"}
SCHEMA = """
CREATE TABLE IF NOT EXISTS models (
    key TEXT PRIMARY KEY,          -- the Ollama library name, e.g. muse-glimmer-1.5
    released TEXT,                 -- YYYY-MM-DD, when it was added to Ollama's library
    rank INTEGER,                  -- its place in that list on the morning it was found (0 = newest)
    found_at TEXT NOT NULL,
    status TEXT NOT NULL,          -- waiting, skipped, testing, queued, failed
    detail TEXT,
    engine TEXT,                   -- exo or ollama: the engine it's tested and queued on
    model_id TEXT,                 -- the exact build
    effort TEXT,
    fallback TEXT,                 -- JSON: the Ollama build to try if exo fails its test
    size_gb REAL,
    capabilities TEXT,             -- JSON list from Ollama: tools, thinking, vision …
    description TEXT,              -- Ollama's one-line description of it
    test_job INTEGER,
    jobs TEXT,                     -- JSON list of the round jobs queued
    updated_at TEXT
);
"""
SETTLED = ("testing", "queued", "failed", "skipped")


class DiscoveryError(RuntimeError):
    pass


# ---------- reading the listings ----------

def _get(url, accept=None, timeout=30, part=False):
    headers = dict(UA)
    if accept:
        headers["accept"] = accept
    if part:
        headers["hx-request"] = "true"   # the page's own "load more" asks this way, and gets that page's list
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as r:
            return r.read()
    except (urllib.error.URLError, OSError) as e:
        raise DiscoveryError(f"couldn't read {url}: {getattr(e, 'reason', e)}")


def _json(url, accept=None):
    try:
        return json.loads(_get(url, accept))
    except ValueError:
        raise DiscoveryError(f"{url} didn't send JSON")


CAPS = ("tools", "thinking", "vision", "audio", "embedding", "decision", "cloud")


def kind(capabilities, description=""):
    """What sort of model it is, for the Models list: {"type", "reads", "makes", "rounds"}. type is LLM (writes text
    and code), Audio (makes speech or sound), Image or Video (makes pictures or video), Decision (scores and picks
    answers) or Embedding (turns text into numbers). rounds: whether it can do Model Wars rounds at all."""
    caps, d = set(capabilities or []), (description or "").lower()
    if "embedding" in caps:
        t, makes = "Embedding", "numbers that stand for its input, for search"
    elif "decision" in caps:
        t, makes = "Decision", "choices, yes/no answers and scores"
    elif re.search(r"text[- ]to[- ](speech|audio|music)|\btts\b|speech synthesis|generates? (speech|music|audio)", d):
        t, makes = "Audio", "speech or sound"
    elif re.search(r"text[- ]to[- ]video|video generation|generates? videos?", d):
        t, makes = "Video", "video"
    elif re.search(r"text[- ]to[- ]image|image generation|generates? images?", d):
        t, makes = "Image", "pictures"
    else:
        t, makes = "LLM", "text and code" + (" and speech" if "audio" in caps and "speech" in d else "")
    reads = ["text"] + (["images"] if "vision" in caps else []) \
        + (["video"] if "vision" in caps and "video" in d else []) + (["audio"] if "audio" in caps else [])
    return {"type": t, "reads": reads, "makes": makes, "rounds": t == "LLM"}


NOT_LLM = {"Embedding": "it's an embedding model: it turns text into numbers for search, and can't write anything",
           "Decision": "it's a decision model: it scores and picks answers, and can't write a round's code",
           "Audio": "it makes speech or sound, and can't write a round's code",
           "Image": "it makes pictures, and can't write a round's code",
           "Video": "it makes video, and can't write a round's code"}


def parse_library(page):
    """Ollama's search page, newest first -> [{"name", "updated", "released", "rank", "capabilities", "sizes",
    "cloud_only", "description"}]. released is the earliest update date among this model and every model above it."""
    out, earliest = [], None
    for item in re.findall(r"<li\b[^>]*>(.*?)</li>", page, re.S):
        m = re.search(r'href="/library/([a-z0-9][a-z0-9._-]*)"', item)
        if not m:
            continue
        when = re.search(r'title="Updated ([A-Z][a-z]+ \d{1,2}, \d{4})"', item)
        try:
            updated = dt.datetime.strptime(when.group(1), "%B %d, %Y").date() if when else None
        except ValueError:
            updated = None
        if updated and (earliest is None or updated < earliest):
            earliest = updated
        chips = [html.unescape(c).strip().lower() for c in re.findall(r"<span[^>]*rounded-md[^>]*>([^<]+)</span>", item)]
        caps = [c for c in chips if c in CAPS]
        sizes = [c for c in chips if re.fullmatch(r"e?[0-9.]+[bmk](-a[0-9.]+b)?", c)]
        about = re.search(r"<p\b[^>]*>(.*?)</p>", item, re.S)
        out.append({"name": m.group(1), "updated": updated.isoformat() if updated else None,
                    "released": earliest.isoformat() if earliest else None, "rank": len(out),
                    "capabilities": [c for c in caps if c != "cloud"], "sizes": sizes,
                    "cloud_only": "cloud" in caps and not sizes,
                    "description": " ".join(html.unescape(re.sub(r"<[^>]+>", "", about.group(1))).split()) if about else ""})
    return out


def library(days=None):
    """Every model in Ollama's library added in the last `days` days (DISCOVER_DAYS), newest first, read a page at a
    time, plus the first one older than that. Release dates and ranks run across all the pages."""
    days = DISCOVER_DAYS if days is None else days
    out, seen, earliest = [], set(), None
    for n in range(1, LIBRARY_PAGES + 1):
        page = _get(OLLAMA_SITE + "/search?o=newest" + (f"&page={n}" if n > 1 else ""), part=True)
        items = [m for m in parse_library(page.decode("utf-8", "replace")) if m["name"] not in seen]
        if not items:
            break
        for m in items:
            if m["updated"] and (earliest is None or m["updated"] < earliest):
                earliest = m["updated"]
            m["released"], m["rank"] = earliest, len(out)
            seen.add(m["name"])
            out.append(m)
        if earliest and not _recent(earliest, days):
            break                                   # everything further down was added earlier still
    return out


def parse_tags(page, name):
    return sorted({t for t in re.findall(r'href="/library/' + re.escape(name) + r':([A-Za-z0-9._-]+)"', page)
                   if t != "latest" and "cloud" not in t})


def quant_of(cfg, tag=""):
    """The weight format of an Ollama build: nvfp4, mxfp4, q4 (a 4-bit GGUF), or None for anything else. Safetensors
    builds often leave file_type empty, so the tag (26b-nvfp4) decides then."""
    ft = str(cfg.get("file_type") or "").lower()
    if not ft:
        m = re.search(r"(?<![a-z0-9])(nvfp4|mxfp4|q4[a-z0-9_]*|int4)(?![a-z0-9])", tag.lower())
        ft = m.group(1) if m else ""
    if ft in ("nvfp4", "mxfp4"):
        return ft
    if ft.startswith("q4") or ft == "int4":
        return "q4"
    return None


def ollama_builds(name):
    """Every tagged build of an Ollama model: [{"tag", "size_gb", "quant", "requires", "capabilities"}]."""
    tags = parse_tags(_get(f"{OLLAMA_SITE}/library/{name}/tags").decode("utf-8", "replace"), name)
    accept = "application/vnd.docker.distribution.manifest.v2+json"
    builds = []
    for tag in tags:
        try:
            man = _json(f"{OLLAMA_REGISTRY}/v2/library/{name}/manifests/{tag}", accept)
            cfg = _json(f"{OLLAMA_REGISTRY}/v2/library/{name}/blobs/{man['config']['digest']}")
        except (DiscoveryError, KeyError, TypeError):
            continue
        size = sum(int(l.get("size") or 0) for l in man.get("layers") or []) / 1e9
        builds.append({"tag": tag, "size_gb": round(size, 1), "quant": quant_of(cfg, tag),
                       "requires": cfg.get("requires"), "capabilities": cfg.get("capabilities") or []})
    return builds


QUANT_ORDER = {"nvfp4": 0, "mxfp4": 1, "q4": 2}


def pick_build(builds, limit_gb):
    """The largest 4-bit build that fits; at about the same size (within 20%), MLX before GGUF.
    Returns (build, None) or (None, why)."""
    four_bit = [b for b in builds if b["quant"]]
    if not four_bit:
        return None, "it has no 4-bit build to run"
    fits = [b for b in four_bit if b["size_gb"] <= limit_gb]
    if not fits:
        smallest = min(b["size_gb"] for b in four_bit)
        return None, f"too big for this Mac: its smallest 4-bit build is {smallest} GB; up to {limit_gb} GB fits"
    biggest = max(b["size_gb"] for b in fits)
    near = [b for b in fits if b["size_gb"] >= 0.8 * biggest]
    return min(near, key=lambda b: (QUANT_ORDER[b["quant"]], -b["size_gb"])), None


def size_token(text):
    """The parameter size in a tag or repo name (30b, 26b-a5b, e4b …), lowercased, or None."""
    m = re.search(r"(?<![a-z0-9.])(e?[0-9]+(?:\.[0-9]+)?b(?:-a[0-9.]+b)?)(?![a-z0-9])", text.lower())
    return m.group(1) if m else None


def _slug(text):
    return re.sub(r"[^a-z0-9.]+", "-", text.lower()).strip("-")


def after_name(repo, name):
    """What follows an Ollama model's name in a Hugging Face repo name (hyphens ignored, so medgemma2 matches
    medgemma-2-…), or None when the repo is another model (flint is not flint-1.1)."""
    repo, target = _slug(repo), re.sub(r"[^a-z0-9.]", "", name.lower())
    i = j = 0
    while j < len(target):
        if i >= len(repo):
            return None
        if repo[i] == target[j]:
            i, j = i + 1, j + 1
        elif repo[i] == "-":
            i += 1
        else:
            return None
    rest = repo[i:]
    if rest and not rest.startswith("-"):
        return None
    return rest.strip("-")


def mlx_build(name, tag, limit_gb):
    """A 4-bit MLX build of the same model and size on Hugging Face's mlx-community, for exo, or None."""
    want = size_token(tag)
    if not want:
        return None
    try:
        found = _json(f"{HF}/api/models?" + urllib.parse.urlencode(
            {"author": "mlx-community", "search": name, "sort": "createdAt", "direction": "-1", "limit": "40",
             "full": "true", "config": "true"}))
    except DiscoveryError:
        return None
    for m in found:
        rid = m.get("id") or ""
        rest = after_name(rid.split("/", 1)[-1], name)
        # a plain 4-bit build named for the same size: 30b-4bit, 30b-mlx-4bit, 26b-a4b-it-4bit
        if rest is None or not re.fullmatch(r"(e?[0-9.]+b)(-a[0-9.]+b)?(-(mlx|it|instruct))*-4bit", rest):
            continue
        if size_token(rest).split("-")[0] != want.split("-")[0]:
            continue
        licence = [t[len("license:"):] for t in m.get("tags") or [] if t.startswith("license:")]
        if not licence:
            continue
        try:
            info = _json(f"{HF}/api/models/{rid}?blobs=true")
        except DiscoveryError:
            continue
        size = round(sum(int(s.get("size") or 0) for s in info.get("siblings") or []) / 1e9, 1)
        if size and size <= limit_gb:
            return {"id": rid, "size_gb": size, "architecture": (m.get("config") or {}).get("model_type"),
                    "licence": licence[0]}
    return None


# ---------- this Mac ----------

def memory_limit_gb():
    """The biggest model that can run here: all memory less the run's working room and what macOS needs."""
    try:
        total = int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True).stdout.strip()) / 1e9
    except (OSError, ValueError):
        total = 48 * 2 ** 30 / 1e9
    return round(total - config.MEMORY_HEADROOM_GB - MACOS_RESERVE_GB, 1)


def _size_of(path):
    total = 0
    for root, _, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def folder_room_gb():
    """What's left of the model folder limit (Ollama's and exo's model folders together)."""
    limit = float(os.environ.get("MWP_MODEL_FOLDER_LIMIT_GB") or config.settings()["model_folder_limit_gb"])
    used = (_size_of(config.OLLAMA_MODELS / "blobs") + _size_of(Path.home() / ".exo" / "models")) / 1e9
    return round(limit - used, 1), limit


def ollama_version():
    from .engines import ollama
    v = ollama.version()
    if v:
        return v
    try:
        out = subprocess.run([str(config.OLLAMA_BIN), "--version"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"(\d+\.\d+\.\d+)", out)
    return m.group(1) if m else None


def _ver(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3]) or (0,)


def exo_failed():
    try:
        return json.loads(EXO_FAILED.read_text())
    except (FileNotFoundError, ValueError):
        return {}


# ---------- the models table ----------

def _db():
    db = queue.connect()
    db.executescript(SCHEMA)
    if "description" not in {c[1] for c in db.execute("PRAGMA table_info(models)")}:
        db.execute("ALTER TABLE models ADD COLUMN description TEXT")    # added December 2026
    return db


def get(key):
    with _db() as db:
        r = db.execute("SELECT * FROM models WHERE key = ?", (key,)).fetchone()
        return dict(r) if r else None


def save(key, **fields):
    fields = {k: (json.dumps(v) if isinstance(v, (list, dict)) else v) for k, v in fields.items()}
    fields["updated_at"] = queue.now_iso()
    with _db() as db:
        if db.execute("SELECT 1 FROM models WHERE key = ?", (key,)).fetchone():
            sets = ", ".join(f"{k} = ?" for k in fields)
            db.execute(f"UPDATE models SET {sets} WHERE key = ?", (*fields.values(), key))
        else:
            fields.setdefault("found_at", queue.now_iso())
            fields.setdefault("status", "waiting")
            cols = ", ".join(["key", *fields])
            db.execute(f"INSERT INTO models ({cols}) VALUES ({', '.join('?' * (len(fields) + 1))})",
                       (key, *fields.values()))


def models():
    with _db() as db:
        return [dict(r) for r in db.execute("SELECT * FROM models ORDER BY released DESC, rank ASC")]


# ---------- deciding ----------

def _recent(released, days):
    return bool(released) and (dt.date.today() - dt.date.fromisoformat(released)).days <= days


def _by_hand(name):
    """Jobs already run for this Ollama model (any of its tags, or an exo build of it), not by discovery."""
    out = []
    for j in queue.jobs(limit=2000):
        if j["intelligence_wrapper"] or (j["source"] or "").startswith("discovery"):
            continue
        model = j["model"].lower()
        if model.startswith(name + ":") or (model.startswith("mlx-community/")
                                            and after_name(model.split("/", 1)[1], name)):
            out.append(dict(j))
    return out


def queue_engine(job):
    if job["engine"] in ("exo", "ollama"):
        return job["engine"]
    return "exo" if "/" in job["model"] else "ollama"


def decide(m, limit_gb, local_ollama, failed_archs, no_exo=False):
    """One model from the listing -> a decision: {"action": "test" | "adopt" | "wait" | "skip" | "fail", "why", …}."""
    d = {"key": m["name"], "released": m["released"], "rank": m["rank"], "capabilities": m["capabilities"],
         "description": m.get("description") or ""}
    k = kind(m["capabilities"], m.get("description"))
    if not k["rounds"]:
        return dict(d, action="skip", why=NOT_LLM[k["type"]])
    if m["cloud_only"]:
        return dict(d, action="skip", why="it only runs in Ollama's cloud, not on this Mac")
    if "tools" not in m["capabilities"]:
        return dict(d, action="skip", why="it can't call tools, so it can't work in Codex")
    earlier = _by_hand(m["name"])
    good = [j for j in earlier if j["status"] == "done" and j["result"] == "complete" and j["prompt_kind"] != "test"]
    if good:
        j = max(good, key=lambda j: j["id"])
        return dict(d, action="adopt", engine=queue_engine(j), model_id=j["model"], effort=j["effort"],
                    why=f"already run by hand (job #{j['id']} completed), so its other rounds are queued with the "
                        f"same build, {j['model']}")
    bad = [j for j in earlier if j["status"] == "failed" and j["prompt_kind"] != "test"]
    if bad:
        j = max(bad, key=lambda j: j["id"])
        return dict(d, action="fail", why=f"it failed when run by hand (job #{j['id']}): {j['detail'] or 'no reason given'}")
    try:
        builds = ollama_builds(m["name"])
    except DiscoveryError as e:
        return dict(d, action="wait", why=f"{e}; checked again next morning")
    build, why = pick_build(builds, limit_gb)
    if not build:
        return dict(d, action="skip", why=why)
    if build["capabilities"] and "tools" not in build["capabilities"]:   # older builds list none: the listing decides
        return dict(d, action="skip", why=f"its {build['tag']} build can't call tools")
    ollama = {"engine": "ollama", "model_id": f"{m['name']}:{build['tag']}", "size_gb": build["size_gb"]}
    too_old = bool(build["requires"]) and _ver(build["requires"]) > _ver(local_ollama)
    needs = f"its Ollama build needs Ollama {build['requires']}; this Mac has {local_ollama or 'no Ollama'}"
    mlx = mlx_build(m["name"], build["tag"], limit_gb)
    if mlx and no_exo:
        mlx = dict(mlx, architecture=f"{mlx['architecture']}, which failed its test here")
    elif mlx and mlx["architecture"] not in config.EXO_UNSUPPORTED_ARCHITECTURES and mlx["architecture"] not in failed_archs:
        return dict(d, action="test", engine="exo", model_id=mlx["id"], size_gb=mlx["size_gb"],
                    fallback=None if too_old else ollama,
                    why=f"exo, with mlx-community's 4-bit build ({mlx['size_gb']} GB, {mlx['licence']} licence); "
                        + (needs + ", so there's no fallback" if too_old else f"{ollama['model_id']} on Ollama if it fails"))
    if too_old:
        # Keep saying exo couldn't run it: the next look reads that from the detail, so exo isn't tried again.
        lead = "exo couldn't set it up earlier, and " if mlx and no_exo else ""
        return dict(d, action="wait", why=f"{lead}{needs}. Checked again each morning")
    reason = f"exo can't run its architecture ({mlx['architecture']})" if mlx else "no 4-bit MLX build for exo"
    return dict(d, action="test", engine="ollama", model_id=ollama["model_id"], size_gb=build["size_gb"],
                fallback=None, why=f"Ollama, {build['tag']} ({build['size_gb']} GB, {build['quant']}); {reason}")


def plan(log=print):
    """Read the listings and decide, downloading and queueing nothing. Newest release first."""
    limit_gb = memory_limit_gb()
    local = ollama_version()
    failed_archs = exo_failed()
    out = []
    for m in library():
        if not _recent(m["released"], DISCOVER_DAYS):
            continue
        row = get(m["name"])
        if row and row["status"] == "testing" and not row["test_job"]:
            row = None                                   # its download was cut off: start again
        if row and row["status"] == "testing" and row["test_job"]:
            job = queue.get(row["test_job"])
            if job and job["status"] not in queue.OPEN:
                on_job_finished(row["test_job"], log)   # its test ended without the worker's hook (blocked, cancelled)
                row = get(m["name"])
        if row and row["status"] in SETTLED:
            out.append({"key": m["name"], "released": m["released"], "rank": m["rank"], "action": "settled",
                        "capabilities": m["capabilities"], "description": m.get("description") or "",
                        "why": f"{row['status']}: {row['detail'] or ''}".strip()})
            continue
        out.append(decide(m, limit_gb, local, failed_archs,
                          no_exo=bool(row and (row["detail"] or "").startswith(("exo failed its test",
                                                                                 "exo couldn't set it up")))))
    return out


# ---------- acting ----------

def _engine(name):
    from .engines import exo, ollama
    return {"exo": exo, "ollama": ollama}[name]


def _download(engine, model_id, log):
    """Download a build if it isn't here yet. Returns the efforts the engine offers for it."""
    eng = _engine(engine)
    was_up = eng.is_up()
    if not was_up:
        eng.start()
    try:
        if not eng.is_downloaded(model_id):
            log(f"discovery: downloading {model_id} for {engine} …")
            t0 = time.time()
            eng.download(model_id)
            log(f"discovery: downloaded {model_id} in {round((time.time() - t0) / 60, 1)} min")
        return eng.describe(model_id).get("efforts") or []
    finally:
        if not was_up:
            eng.stop()


def pick_effort(efforts):
    """High when the model offers it (it thinks), else the only setting it has."""
    return "high" if "high" in efforts else (efforts[0] if efforts else "none")


def _queue_test(key, engine, model_id, effort, released, log):
    jid, why = queue.add(model_id, str(SMOKE_PROMPT), effort, engine=engine, timeout_min=SMOKE_TIMEOUT_MIN,
                         priority=SMOKE_PRIORITY, source=TEST_SOURCE + key, again=True, released=released)
    if not jid:
        raise DiscoveryError(f"couldn't queue its test task: {why}")
    log(f"discovery: {key}: test task queued as job #{jid} ({engine}, {model_id}, effort {effort})")
    return jid


def start_test(d, log=print):
    """Download the chosen build and queue its test task. Returns the job id."""
    room, limit = folder_room_gb()
    if d["size_gb"] > room:
        save(d["key"], released=d["released"], rank=d["rank"], status="waiting", capabilities=d["capabilities"],
             description=d.get("description"), detail=f"the model folder is full: it needs {d['size_gb']} GB and {max(room, 0)} GB is left of "
                    f"{limit:g} GB. Checked again each morning")
        raise DiscoveryError("the model folder is full")
    save(d["key"], released=d["released"], rank=d["rank"], status="testing", engine=d["engine"],
         model_id=d["model_id"], size_gb=d["size_gb"], fallback=d.get("fallback"), capabilities=d["capabilities"],
         description=d.get("description"), test_job=None, detail="downloading")
    try:
        efforts = _download(d["engine"], d["model_id"], log)
    except Exception as e:
        if d["engine"] == "exo":
            # exo couldn't take it (an architecture it doesn't know fails here): its Ollama build, now or later.
            if d.get("fallback"):
                log(f"discovery: exo couldn't set up {d['model_id']} ({e}); trying {d['fallback']['model_id']} on Ollama")
                return start_test(dict(d, **d["fallback"], fallback=None), log)
            save(d["key"], status="waiting", detail=f"exo couldn't set it up ({e}). Its Ollama build needs a newer "
                                                    "Ollama than this Mac has; checked again each morning")
            raise DiscoveryError(f"exo couldn't set up {d['model_id']}: {e}")
        save(d["key"], status="waiting", detail=f"its download failed ({e}); tried again next morning")
        raise DiscoveryError(f"the download of {d['model_id']} failed: {e}")
    effort = pick_effort(efforts)
    jid = _queue_test(d["key"], d["engine"], d["model_id"], effort, d["released"], log)
    save(d["key"], test_job=jid, effort=effort, detail=f"test task: job #{jid}")
    return jid


def daily(log=print, dry_run=False, new_per_day=None):
    """The morning step. Holds the run lock, so downloads never overlap a run. Returns the decisions."""
    new_per_day = NEW_PER_DAY if new_per_day is None else new_per_day
    if dry_run:
        return _daily(log, True, new_per_day)
    from . import worker
    with worker.run_lock(wait_s=0, log=log) as got:
        if not got:
            log("discovery: a run is in progress, so discovery waits for the next morning (downloads never overlap a run)")
            return []
        return _daily(log, False, new_per_day)


def _daily(log, dry_run, new_per_day):
    try:
        decisions = plan(log)
    except DiscoveryError as e:
        log(f"discovery: couldn't read Ollama's library ({e}); tried again next morning")
        return []
    started = 0
    for d in decisions:
        if d["action"] == "settled":
            if not dry_run:   # keep what sort of model it is up to date (rows found before types were kept)
                save(d["key"], capabilities=d["capabilities"], description=d["description"])
            continue
        line = f"discovery: {d['key']} (out {d['released']}): {d['action']}, {d['why']}"
        if switches.is_off(key=d["key"], model_id=d.get("model_id")):
            log(f"discovery: {d['key']} is switched off in Models, so it's left alone")
            continue
        if dry_run:
            log(line)
            continue
        if d["action"] in ("skip", "wait", "fail"):
            save(d["key"], released=d["released"], rank=d["rank"], capabilities=d["capabilities"], detail=d["why"],
                 description=d["description"], status={"skip": "skipped", "wait": "waiting", "fail": "failed"}[d["action"]])
            log(line)
            continue
        if d["action"] == "adopt":
            save(d["key"], released=d["released"], rank=d["rank"], capabilities=d["capabilities"], engine=d["engine"],
                 description=d["description"], model_id=d["model_id"], effort=d["effort"], status="testing")
            ids = queue_rounds(get(d["key"]), log)
            save(d["key"], status="queued", jobs=ids, detail=f"{d['why']}: {len(ids)} rounds queued")
            log(f"{line}: {len(ids)} rounds queued")
            continue
        if started >= new_per_day:
            save(d["key"], released=d["released"], rank=d["rank"], status="waiting", capabilities=d["capabilities"],
                 description=d["description"], detail=f"found; its test starts on a later morning ({new_per_day} new models a day)")
            log(f"discovery: {d['key']} (out {d['released']}) found; its test starts on a later morning "
                f"({new_per_day} new models a day)")
            continue
        log(line)
        try:
            start_test(d, log)
            started += 1
        except DiscoveryError as e:
            log(f"discovery: {d['key']}: {e}")
    try:
        decisions += frontier_daily(log, dry_run, new_per_day)
    except Exception as e:
        log(f"discovery: couldn't look for frontier models ({type(e).__name__}: {e}); tried again next morning")
    return decisions


# ---------- frontier models, on the plans signed in under Settings ----------

FRONTIER_READY = ("chatgpt", "claude")   # Google: once Antigravity runs are built


def frontier_plan(log=print):
    """Frontier models from each signed-in plan, released in the last DISCOVER_DAYS days, newest first."""
    from . import frontier
    from .engines import hosted
    out = []
    for provider in FRONTIER_READY:
        if not frontier.status(provider).get("signed_in"):
            continue
        for rank, m in enumerate(hosted.models(provider)):
            released = dt.date.fromtimestamp(m["released"]).isoformat() if m.get("released") else None
            if not _recent(released, DISCOVER_DAYS):
                continue
            key = f"{provider}:{m['id']}"
            row = get(key)
            if row and row["status"] == "testing" and row["test_job"]:
                job = queue.get(row["test_job"])
                if job and job["status"] not in queue.OPEN:
                    on_job_finished(row["test_job"], log)
                    row = get(key)
            info = frontier.PROVIDERS[provider]
            d = {"key": key, "released": released, "rank": rank, "engine": provider, "model_id": m["id"],
                 "capabilities": ["tools", "thinking"], "efforts": m.get("efforts") or [],
                 "description": f"{m['name']}: a frontier model on your {info['name']} plan, through {info['cli']}"}
            if row and row["status"] in SETTLED:
                out.append(dict(d, action="settled", why=f"{row['status']}: {row['detail'] or ''}".strip()))
            else:
                out.append(dict(d, action="test", why=f"on {hosted.PROVIDER_SERVERS[provider]}, through {info['cli']}"))
    return out


def frontier_daily(log=print, dry_run=False, new_per_day=None):
    """Queue the test task of each new frontier model (up to new_per_day a plan each morning)."""
    new_per_day = NEW_PER_DAY if new_per_day is None else new_per_day
    decisions, started = frontier_plan(log), {}
    for d in decisions:
        if d["action"] == "settled":
            continue
        line = f"discovery: {d['key']} (out {d['released']}): test, {d['why']}"
        if switches.is_off(key=d["key"], model_id=d["model_id"]):
            log(f"discovery: {d['key']} is switched off in Models, so it's left alone")
            continue
        if dry_run:
            log(line)
            continue
        if started.get(d["engine"], 0) >= new_per_day:
            save(d["key"], released=d["released"], rank=d["rank"], status="waiting", engine=d["engine"],
                 model_id=d["model_id"], capabilities=d["capabilities"], description=d["description"],
                 detail=f"found; its test starts on a later morning ({new_per_day} new models a plan a day)")
            continue
        log(line)
        effort = pick_effort(d["efforts"])
        save(d["key"], released=d["released"], rank=d["rank"], status="testing", engine=d["engine"],
             model_id=d["model_id"], effort=effort, capabilities=d["capabilities"], description=d["description"],
             size_gb=None, fallback=None, test_job=None, detail="queueing its test task")
        jid = _queue_test(d["key"], d["engine"], d["model_id"], effort, d["released"], log)
        save(d["key"], test_job=jid, detail=f"test task: job #{jid}")
        started[d["engine"]] = started.get(d["engine"], 0) + 1
    return decisions


# ---------- after a test ----------

def test_passed(job):
    """(True, None) when a finished test task shows the model works as a Codex agent, else (False, why)."""
    if job["status"] != "done":
        return False, f"its test task ended {job['status']}" + (f": {job['detail']}" if job["detail"] else "")
    try:
        rec = json.loads((Path(job["bundle"]) / "run.json").read_text())
    except (TypeError, OSError, ValueError):
        return False, "its test task left no record"
    if rec.get("status") != "complete":
        return False, f"its test task was {rec.get('status')}" + (
            f": {rec['status_detail']}" if rec.get("status_detail") else "")
    if "index.html" not in [f.get("path") for f in (rec.get("build") or {}).get("files") or []]:
        return False, "its test task didn't create index.html, so its tool calls didn't work"
    if not (rec.get("tokens") or {}).get("total"):
        return False, "its test task reported no token usage"
    if (rec.get("effort") or {}).get("verified") is False:
        return False, f"the effort it was sent ({job['effort']}) didn't reach the engine"
    return True, None


def first_looks(catalog):
    """Round ids for a new model's first look: in each category, the rounds with the most results on the site; on a
    tie, the newer round (the site lists new rounds first)."""
    by_cat = {}
    for i, r in enumerate(catalog.get("rounds") or []):
        by_cat.setdefault(r.get("section") or "games", []).append((-len(r.get("results") or []), i, r["id"]))
    return {rid for rows in by_cat.values() for _, _, rid in sorted(rows)[:FIRST_LOOKS_PER_CATEGORY]}


def release_priority(released, rank):
    """Newer releases higher; on the same day, the one higher in Ollama's list. Always below a test task."""
    day = dt.date.fromisoformat(released or dt.date.today().isoformat())
    return (day - dt.date(2000, 1, 1)).days * 1000 + max(0, 999 - (rank or 0))


def _round_files():
    out = {}
    for p in sorted(SITE_PROMPTS.glob("*.md")):
        m = re.search(r"^round:\s*(\S+)\s*$", p.read_text(), re.M)
        if m:
            out[m.group(1)] = p
    return out


def queue_rounds(row, log=print):
    """Queue every round for a model that passed its test. Returns the new job ids (none for a model switched off).
    A round that asks to be queued by hand (rounds.py: a long one, or one only some models can run) is left out."""
    from . import prompts, rounds
    if switches.is_off(key=row["key"], model_id=row["model_id"]):
        log(f"discovery: {row['key']} is switched off in Models, so no rounds are queued for it")
        return []
    try:
        firsts = first_looks(_json(prompts.catalog_url()))
    except DiscoveryError as e:
        log(f"discovery: couldn't read the site's catalog ({e}), so all of {row['key']}'s rounds join the back")
        firsts = set()
    front = release_priority(row["released"], row["rank"])
    ids = []
    for rid, path in _round_files().items():
        if rounds.of_text(path.read_text())["by_hand"]:
            continue
        first = rid in firsts
        jid, _ = queue.add(row["model_id"], str(path), row["effort"] or "high", engine=row["engine"],
                           priority=front if first else 0, released=row["released"],
                           source=f"discovery: {row['key']}" + (" (first look)" if first else ""))
        if jid:
            ids.append(jid)
    return ids


def on_job_finished(job_id, log=print):
    """The worker calls this after every job. It acts only on discovery's test tasks that have ended: one still
    queued or waiting (short of memory, or a plan's usage limit) isn't judged yet."""
    job = queue.get(job_id)
    if not job or not (job["source"] or "").startswith(TEST_SOURCE) or job["status"] in queue.OPEN:
        return None
    key = job["source"][len(TEST_SOURCE):]
    row = get(key)
    if not row or row["status"] != "testing" or row["test_job"] != job_id:
        return None
    ok, why = test_passed(job)
    if ok:
        ids = queue_rounds(row, log)
        save(key, status="queued", jobs=ids,
             detail=f"passed its test on {row['engine']}; {len(ids)} rounds queued at effort {row['effort']}")
        log(f"discovery: {key} passed its test on {row['engine']}; {len(ids)} rounds queued")
        arch = (re.search(r"exo failed its test \(architecture ([^)]+)\)", row["detail"] or "") or [None, None])[1]
        if row["engine"] == "ollama" and arch and arch != "unknown":
            failed = exo_failed()
            failed[arch] = {"model": key, "at": queue.now_iso(), "why": "it failed its test on exo and passed on Ollama"}
            EXO_FAILED.parent.mkdir(parents=True, exist_ok=True)
            EXO_FAILED.write_text(json.dumps(failed, indent=2) + "\n")
        return "queued"
    if job["status"] == "cancelled":
        save(key, status="skipped", detail="its test task was cancelled by hand, so its rounds aren't queued")
        log(f"discovery: {key}'s test task was cancelled; its rounds aren't queued")
        return "skipped"
    fallback = json.loads(row["fallback"] or "null")
    if row["engine"] == "exo" and fallback:
        try:
            from .engines import architecture
            arch = architecture(row["model_id"]) or "unknown"
        except Exception:
            arch = "unknown"
        log(f"discovery: {key} failed its test on exo ({why}); trying its Ollama build {fallback['model_id']}")
        save(key, engine="ollama", model_id=fallback["model_id"], size_gb=fallback["size_gb"], fallback=None,
             detail=f"exo failed its test (architecture {arch}): {why}")
        try:
            effort = pick_effort(_download("ollama", fallback["model_id"], log))
            jid = _queue_test(key, "ollama", fallback["model_id"], effort, row["released"], log)
            save(key, test_job=jid, effort=effort)
            return "retesting"
        except Exception as e:
            save(key, status="waiting", detail=f"exo failed its test, and its Ollama build couldn't be set up ({e}); "
                                               "tried again next morning")
            return "waiting"
    if job["status"] == "blocked":
        blocked = [j for j in queue.jobs(["blocked"], limit=2000) if j["source"] == TEST_SOURCE + key]
        if len(blocked) < 2:
            # The pipeline couldn't start it (not the model's doing, as far as anyone knows): once more tomorrow.
            save(key, status="waiting", detail=f"its test task couldn't start ({job['detail']}); tried again next morning")
            log(f"discovery: {key}'s test task couldn't start ({job['detail']}); tried again next morning")
            return "waiting"
    if row["engine"] == "exo":
        # No Ollama build to fall back on yet (it needs a newer Ollama): wait for one, and don't try exo again.
        save(key, status="waiting", engine=None, detail=f"exo failed its test: {why}. Its Ollama build needs a newer "
                                                        "Ollama than this Mac has; checked again each morning")
        log(f"discovery: {key} failed its test on exo ({why}); it waits for an Ollama that can run it")
        return "waiting"
    save(key, status="failed", detail=f"failed its test on {row['engine']}: {why}")
    log(f"discovery: {key} failed its test on {row['engine']}: {why}. No rounds are queued for it")
    return "failed"
