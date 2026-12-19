"""Tests model discovery (mwp/discover.py) against a stand-in for Ollama's library, its registry, Hugging Face and the
site's catalog, served on this Mac.

    python3 tests/discover_test.py
Nothing is downloaded, and the real data folder and queue aren't touched: downloads are recorded, not made.
"""
import datetime as dt
import http.server
import json
import os
import sys
import tempfile
import threading
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-discover-test-"))
os.environ["MWP_DATA"] = str(TMP / "data")
sys.path.insert(0, str(ROOT))
from mwp import cli, dashboard, discover, engines, prompts, queue, worker  # noqa: E402  (after MWP_DATA is set)

TODAY = dt.date.today()


def day(n):
    """n days ago, as the library page writes it ("December 19, 2026")."""
    d = TODAY - dt.timedelta(days=n)
    return d.strftime("%B ") + str(d.day) + d.strftime(", %Y")


def iso(n):
    return (TODAY - dt.timedelta(days=n)).isoformat()


CHIP = '<span class="inline-flex items-center rounded-md bg-x px-2 py-0.5 text-xs">{}</span>'


def item(name, updated_days_ago, chips, about=""):
    return (f'<li x-test-model class="flex"><a href="/library/{name}" class="group w-full"><div><h2><span>{name}</span></h2>'
            + (f'<p class="max-w-lg break-words text-neutral-800">{about}</p>' if about else "")
            + "".join(CHIP.format(c) for c in chips)
            + f'<span class="flex-none" title="Updated {day(updated_days_ago)}">{updated_days_ago}d</span></div></a></li>')


# The library, newest first (by when each model was added), as ollama.com lists it: every sort of model, 20 a page.
LIBRARY = [
    ("alpha", 0, ["tools", "thinking", "30b"]),       # MLX build on Hugging Face: exo, with Ollama as the fallback
    ("bravo", 1, ["tools", "20b"]),                   # needs a newer Ollama, no MLX build: waits
    ("cloudy", 1, ["tools", "cloud"]),                # only in Ollama's cloud: skipped
    ("charlie", 9, ["tools", "thinking", "12b"]),     # Ollama, no MLX build
    ("handrun", 3, ["tools", "26b"]),                 # updated 3 days ago, but added before charlie (9 days ago)
    ("huge", 10, ["tools", "400b"]),                  # too big: skipped
    ("delta", 12, ["tools", "8b"]),                   # found, but the day's tests are used up
    ("seer", 13, ["vision", "4b"], "A small model that reads images and answers questions about them."),  # no tools
    ("judge", 14, ["vision", "decision", "8b"], "A decision model that returns choices, yes/no probabilities and scores."),
    ("speaker", 15, [], "A text-to-speech family that turns written text into spoken audio as it generates."),
    ("finder", 16, ["embedding", "300m"], "An open embedding model for search."),
    ("oldie", 200, ["tools", "7b"]),                  # out of the six-month window: not looked at
]
PAGES = [LIBRARY[:6], LIBRARY[6:], [("ancient", 400, ["tools", "7b"])]]   # the last page is never asked for
GB = 10 ** 9
TAGS = {   # tag: (size in bytes, file_type, requires, capabilities)
    "alpha": {"30b": (19 * GB, "Q4_K_M", None, []), "30b-nvfp4": (18 * GB, "", "0.40.10", ["completion", "tools", "thinking"]),
              "30b-bf16": (60 * GB, "BF16", None, [])},
    "bravo": {"20b-nvfp4": (12 * GB, "nvfp4", "0.40.30", ["completion", "tools"])},
    "charlie": {"12b": (8 * GB, "Q4_K_M", None, []), "4b": (3 * GB, "Q4_K_M", None, []),
                "12b-mxfp8": (13 * GB, "", "0.30.0", ["completion", "tools", "thinking"])},
    "handrun": {"26b-nvfp4": (17 * GB, "", "0.40.0", ["completion", "tools", "thinking"])},
    "huge": {"400b": (240 * GB, "Q4_K_M", None, [])},
    "delta": {"8b": (5 * GB, "Q4_K_M", None, [])},
    "oldie": {"7b": (4 * GB, "Q4_K_M", None, [])},
}
HF_MODELS = [
    {"id": "mlx-community/Alpha-30B-MLX-4bit", "tags": ["license:apache-2.0"], "config": {"model_type": "alpha_arch"}},
    {"id": "mlx-community/Alpha-30B-8bit", "tags": ["license:apache-2.0"], "config": {"model_type": "alpha_arch"}},
    {"id": "mlx-community/Alpha-Two-30B-4bit", "tags": ["license:mit"], "config": {"model_type": "other"}},
    {"id": "mlx-community/charlie-OptiQ-4bit", "tags": ["license:mit"], "config": {"model_type": "charlie"}},
]
CATALOG = {"rounds": [
    {"id": "g-new", "section": "games", "results": [1]},
    {"id": "g-most", "section": "games", "results": [1, 2, 3]},
    {"id": "g-tie", "section": "games", "results": [1]},
    {"id": "g-none", "section": "games", "results": []},
    {"id": "e-one", "section": "engineering", "results": []},
    {"id": "e-two", "section": "engineering", "results": [1]},
]}
SEEN = []


