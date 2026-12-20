"""Checks the limits that end a run that has gone wrong, and Blender inside the run sandbox:
- every run stops after 3 hours in all (a job may ask for less, not more);
- a reply that grows past the run's context window is cut off at the proxy, and the run is stopped and failed;
- Blender, when installed, is on the run's PATH, readable in the sandbox, and loads the guard that keeps its renders on
  the CPU (the sandbox gives runs no GPU), without weakening the isolation self-test.
Run: python3 tests/run_limits_test.py"""
import http.server
import json
import os
import socketserver
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-limits-test-"))
os.environ["MWP_DATA"] = str(TMP / "data")
sys.path.insert(0, str(ROOT))
from mwp import blender, codex, config, run, sandbox  # noqa: E402  (after MWP_DATA is set)
from mwp.proxy import EngineProxy  # noqa: E402

config.ensure_dirs()

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


# --- the 3-hour limit
check("the standard limit is 3 hours", config.RUN_TIME_LIMIT_MIN == 180, config.RUN_TIME_LIMIT_MIN)
check("a job with no limit of its own gets 3 hours", run.run_limit_min(0) == 180)
check("a job may ask for less (the 30-minute first look)", run.run_limit_min(30) == 30)
check("...but not for more", run.run_limit_min(500) == 180)
check("the limit reads as '3-hour'", run.limit_label(180) == "3-hour", run.limit_label(180))
check("...and a shorter one in minutes", run.limit_label(30) == "30-minute", run.limit_label(30))

# --- a runaway reply, through the real proxy, from a stand-in engine that never stops
upstream_saw_close = threading.Event()


class Endless(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length") or 0))
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        piece = b'event: response.output_text.delta\ndata: {"type":"response.output_text.delta","delta":"bridge "}\n\n'
        try:
            for _ in range(100000):
                self.wfile.write(piece * 5)
                self.wfile.flush()
                time.sleep(0.002)
        except (BrokenPipeError, ConnectionResetError):
            upstream_saw_close.set()


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


up = Server(("127.0.0.1", 0), Endless)
threading.Thread(target=up.serve_forever, daemon=True).start()
port = up.server_address[1]
logs = TMP / "proxy"
logs.mkdir()
proxy_port = 47000 + os.getpid() % 1000
proxy = EngineProxy(f"http://127.0.0.1:{port}/v1", proxy_port, "inkling-test", logs / "requests.jsonl",
                    logs / "first-request.json", max_reply_tokens=200).start()
body = json.dumps({"model": "inkling-test", "input": "fold a bridge", "stream": True}).encode()
got = b""
err = None
try:
    with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{proxy_port}/v1/responses", data=body,
                                                       method="POST"), timeout=30) as r:
        while True:
            c = r.read(4096)
            if not c:
                break
            got += c
except Exception as e:   # the cut stream may end as an incomplete read: that's the point
    err = e
time.sleep(0.5)
ra = proxy.runaway
check("the proxy notices a reply past the run's context window", bool(ra) and ra["limit"] == 200, ra)
check("...and cuts it off there, not much later", ra and 200 < ra["tokens"] <= 260, ra)
check("the run's client got only the part before the cut", 0 < got.count(b'.delta"') <= 260, got.count(b'.delta"'))
check("the engine's stream is closed, so it stops generating", upstream_saw_close.wait(5))
proxy.stop()
rec = json.loads((logs / "requests.jsonl").read_text().splitlines()[-1])
check("the request's record says why it was cut", "context" in (rec.get("cut_off") or ""), rec.get("cut_off"))
up.shutdown()

quiet = EngineProxy("http://127.0.0.1:9/v1", proxy_port + 1, "m", logs / "r2.jsonl", logs / "f2.json")
check("without a context window, nothing is cut", quiet.max_reply_tokens is None and quiet.runaway is None)

