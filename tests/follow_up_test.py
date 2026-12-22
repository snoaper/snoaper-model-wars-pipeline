"""Follow-ups, start to finish, without a real model, sign-in or snoaper.uk: a stand-in Claude Code builds a tower in
the real sandbox and it is listed on tests/mock_site.py; the round's wording then asks for G-code too; a follow-up
fetches the first run's files back from the site (checked against this Mac's ledger), gives them to the same model
with the follow-up request, writes its own G-code (no slicer is offered: the model makes it), and is listed with the
two parts' figures added together while the first run's card comes down. Also the queue's rules for follow-ups and
the unpacking checks.
Run: python3 tests/follow_up_test.py"""
import atexit
import hashlib
import io
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(os.path.realpath(tempfile.mkdtemp(prefix="mwp-follow-up-test-")))
DATA = TMP / "data"
DATA.mkdir()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


FAKE_CLAUDE = TMP / "fake" / "claude.app" / "Contents" / "MacOS" / "claude"
os.environ.update({"MWP_DATA": str(DATA), "MWP_RUN_ROOT": str(TMP / "runs"), "MWP_PROXY_PORT": str(free_port()),
                   "MWP_CODEX": str(TMP / "fake" / "codex")})
sys.path.insert(0, str(ROOT))
NOW = int(time.time())

# The stand-in Claude Code: a first run makes tower.stl and index.html; a follow-up finds them, checks no slicer is
# on offer, writes its own G-code and adds it to the page. It runs inside the real sandbox.
FAKE_CLAUDE.parent.mkdir(parents=True)
FAKE_CLAUDE.write_text(r'''#!/usr/bin/python3 -I
import json, os, subprocess, sys
if "--version" in sys.argv:
    print("9.9.9 (Claude Code)"); sys.exit(0)
prompt = json.loads(sys.stdin.readline())["message"]["content"]
fd = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR")
if fd: os.read(int(fd), 4096)
def out(ev): print(json.dumps(ev), flush=True)
out({"type": "system", "subtype": "init", "model": "claude-test-1", "tools": [], "mcp_servers": []})
said = []
if "Earlier you were given this round" in prompt:
    said.append("FOLLOW_UP")
    if open("tower.stl").read().startswith("solid tower") and "Tall Tower" in open("index.html").read():
        said.append("HAS_FIRST_FILES")
    import shutil
    if "slice" not in prompt.replace("sliced from", "") and not any(shutil.which(c) for c in ("sv04-slice", "prusa-slicer", "PrusaSlicer", "CuraEngine")):
        said.append("NO_SLICER")
    open("tower.gcode", "w").write("; written by the model\nG28\nG1 Z0.2 F600\n")
    page = open("index.html").read().replace("</body>", "<p>G-code: tower.gcode</p></body>")
    open("index.html", "w").write(page)
    usage = (10, 1000, 2000, 300)
else:
    v = [(0,0,0),(30,0,0),(30,30,0),(0,30,0),(0,0,60),(30,0,60),(30,30,60),(0,30,60)]
    f = [(0,2,1),(0,3,2),(4,5,6),(4,6,7),(0,1,5),(0,5,4),(1,2,6),(1,6,5),(2,3,7),(2,7,6),(3,0,4),(3,4,7)]
    with open("tower.stl", "w") as o:
        o.write("solid tower\n")
        for a, b, c in f:
            o.write(" facet normal 0 0 0\n  outer loop\n")
            for i in (a, b, c): o.write("   vertex %g %g %g\n" % v[i])
            o.write("  endloop\n endfacet\n")
        o.write("endsolid tower\n")
    open("index.html", "w").write("<!doctype html><title>Tall Tower</title><body><p>60 mm</p></body>")
    usage = (20, 3000, 0, 1000)
i, cw, cr, o = usage
out({"type": "assistant", "message": {"id": "m1", "usage": {"input_tokens": i, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": o}}})
out({"type": "result", "subtype": "success", "is_error": False, "num_turns": 1, "result": " ".join(said) or "made the tower",
     "usage": {"input_tokens": i, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": o},
     "modelUsage": {"claude-test-1": {"inputTokens": i, "outputTokens": o, "costUSD": 0.25 if said else 0.5, "costBasis": "list"}},
     "total_cost_usd": 0.25 if said else 0.5})
''')
FAKE_CLAUDE.chmod(0o755)
FAKE_CODEX = TMP / "fake" / "codex"   # never run here: a run only checks Codex CLI is there
FAKE_CODEX.write_text("#!/bin/sh\necho 'codex-cli 0.0.0-test'\n")
FAKE_CODEX.chmod(0o755)
(DATA / "settings.json").write_text(json.dumps({"claude_code": str(FAKE_CLAUDE)}))