class Fake(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype="application/json", code=200):
        body = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)
        SEEN.append((self.path, self.headers.get("user-agent")))
        parts = u.path.strip("/").split("/")
        if u.path == "/search" and "c" not in q and q.get("o") == ["newest"] and self.headers.get("hx-request") == "true":
            n = int(q.get("page", ["1"])[0])
            return self.send("<ul>" + "".join(item(*m) for m in (PAGES[n - 1] if n <= len(PAGES) else [])) + "</ul>",
                             "text/html")
        if parts[0] == "library" and parts[-1] == "tags":
            name = parts[1]
            links = "".join(f'<a href="/library/{name}:{t}">{t}</a>' for t in list(TAGS.get(name, {})) + ["latest", "cloud"])
            return self.send(f"<div>{links}</div>", "text/html")
        if parts[:2] == ["v2", "library"] and parts[3] == "manifests":
            name, tag = parts[2], parts[4]
            if tag not in TAGS.get(name, {}):
                return self.send({"errors": []}, code=404)
            return self.send({"config": {"digest": f"sha256-{name}-{tag}"},
                              "layers": [{"size": TAGS[name][tag][0] - 1000}, {"size": 1000}]})
        if parts[:2] == ["v2", "library"] and parts[3] == "blobs":
            name, tag = parts[4][len("sha256-"):].split("-", 1)
            size, ft, req, caps = TAGS[name][tag]
            cfg = {"model_format": "gguf" if ft.startswith(("Q", "BF")) else "safetensors", "file_type": ft,
                   "capabilities": caps}
            if req:
                cfg["requires"] = req
            return self.send(cfg)
        if u.path == "/api/models" and q.get("author") == ["mlx-community"]:
            want = q.get("search", [""])[0].lower()
            return self.send([m for m in HF_MODELS if want in m["id"].lower()])
        if u.path.startswith("/api/models/"):
            rid = u.path[len("/api/models/"):]
            size = {"mlx-community/Alpha-30B-MLX-4bit": 17 * GB}.get(rid, 30 * GB)
            return self.send({"id": rid, "siblings": [{"rfilename": "a.safetensors", "size": size - 5},
                                                      {"rfilename": "config.json", "size": 5}]})
        if u.path == "/catalog.json":
            return self.send(CATALOG)
        self.send({"error": "not here"}, code=404)


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
discover.OLLAMA_SITE = discover.OLLAMA_REGISTRY = discover.HF = BASE
os.environ["MWP_PROMPTS_FROM"] = BASE + "/catalog.json"

# Round prompts, one per catalog round, in a folder of their own.
SITE = TMP / "site"
SITE.mkdir()
for r in CATALOG["rounds"]:
    (SITE / f"{r['id']}.md").write_text(f"---\nid: site-{r['id']}\ncategory: {r['section']}\ntitle: {r['id']}\n"
                                        f"round: {r['id']}\nwrapper: none\ninternet: false\n---\nMake {r['id']}.\n")
discover.SITE_PROMPTS = SITE

