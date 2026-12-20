"""Private trials: shared deadlines, interrupted turns, provenance and upload guards. No models or network."""
import hashlib
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
TEMP = tempfile.TemporaryDirectory(prefix="mwp-wrapper-run-")
os.environ.update(MWP_DATA=str(Path(TEMP.name) / "data"), MWP_RUN_ROOT=str(Path(TEMP.name) / "runs"))
sys.path.insert(0, str(ROOT))
from mwp import codex, config, discover, intelligence, package, prompts, queue, run, sandbox, upload, worker  # noqa: E402
config.save_settings({"intelligence_wrapper_on": True})   # off by default; these tests use it (see wrapper_switch_test)
from mwp.proxy import EngineProxy, is_loopback  # noqa: E402


class Trial(unittest.TestCase):
    def setUp(self):
        root = config.DATA / self._testMethodName
        self.build = root / "build"
        (self.build / "workspace").mkdir(parents=True)
        self.bundle = root / "bundle"
        self.bundle.mkdir()
        (self.bundle / "prompt.txt").write_text("Task")
        self.proxy = EngineProxy("http://127.0.0.1:9", 0, "muse", None, None)
        self.report = {"passes": [], "local_only": True}
        self.now = 103
        self.limits = []
        self.failure = None
        self.stop = None
        self.probe = patch.object(sandbox, "selftest", return_value=(True, []))
        self.checks = self.probe.start()
        self.addCleanup(self.probe.stop)

    def fake_turn(self, rd, prompt, remaining, *args, **kwargs):
        self.limits.append(remaining)
        self.assertGreater(remaining, 0)
        first = len(self.limits) == 1
        left, right = (100, 103) if first else (104, 109)
        tokens = dict(input_tokens=20, output_tokens=10, cached_input_tokens=0 if first else 5,
                      reasoning_output_tokens=3, cache_write_input_tokens=2)
        self.proxy.records.append(dict(path="/v1/responses", model="muse", effort="high", status=200, usage={
            "input_tokens": 20, "output_tokens": 10, "input_tokens_details": {"cached_tokens": tokens["cached_input_tokens"]}}))
        failed = len(self.limits) == self.failure
        return dict(t_submit=left, t_turn_end=None if failed else right, t_exit=right, elapsed_seconds=right - left,
                    timed_out=bool(failed and self.stop), stopped_for=self.stop if failed else None,
                    turn_completed=None if failed else {"usage": tokens}, exit_code=int(failed), errors=[])

    def execute(self, limit_s=10):
        with patch.object(codex, "run", self.fake_turn), patch.object(intelligence.time, "time", lambda: self.now):
            result, _ = intelligence.build_and_review(self.build, self.bundle, self.proxy, "muse", "high", {},
                                                      limit_s, "Task", self.report, lambda _: None, lambda ws: "Task")
            return result

    def test_deadline_and_cached_tokens(self):
        result = self.execute()
        self.assertEqual(self.limits, [10, 7])
        self.assertEqual(result["elapsed_seconds"], 9)
        self.assertEqual(result["turn_completed"]["usage"],
                         dict(input_tokens=40, output_tokens=20, cached_input_tokens=5,
                              reasoning_output_tokens=6, cache_write_input_tokens=4))

    def test_no_review_after_failed_build(self):
        self.failure = 1
        result = self.execute()
        self.assertIsNone(result["turn_completed"])
        self.assertEqual(self.limits, [10])
        self.checks.assert_not_called()

    def test_late_review_is_marked_in_both_reports(self):
        result = self.execute(limit_s=8)
        self.assertTrue(result["timed_out"])
        self.assertEqual(self.report["passes"][-1]["stopped_for"], "time limit")
        self.assertEqual(result["stopped_for"], "time limit")

    def test_no_second_pass_after_runaway_reply(self):
        self.proxy.runaway = {"tokens": 33, "limit": 32}
        result = self.execute()
        self.assertTrue(result["timed_out"])
        self.assertEqual(self.report["passes"][0]["stopped_for"], "runaway reply")
        self.assertEqual(len(self.limits), 1)

    def test_no_unlimited_turn_after_setup(self):
        def slow(*args, **kwargs):
            self.now = 110
            return True, []
        self.checks.side_effect = slow
        result = self.execute()
        self.assertEqual(self.limits, [10])
        self.assertEqual(result["stopped_for"], "time limit")
        self.assertIsNone(result["turn_completed"])

    def test_no_review_without_isolation(self):
        (self.build / "workspace" / "index.html").write_text("First version")
        self.checks.return_value = (False, [])
        with patch("mwp.frontier._secret_values", return_value=[]), self.assertRaisesRegex(RuntimeError, "isolation"):
            self.execute()
        self.assertEqual(self.limits, [10])
        with zipfile.ZipFile(self.bundle / "before-review.zip") as checkpoint:
            self.assertEqual(checkpoint.read("index.html"), b"First version")

    def test_check_files_before_saving_or_reviewing(self):
        (self.build / "workspace" / "index.html").write_text("test-only-marker")
        with patch("mwp.frontier._secret_values", return_value=[b"test-only-marker"]), \
                self.assertRaisesRegex(RuntimeError, "sign-in"):
            self.execute()
        self.assertFalse((self.bundle / "before-review.zip").exists())
        self.assertEqual(self.limits, [10])

    def test_interrupted_review_uses_engine_totals(self):
        self.failure, self.stop = 2, "no activity"
        result = self.execute()
        self.assertIsNone(result["turn_completed"])
        self.assertEqual(result["stopped_for"], "no activity")
        tokens, cross = run.cross_check({}, self.proxy.summary(), finished=False)
        self.assertEqual((tokens["total"], tokens["cached_input"], cross["matches"]), (60, 5, None))

    def test_validation_checks_each_turn(self):
        self.execute()
        record = {"model": {"id": "muse"}, "effort": {"requested": "high"}, "wrapper": self.report}
        check = lambda: package._validate_wrapper(record, self.bundle)
        self.assertFalse(check())
        first, second = self.report["passes"]
        first["usage"]["input_tokens"] += 1
        second["usage"]["input_tokens"] -= 1
        self.assertEqual(len(check()), 2)   # aggregate still matches
        second["models"] = ["other"]
        (self.bundle / "review-prompt.txt").write_text("changed")
        self.assertTrue(any("different model" in p for p in check()))
        self.assertTrue(any("prompt" in p for p in check()))
        self.report["passes"].pop()
        self.assertTrue(check())

    def test_reject_unsupported_before_preflight(self):
        with patch.object(run, "preflight") as pre:
            for engine, name in (("chatgpt", "games-viral-short-game.md"), ("ollama", "smoke-counter.md")):
                with self.assertRaises(run.RunBlocked):
                    run.run_job("example", ROOT / "prompts" / name, "high", engine=engine, intelligence_wrapper=True)
            pre.assert_not_called()

    def test_require_direct_local_engine(self):
        for uri in ("http://127.0.0.1:11435", "http://localhost:52415/", "http://[::1]:52415"):
            self.assertTrue(is_loopback(uri))
        for uri in ("http://example.test:52415", "https://127.0.0.1.example.test", "http://localhost@example.test"):
            with self.assertRaisesRegex(ValueError, "loopback"):
                EngineProxy(uri, 0, "muse", None, None, local_only=True)
        with patch.object(config, "CODEX_BIN", self.bundle / "prompt.txt"), patch.object(run, "route") as route:
            route.return_value = (SimpleNamespace(API="https://example.test"), "muse", "")
            with self.assertRaisesRegex(run.RunBlocked, "loopback"):
                run.preflight("muse", "high", engine="exo", intelligence_wrapper=True)

    def test_changed_starter_files(self):
        meta = {"round": "r", "inputs": "index.html", "inputs_sha256": hashlib.sha256(
            b"index.html\0" + hashlib.sha256(b"original").digest()).hexdigest()}
        with patch.object(prompts, "INPUTS_DIR", self.bundle):
            page = self.bundle / "r" / "index.html"
            page.parent.mkdir()
            page.write_text("original")
            run.stage_inputs(meta, self.build, verify=True)
            page.write_text("changed")
            with self.assertRaisesRegex(run.RunBlocked, "starter files have changed"):
                run.stage_inputs(meta, self.build, verify=True)

    def test_upload_defence_even_in_outbox(self):
        # Both a normal worker sweep and an explicit publish must leave the trial here, without reading a token.
        with patch.object(upload, "configured", return_value=(True, None)), patch.object(upload, "_token") as token, \
                patch.object(upload, "_request") as send:
            for i, marker in enumerate(({"intelligence_wrapper": True}, {"job": {"intelligence_wrapper": True}},
                                        {"wrapper": {"local_only": True}}, {})):
                folder = (config.OUTBOX if marker else config.WRAPPED_RUNS) / str(i)
                folder.mkdir(parents=True)
                package.write_json(folder / "run.json", dict(run_id=str(i), status="complete", validation={"passed": True},
                                                              **marker))
                with self.assertRaisesRegex(upload.UploadError, "stay on this Mac"):
                    upload.publish(folder)
            self.assertEqual(upload.publish_pending(), ([], {}))
            token.assert_not_called()
            send.assert_not_called()

    def test_worker_claim_uses_latest_choice(self):
        task = self.bundle / "prompt.txt"
        jid, _ = queue.add("trial:1b", task, "high")
        stale = queue.get(jid)
        queue.set_intelligence_wrapper(jid, True)
        record = dict(status="complete", validation={"passed": True}, purge={"done": True})
        with patch.object(worker, "run_job", return_value=(record, self.bundle)) as runner, \
                patch.object(worker, "_upload_status") as send:
            self.assertEqual(worker.run_one(stale, None, log=lambda _: None), "done")
            self.assertIs(runner.call_args.kwargs["intelligence_wrapper"], True)
            self.assertFalse(discover._by_hand("trial"))
            send.assert_not_called()
            self.assertEqual(worker.run_one(stale, None, log=lambda _: None), "cancelled")
            runner.assert_called_once()


if __name__ == "__main__":
    unittest.main()