from mwp import config, followup, frontier, listing, prompts, queue, run, sandbox, upload  # noqa: E402
from mwp.engines import hosted  # noqa: E402

passed = failed = 0
servers = []
atexit.register(lambda: [p.terminate() for p in servers])   # a failure mustn't leave the stand-in site running


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


def sha(b):
    return hashlib.sha256(b).hexdigest()


OLD = "Design a tall tower. Deliver the STL file and an HTML page."
NEW = "Design a tall tower. Deliver the STL file, a G-code file for a Sovol SV04, and an HTML page."
ROUND_ID = "one-prompt-youtube-games"   # a round the sample catalog has; its wording is replaced below
CATALOG = TMP / "catalog.json"


def set_round(text):
    cat = json.loads((ROOT / "tests" / "site-catalog-sample.json").read_text())
    for r in cat["rounds"]:
        if r["id"] == ROUND_ID:
            r["prompt"] = text
    CATALOG.write_text(json.dumps(cat))
    site_prompts = TMP / "site-prompts"
    site_prompts.mkdir(exist_ok=True)
    (site_prompts / f"{ROUND_ID}.md").write_text(f"---\nid: site-{ROUND_ID}\nround: {ROUND_ID}\n---\n{text}\n")
    prompts.SITE_DIR = site_prompts


def site():
    port = free_port()
    token = secrets.token_hex(16)   # a throwaway token for the stand-in site only
    p = subprocess.Popen([sys.executable, str(ROOT / "tests" / "mock_site.py"), "--port", str(port), "--store",
                          str(TMP / "site"), "--catalog", str(CATALOG)], env={**os.environ, "MOCK_SITE_TOKEN": token})
    servers.append(p)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    os.environ.update({"MWP_UPLOAD_ENDPOINT": f"http://127.0.0.1:{port}/api/model-wars/runs",
                       "MWP_UPLOAD_CATALOG": f"http://127.0.0.1:{port}/model-wars/catalog.json",
                       "MWP_UPLOAD_TOKEN": token})


def cards():
    """The pipeline's cards in the round (the sample catalog has the site's own cards there too)."""
    with urllib.request.urlopen(os.environ["MWP_UPLOAD_CATALOG"]) as r:
        data = json.loads(r.read())
    return [c for c in next(r for r in data["rounds"] if r["id"] == ROUND_ID)["results"] if c["id"].startswith("mwp-")]


def prompt_file(name, text, meta):
    p = TMP / f"{name}.md"
    p.write_text("---\n" + "".join(f"{k}: {v}\n" for k, v in meta.items()) + f"---\n{text}\n")
    return p


# ---------- the stand-ins ----------
frontier.status = lambda provider: {"provider": provider, "signed_in": True, "installed": True}
frontier.claude_token = lambda account="claude": "sk-ant-oat01-" + "Q" * 60
hosted.models = lambda provider: [{"id": "claude-test-1", "name": "Claude Test 1", "context_length": 200000,
                                   "released": NOW - 86400, "efforts": ["high"], "base_model": "anthropic/claude-test-1",
                                   "hosted": True, "provider": "claude", "quantization": None, "storage_gb": None}]
sandbox.selftest = lambda run_dir, check_proxy=False, gate_host=None: (
    True, [{"check": f"reach {gate_host} through the gate", "result": "pass", "exit_code": 0}])
upload.send_screenshot = lambda *a, **k: {}
upload.run_checks = lambda *a, **k: {"ok": False}
noop = lambda *a, **k: None
config.ensure_dirs()

