"""Quiet spells, the stop limits, dashboard, and a real sandboxed pipe with an offline Claude stand-in."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
TEMP = tempfile.TemporaryDirectory(prefix="mwp-watchdog-")
TMP = Path(TEMP.name).resolve()
os.environ.update(MWP_DATA=str(TMP / "data"), MWP_RUN_ROOT=str(TMP / "runs"))
sys.path.insert(0, str(ROOT))
from mwp import claude_code, config, dashboard, live, sandbox  # noqa: E402
from mwp.watchdog import LEFTOVER, NUDGE, Watchdog  # noqa: E402


class QuietSpell(unittest.TestCase):
    def setUp(self):
        self.result = {}
        self.activity = Mock(return_value=0)
        self.send = Mock(return_value=True)
        self.watch = Watchdog(None, self.result, TMP, 0, 10800, 1200, self.activity, self.send)
        self.watch.workspace = Mock(return_value=0)
        self.check = self.watch._check

    def test_schedule_and_final_window(self):
        for i, t in enumerate((300, 600, 900, 1200)):
            self.assertIsNone(self.check(t - .01))
            self.assertEqual(self.send.call_count, i)
            self.assertIsNone(self.check(t))
            self.send.assert_called_with(NUDGE)
        self.assertIsNone(self.check(1229.99))
        self.assertEqual(self.check(1230), "no activity")
        self.assertEqual(self.send.call_count, 4)
        self.assertEqual([n["idle_seconds"] for n in self.result["nudges"]], [300, 600, 900, 1200])

    def test_progress_during_grace_resets_all_attempts(self):
        for t in (300, 600, 900, 1200):
            self.check(t)
        self.watch.progress(1229)
        self.assertIsNone(self.check(1230))
        self.assertEqual(self.watch.attempts, 0)
        self.check(1529)
        self.assertEqual(self.result["nudges"][-1]["number"], 1)
        self.activity.return_value = 1550
        self.check(1829)
        self.assertEqual(self.watch.attempts, 0)
        self.assertEqual(self.watch.next_at, 1850)

    def test_background_frames_and_late_poll(self):
        for now in range(300, 2100, 300):
            self.watch.workspace.return_value = now - 1
            self.assertIsNone(self.check(now))
        self.send.assert_not_called()
        self.check(2900)
        self.check(2901)
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.watch.next_at, 3200)

    def test_hard_stops_have_priority(self):
        for why in ("runaway reply", "too hot"):
            self.watch.stop_reason = lambda: why
            self.assertEqual(self.check(300), why)
        self.assertEqual(self.check(10800), "time limit")
        self.send.assert_not_called()

    def test_answers_do_not_keep_a_finished_run_open(self):
        self.watch.finished = lambda: 100   # it answered at 100, and left a command running
        for t in (400, 701, 1002):
            self.assertIsNone(self.check(t))
            self.send.assert_called_with(LEFTOVER)
            self.watch.progress(t + 1)      # it answers every reminder
            self.assertIsNone(self.check(t + 2))
        self.assertEqual(self.check(1303), "finished")
        self.assertEqual({n["about"] for n in self.result["nudges"]}, {"a command left running"})

    def test_a_file_written_keeps_a_finished_run_open(self):
        self.watch.finished = lambda: 100   # the command it's waiting for is a renderer
        for now in range(400, 4000, 300):
            self.watch.workspace.return_value = now - 1
            self.assertIsNone(self.check(now))
        self.send.assert_not_called()
        self.assertIsNone(self.check(4000))
        self.watch.progress(4001)
        self.check(4002)
        self.assertIsNone(self.check(4302))
        self.watch.progress(4303)
        self.check(4304)
        self.assertIsNone(self.check(4604))
        self.watch.progress(4605)
        self.check(4606)
        self.assertEqual(self.check(4906), "finished")

    def test_closed_pipe_keeps_the_watchdog_alive(self):
        self.send.side_effect = BrokenPipeError()
        for t in (300, 600, 900, 1200):
            self.assertIsNone(self.check(t))
        self.assertEqual(self.check(1230), "no activity")
        self.assertEqual(self.watch.sent, 0)

    def test_dashboard_uses_the_same_clock(self):
        live.begin(step="building", job_id=55)
        self.check(300)
        live.update(tokens={})  # next live sample
        with patch.object(dashboard.queue, "jobs", return_value=[{"id": 55}]), \
                patch.object(dashboard, "job_view", return_value={"id": 55}):
            a = dashboard.running_view({})[1]
        self.assertTrue(a["live"])
        self.assertEqual(a["last_activity"], 0)
        self.assertEqual(a["nudges"]["next_at"], 600)
        self.assertEqual(a["nudges"]["sent"], 1)
        self.watch.workspace.return_value = 349
        self.check(350)
        live.update(tokens={})
        self.assertEqual(live.read()["nudges"]["source"], "workspace")
        self.assertEqual(live.read()["nudges"]["attempts"], 0)
        self.assertEqual(live.read()["last_activity"], 349)

    def test_dashboard_countdown(self):
        jsc = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
        if not jsc.is_file():
            self.skipTest("requires JavaScriptCore")
        page = dashboard.PAGE.read_text().split("<script>")[1].split("</script>")[0]
        script = TMP / "countdown.js"
        script.write_text("""