DOWNLOADS = []
EFFORTS = {"exo": ["none", "low", "medium", "high"], "ollama": ["none", "low", "medium", "high", "xhigh"]}


def fake_download(engine, model_id, log):
    DOWNLOADS.append((engine, model_id))
    if model_id.startswith("bad-download"):
        raise RuntimeError("connection reset")
    return EFFORTS[engine]


discover._download = fake_download
discover.ollama_version = lambda: "0.40.24"
discover.memory_limit_gb = lambda: 37.5
ROOM = {"gb": 500.0}
discover.folder_room_gb = lambda: (ROOM["gb"], 600.0)
engines.architecture = lambda model_id: "alpha_arch"

results = []


def check(name, ok, detail=""):
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))


def finish_test(job_id, status="complete", files=("index.html",), tokens=900, verified=True, job_status="done"):
    """Record a test task's outcome as the worker would."""
    bundle = TMP / "runs" / f"job-{job_id}"
    bundle.mkdir(parents=True, exist_ok=True)
    (bundle / "run.json").write_text(json.dumps({
        "status": status, "status_detail": None if status == "complete" else "it stopped",
        "build": {"files": [{"path": f} for f in files]}, "tokens": {"total": tokens},
        "effort": {"verified": verified}}))
    queue.finish(job_id, job_status, "complete; not uploaded (pipeline test)" if job_status == "done" else "blocked",
                 result=status, bundle=str(bundle))


def by_key(decisions):
    return {d["key"]: d for d in decisions}


# ---------- reading the listings ----------
lib = discover.library()
names = [m["name"] for m in lib]
check("the library is read newest first", names == [m[0] for m in LIBRARY], names)
rel = {m["name"]: m["released"] for m in lib}
check("a release date is the earliest update at or above it (handrun, updated 3 days ago, was added 9+ days ago)",
      rel["alpha"] == iso(0) and rel["bravo"] == iso(1) and rel["charlie"] == iso(9) and rel["handrun"] == iso(9)
      and rel["oldie"] == iso(200), rel)
check("every sort of model is read a page at a time, not only those that call tools",
      {"seer", "judge", "speaker", "finder"} <= set(names) and any("page=2" in p for p, _ in SEEN), names)
check("reading stops at the first page that goes past the six-month window",
      "ancient" not in names and not any("page=3" in p for p, _ in SEEN), [p for p, _ in SEEN if "search" in p])
m = {x["name"]: x for x in lib}
check("a model only in Ollama's cloud is spotted", m["cloudy"]["cloud_only"] and not m["alpha"]["cloud_only"])
check("capabilities and sizes come from the chips", m["alpha"]["capabilities"] == ["tools", "thinking"]
      and m["alpha"]["sizes"] == ["30b"], m["alpha"])
check("the user agent names the pipeline", all("model-wars-pipeline" in (ua or "") for _, ua in SEEN))

builds = {b["tag"]: b for b in discover.ollama_builds("alpha")}
check("tags are read without latest or cloud", sorted(builds) == ["30b", "30b-bf16", "30b-nvfp4"], sorted(builds))
check("a build's size is its layers, in GB", builds["30b"]["size_gb"] == 19.0, builds["30b"])
check("an empty file_type is read from the tag (30b-nvfp4)", builds["30b-nvfp4"]["quant"] == "nvfp4"
      and builds["30b"]["quant"] == "q4" and builds["30b-bf16"]["quant"] is None)
check("mxfp8 isn't taken for a 4-bit build", discover.quant_of({"file_type": ""}, "12b-mxfp8") is None)
pick, why = discover.pick_build(list(builds.values()), 37.5)
check("at about the same size, NVFP4 comes before a 4-bit GGUF", pick["tag"] == "30b-nvfp4", pick)
pick, _ = discover.pick_build(discover.ollama_builds("charlie"), 37.5)
check("the largest 4-bit build that fits is picked (12b, not 4b)", pick["tag"] == "12b", pick)
pick, why = discover.pick_build(discover.ollama_builds("huge"), 37.5)
check("a model too big for this Mac says so", pick is None and "240.0 GB" in why and "37.5 GB" in why, why)