# ---------- no slicer: the model makes its own G-code ----------
check("a task that asks for G-code gets no slicer and no note about one",
      "slice" not in run.compose_prompt(NEW, "/w").replace(NEW, "") and not (ROOT / "mwp" / "slicer.py").exists())

# ---------- unpacking a first run's files ----------
files = {"index.html": b"<title>t</title>", "parts/tower.stl": b"solid t\nendsolid t\n"}
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    for n, d in files.items():
        z.writestr(n, d)
orig = {"record": {"build": {"files": [{"path": n, "sha256": sha(d)} for n, d in files.items()]}}, "zip": buf.getvalue()}
ws = TMP / "ws"
ws.mkdir()
staged = followup.unpack(orig, ws)
check("the first run's files are put back in the workspace, each checked",
      staged == {n: sha(d) for n, d in files.items()} and (ws / "parts" / "tower.stl").read_bytes() == files["parts/tower.stl"])
for name, bad in (("a file whose hash is wrong", {**orig, "record": {"build": {"files": [
                      {"path": "index.html", "sha256": "0" * 64}, {"path": "parts/tower.stl", "sha256": sha(files["parts/tower.stl"])}]}}}),
                  ("a zip with a file the record doesn't list", {**orig, "record": {"build": {"files": [
                      {"path": "index.html", "sha256": sha(files["index.html"])}]}}})):
    try:
        followup.unpack(bad, TMP / "ws2")
        check(f"unpacking refuses {name}", False)
    except followup.FollowUpError:
        check(f"unpacking refuses {name}", True)
evil = io.BytesIO()
with zipfile.ZipFile(evil, "w") as z:
    z.writestr("../escape.txt", b"x")
try:
    followup.unpack({"record": {"build": {"files": [{"path": "../escape.txt", "sha256": sha(b"x")}]}}, "zip": evil.getvalue()},
                    TMP / "ws3")
    check("unpacking refuses a path outside the workspace", False)
except followup.FollowUpError:
    check("unpacking refuses a path outside the workspace", not (TMP / "escape.txt").exists())
check("the follow-up's text quotes the first run's task",
      followup.request('Earlier: "{original_task}" Add G-code.', {"record": {"prompt": {"task": OLD}}})
      == f'Earlier: "{OLD}" Add G-code.')

# ---------- a first run, listed ----------
set_round(OLD)
site()
first_prompt = prompt_file("tower", OLD, {"id": "site-tower", "category": "engineering", "title": "Tower",
                                          "round": ROUND_ID})
job_id, why = queue.add("claude-test-1", first_prompt, "high", engine="claude")
rec1, bundle1 = run.run_job("claude-test-1", str(first_prompt), "high", engine="claude", timeout_min=5, log=noop,
                            job={"id": job_id})
check("the first run completes", rec1["status"] == "complete" and rec1["validation"]["passed"],
      (rec1["status"], rec1.get("status_detail"), rec1["validation"]))
got1 = upload.publish(bundle1, log=noop)
queue.update(job_id, run_id=rec1["run_id"], bundle=str(bundle1))
queue.finish(job_id, "done", "complete")
check("...is listed under the round", (got1.get("listed") or {}).get("round") == ROUND_ID
      and [c["id"] for c in cards()] == [listing.result_id(rec1["run_id"])], got1)
check("...and its local copy is gone, as after every upload", not bundle1.exists())

# ---------- the queue's rules ----------
set_round(NEW)
fu_prompt = prompt_file("tower-gcode", 'Earlier you were given this round: "{original_task}" Add a G-code file sliced from '
                        "your STL for a Sovol SV04, and its figures to your page. Don't redesign it.",
                        {"id": "follow-up-tower-gcode", "kind": "follow-up", "title": "Tower: G-code follow-up",
                         "round": ROUND_ID, "round_task_sha256": listing.task_sha(NEW),
                         "asked_for": "a G-code file ready to print on a Sovol SV04"})
