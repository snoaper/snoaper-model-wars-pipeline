"""Steer an ephemeral Codex turn through the real sandbox and a local stand-in. No account or network."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMP = tempfile.TemporaryDirectory(prefix="mwp-codex-nudge-")
TMP = Path(TEMP.name).resolve()
CLI = TMP / "fake" / "codex-cli" / "codex"
os.environ.pop("MWP_CODEX_APP", None)
os.environ.update(MWP_RUN_ROOT=str(TMP / "runs"), MWP_DATA=str(TMP / "data"), MWP_CODEX=str(CLI))
sys.path.insert(0, str(ROOT))
from mwp import codex, config, sandbox, watchdog  # noqa: E402

CLI.parent.mkdir(parents=True)
CLI.write_text((ROOT / "tests" / "mock_codex.py").read_text() + r'''
prompt = start()
event("remoteControl/status/changed", serverName="private-hostname")
if prompt == "failure":
    event("turn/completed", turn={"id": "turn1", "status": "failed", "error": {"message": "test failure"}})
    sys.exit(0)

event("item/started", item={"id": "cmd", "type": "commandExecution", "command": "build"})
event("thread/tokenUsage/updated", tokenUsage={"total": {"inputTokens": 10, "outputTokens": 2}})
for i in range(1, 10):
    msg = receive("turn/steer")
    params = msg["params"]
    assert params["threadId"] == "thread1" and params["expectedTurnId"] == "turn1"
    assert params["input"] == [{"type": "text", "text": %NUDGE%}]
    if prompt == "reject":
        print(json.dumps({"id": msg["id"], "error": {"code": -32602, "message": "inactive turn"}}), flush=True)
        finish("done", inputTokens=10, outputTokens=2)
        break
    reply(msg, turnId="turn1")
    event("item/started", item={"type": "userMessage", "content": params["input"]})
    event("item/completed", item={"type": "userMessage", "content": params["input"]})
    event("thread/status/changed", status={"type": "active"})
    if prompt == "resume":
        if i == 2:
            event("item/commandExecution/outputDelta", delta="building")
        if i == 3:
            event("item/completed", item={"id": "cmd", "type": "commandExecution", "exitCode": 0})
            finish("done", inputTokens=20, cachedInputTokens=8, cacheWriteInputTokens=3, outputTokens=7,
                   reasoningOutputTokens=4)
            break
'''.replace("%NUDGE%", repr(watchdog.NUDGE)))
CLI.chmod(0o755)


class CodexNudge(unittest.TestCase):
    def exercise(self, prompt):
        run = config.RUN_ROOT / prompt
        for d in ("workspace", "tmp", "home", "codex-home"):
            (run / d).mkdir(parents=True)
        sandbox.write_profile(run)
        events = TMP / "events.jsonl"
        final = run / "final.txt"
        outside = TMP / "outside.txt"
        outside.write_text("unchanged")
        final.symlink_to(outside)
        result = codex.run(run, prompt, 10, events, final, TMP / "stderr.log", idle_s=2)
        self.assertEqual(outside.read_text(), "unchanged")
        self.assertNotIn("private-hostname", events.read_text())
        self.assertNotIn(watchdog.NUDGE, events.read_text())
        return result, final.read_text(), events.read_text()

    def test_only_real_work_restarts_the_count(self):
        result, final, events = self.exercise("resume")
        self.assertEqual(result["exit_code"], 0, result)
        self.assertEqual(final, "done")
        self.assertIn("command_execution", events)
        self.assertEqual([x["number"] for x in result["nudges"] if x["sent"]], [1, 2, 1])
        self.assertEqual(result["turn_completed"]["usage"], {
            "input_tokens": 20, "cached_input_tokens": 8, "cache_write_input_tokens": 3,
            "output_tokens": 7, "reasoning_output_tokens": 4})

    def test_steer_echoes_cannot_keep_a_stalled_turn_alive(self):
        result, _, _ = self.exercise("stall")
        self.assertEqual(result["stopped_for"], "no activity", result)
        self.assertEqual([x["number"] for x in result["nudges"] if x["sent"]], [1, 2, 3, 4])
        self.assertIsNone(result["turn_completed"])

    def test_rejected_nudge_is_not_counted_as_sent(self):
        result, final, events = self.exercise("reject")
        self.assertIn("nudge.rejected", events)
        self.assertFalse(result["nudges"][-1]["sent"])
        self.assertEqual(final, "done")

    def test_turn_error_survives_a_successful_server_exit(self):
        result, _, _ = self.exercise("failure")
        self.assertEqual(result["exit_code"], 0)
        self.assertIsNone(result["turn_completed"])
        self.assertEqual(result["turn_failed"]["error"]["message"], "test failure")


def tearDownModule():
    TEMP.cleanup()


if __name__ == "__main__":
    unittest.main()