# --- the runner stops Codex at once when the proxy reports a runaway reply
rd = TMP / "runs" / "runaway"
for d in ("workspace", "home", "tmp", "tmp/zsh", "codex-home"):
    (rd / d).mkdir(parents=True, exist_ok=True)
sandbox.write_profile(rd)
stand_in = Path(os.path.realpath(rd)) / "codex-stand-in"   # inside the run folder, where the sandbox lets it run
stand_in.write_text("#!/bin/zsh -f\ncat >/dev/null\nwhile true; do sleep 1; done\n")
stand_in.chmod(0o755)
real_bin = config.CODEX_BIN
config.CODEX_BIN = stand_in
t0 = time.time()
flag = {"on": False}
threading.Timer(2, lambda: flag.update(on=True)).start()
try:
    result = codex.run(rd, "fold a bridge", 600, TMP / "events.jsonl", rd / "final.txt", TMP / "stderr.log",
                       idle_s=1200, activity=time.time,
                       stop_reason=lambda: "runaway reply" if flag["on"] else None)
finally:
    config.CODEX_BIN = real_bin
took = time.time() - t0
check("the run is stopped for the runaway reply", result["stopped_for"] == "runaway reply",
      (result["stopped_for"], result.get("exit_code"), (TMP / "stderr.log").read_text()[-300:]))
check("...within seconds, not at the idle or time limit", 2 <= took < 15, round(took, 1))

# --- Blender for the runs (uses the copy installed on this Mac, if there is one)
check("no Blender installed: nothing is added", blender.app() is None and blender.env() == {}
      and blender.read_roots() == ([], []) and blender.note("In Blender, make a statue") == "")
real_root = ROOT / "data" / "engines" / "blender"
blender.ROOT = real_root
if blender.app() is None:
    print("skip Blender checks: Blender isn't installed in data/engines/blender")
else:
    v = blender.version()
    check("the newest installed Blender is found", v and blender.binary().is_file(), v)
    check("the task's instructions mention Blender only when the task asks for it",
          "blender -b" in blender.note("In Blender, make a 3D Statue of Liberty") and blender.note("Make a game") == "")
    check("...and say it renders with Cycles on the CPU", "Cycles on the CPU" in blender.note("blender"))
    check("the run's environment points Blender at the guard",
          blender.env() == {"BLENDER_SYSTEM_SCRIPTS": str(blender.GUARD_DIR)})
    rd = TMP / "runs" / "blender"
    for d in ("workspace", "home", "tmp", "tmp/zsh"):
        (rd / d).mkdir(parents=True, exist_ok=True)
    prof = sandbox.profile(rd)
    app = os.path.realpath(blender.app())
    check("the sandbox lets the run read and load Blender", prof.count(app) >= 3)
    check("...and read the guard", os.path.realpath(blender.GUARD_DIR) in prof)
    sandbox.write_profile(rd)
    sandbox.prepare_home(rd)
    cmd = Path(os.path.realpath(rd)) / "tools" / "bin" / "blender"
    check("the run has a blender command", cmd.is_file() and os.access(cmd, os.X_OK))
    env = sandbox.sandbox_env(rd)
    check("...on its PATH", str(cmd.parent) in env["PATH"] and str(cmd.parent) in (rd / "home" / ".zprofile").read_text())
    import subprocess
    probe = ("blender -b --factory-startup --python-expr \"import bpy; print('GUARD', any(getattr(h, '__name__', '') "
             "== 'before_render' for h in bpy.app.handlers.render_init), bpy.context.scene.render.engine)\"")
    p = subprocess.run(sandbox.wrap(rd, ["/bin/zsh", "-lc", probe]), env=env, cwd=str(rd / "workspace"),
                       capture_output=True, text=True, timeout=120)
    check("Blender starts inside the sandbox and loads the guard", "GUARD True CYCLES" in p.stdout,
          (p.stdout + p.stderr)[-600:])
    ok, checks = sandbox.selftest(rd)
    check("the isolation self-test still passes with Blender added", ok,
          [c for c in checks if c["result"] != "pass"])

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