other, _ = queue.add("claude-test-1", prompt_file("other", "Make a page.", {"id": "other"}), "high", engine="claude")
not_done, _ = queue.add("claude-test-1", prompt_file("other2", "Make a game.", {"id": "other2"}), "high", engine="claude")
check("a follow-up needs a finished run", queue.add_follow_up(not_done, fu_prompt)[0] is None)
check("...and a follow-up prompt", queue.add_follow_up(job_id, first_prompt)[0] is None)
fu_id, why = queue.add_follow_up(job_id, fu_prompt)
fu_job = queue.get(fu_id)
check("a follow-up is queued with the first run's model, engine and effort, first in line",
      fu_id and fu_job["follow_up_of"] == job_id and fu_job["prompt_kind"] == "follow-up"
      and (fu_job["model"], fu_job["engine"], fu_job["effort"]) == ("claude-test-1", "claude", "high")
      and queue.ready()[0]["id"] == fu_id, why)
check("...only once", queue.add_follow_up(job_id, fu_prompt)[0] is None)

# A job queued with a relative path (prompts/site/x.md, as `mw queue add` takes it) still takes a synced prompt.
rel = "prompts/site/printed-5kg-tower.md"
if (ROOT / rel).is_file():
    rel_id, _ = queue.add("claude-test-1", rel, "low", engine="claude")
    with queue.connect() as db:
        db.execute("UPDATE jobs SET prompt_text = 'old', prompt_sha256 = 'old' WHERE id = ?", (rel_id,))
    check("a job queued with a relative path takes the round's new prompt when it syncs",
          queue.refresh_prompt(ROOT / rel) == [rel_id] and queue.get(rel_id)["prompt_text"] == (ROOT / rel).read_text())
    queue.cancel(rel_id)

# ---------- the follow-up ----------
first = followup.fetch_original(dict(queue.get(job_id)))
check("the first run is fetched back from the site and checked against the ledger",
      first["record"]["run_id"] == rec1["run_id"] and sha(first["zip"]) == rec1["build"]["zip"]["sha256"])
time.sleep(1.1)   # a run's id carries the second it started
fu_file = TMP / "fu-job.md"
fu_file.write_text(fu_job["prompt_text"])
rec2, bundle2 = run.run_job("claude-test-1", str(fu_file), "high", engine="claude", timeout_min=5, log=noop,
                            job={"id": fu_id, "follow_up_of": job_id}, follow_up=first)
said = (bundle2 / "final-message.txt").read_text()
check("the follow-up completes and passes its checks", rec2["status"] == "complete" and rec2["validation"]["passed"],
      (rec2["status"], rec2.get("status_detail"), rec2["validation"]))
check("...its model was sent its own files back with the request", "FOLLOW_UP" in said and "HAS_FIRST_FILES" in said
      and OLD in (bundle2 / "prompt.txt").read_text(), said)
with zipfile.ZipFile(bundle2 / "source.zip") as z:
    gcode = z.read("tower.gcode").decode()
check("...found no slicer in the sandbox, and its own G-code is in the build",
      "NO_SLICER" in said and gcode.startswith("; written by the model"), said)
check("...it's listed as the round's task now, with what each part was sent",
      rec2["prompt"]["task"] == NEW and rec2["prompt"]["task_sha256"] == listing.task_sha(NEW)
      and rec2["prompt"]["parts"][0]["task"] == OLD and rec2["prompt"]["parts"][0]["run_id"] == rec1["run_id"]
      and OLD in rec2["prompt"]["parts"][1]["request"], rec2["prompt"])
check("...its own figures are its own part; the two together are in combined",
      rec2["tokens"]["total"] == 3310 and rec2["combined"]["tokens"]["total"] == rec1["tokens"]["total"] + 3310
      and rec2["combined"]["cost_usd"] == 0.75
      and rec2["combined"]["elapsed_seconds"] == rec1["timing"]["elapsed_seconds"] + rec2["timing"]["elapsed_seconds"],
      rec2.get("combined"))
led = [json.loads(l) for l in config.LEDGER.read_text().splitlines()]
mine = [l for l in led if l.get("run_id") == rec2["run_id"] and l.get("status")]
check("...and the ledger counts only its own part, so lifetime totals aren't counted twice",
      mine and mine[-1]["tokens"]["total"] == 3310, mine[-1:])
set_round(OLD)
try:
    followup.round_task({"round": ROUND_ID, "round_task_sha256": listing.task_sha(NEW)})
    check("a follow-up doesn't run against wording it wasn't written for", False)
except followup.FollowUpError:
    check("a follow-up doesn't run against wording it wasn't written for", True)
