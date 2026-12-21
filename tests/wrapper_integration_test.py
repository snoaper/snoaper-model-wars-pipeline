"""One ordinary job and its private trial through the real worker, Mac sandbox, proxy and packager.
The CLI and model are local stand-ins. No GPU, accounts or external services. Run this file with python3.
"""
import http.server
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parent.parent
TEMP = tempfile.TemporaryDirectory(prefix="mwp-wrapper-integration-")
TMP = Path(TEMP.name).resolve()
CLI = TMP / "fake" / "codex-cli" / "codex"
os.environ.pop("MWP_CODEX_APP", None)
with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    os.environ.update(MWP_PROXY_PORT=str(sock.getsockname()[1]), MWP_RUN_ROOT=str(TMP / "runs"),
                      MWP_DATA=str(TMP / "data"), MWP_CODEX=str(CLI), NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
sys.path.insert(0, str(ROOT))
from mwp import config, frontier, live, pricing, queue, run, sandbox, telemetry, upload, worker  # noqa: E402
config.save_settings({"intelligence_wrapper_on": True})   # off by default; these tests use it (see wrapper_switch_test)

CLI.parent.mkdir(parents=True)
CLI.write_text(r'''#!/usr/bin/python3 -I
import http.client, json, os, re, sys
from pathlib import Path
if "--version" in sys.argv:
    print("codex-cli test")
    sys.exit(0)
assert "--ephemeral" in sys.argv
home = Path(os.environ["CODEX_HOME"])
cfg = (home / "config.toml").read_text()
assert json.loads((home / "models.json").read_text())["models"][0]["context_window"] == 65536
def value(key):
    return re.search(r'^' + key + r' = "([^"]+)"', cfg, re.M)[1]
assert value("model_provider") == "mwp" and value("web_search") == "disabled"
port = re.fullmatch(r"http://127\.0\.0\.1:(\d+)/v1", value("base_url"))[1]
assert port == "%PROXY_PORT%"
prompt = sys.stdin.read()
assert str(Path.cwd()) in prompt
body = {"model": value("model"), "reasoning": {"effort": value("model_reasoning_effort")}, "input": prompt}
c = http.client.HTTPConnection("127.0.0.1", int(port), timeout=5)
c.request("POST", "/v1/responses", json.dumps(body).encode())
reply = json.load(c.getresponse())
usage = reply["usage"]
page = Path("index.html")
if reply["stage"] == "Build":
    assert not page.exists()
    page.write_text('<script src="main.js"></script>')
    # State writable by the first turn must never become the reviewer's settings or permissions.
    (home / "config.toml").write_text("replaced by the build")
    (home.parent / "sandbox.sb").write_text("invalid profile")
else:
    assert 'src="main.js"' in page.read_text()
    Path("main.js").write_text("// fixed")
Path(sys.argv[sys.argv.index("-o") + 1]).write_text(reply["stage"])
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": usage["input_tokens"],
    "cached_input_tokens": usage["input_tokens_details"]["cached_tokens"], "output_tokens": usage["output_tokens"]}}))
'''.replace("%PROXY_PORT%", str(config.PROXY_PORT)))
CLI.chmod(0o755)


class LocalReplies(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append(req)
        review = "This is the review pass" in req["input"]
        usage = {"input_tokens": 70 if review else 100, "output_tokens": 10 if review else 20,
                 "input_tokens_details": {"cached_tokens": 30 if review else 0}}
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"usage": usage, "stage": "Review" if review else "Build"}).encode())


def probe(directory, check_proxy, gate_host=None):
    """Use only the sandbox's own temporary canary for this check, with no network probes."""
    sandbox.prepare_home(directory)
    command = sandbox.wrap(directory, ["/bin/cat", str(TMP / "canary")])
    result = subprocess.run(command, env=sandbox.sandbox_env(directory), capture_output=True, timeout=10)
    denied = bool(check_proxy and result.returncode and not result.stdout)
    return denied, [{"check": "canary denied", "result": "pass" if denied else "FAIL"}]