const document = {addEventListener() {}, getElementById() { return {addEventListener() {}}; }};
""" + page.split("setInterval(render, 1000);")[0] + """
Date.now = () => 2000000;
const n = {attempts:0, sent:0, limit:4, next_at:2100, interval_seconds:300, source:"workspace"};
const a = {live:true, step:"building", last_activity:1996, nudges:n};
print(activity(a));
a.last_activity = 1800;
print(activity(a));
n.sent = n.attempts = 2;
print(activity(a));
n.sent = n.attempts = 4;
n.next_at = 2030;
print(activity(a));
""")
        text = subprocess.check_output([str(jsc), str(script)], text=True, timeout=15)
        for expected in ("File updated 4 s ago", "First nudge in 1:40", "Next nudge in 1:40",
                         "2 of 4 nudges sent", "4 of 4 nudges sent", "Stops in 0:30"):
            self.assertIn(expected, text)


FAKE = r'''#!/usr/bin/python3 -I
import json, sys
def out(**ev):
    print(json.dumps(ev), flush=True)
def message():
    msg = json.loads(sys.stdin.readline())
    assert msg["type"] == "user"
    return msg["message"]["content"]
assert sys.argv[sys.argv.index("--input-format") + 1] == "stream-json"
prompt = message()
assert prompt.startswith("the task\n")
if prompt.endswith("quiet"):
    while True:
        text = message()
        out(type="user", message={"role":"user", "content":text})
        out(type="system", subtype="status", status="requesting")
else:
    out(type="system", subtype="background_tasks_changed", tasks=[{"task_id":"render"}])
    out(type="result", subtype="success", result="waiting", usage={"input_tokens":10,"output_tokens":5},
        num_turns=2, total_cost_usd=0.1)
    text = message()
    out(type="user", message={"role":"user", "content":text})
    out(type="assistant", message={"content":"checking"})
    out(type="system", subtype="background_tasks_changed", tasks=[])
    out(type="result", subtype="success", result="ready", usage={"input_tokens":6,"output_tokens":2},
        num_turns=1, total_cost_usd=0.15)
    assert sys.stdin.read() == ""
'''


class ClaudePipe(unittest.TestCase):
    def session(self, task):
        rd = TMP / self._testMethodName
        for part in ("workspace", "home", "tmp", "codex-home"):
            (rd / part).mkdir(parents=True)
        cli = rd / "claude"
        cli.write_text(FAKE)
        cli.chmod(0o755)
        outside = TMP / "outside.txt"
        outside.write_text("unchanged")
        (rd / "final").symlink_to(outside)
        sandbox.write_profile(rd)
        with patch.object(claude_code.frontier, "claude_bin", return_value=cli):
            result = claude_code.run(rd, "the task\n" + task, "stand-in", "high", config.PROXY_PORT, 8,
                                     rd / "events", rd / "final", rd / "errors", idle_s=1.6, token="test")
        ev = [json.loads(row)["event"] for row in (rd / "events").read_text().splitlines()]
        echoes = [e["message"]["content"] for e in ev if e["type"] == "user"]
        self.assertEqual(outside.read_text(), "unchanged")
        self.assertEqual(echoes, [LEFTOVER if n.get("about") else NUDGE for n in result["nudges"]],
                         (rd / "errors").read_text())
        return result, (rd / "final").read_text()

    def test_four_unanswered_messages_stop_session(self):
        r, _ = self.session("quiet")
        self.assertEqual(len(r["nudges"]), 4)
        self.assertEqual(r["stopped_for"], "no activity")
        self.assertTrue(r["timed_out"])
        self.assertGreaterEqual(r["idle_seconds"], 2)

    def test_wait_for_background_task_and_sum_usage(self):
        r, final = self.session("render")
        self.assertEqual(r["exit_code"], 0)
        self.assertEqual([n["about"] for n in r["nudges"]], ["a command left running"])
        self.assertEqual(final, "ready")
        self.assertEqual(r["result_event"]["usage"]["input_tokens"], 16)
        self.assertEqual(r["result_event"]["usage"]["output_tokens"], 7)
        self.assertEqual(r["result_event"]["total_cost_usd"], .15)
        self.assertEqual(r["result_event"]["num_turns"], 3)


if __name__ == "__main__":
    unittest.main()
