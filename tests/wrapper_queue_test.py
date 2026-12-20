"""Per-round intelligence wrapper, History copies and CLI. CPU only, with a temporary queue and no models."""
import contextlib
import io
import os
import sqlite3
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
TEMP = tempfile.TemporaryDirectory(prefix="mwp-wrapper-queue-")
os.environ["MWP_DATA"] = str(Path(TEMP.name) / "data")
os.environ["MWP_RUN_ROOT"] = str(Path(TEMP.name) / "runs")
sys.path.insert(0, str(ROOT))
from mwp import cli, config, models, queue  # noqa: E402


class WrapperQueue(unittest.TestCase):
    def setUp(self):
        config.ensure_dirs()
        queue.DB = config.DATA / (self._testMethodName + ".db")
        config.SETTINGS_FILE.unlink(missing_ok=True)
        config.save_settings({"intelligence_wrapper_on": True})   # each test starts from fresh settings
        self.prompt = config.DATA / "one.md"
        self.prompt.write_text("---\nid: one\nwrapper: none\n---\nOriginal task.\n")
        self.other = config.DATA / "two.md"
        self.other.write_text("Another task.\n")
        self.test_prompt = ROOT / "prompts" / "smoke-counter.md"

    def add(self, **kwargs):
        job_id, why = queue.add("muse:30b", self.prompt, "high", **kwargs)
        self.assertIsNone(why)
        return job_id

    def test_existing_jobs_default_off(self):
        with sqlite3.connect(queue.DB) as db:
            db.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, status TEXT)")
            db.execute("INSERT INTO jobs VALUES (1, 'running')")
        with ThreadPoolExecutor(4) as threads:
            for job in threads.map(queue.get, [1] * 4):
                self.assertEqual((job["status"], job["intelligence_wrapper"], job["wrapper_of"]),
                                 ("running", 0, None))

    def test_independent_toggle_and_retry(self):
        first = self.add()
        second, _ = queue.add("muse:30b", self.other, "high")
        self.assertEqual(queue.set_intelligence_wrapper(first, True), (first, None))
        self.assertEqual([j["intelligence_wrapper"] for j in queue.ready()], [1, 0])
        queue.wait(first, "busy")
        self.assertEqual(queue.set_intelligence_wrapper(first, False), (first, None))
        self.assertEqual(queue.get(first)["intelligence_wrapper"], 0)
        self.assertEqual(queue.set_intelligence_wrapper(first, True), (first, None))
        self.assertEqual(queue.events(first)[0]["detail"], "on")
        queue.start(first, 1)
        self.assertIsNone(queue.set_intelligence_wrapper(first, False)[0])
        queue.finish(first, "failed")
        self.assertEqual(queue.retry(first), (first, None))
        self.assertEqual(queue.get(first)["intelligence_wrapper"], 1)
        self.assertEqual(queue.get(second)["intelligence_wrapper"], 0)

    def test_old_worker_cannot_claim_a_trial(self):
        trial = self.add(intelligence_wrapper=True)
        plain = self.add()
        # A worker started before upgrading does an unconditional queue -> running update.
        with sqlite3.connect(queue.DB) as db:
            db.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (plain,))
            with self.assertRaisesRegex(sqlite3.IntegrityError, "Restart the worker"):
                db.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (trial,))
        self.assertEqual(queue.get(plain)["status"], "running")
        self.assertEqual(queue.get(trial)["status"], "queued")
        self.assertEqual(queue.start(trial, 1), 1)
        self.assertEqual(queue.get(trial)["status"], "running")

    def test_toggle_is_reversible_for_a_repeat(self):
        finished = self.add()
        queue.finish(finished, "done")
        repeat = self.add(again=True)
        for enabled in (True, False):
            self.assertEqual(queue.set_intelligence_wrapper(repeat, enabled), (repeat, None))

    def test_duplicate_guard_and_model_switch(self):
        first = self.add()
        wrapped = self.add(intelligence_wrapper=True)
        self.assertIsNone(queue.set_intelligence_wrapper(first, True)[0])
        self.assertIsNone(queue.set_intelligence_wrapper(wrapped, False)[0])
        self.assertEqual(models.switch("muse:30b", False), 2)
        self.assertEqual(models.switch("muse:30b", True), 2)
        self.assertEqual([j["intelligence_wrapper"] for j in queue.ready()], [0, 1])
        queue.finish(wrapped, "done")
        self.assertIsNone(queue.add("muse:30b", self.prompt, "high", intelligence_wrapper=True)[0])
        self.add(intelligence_wrapper=True, again=True)
        self.assertIsNone(queue.add("muse:30b", self.prompt, "high", intelligence_wrapper=True, again=True)[0])

    def test_copy_is_independent_and_preserves_input(self):
        job_id = self.add(engine="ollama", context=65536, timeout_min=24, source="discovery: muse", released="2026-12-19")
        queue.finish(job_id, "done", result="complete", run_id="baseline", bundle="old", upload="listed")
        original = dict(queue.get(job_id))
        other, _ = queue.add("muse:30b", self.other, "low", priority=123)
        self.prompt.write_text("New task.\n")
        with ThreadPoolExecutor(4) as threads:
            trials = [jid for jid, _ in threads.map(queue.queue_wrapped_copy, [job_id] * 4) if jid]
        self.assertEqual(len(trials), 1)
        trial = trials[0]
        self.assertEqual(queue.wrapped_copies(), {job_id: trial})
        self.assertEqual(queue.refresh_prompt(self.prompt), [])
        self.assertEqual([j["id"] for j in queue.ready()], [trial, other])
        self.assertEqual(queue.get(other)["priority"], 123)
        self.assertIsNone(queue.set_intelligence_wrapper(trial, False)[0])
        self.assertIsNone(queue.set_context(trial, 32768)[0])
        self.assertIsNone(queue.cancel_wrapped_copy(job_id)[0])
        queue.start(trial, 1)
        self.assertIsNone(queue.cancel_wrapped_copy(trial)[0])
        queue.finish(trial, "failed")
        queue.retry(trial)
        copied = queue.get(trial)
        for key in ("model", "engine", "context", "effort", "prompt_text", "prompt_sha256", "prompt_file",
                    "prompt_id", "prompt_kind", "timeout_min", "source", "released"):
            self.assertEqual(copied[key], original[key])
        for key in ("run_id", "result", "bundle", "upload"):
            self.assertIsNone(copied[key])
        self.assertEqual((copied["intelligence_wrapper"], copied["wrapper_of"]), (1, job_id))
        self.assertEqual(queue.cancel_wrapped_copy(trial), (trial, None))
        self.assertIsNone(queue.start(trial, 1))
        queue.wait(trial, "busy")
        self.assertFalse(queue.block_if_waiting(trial, "stale preflight"))
        self.assertEqual(queue.get(trial)["status"], "cancelled")
        self.assertTrue(queue.block_if_waiting(other, "engine unavailable"))
        self.assertEqual(queue.get(other)["status"], "blocked")
        self.assertEqual(queue.wrapped_copies(), {})
        self.assertEqual(dict(queue.get(job_id)), original)

    def test_retry_cannot_duplicate_new_trial(self):
        job_id = self.add()
        queue.finish(job_id, "done")
        first, _ = queue.queue_wrapped_copy(job_id)
        queue.finish(first, "failed")
        second, _ = queue.queue_wrapped_copy(job_id)
        self.assertIsNotNone(second)
        self.assertIsNone(queue.retry(first)[0])
        self.assertEqual([j["id"] for j in queue.ready()], [second])

    def test_invalid_requests(self):
        for engine, path in (("chatgpt", self.prompt), ("claude", self.prompt), ("google", self.prompt),
                             ("ollama", self.test_prompt)):
            self.assertIsNone(queue.add("demo", path, "high", engine=engine, intelligence_wrapper=True)[0])
            job_id, _ = queue.add("demo", path, "high", engine=engine)
            self.assertIsNone(queue.set_intelligence_wrapper(job_id, True)[0])
            queue.finish(job_id, "done")
            self.assertIsNone(queue.queue_wrapped_copy(job_id)[0])
        local = self.add(engine="exo")
        self.assertIsNone(queue.queue_wrapped_copy(local)[0])
        for bad in (None, 0, "false", [], 1):
            self.assertIsNone(queue.set_intelligence_wrapper(local, bad)[0])
            self.assertIsNone(queue.add("demo", self.prompt, "high", intelligence_wrapper=bad)[0])
        queue.finish(local, "done")
        for invalid in (None, 0, -1, 2**64, "1", True):
            self.assertIsNone(queue.queue_wrapped_copy(invalid)[0])
        models.switch("muse:30b", False)
        self.assertIsNone(queue.queue_wrapped_copy(local)[0])
        models.switch("muse:30b", True)
        self.assertIsNotNone(queue.queue_wrapped_copy(local)[0])

    def test_cli(self):
        args = ["--model", "muse:30b", "--prompt", str(self.prompt)]
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            self.assertEqual(cli.main(["queue", "add", *args, "--wrapper", "--prompt", str(self.test_prompt)]), 2)
            self.assertFalse(queue.ready())
            self.assertEqual(cli.main(["queue", "add", *args]), 0)
            self.assertEqual(cli.main(["queue", "add", *args, "--intelligence-wrapper"]), 0)
            self.assertEqual([j["intelligence_wrapper"] for j in queue.ready()], [0, 1])
            self.assertEqual(cli.main(["queue", "list"]), 0)
            self.assertIn("[intelligence wrapper · local only]", output.getvalue())
            with patch.object(cli, "run_job", side_effect=cli.RunBlocked("stub")) as run:
                for flags in ([], ["--wrapper"], ["--intelligence-wrapper"]):
                    self.assertEqual(cli.main(["run", *args, *flags]), 3)
                    self.assertIs(run.call_args.kwargs["intelligence_wrapper"], bool(flags))
                run.reset_mock()
                self.assertEqual(cli.main(["run", "--model", "demo", "--prompt", str(self.test_prompt), "--wrapper"]), 2)
                run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