check("a Hugging Face name follows the Ollama name, hyphens ignored",
      discover.after_name("MedGemma-2-26B-it-4bit", "medgemma2") == "26b-it-4bit"
      and discover.after_name("Qwen3.6-35B-A3B-4bit", "qwen3.6") == "35b-a3b-4bit")
check("a different model with a longer name isn't matched (flint is not flint-1.1, alpha is not alpha-two)",
      discover.after_name("flint-1.1-40B-4bit", "flint") == "1.1-40b-4bit"
      and discover.mlx_build("alpha", "30b-nvfp4", 37.5)["id"] == "mlx-community/Alpha-30B-MLX-4bit")
check("an 8-bit or OptiQ build isn't taken for exo", discover.mlx_build("charlie", "12b", 37.5) is None)

# ---------- deciding ----------
jid, _ = queue.add("handrun:26b-nvfp4", str(SITE / "g-most.md"), "high", engine="ollama", source="by hand")
finish_test(jid)   # a completed round run by hand: it stands in for the test
plan = by_key(discover.plan(log=lambda *_: None))
check("models older than the window aren't looked at", "oldie" not in plan, list(plan))
check("Ollama's description of each model is kept",
      plan["speaker"]["description"].startswith("A text-to-speech family"), plan["speaker"])
check("a model that isn't an LLM is listed with why it can't do rounds",
      plan["judge"]["action"] == "skip" and "decision model" in plan["judge"]["why"]
      and plan["speaker"]["action"] == "skip" and "speech" in plan["speaker"]["why"]
      and plan["finder"]["action"] == "skip" and "embedding model" in plan["finder"]["why"],
      {k: plan[k]["why"] for k in ("judge", "speaker", "finder")})
check("an LLM that can't call tools is skipped, saying so", plan["seer"]["action"] == "skip"
      and "tools" in plan["seer"]["why"], plan["seer"])
K = discover.kind
check("each model gets a clear type",
      K(["tools", "thinking"])["type"] == "LLM" and K(["vision", "decision"])["type"] == "Decision"
      and K(["embedding", "vision", "audio"])["type"] == "Embedding"
      and K([], "Phonon is a text-to-speech family.")["type"] == "Audio"
      and K([], "A text-to-video model that makes short clips.")["type"] == "Video"
      and K([], "Fast text-to-image generation.")["type"] == "Image" and not K([], "text-to-image")["rounds"])
o = K(["vision", "tools", "audio"], "A single model that understands text, images, video and audio, and answers in text and speech")
check("an LLM's list says what it understands: text, images, video, audio", o["type"] == "LLM" and o["rounds"]
      and o["reads"] == ["text", "images", "video", "audio"] and "speech" in o["makes"], o)
check("alpha runs on exo, with its Ollama build as the fallback", plan["alpha"]["action"] == "test"
      and plan["alpha"]["engine"] == "exo" and plan["alpha"]["model_id"] == "mlx-community/Alpha-30B-MLX-4bit"
      and plan["alpha"]["fallback"]["model_id"] == "alpha:30b-nvfp4", plan["alpha"])
check("bravo waits for a newer Ollama", plan["bravo"]["action"] == "wait" and "0.40.30" in plan["bravo"]["why"]
      and "0.40.24" in plan["bravo"]["why"], plan["bravo"])
check("a cloud-only model is skipped", plan["cloudy"]["action"] == "skip" and "cloud" in plan["cloudy"]["why"])
check("charlie runs on Ollama (no MLX build)", plan["charlie"]["action"] == "test" and plan["charlie"]["engine"] == "ollama"
      and plan["charlie"]["model_id"] == "charlie:12b", plan["charlie"])
check("a model already run by hand is adopted with the same build", plan["handrun"]["action"] == "adopt"
      and plan["handrun"]["model_id"] == "handrun:26b-nvfp4" and plan["handrun"]["effort"] == "high", plan["handrun"])
check("a model too big is skipped", plan["huge"]["action"] == "skip")
check("a dry run downloads and records nothing", not DOWNLOADS and not discover.models())

