"""The per-job dashboard controls, including the page's JS. No real engine, GPU, browser or Finder."""
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
TEMP = tempfile.TemporaryDirectory(prefix="mwp-wrapper-dashboard-")
os.environ["MWP_DATA"] = str(Path(TEMP.name) / "data")
os.environ["MWP_RUN_ROOT"] = str(Path(TEMP.name) / "runs")
sys.path.insert(0, str(ROOT))
from mwp import config, dashboard, live, queue  # noqa: E402
config.save_settings({"intelligence_wrapper_on": True})   # off by default; these tests use it (see wrapper_switch_test)

JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")


class WrapperDashboard(unittest.TestCase):
    def setUp(self):
        config.ensure_dirs()
        queue.DB = config.DATA / (self._testMethodName + ".db")
        live.PATH.unlink(missing_ok=True)
        self.prompt = config.DATA / "example.md"
        self.prompt.write_text("Make a page.\n")
        fake = patch.object(dashboard, "model_info", side_effect=lambda name, engine: {
            "display": name, "engine": engine, "on_mac": True, "size_gb": 10, "hosted": engine in dashboard.HOSTED})
        fake.start()
        self.addCleanup(fake.stop)

    def add(self, engine="ollama", wrapped=False, test=False):
        prompt = ROOT / "prompts" / "smoke-counter.md" if test else self.prompt
        job_id, why = queue.add("Example", prompt, "high", engine=engine, intelligence_wrapper=wrapped)
        self.assertIsNone(why)
        return job_id

    def post(self, job_id, action, status=200, **body):
        code, result = dashboard.act(f"/api/jobs/{job_id}/{action}", body)
        self.assertEqual(code, status, result)
        self.assertIn("ok" if status == 200 else "error", result)
        return result

    def test_select_individual_prompts_and_show_active_pass(self):
        local, other = self.add(), self.add("exo")
        excluded = [self.add("claude"), self.add("chatgpt"), self.add("google"), self.add(test=True)]
        jobs = dashboard.waiting_jobs({})
        self.assertEqual([j["id"] for j in jobs if j["wrapper_editable"]], [local, other])
        self.assertFalse(any(j["intelligence_wrapper"] for j in jobs))
        for value in (None, 1, "false", [], {}):
            self.post(local, "wrapper", 400, enabled=value)
        for job in excluded:
            self.post(job, "wrapper", 409, enabled=True)
            queue.finish(job, "done")
            self.post(job, "wrapped-copy", 409)
        self.assertFalse(any(j["can_queue_wrapped_copy"] for j in dashboard.history({}, [])))
        self.post(local, "wrapper", enabled=True)
        self.assertEqual([j["intelligence_wrapper"] for j in dashboard.waiting_jobs({})], [True, False])
        queue.start(local, 1)
        self.post(local, "wrapper", 409, enabled=False)
        live.begin(job_id=local, step="building", wrapper_stage="Build", intelligence_wrapper=True)
        job, arena = dashboard.running_view({})
        self.assertTrue(job["intelligence_wrapper"] and arena["intelligence_wrapper"])
        self.assertFalse(job["wrapper_editable"])
        self.assertEqual(arena["wrapper_stage"], "Build")
        live.update(wrapper_stage="Review")
        self.assertEqual(dashboard.running_view({})[1]["wrapper_stage"], "Review")

    def test_queue_and_remove_history_copy(self):
        original = self.add()
        queue.finish(original, "done", run_id="first", result="complete")
        self.assertTrue(dashboard.history({}, [])[0]["can_queue_wrapped_copy"])
        copy = self.post(original, "wrapped-copy")["job_id"]
        row = dashboard.history({}, [])[0]
        self.assertFalse(row["can_queue_wrapped_copy"])
        self.assertEqual(row["wrapped_copy"], copy)
        job = dashboard.waiting_jobs({})[0]
        self.assertEqual((job["id"], job["wrapper_of"], job["wrapper_editable"]), (copy, original, False))
        self.assertFalse(job["context_editable"])
        self.post(copy, "context", 409, tokens=65536)
        self.post(original, "wrapped-copy", 409)
        self.post(original, "remove-wrapped-copy", 409)
        self.post(copy, "remove-wrapped-copy")
        self.assertTrue(dashboard.history({}, [])[0]["can_queue_wrapped_copy"])
        self.assertEqual(dashboard.waiting_jobs({}), [])

    def test_dashboard_http_actions_use_only_the_chosen_job(self):
        first, second = self.add(), self.add("exo")
        # Serve only the request handler on a temporary port, with no worker or machine sampler.
        server = dashboard.Server(("127.0.0.1", 0), dashboard.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        http_client = http.client.HTTPConnection(*server.server_address, timeout=5)
        self.addCleanup(http_client.close)
        path = f"/api/jobs/{first}/wrapper"
        headers = {"Content-Type": "application/json"}
        def send(action, body, expected):
            http_client.request("POST", action, json.dumps(body), headers)
            reply = http_client.getresponse()
            data = json.load(reply)
            self.assertEqual(reply.status, expected, data)
            return data

        send(path, {"enabled": True}, 403)
        self.assertFalse(queue.get(first)["intelligence_wrapper"])
        headers["X-MWP-Dashboard"] = "1"
        send(path, {"enabled": True}, 200)
        self.assertTrue(queue.get(first)["intelligence_wrapper"])
        self.assertFalse(queue.get(second)["intelligence_wrapper"])
        send(path, {"enabled": False}, 200)
        queue.finish(first, "done", result="complete")
        send(path, {"enabled": True}, 409)
        trial = send(f"/api/jobs/{first}/wrapped-copy", {}, 200)["job_id"]
        self.assertEqual(queue.get(trial)["wrapper_of"], first)
        send(f"/api/jobs/{trial}/remove-wrapped-copy", {}, 200)
        self.assertEqual(queue.get(trial)["status"], "cancelled")
        self.assertEqual(queue.get(first)["status"], "done")

    def test_reveal_only_a_completed_wrapped_archive(self):
        job = self.add(wrapped=True)
        folder = config.WRAPPED_RUNS / "example-wrapped"
        folder.mkdir(parents=True)
        archive = folder / "source.zip"
        archive.write_bytes(b"trial")
        queue.finish(job, "done", run_id=folder.name, result="complete", bundle=str(folder))
        row = dashboard.history({}, [])[0]
        self.assertTrue(row["intelligence_wrapper"] and row["can_reveal_wrapped"])
        self.assertEqual(row["chip"], "Local only")
        self.assertFalse(row["can_queue_wrapped_copy"])
        with patch.object(dashboard.subprocess, "run") as show:
            self.post(job, "reveal-wrapped")
            show.assert_called_once_with(["/usr/bin/open", "-R", str(archive)], check=True, timeout=5)
            show.reset_mock()
            for key, bad in (("status", "held"), ("result", "failed"), ("intelligence_wrapper", 0),
                             ("bundle", str(config.DATA)), ("run_id", "../other")):
                before = queue.get(job)[key]
                queue.update(job, **{key: bad})
                self.post(job, "reveal-wrapped", 409)
                queue.update(job, **{key: before})
            archive.unlink()
            self.post(job, "reveal-wrapped", 400, path=str(self.prompt))
            self.post(job, "reveal-wrapped", 409)
            archive.symlink_to(self.prompt)
            self.post(job, "reveal-wrapped", 409)
            archive.unlink()
            folder.rmdir()
            (config.DATA / "source.zip").write_bytes(b"wrong folder")
            folder.symlink_to(config.DATA)
            self.post(job, "reveal-wrapped", 409)
            self.assertFalse(dashboard.history({}, [])[0]["can_reveal_wrapped"])
            show.assert_not_called()

    def test_ledger_only_trial(self):
        folder = config.WRAPPED_RUNS / "manual-wrapped"
        folder.mkdir(parents=True)
        archive = folder / "source.zip"
        archive.touch()
        ledger = [{"run_id": folder.name, "bundle": str(folder), "status": "complete", "intelligence_wrapper": True,
                   "validated": True, "purged": True}]
        row = dashboard.history({}, ledger)[0]
        self.assertEqual((row["chip"], row["note"]), ("Local only", str(archive)))
        self.assertFalse(row.get("can_reveal_wrapped"))

    @unittest.skipUnless(JSC.is_file(), "JavaScriptCore on macOS")
    def test_controls_in_javascriptcore(self):
        self.add()
        self.add("exo", wrapped=True)
        self.add("claude")
        self.add(test=True)
        trial = self.add("auto", wrapped=True)
        queue.finish(trial, "done", result="complete", run_id="example")
        page = dashboard.PAGE.read_text().split("<script>")[1].split("</script>")[0]
        state = {"waiting": dashboard.waiting_jobs({}), "history": dashboard.history({}, [])}
        script = config.DATA / "controls.js"
        script.write_text("""
const document = {addEventListener() {}, getElementById() { return {addEventListener() {}}; }};
""" + page.split("setInterval(render, 1000);")[0] + "\nS = " + json.dumps(state) + """;
const check = (v, msg) => { if (!v) throw Error(msg); };
const boxes = waitingList().match(/<input [^>]*data-wrapper[^>]*>/g);
check(boxes.length === 2 && !boxes[0].includes(" checked") && boxes[1].includes(" checked"), "eligibility");
check(historyList().includes("Local only") && !historyList().includes("hprompt"), "private history");
S.history = [{job_id: 4, can_reveal_wrapped: true}, {job_id: 5, can_queue_wrapped_copy: true}];
check(historyList().includes("Show in Finder") && historyList().includes("Queue with wrapper"), "history actions");
S.running = S.waiting[1];
S.arena = {intelligence_wrapper: true, step: "building", wrapper_stage: "Review"};
check(runningCard().includes("Review 2/2") && arena().includes("Review 2/2"), "review progress");
render = toast = poll = () => {};
const box = {dataset: {wrapper: S.waiting[0].id}, checked: true};
(async () => {
  post = async () => { throw Error("already running"); };
  await saveWrapper(box);
  check(!box.checked && !S.waiting[0].intelligence_wrapper && wrapperChanges.size === 0, "failed save");
  box.checked = true;
  let saved;
  post = async (path, body) => { saved = [path, body.enabled]; };
  await saveWrapper(box);
  check(S.waiting[0].intelligence_wrapper && saved[1] && saved[0] === "/api/jobs/1/wrapper", "save");
  print("ok");
})().catch((e) => print("failed " + e));
""")
        result = subprocess.run([str(JSC), str(script)], capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "ok"), result.stderr)


if __name__ == "__main__":
    unittest.main()
