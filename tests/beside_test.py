"""Checks two frontier runs at once (slots.py, and Beside in worker.py): only rounds that allow it, only models on
their providers' servers, each on an account of its own; the second run is a process of its own with its own gate,
localhost ports and live record; other rounds wait for both; stopping, a second run that dies, and the emergency stop
leave nothing behind. Stand-in programs play Claude Code and Codex, inside the real sandbox.
Run: python3 tests/beside_test.py"""
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import frontier_standins as standins

TMP = standins.prepare("beside")
from mwp import config, dashboard, live, playtest, queue, rounds, run, slots, usage, worker  # noqa: E402
standins.patch()
worker.beside_command = lambda job_id: [sys.executable, standins.__file__, "beside", "--job", str(job_id)]

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name, flush=True)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail != "" else ""), flush=True)


made = 0


def add(engine, words, **conditions):
    global made
    made += 1
    p = TMP / f"p{made}.md"
    p.write_text(f"---\nid: p{made}\ncategory: games\ntitle: p{made}\n{rounds.frontmatter(conditions)}---\n{words} ({made})\n")
    jid, why = queue.add("claude-test-1" if engine == "claude" else "gpt-test-1", p, "high", engine=engine, timeout_min=2)
    assert jid, why
    return jid


def work():
    lines = []
    time.sleep(1.1)   # a run's id has its start in seconds, and these runs are quicker than that
    s = worker.work(wait_min=1, log=lines.append)
    return s, lines


def built(jid):
    """What a finished job's run said about itself, with its record."""
    j = queue.get(jid)
    bundle = Path(j["bundle"])
    said = json.loads((bundle / "final-message.txt").read_text())
    return dict(said, record=json.loads((bundle / "run.json").read_text()))


def overlap(a, b):
    return min(a["ended"], b["ended"]) - max(a["started"], b["started"])


TWO = {"together": 2}

# ---------- which jobs may share ----------
a, b = add("claude", "x", **TWO), add("claude", "x")
check("a job shares the Mac only when its round allows it", worker.may_share(queue.get(a)) and not worker.may_share(queue.get(b)))
local = dict(queue.get(a), engine="ollama")
check("...and never when its model runs here", not worker.may_share(local) and not worker.may_share(dict(local, engine="auto")))
for j in (a, b):
    queue.cancel(j)
check("an account in use isn't picked for a second run",
      usage.pick_account("claude", "claude-test-1", busy={"claude"})["account"] is None
      and usage.pick_account("claude", "claude-test-1", busy={"chatgpt"})["account"] == "claude")
try:
    run.pick_run_account("claude", "claude-test-1", lambda m: None, {"claude"})
    check("...and a run that finds its only account taken waits", False)
except run.RunBlocked as e:
    check("...and a run that finds its only account taken waits", e.transient, e)

# ---------- two at once, with another round waiting between them ----------
first = add("claude", "SLOW 9 PORTS Make a page.", **TWO)
alone = add("claude", "Make another page.")
second = add("chatgpt", "SLOW 5 PORTS Make a page.", **TWO)
s, lines = work()
check("all three jobs ran", s["outcomes"] == {first: "done", second: "done", alone: "done"} and
      s["stopped_because"] == "the queue is empty", (s, lines[-8:]))
A, B, C = built(first), built(second), built(alone)
check("the two that allow it built at the same time", overlap(A, B) > 2, overlap(A, B))
check("...and the other round waited for both", C["started"] >= max(A["ended"], B["ended"]), (A["ended"], B["ended"], C["started"]))
check("...each through a gate of its own", A["proxy"] != B["proxy"] and A["proxy"].endswith(f":{config.PROXY_PORT}")
      and B["proxy"].endswith(f":{config.PROXY_PORT + 1}"), (A["proxy"], B["proxy"]))
check("...each able to serve on its own localhost ports only", A["ports"] == {"3000": True, "3001": False, "8888": True,
      "8889": False, "9123": False} and B["ports"] == {"3000": False, "3001": True, "8888": False, "8889": True, "9123": False},
      (A["ports"], B["ports"]))
