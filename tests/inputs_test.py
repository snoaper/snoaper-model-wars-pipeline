"""Checks starter files ("inputs"): prompts.sync fetches a round's starter files from the catalog's own site and
records them in its prompt file, run.stage_inputs copies them into a run's workspace, and compose_prompt names them.
Uses a throwaway folder and a site served on 127.0.0.1 only.  Run: python3 tests/inputs_test.py"""
import functools
import hashlib
import http.server
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp(prefix="mwp-inputs-"))
os.environ["MWP_DATA"] = str(tmp / "data")
sys.path.insert(0, str(ROOT))
from mwp import config, prompts, queue, run  # noqa: E402  (after MWP_DATA is set)

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        # Like Cloudflare Pages: …/index.html answers 308 with the folder's address
        if self.path.startswith("/model-wars/starters/") and self.path.endswith("/index.html"):
            self.send_response(308)
            self.send_header("Location", self.path[:-len("index.html")])
            self.end_headers()
            return
        if self.path == "/model-wars/away.js":
            self.send_response(302)
            self.send_header("Location", "http://localhost:1/x.js")
            self.end_headers()
            return
        return super().do_GET()


config.ensure_dirs()
site = tmp / "site"
(site / "model-wars" / "starters" / "ball").mkdir(parents=True)
(site / "model-wars" / "starters" / "three").mkdir(parents=True)
(site / "model-wars" / "starters" / "ball" / "index.html").write_text("<!doctype html><p>starter</p>")
(site / "model-wars" / "starters" / "three" / "three.module.js").write_text("export const THREE = 1;")
BOUNDARY = "\n\nThis is an independent Model Wars run. Work only inside the isolated workspace assigned to this run."
catalog = {"rounds": [
    {"id": "ball", "section": "engineering", "title": "Ball", "prompt": "Launch the ball." + BOUNDARY,
     "inputs": ["starters/ball/index.html", "starters/three/three.module.js"], "results": []},
    {"id": "plain", "title": "Plain", "prompt": "Make a game." + BOUNDARY, "results": []},
    {"id": "elsewhere", "title": "Elsewhere", "prompt": "Use a file from another site." + BOUNDARY,
     "inputs": ["https://example.com/x.js"], "results": []},
    {"id": "missing", "title": "Missing", "prompt": "Use a file that isn't there." + BOUNDARY,
     "inputs": ["starters/none/index.html"], "results": []},
    {"id": "away", "title": "Away", "prompt": "Use a file that moved to another site." + BOUNDARY,
     "inputs": ["away.js"], "results": []},
]}


def write_catalog():
    (site / "model-wars" / "catalog.json").write_text(json.dumps(catalog))


write_catalog()
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(site)))
threading.Thread(target=server.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{server.server_address[1]}/model-wars/catalog.json"
prompts.SITE_DIR = tmp / "prompts" / "site"
prompts.INPUTS_DIR = prompts.SITE_DIR / "inputs"
quiet = lambda *a: None  # noqa: E731

try:
    got = prompts.sync(URL, log=quiet)
    check("a round's starter files are fetched with its prompt, following a 308 redirect as Cloudflare Pages sends",
          sorted(got["added"]) == ["ball", "plain"]
          and (prompts.INPUTS_DIR / "ball" / "index.html").read_text() == "<!doctype html><p>starter</p>"
          and (prompts.INPUTS_DIR / "ball" / "three.module.js").exists(), got)
    check("a starter file on another site, redirected to one, or not there, leaves that round out and says why",
          sorted(f.split(":")[0] for f in got["failed"]) == ["away", "elsewhere", "missing"]
          and any(f.startswith("away:") and "another site" in f for f in got["failed"])
          and not (prompts.SITE_DIR / "elsewhere.md").exists() and not (prompts.SITE_DIR / "missing.md").exists(), got["failed"])
    meta, task = run.load_prompt(prompts.SITE_DIR / "ball.md")
    check("the prompt file names the starter files and keeps a hash of them",
          meta.get("inputs") == "index.html, three.module.js" and len(meta.get("inputs_sha256", "")) == 64
          and task.startswith("Launch the ball."), meta)
    plain, _ = run.load_prompt(prompts.SITE_DIR / "plain.md")
    check("a round without starter files says nothing about them", "inputs" not in plain, plain)

    again = prompts.sync(URL, log=quiet)
    check("syncing again changes nothing", again["same"] == 2 and not again["added"] and not again["changed"], again)

    (prompts.INPUTS_DIR / "ball" / "index.html").unlink()
    back = prompts.sync(URL, log=quiet)
    check("a deleted starter file is put back without counting the prompt as changed",
          (prompts.INPUTS_DIR / "ball" / "index.html").exists() and back["same"] == 2 and not back["changed"], back)

    waiting, _ = queue.add("model-a", prompts.SITE_DIR / "ball.md", "high")
    started, _ = queue.add("model-b", prompts.SITE_DIR / "ball.md", "high")
    queue.finish(started, "done", "complete")
    old_text = queue.get(waiting)["prompt_text"]
    (site / "model-wars" / "starters" / "ball" / "index.html").write_text("<!doctype html><p>a new starter</p>")
    changed = prompts.sync(URL, log=quiet)
    check("a waiting job of a changed round takes the new version; a finished one keeps what it ran",
          changed.get("refreshed") == {"ball": [waiting]}
          and queue.get(waiting)["prompt_text"] == (prompts.SITE_DIR / "ball.md").read_text() != old_text
          and queue.get(started)["prompt_text"] == old_text, changed)
    again, why = queue.retry(started)
    check("a finished job put back in the queue runs the round's current wording, not the one it last ran",
          again == started and queue.get(started)["prompt_text"] == (prompts.SITE_DIR / "ball.md").read_text() != old_text,
          why)
    meta2, _ = run.load_prompt(prompts.SITE_DIR / "ball.md")
    check("a changed starter file counts as a changed prompt", changed["changed"] == ["ball"]
          and meta2["inputs_sha256"] != meta["inputs_sha256"]
          and (prompts.INPUTS_DIR / "ball" / "index.html").read_text().endswith("a new starter</p>"), changed)

    ws = tmp / "workspace"
    ws.mkdir()
    staged = run.stage_inputs(meta2, ws)
    check("a run's workspace gets the starter files, with their hashes", sorted(staged) == ["index.html", "three.module.js"]
          and staged["index.html"] == hashlib.sha256((ws / "index.html").read_bytes()).hexdigest(), staged)
    check("a round without starter files stages nothing", run.stage_inputs(plain, tmp / "workspace") == {})
    text = run.compose_prompt("Launch the ball.", str(ws), isolation_block=False, inputs=list(staged))
    check("the model is told the starter files are in its workspace",
          "starter files are already in your workspace: index.html, three.module.js" in text, text)
    check("a prompt without starter files says nothing about them",
          "starter" not in run.compose_prompt("Make a game.", str(ws), isolation_block=False))
    (prompts.INPUTS_DIR / "ball" / "three.module.js").unlink()
    try:
        run.stage_inputs(meta2, tmp / "workspace")
        check("a missing starter file stops the run before it starts", False)
    except run.RunBlocked as e:
        check("a missing starter file stops the run before it starts", "three.module.js" in str(e), e)

    catalog["rounds"][0]["inputs"] = ["starters/ball/index.html", "starters/../ball/index.html"]
    write_catalog()
    dup = prompts.sync(URL, log=quiet)
    check("two starter files with the same name are refused", any(f.startswith("ball:") for f in dup["failed"]), dup)
finally:
    server.shutdown()

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