# ---------- the morning step ----------
log = []
discover.daily(log=log.append, new_per_day=2)
rows = {r["key"]: r for r in discover.models()}
check("two new models start their test: alpha on exo, then charlie on Ollama",
      DOWNLOADS == [("exo", "mlx-community/Alpha-30B-MLX-4bit"), ("ollama", "charlie:12b")], DOWNLOADS)
check("the third waits for a later morning", rows["delta"]["status"] == "waiting" and "later morning" in rows["delta"]["detail"])
check("skips and waits are recorded with the reason", rows["cloudy"]["status"] == "skipped" and rows["bravo"]["status"] == "waiting"
      and rows["huge"]["status"] == "skipped")
check("what sort of model it is is recorded too", rows["judge"]["status"] == "skipped"
      and "decision" in rows["judge"]["capabilities"] and rows["speaker"]["description"].startswith("A text-to-speech"))
ta = queue.get(rows["alpha"]["test_job"])
check("the test task goes to the top, at the effort its rounds will use, and is a test (never uploaded)",
      ta["priority"] == discover.SMOKE_PRIORITY and ta["effort"] == "high" and ta["prompt_kind"] == "test"
      and ta["engine"] == "exo" and ta["released"] == iso(0) and ta["timeout_min"] == discover.SMOKE_TIMEOUT_MIN, dict(ta))
check("the worker takes the newest model's test first", queue.ready()[0]["id"] == ta["id"])
hr = [dict(j) for j in queue.jobs(limit=100) if j["source"] and j["source"].startswith("discovery: handrun")]
check("the adopted model's other rounds are queued (the round it ran isn't queued again)",
      rows["handrun"]["status"] == "queued" and len(hr) == len(CATALOG["rounds"]) - 1
      and all(j["model"] == "handrun:26b-nvfp4" and j["effort"] == "high" for j in hr), len(hr))

log2 = []
again = by_key(discover.daily(log=log2.append, new_per_day=2))
check("the next morning, what's settled isn't looked at again", again["alpha"]["action"] == "settled"
      and again["cloudy"]["action"] == "settled" and len(DOWNLOADS) == 3, (len(DOWNLOADS), again["alpha"]))
check("…and the waiting model gets its test then", DOWNLOADS[-1] == ("ollama", "delta:8b"), DOWNLOADS[-1])

# ---------- after a test ----------
finish_test(ta["id"])
out = worker._after_job(ta["id"], log.append)
row = discover.get("alpha")
alpha_jobs = [queue.get(j) for j in json.loads(row["jobs"])]
check("a passed test queues every round", row["status"] == "queued" and len(alpha_jobs) == len(CATALOG["rounds"]), row)
firsts = sorted(j["prompt_id"] for j in alpha_jobs if j["priority"] > 0)
check("the first look is 2 per category: most results, then the newer round on a tie",
      firsts == ["site-e-one", "site-e-two", "site-g-most", "site-g-new"], firsts)
check("first looks go ahead of hand-queued jobs, the rest to the back",
      all(j["priority"] == discover.release_priority(iso(0), 0) for j in alpha_jobs if j["priority"] > 0)
      and all(j["priority"] == 0 for j in alpha_jobs if j["prompt_id"] not in firsts))
hr_first = [j for j in hr if j["priority"] > 0]
check("a newer release's first looks go ahead of an older one's",
      discover.release_priority(iso(0), 0) > max(j["priority"] for j in hr_first) > 0)
check("…and every first look stays behind a test task", discover.release_priority(iso(0), 0) < discover.SMOKE_PRIORITY)
check("each round job carries its release date and engine", all(j["released"] == iso(0) and j["engine"] == "exo" for j in alpha_jobs))
check("the dashboard marks a first look and a test", dashboard.discovery_role(alpha_jobs[0]["source"]) in ("first look", "round")
      and dashboard.discovery_role(ta["source"]) == "test" and dashboard.discovery_role("by hand") is None)

# exo fails, Ollama passes: exo is noted as unable to run that architecture
discover.save("echo", released=iso(2), rank=1, status="testing", engine="exo", model_id="mlx-community/Echo-9B-4bit",
              effort="high", size_gb=6, fallback={"engine": "ollama", "model_id": "echo:9b", "size_gb": 6})