set_round(NEW)

got2 = upload.publish(bundle2, log=noop)
shown = cards()
card = next((c for c in shown if c["id"] == listing.result_id(rec2["run_id"])), None)
check("the follow-up is listed, and the first run's card comes down",
      card is not None and [c["id"] for c in shown] == [card["id"]]
      and (got2["listed"] or {}).get("replaces") == {"run_id": rec1["run_id"], "unlisted": True}, (got2, shown))
check("...its card shows the two parts added together",
      card and card["tokens"] == rec1["tokens"]["total"] + 3310 and card["costMicros"] == 750000
      and card["seconds"] == round(rec1["timing"]["elapsed_seconds"] + rec2["timing"]["elapsed_seconds"]), card)
check("...and says so", card and "Built in two parts by the same model" in card["notes"]
      and "a G-code file ready to print on a Sovol SV04" in card["notes"], card and card["notes"])
check("...the first run's files stay stored on the site", (TMP / "site" / rec1["run_id"] / "record.json").is_file()
      and (TMP / "site" / rec1["run_id"] / "files" / "source.zip").is_file())

# ---------- a redone follow-up, run by the worker: listed, then wiped last ----------
from mwp import live, worker  # noqa: E402
queue.update(fu_id, run_id=rec2["run_id"], bundle=str(bundle2))
queue.finish(fu_id, "done", "complete")
check("the same follow-up isn't queued twice", queue.add_follow_up(job_id, fu_prompt)[0] is None)
redo_id, why = queue.add_follow_up(job_id, fu_prompt, redo=True)
check("...but it can be redone after it finished, first in line", redo_id and queue.ready()[0]["id"] == redo_id, why)
seen = {}
real_publish = upload.publish


def spy(bundle, delete_after=True, log=print):
    rid = json.loads((bundle / "run.json").read_text())["run_id"]
    root = (run._AFTER_UPLOAD.get(rid) or (None, None))[0]
    seen.update(sandbox=bool(root) and Path(root).is_dir(), bundle=bundle.is_dir(), delete_after=delete_after,
                step=json.loads(live.PATH.read_text()).get("step"), root=root)
    got = real_publish(bundle, delete_after=delete_after, log=log)
    seen["after"] = {"sandbox": bool(root) and Path(root).is_dir(), "bundle": bundle.is_dir()}
    return got


upload.publish = spy
time.sleep(1.1)
said = []
out = worker.run_one(queue.get(redo_id), None, log=said.append)
upload.publish = real_publish
redo = queue.get(redo_id)
check("the redo runs and is listed", out == "done" and "listed" in (redo["detail"] or ""), (out, redo["detail"], said[-3:]))
check("...uploaded and listed while its sandbox and local copy are still here",
      seen.get("sandbox") and seen.get("bundle") and seen.get("delete_after") is False and seen.get("step") == "upload"
      and seen["after"] == {"sandbox": True, "bundle": True}, seen)
check("...then wiped last: the sandbox and the local copy are gone",
      not Path(seen.get("root") or "/nonexistent").exists() and not Path(redo["bundle"]).exists())
led = [json.loads(l) for l in config.LEDGER.read_text().splitlines()]
order = [l.get("event") for l in led if l.get("run_id") == redo["run_id"] and l.get("event") in ("uploaded", "wiped")]
wiped = [l for l in led if l.get("run_id") == redo["run_id"] and l.get("event") == "wiped"]
check("...the ledger has the upload, then the wipe, done", order == ["uploaded", "wiped"] and wiped[0]["done"]
      and wiped[0]["sandbox_deleted"] and wiped[0]["local_copy_deleted"], (order, wiped))
lv = json.loads(live.PATH.read_text())
check("...and the steps end with the wipe", lv["steps"][-3:] == ["upload", "listed", "wipe"]
      and lv.get("reached") == "wipe" and lv.get("outcome") == "listed" and not lv.get("marks"), lv.get("steps"))
shown = cards()
check("the redo's card replaces the earlier follow-up's", [c["id"] for c in shown] == [listing.result_id(redo["run_id"])],
      [c["id"] for c in shown])

for p in servers:
    p.terminate()
print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