check("...both records say they shared the Mac, and the other's doesn't",
      A["record"].get("beside") == [B["record"]["run_id"]] and B["record"].get("beside") == [A["record"]["run_id"]]
      and "beside" not in C["record"], (A["record"].get("beside"), B["record"].get("beside")))
lv, lv2 = live.read(), live.read(live.SECOND)
check("...each with a live record of its own", lv2 and lv2["run_id"] == B["record"]["run_id"] and lv["run_id"] == C["record"]["run_id"],
      (lv.get("run_id"), (lv2 or {}).get("run_id")))
check("...both passed their checks, and their sandboxes are gone", A["record"]["validation"]["passed"]
      and B["record"]["validation"]["passed"] and not any((TMP / "runs").iterdir()))
check("...and no account is left marked as in use", slots.running() == [] and not list(config.DATA.glob("slot-*.json")))

# ---------- the second outlives the first: another joins it, on the account that's free again ----------
a, b, c = add("claude", "SLOW 4", **TWO), add("chatgpt", "SLOW 12", **TWO), add("claude", "SLOW 2", **TWO)
s, lines = work()
A, B, C = built(a), built(b), built(c)
check("when the first ends, the next that may share joins the second", s["outcomes"] == {a: "done", b: "done", c: "done"}
      and overlap(A, B) > 1 and overlap(B, C) > 1 and overlap(A, C) <= 0, (s["outcomes"], overlap(A, B), overlap(B, C), overlap(A, C)))

# ---------- one account ----------
a, b = add("chatgpt", "SLOW 3", **TWO), add("chatgpt", "SLOW 1", **TWO)
s, lines = work()
check("two models on one account take turns", s["outcomes"] == {a: "done", b: "done"} and overlap(built(a), built(b)) <= 0,
      (s["outcomes"], overlap(built(a), built(b))))

# ---------- each with a browser to play its build in ----------
if playtest.ready()[0]:
    a, b = add("claude", "SLOW 5 LOOK", browser=True, **TWO), add("chatgpt", "SLOW 1 LOOK", browser=True, **TWO)
    s, lines = work()
    A, B = built(a), built(b)
    check("two runs play their builds at once, each in its own browser, with two players in a room",
          s["outcomes"] == {a: "done", b: "done"} and overlap(A, B) > 1 and A["look"]["code"] == B["look"]["code"] == 0,
          (s["outcomes"], A.get("look"), B.get("look")))
    check("...on servers of their own", f"localhost:{config.DEV_PORTS[0]}/build/" in A["look"]["said"]
          and f"localhost:{config.DEV_PORTS[0] + 1}/build/" in B["look"]["said"], (A["look"]["said"], B["look"]["said"]))
    check("...the records say which browser it was, and that what they left running was stopped",
          all(r["record"]["browser"]["selftest_passed"] and r["record"]["browser"]["browser"] and r["record"]["leftovers_stopped"]
              for r in (A, B)), (A["record"].get("browser"), A["record"].get("leftovers_stopped")))
else:
    print("skipped: two runs with a browser each (" + playtest.ready()[1] + ")")

# ---------- stop after this run ----------
a, b, c = add("claude", "SLOW 6", **TWO), add("chatgpt", "SLOW 9", **TWO), add("claude", "SLOW 1", **TWO)


page = {}


def ask_to_stop():
    while not (len(queue.jobs(["running"])) == 2 and all((live.read(p) or {}).get("step") == "building" for p in (live.PATH, live.SECOND))):
        time.sleep(0.2)
    page["two"] = dashboard.running_views({})
    worker.STOP_AFTER.write_text("now")
    while len(queue.jobs(["running"])) == 2:
        time.sleep(0.2)
    page["one"] = dashboard.running_views({})


threading.Thread(target=ask_to_stop, daemon=True).start()
s, lines = work()
check("Stop after this run lets both finish, and starts no other", s["stopped_because"] == worker.STOPPED_AS_ASKED
      and s["outcomes"] == {a: "done", b: "done"} and queue.get(c)["status"] == "queued", s)