tj, _ = discover.queue.add("mlx-community/Echo-9B-4bit", str(discover.SMOKE_PROMPT), "high", engine="exo",
                           source=discover.TEST_SOURCE + "echo", again=True)
discover.save("echo", test_job=tj)
finish_test(tj, files=())
check("a failed exo test tries the Ollama build", discover.on_job_finished(tj) == "retesting"
      and discover.get("echo")["engine"] == "ollama" and DOWNLOADS[-1] == ("ollama", "echo:9b"), discover.get("echo"))
row = discover.get("echo")
check("…saying why exo failed", "tool calls didn't work" in row["detail"] and "alpha_arch" in row["detail"], row["detail"])
finish_test(row["test_job"])
check("…and when Ollama passes, its rounds are queued on Ollama", discover.on_job_finished(row["test_job"]) == "queued"
      and all(queue.get(j)["engine"] == "ollama" for j in json.loads(discover.get("echo")["jobs"])))
check("…and exo is noted as unable to run that architecture", "alpha_arch" in discover.exo_failed())

# Ollama fails: the model is marked failed and nothing is queued
tc = discover.get("charlie")["test_job"]
finish_test(tc, status="stalled", files=("index.html",))
check("a failed Ollama test marks the model failed, with the reason", discover.on_job_finished(tc) == "failed"
      and "stalled" in discover.get("charlie")["detail"] and not discover.get("charlie")["jobs"], discover.get("charlie"))
tt, _ = queue.add("charlie:12b", str(discover.SMOKE_PROMPT), "low", engine="ollama", source="by hand")
finish_test(tt, tokens=0)
ok, why = discover.test_passed(queue.get(tt))
check("a test that reported no token usage fails", not ok and "token" in why, why)
tt, _ = queue.add("charlie:12b", str(discover.SMOKE_PROMPT), "medium", engine="ollama", source="by hand")
finish_test(tt)
check("a test that did everything passes", discover.test_passed(queue.get(tt)) == (True, None))

# exo fails and there's no Ollama build it can use yet: it waits, and isn't tried on exo again
discover.save("foxtrot", released=iso(1), rank=2, status="testing", engine="exo", model_id="mlx-community/Foxtrot-4bit",
              effort="high", size_gb=6, fallback=None)
tf, _ = queue.add("mlx-community/Foxtrot-4bit", str(discover.SMOKE_PROMPT), "high", engine="exo",
                  source=discover.TEST_SOURCE + "foxtrot", again=True)
discover.save("foxtrot", test_job=tf)
finish_test(tf, verified=False)
check("exo failing with no usable Ollama build waits for one", discover.on_job_finished(tf) == "waiting"
      and discover.get("foxtrot")["status"] == "waiting" and "effort" in discover.get("foxtrot")["detail"])
d = discover.decide({"name": "alpha", "released": iso(0), "rank": 0, "capabilities": ["tools"], "cloud_only": False},
                    37.5, "0.40.24", {}, no_exo=True)
check("a model whose exo test failed goes to Ollama next time", d["action"] == "test" and d["engine"] == "ollama", d)
d = discover.decide({"name": "alpha", "released": iso(0), "rank": 0, "capabilities": ["tools"], "cloud_only": False},
                    37.5, "0.40.0", {}, no_exo=True)
check("waiting for a newer Ollama still says exo couldn't run it, so exo isn't tried again the next time",
      d["action"] == "wait" and d["why"].startswith("exo couldn't set it up"), d)

# a test task that ended without the worker (blocked before it ran) is settled on the next look
td = discover.get("delta")["test_job"]
queue.finish(td, "blocked", "delta:8b isn't downloaded yet")
d = by_key(discover.plan(log=lambda *_: None))
check("a test that couldn't start is tried once more the next morning", discover.get("delta")["status"] == "waiting"
      and "couldn't start" in discover.get("delta")["detail"] and d["delta"]["action"] == "test", discover.get("delta"))