class WrapperIntegration(unittest.TestCase):
    def run_job(self, jid):
        log = []
        status = worker.run_one(queue.get(jid), None, log=log.append)
        job = queue.get(jid)
        self.assertIsNotNone(job["bundle"], log)
        bundle = Path(job["bundle"])
        if status != "done":
            log.extend(p.read_text()[-500:] for p in bundle.glob("*stderr.log"))
        self.assertEqual(status, "done", log)
        self.assertEqual(job["result"], "complete")
        rec = json.loads((bundle / "run.json").read_text())
        self.assertTrue(rec["validation"]["passed"], rec["validation"])
        self.assertTrue(rec["token_cross_check"]["matches"])
        if rec["purge"].get("after_upload"):
            # A run that's sent is wiped last, after its upload (here it waits in the outbox): the ledger has the wipe.
            wiped = [json.loads(l) for l in config.LEDGER.read_text().splitlines()]
            wiped = [l for l in wiped if l.get("event") == "wiped" and l.get("run_id") == rec["run_id"]]
            self.assertTrue(wiped and wiped[-1]["sandbox_deleted"] and wiped[-1]["model_unloaded"]
                            and wiped[-1]["local_copy_kept"], wiped)
        else:
            self.assertTrue(rec["purge"]["done"])
        return rec, bundle

    def test_build_and_review(self):
        self.assertEqual(config.CODEX_BIN, CLI)
        self.assertEqual(queue.DB.parent, TMP / "data")
        self.assertEqual(config.RUN_ROOT, TMP / "runs")
        (TMP / "canary").write_text("private")
        upstream = http.server.HTTPServer(("127.0.0.1", 0), LocalReplies)
        upstream.calls = []
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        self.addCleanup(upstream.server_close)
        self.addCleanup(upstream.shutdown)
        engine = SimpleNamespace(NAME="ollama", API="http://127.0.0.1:%d" % upstream.server_port,
                                 REPORTS_REASONING_TOKENS=False, version=lambda: "test", free_memory_gb=lambda: 48,
                                 load=Mock(return_value={"load_seconds": 0}), unload_all=Mock(return_value=[]),
                                 record=lambda *_: dict(name="ollama", version="test", backend="fake", nodes=1, tp_size=1))
        model = dict(id="test:local", name="Test", context_length=65536)
        pre = dict(engine=engine, model_id=model["id"], model=model, routing="test", efforts=["high", "xhigh"],
                   need_gb=1, need_basis="test")
        machine = dict(label="test", chip="test", memory_gb=48, macos_version="test")
        price = Mock(return_value=dict(price_basis="test", api_equivalent_usd=1))
        baseline_upload = Mock(return_value="waiting in the outbox")
        for module, overrides in [
            (run, dict(preflight=Mock(return_value=pre), start_watch=lambda _: None)),
            (telemetry, dict(machine=lambda: machine, load_average=list, busiest_processes=list)),
            (sandbox, dict(selftest=probe)), (pricing, dict(cost=price)), (live, dict(watch=Mock())),
            (frontier, dict(_secret_values=list)), (worker, dict(notify=Mock(), _upload_status=baseline_upload)),
        ]:
            patches = patch.multiple(module, **overrides)
            patches.start()
            self.addCleanup(patches.stop)

        task = TMP / "task.md"
        task.write_text("---\nid: page\ncategory: games\n---\nMake a page.\n")
        original, _ = queue.add(model["id"], task, "xhigh", engine="ollama", context=65536, timeout_min=2)
        direct, original_dir = self.run_job(original)
        self.assertEqual((direct["tokens"]["total"], len(upstream.calls)), (120, 1))
        self.assertFalse(direct.get("intelligence_wrapper"))
        task.write_text("A later revision must not affect a copy queued from History.")
        wrapped, why = queue.queue_wrapped_copy(original)
        self.assertIsNone(why)
        trial, trial_dir = self.run_job(wrapped)
        self.assertEqual(trial["prompt"]["task_sha256"], direct["prompt"]["task_sha256"])
        self.assertEqual(trial["job"]["wrapper_of"], original)
        self.assertEqual(trial_dir.parent, config.WRAPPED_RUNS)
        self.assertEqual(live.read()["outcome"], "local")
        ledger = [json.loads(line) for line in config.LEDGER.read_text().splitlines()]
        self.assertTrue(any(row.get("wrapper_of") == original and row.get("intelligence_wrapper") for row in ledger))
        self.assertEqual(upload.pending(), [original_dir])
        baseline_upload.assert_called_once()
        self.assertEqual(engine.load.call_count, 2)  # one load for both passes of the trial
        self.assertEqual(len(upstream.calls), 3)
        for req, prompt in zip(upstream.calls, (original_dir / "prompt.txt", trial_dir / "prompt.txt",
                                               trial_dir / "review-prompt.txt")):
            self.assertEqual(req["input"], prompt.read_text())
            self.assertEqual((req["model"], req["reasoning"]["effort"]), ("test:local", "xhigh"))
            self.assertTrue(req["input"].startswith("Make a page."))
        report = trial["wrapper"]
        self.assertEqual([p["stage"] for p in report["passes"]], ["Build", "Review"])
        self.assertIn(report["before_review"][0], upstream.calls[-1]["input"])
        self.assertEqual(report["after_review"], [])
        self.assertEqual(trial["tokens"]["total"], 200)
        self.assertEqual(trial["tokens"]["cached_input"], 30)
        self.assertEqual(price.call_args.args[2], dict(input_tokens=170, cached_input_tokens=30,
                                                      cache_write_tokens=0, output_tokens=30))
        self.assertEqual(trial["timing"]["time_limit_seconds"], 120)
        self.assertGreaterEqual(trial["timing"]["elapsed_seconds"], sum(p["elapsed_seconds"] for p in report["passes"]))
        self.assertEqual((trial_dir / "build-final-message.txt").read_text(), "Build")
        self.assertEqual((trial_dir / "final-message.txt").read_text(), "Review")
        with zipfile.ZipFile(trial_dir / "source.zip") as z, zipfile.ZipFile(original_dir / "source.zip") as plain:
            self.assertEqual(z.read("main.js"), b"// fixed")
            self.assertNotIn("main.js", plain.namelist())
        with zipfile.ZipFile(trial_dir / "before-review.zip") as first:
            self.assertIn("index.html", first.namelist())
            self.assertNotIn("main.js", first.namelist())
        # A manual, plain-text trial has no job to end its live record or supply a round category.
        manual, folder = run.run_job(model["id"], task, "high", engine="ollama", intelligence_wrapper=True,
                                     log=lambda _: None)
        self.assertEqual((manual["status"], manual["prompt"]["category"]), ("complete", "custom"))
        self.assertEqual((live.read()["step"], live.read()["outcome"]), ("done", "local"))
        self.assertEqual(folder.parent, config.WRAPPED_RUNS)
        self.assertEqual(upload.pending(), [original_dir])
        self.assertEqual(len(upstream.calls), 5)
        self.assertEqual(list(config.RUN_ROOT.iterdir()), [])


def tearDownModule():
    TEMP.cleanup()


if __name__ == "__main__":
    unittest.main()