check("the dashboard shows both runs, each with its own figures", [(j["id"], x["job_id"], x["live"]) for j, x in page["two"]]
      == [(a, a, True), (b, b, True)], page.get("two"))
check("...and the one that's left in the first one's place", [(j["id"], x["job_id"]) for j, x in page["one"]] == [(b, b)],
      page.get("one"))
queue.cancel(c)

# ---------- the second run's process dies ----------
a, b = add("claude", "SLOW 12", **TWO), add("chatgpt", "SLOW 6", **TWO)
killed = []


def kill_second():
    while not killed:
        j = queue.get(b)
        if j["status"] == "running" and j["run_dir"] and list(Path(j["run_dir"]).glob("workspace")):
            time.sleep(1.5)
            os.kill(j["worker_pid"], signal.SIGKILL)
            killed.append(j["run_dir"])
        time.sleep(0.2)


threading.Thread(target=kill_second, daemon=True).start()
real = config.WORKER_RECHECK_S
config.WORKER_RECHECK_S = 1
s, lines = work()
config.WORKER_RECHECK_S = real
check("a second run whose process dies is queued again and then done, and the first isn't touched",
      s["outcomes"] == {a: "done", b: "done"} and queue.get(b)["attempts"] == 2 and queue.get(a)["attempts"] == 1
      and built(a)["record"]["validation"]["passed"], (s["outcomes"], queue.get(b)["attempts"], [x for x in lines if "second" in x]))
check("...its sandbox went, and its partial bundle was set aside", not Path(killed[0]).exists()
      and list((config.DATA / "interrupted").iterdir()))
ps = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True).stdout
check("...and nothing of it still runs", killed[0] not in ps)

# ---------- the emergency stop ----------
a, b = add("claude", "SLOW 60", **TWO), add("chatgpt", "SLOW 60", **TWO)
kinds = worker._mw_kind
worker._mw_kind = lambda cmd: "worker" if "frontier_standins.py worker" in cmd else "beside" if "frontier_standins.py beside" in cmd else None
child = TMP / "worker.py"   # the worker as a program, starting its second run with the same stand-ins
child.write_text("import sys; sys.path.insert(0, %r); import frontier_standins as s, os; sys.path.insert(0, str(s.ROOT)); s.patch()\n"
                 "from mwp import cli, worker\n"
                 "worker.beside_command = lambda j: [sys.executable, s.__file__, 'beside', '--job', str(j)]\n"
                 "sys.exit(cli.main(sys.argv[2:]))\n" % str(Path(standins.__file__).parent))
p = subprocess.Popen([sys.executable, str(child), "frontier_standins.py worker", "worker"], stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
t0 = time.time()
while time.time() - t0 < 40 and not all(queue.get(j)["run_dir"] and list(Path(queue.get(j)["run_dir"]).glob("sandbox.sb")) for j in (a, b)):
    time.sleep(0.3)
time.sleep(2)
both = [j["id"] for j in queue.jobs(["running"])]
ok, got = worker.emergency_stop(log=lambda m: None)
p.wait(timeout=20)
check("the emergency stop stops both runs", sorted(both) == [a, b] and ok and sorted(got["jobs_stopped"]) == [a, b]
      and [queue.get(j)["status"] for j in (a, b)] == ["stopped", "stopped"], (both, ok, got))
ps = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True).stdout
check("...leaves no process, sandbox or account in use", str(TMP / "runs") not in ps and not any((TMP / "runs").iterdir())
      and slots.running() == [], [x for x in ps.splitlines() if str(TMP) in x])
check("...and ends both live records", live.read()["outcome"] == "stopped" and live.read(live.SECOND)["outcome"] == "stopped")
worker._mw_kind = kinds
r = subprocess.run([sys.executable, standins.__file__, "beside", "--job", str(a)], capture_output=True, text=True,
                   env=dict(os.environ, MWP_SLOT="2"))
check("mw beside does nothing by itself", r.returncode == 2 and "started by the worker" in r.stdout, r.stdout + r.stderr)

print(f"\n{passed} passed, {failed} failed  (test folder: {TMP})")
sys.exit(1 if failed else 0)