discover.daily(log=lambda *_: None, new_per_day=5)
td = discover.get("delta")["test_job"]
queue.finish(td, "blocked", "delta:8b isn't downloaded yet")
discover.plan(log=lambda *_: None)
check("…and blocked twice, the model is marked failed", discover.get("delta")["status"] == "failed"
      and "blocked" in discover.get("delta")["detail"], discover.get("delta"))
discover.save("golf", released=iso(3), rank=3, status="testing", engine="ollama", model_id="golf:4b", effort="high")
tg, _ = queue.add("golf:4b", str(discover.SMOKE_PROMPT), "high", engine="ollama", source=discover.TEST_SOURCE + "golf")
discover.save("golf", test_job=tg)
queue.cancel(tg)
check("a test cancelled by hand skips the model", discover.on_job_finished(tg) == "skipped"
      and discover.get("golf")["status"] == "skipped")
check("a job that isn't a discovery test is left alone", discover.on_job_finished(jid) is None)

# exo can't set a model up (an architecture it doesn't know): its Ollama build is tested instead, or it waits
def exo_refuses(engine, model_id, log):
    if engine == "exo":
        raise RuntimeError("no placement for this model")
    return fake_download(engine, model_id, log)


discover._download = exo_refuses
jh = discover.start_test({"key": "hotel", "released": iso(2), "rank": 4, "capabilities": ["tools"], "engine": "exo",
                          "model_id": "mlx-community/Hotel-9B-4bit", "size_gb": 5,
                          "fallback": {"engine": "ollama", "model_id": "hotel:9b", "size_gb": 6}}, log=lambda *_: None)
check("when exo can't set a model up, its Ollama build is tested at once", queue.get(jh)["engine"] == "ollama"
      and queue.get(jh)["model"] == "hotel:9b" and discover.get("hotel")["engine"] == "ollama", dict(queue.get(jh)))
try:
    discover.start_test({"key": "india", "released": iso(2), "rank": 5, "capabilities": ["tools"], "engine": "exo",
                         "model_id": "mlx-community/India-9B-4bit", "size_gb": 5, "fallback": None}, log=lambda *_: None)
    raised = False
except discover.DiscoveryError:
    raised = True
check("…and with no Ollama build it can use yet, it waits, and exo isn't tried again", raised
      and discover.get("india")["status"] == "waiting" and discover.get("india")["detail"].startswith("exo couldn't set it up"))
discover._download = fake_download

# ---------- the rest ----------
ROOM["gb"] = 3.0
discover.save("delta", status="waiting", detail="retry")
before = len(DOWNLOADS)
discover.daily(log=lambda *_: None, new_per_day=5)
check("a model that doesn't fit the model folder waits, saying so, and isn't downloaded",
      "model folder is full" in discover.get("delta")["detail"] and discover.get("delta")["status"] == "waiting"
      and len(DOWNLOADS) == before, discover.get("delta"))
ROOM["gb"] = 500.0

with worker.run_lock(wait_s=0) as got:
    msgs = []
    r = discover.daily(log=msgs.append)
check("discovery waits while a run holds the lock (downloads never overlap a run)", got and r == []
      and "run is in progress" in msgs[0], msgs)

v = dashboard.discovery_view()
check("the dashboard lists what discovery found, newest first", v["models"][0]["key"] == "alpha"
      and {m["key"] for m in v["models"]} >= {"alpha", "cloudy", "handrun"}, [m["key"] for m in v["models"]])
check("the Model discovery milestone is done", any(m["name"] == "Model discovery" and m["state"] == "done"
                                                    for m in dashboard.MILESTONES))

import contextlib  # noqa: E402
import io  # noqa: E402
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    rc = cli.main(["discover", "list"])
check("mw discover list shows each model and its status", rc == 0 and "alpha" in buf.getvalue()
      and "queued" in buf.getvalue(), buf.getvalue()[:200])
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    before = len(DOWNLOADS)
    rc = cli.main(["discover", "--dry-run"])
check("mw discover --dry-run says what it would do and does nothing", rc == 0 and "dry run" in buf.getvalue()
      and len(DOWNLOADS) == before)

srv.shutdown()
print(f"\n{sum(results)} of {len(results)} checks passed")
sys.exit(0 if all(results) else 1)
