"""Stand-in Codex and Claude Code programs, for the tests of rounds with a team (team_test.py) and of two frontier runs
at once (beside_test.py). They run inside the real sandbox with the system's python3, and do what the task's words say:
TEAM (lead a team), SLOW n (take n seconds), SERVER (leave one running), LINGER (Claude Code kept open by a server it
left running, with STOPS if it stops it when it's reminded), HANGS (Codex that doesn't close when its turn is over),
MISMATCH and OTHERMODEL (a team whose record is wrong), PORTS (try both runs' localhost ports), LOOK (play its page in
the run's own browser, two players at once, as a model would).

Run as a program it is the pipeline itself with the same stand-ins: the second run's own process."""
import json
import os
import socket
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NOW = int(time.time())

COMMON = r'''
import errno, json, os, re, signal, socket, subprocess, sys, time, uuid
def words(prompt):
    m = re.search(r"SLOW (\d+(?:\.\d+)?)", prompt)
    if m: time.sleep(float(m.group(1)))
    if "SERVER" in prompt:
        subprocess.Popen(["/bin/sleep", "300"], start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
def may_serve(port):
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port)); return True
        except OSError as e:
            return e.errno not in (errno.EPERM, errno.EACCES)
def facts(prompt, **more):
    out = dict(more, started=T0, ended=time.time(), workspace=os.getcwd())
    if "PORTS" in prompt: out["ports"] = {p: may_serve(p) for p in (3000, 3001, 8888, 8889, 9123)}
    if "LOOK" in prompt:
        p = subprocess.run(["/bin/zsh", "-lc", "playtest look --players 2 --wait 1 && playtest serve"], capture_output=True, text=True, timeout=100)
        out["look"] = {"code": p.returncode, "said": p.stdout + p.stderr}
    return json.dumps(out)
T0 = time.time()
'''

CODEX = (ROOT / "tests" / "mock_codex.py").read_text() + COMMON + r'''
cfg = open(os.path.join(os.environ["CODEX_HOME"], "config.toml")).read() if "--version" not in sys.argv else ""
kept = "[agents]\nenabled = true" in cfg
prompt = start(ephemeral=not kept)
home = os.environ["CODEX_HOME"]
model = re.search(r'^model = "([^"]+)"', cfg, re.M).group(1)
effort = re.search(r'^model_reasoning_effort = "([^"]+)"', cfg, re.M).group(1)
def iso(t): return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + ".000Z"
class Agent:
    def __init__(self, path, depth, start, parent=None):
        self.id, self.path, self.t = str(uuid.uuid4()), path, start
        folder = os.path.join(home, "sessions", "2026", "12", "22"); os.makedirs(folder, exist_ok=True)
        self.f = open(os.path.join(folder, "rollout-%s.jsonl" % self.id), "w")
        source = {"subagent": {"thread_spawn": {"parent_thread_id": parent.id, "depth": depth, "agent_path": path}}} if parent else "exec"
        self.line("session_meta", {"id": self.id, "source": source, "base_instructions": {"text": "x" * 2000}})
        if parent:   # a forked helper's file also has its parent's first line, and its parent's replies so far
            self.line("session_meta", {"id": parent.id, "source": "exec"})
            for r in parent.said: self.line("token_usage_record", r)
        self.said = []
        self.line("event_msg", {"type": "task_started"})
        self.line("turn_context", {"model": model, "effort": effort})
    def line(self, kind, payload):
        self.f.write(json.dumps({"timestamp": iso(self.t), "type": kind, "payload": payload}) + "\n"); self.f.flush()
    def reply(self, i, cached, o, r=0, model=model):
        self.t += 10
        rec = {"thread_id": self.id, "response_id": "resp_" + uuid.uuid4().hex, "model": model, "usage": {"input_tokens": i,
               "cached_input_tokens": cached, "cache_write_input_tokens": 0, "output_tokens": o, "reasoning_output_tokens": r}}
        self.said.append(rec); self.line("token_usage_record", rec)
    def done(self):
        self.t += 1; self.line("event_msg", {"type": "task_complete"}); self.f.close()
usage = {"input_tokens": 5000, "cached_input_tokens": 3000, "output_tokens": 700, "reasoning_output_tokens": 300}
if "TEAM" in prompt:
    lead = Agent("/root", 0, T0)
    lead.reply(1000, 0, 100, 50)
    if "COMPACT" in prompt:   # Codex shortens the lead's conversation: the reply counts, but not in its own total
        lead.reply(9000, 8000, 900); lead.line("compacted", {"message": "", "compaction_response_id": lead.said[-1]["response_id"]})
    a = Agent("/root/world", 1, T0 + 12, lead); a.reply(2000, 1500, 200, 20)
    b = Agent("/root/hero", 1, T0 + 14, lead); b.reply(3000, 2500, 300, model="gpt-other-1" if "OTHERMODEL" in prompt else model)
    c = Agent("/root/hero/gait", 2, T0 + 20, b); c.reply(400, 0, 40); c.done()
    event("item/completed", item={"type": "subAgentActivity", "id": "call_1", "kind": "started", "agentThreadId": a.id, "agentPath": a.path})
    if "QUIETLEAD" in prompt:   # only a helper is at work: its thread's events are all there is
        for _ in range(14):
            time.sleep(0.5)
            print(json.dumps({"method": "item/reasoning/summaryTextDelta", "params": {"threadId": a.id, "delta": "thinking"}}), flush=True)
    time.sleep(2.5)   # long enough for the live record to be read once
    b.done(); a.reply(2500, 2000, 100); a.done()
    lead.reply(1500, 1000, 150, 60); lead.done()
    usage = {"input_tokens": 2500, "cached_input_tokens": 1000, "output_tokens": 250 + (5 if "MISMATCH" in prompt else 0), "reasoning_output_tokens": 110}
words(prompt)
open("index.html", "w").write("<!doctype html><title>Fake ChatGPT build</title>")
names = {"input_tokens": "inputTokens", "cached_input_tokens": "cachedInputTokens", "output_tokens": "outputTokens", "reasoning_output_tokens": "reasoningOutputTokens"}
finish(facts(prompt, ephemeral=not kept, agents=re.search(r"\[agents\]\n(.*?)\n\n", cfg, re.S).group(1),
             v2=re.search(r"multi_agent_v2(?: = |\]\n)([^\n]*(?:\n[^\n]+)?)", cfg).group(1), proxy=os.environ.get("HTTPS_PROXY")),
       **{names[k]: v for k, v in usage.items()})
if "HANGS" in prompt: time.sleep(120)
'''

CLAUDE = "#!/usr/bin/python3 -I" + COMMON + r'''
if "--version" in sys.argv:
    print("9.9.9 (Claude Code)"); sys.exit(0)
def said():
    line = sys.stdin.readline()
    return json.loads(line)["message"]["content"] if line else None
prompt = said()
args = sys.argv
model = args[args.index("--model") + 1]; tools = args[args.index("--tools") + 1]
def out(ev): print(json.dumps(ev), flush=True)
def reply(mid, i, cw, cr, o, who=None):
    base = {"parent_tool_use_id": who}
    u = {"input_tokens": i, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr}
    if who is None:   # only the lead's replies stream in pieces; a helper's arrive whole
        out(dict(base, type="stream_event", event={"type": "message_start", "message": {"id": mid, "usage": dict(u, output_tokens=1)}}))
        out(dict(base, type="stream_event", event={"type": "message_delta", "usage": {"output_tokens": o}}))
        out(dict(base, type="stream_event", event={"type": "message_stop"}))
    out(dict(base, type="assistant", message={"id": mid, "usage": dict(u, output_tokens=o)}))
def task(tid, depth, what):
    out({"type": "system", "subtype": "task_started", "task_type": "local_agent", "task_id": tid, "tool_use_id": "tu_" + tid, "description": what, "spawn_depth": depth})
def background(*tasks): out({"type": "system", "subtype": "background_tasks_changed", "tasks": [{"task_id": t, "task_type": k} for t, k in tasks]})
def over(tid): out({"type": "system", "subtype": "task_notification", "task_id": tid, "status": "completed", "usage": {"total_tokens": 900}})
def result(text, usage, by_model, cost):
    out({"type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "result": text, "usage": usage, "modelUsage": by_model, "total_cost_usd": cost})
out({"type": "system", "subtype": "init", "model": model, "tools": tools.split(","), "mcp_servers": []})
seen = {k: v for k, v in os.environ.items() if k.startswith(("CLAUDE_CODE_MAX", "CLAUDE_CODE_SUBAGENT", "CLAUDE_CODE_PRINT", "ANTHROPIC_DEFAULT"))}
if "TEAM" in prompt:
    reply("msg_1", 10, 1000, 0, 100)
    task("t1", 1, "Build the world"); task("t2", 1, "Build the hero")
    reply("msg_h1", 5, 500, 0, 50, "tu_t1"); reply("msg_h2", 5, 600, 0, 60, "tu_t2")
    seen_by_h1 = "iVBORw0KGgo" * 3000   # a helper looks at a screenshot: the real one sends it twice
    out({"type": "user", "parent_tool_use_id": "tu_t1", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu_look",
         "content": [{"type": "image", "source": {"type": "base64", "data": seen_by_h1, "media_type": "image/png"}}]}]},
         "tool_use_result": {"type": "image", "file": {"base64": seen_by_h1, "type": "image/png"}}})
    task("t3", 2, "The hero's walk"); reply("msg_h3", 5, 100, 0, 10, "tu_t3")
    time.sleep(2.5)
    if "CUT" in prompt: time.sleep(60)
    background(("t1", "local_agent"), ("t2", "local_agent"))   # it isn't waiting for these two
    result("waiting for my helpers", {"input_tokens": 10, "output_tokens": 100}, {model: {"inputTokens": 25, "outputTokens": 160, "cacheReadInputTokens": 0, "cacheCreationInputTokens": 2100, "costUSD": 0.2, "costBasis": "list"}}, 0.2)
    over("t3"); over("t2"); over("t1"); background()
    reply("msg_2", 10, 50, 1000, 200)
words(prompt)
open("index.html", "w").write("<!doctype html><title>Fake Claude build</title>")
by = {model: {"inputTokens": 40, "outputTokens": 420, "cacheReadInputTokens": 1000, "cacheCreationInputTokens": 2300, "costUSD": 0.5, "costBasis": "list"}}
if "OTHERMODEL" in prompt: by["claude-other-1"] = {"inputTokens": 1, "outputTokens": 1, "costUSD": 0.0001, "costBasis": "list"}
if "TEAM" not in prompt: reply("msg_1", 40, 2300, 1000, 420)
if "LINGER" in prompt:
    background(("b1", "local_bash"))
    signal.signal(signal.SIGTERM, lambda *a: (background(), sys.exit(143)))   # stopped, it stops its command first
result(facts(prompt, tools=tools, args=args[1:], env=seen, proxy=os.environ.get("HTTPS_PROXY")),
       {"input_tokens": 10, "cache_creation_input_tokens": 50, "cache_read_input_tokens": 1000, "output_tokens": 200}, by, 0.5)
while True:   # as the real one does, it stays open until its input closes, and answers whatever it's told
    text = said()
    if text is None: break
    if "STOPS" in prompt: background()
    reply("msg_again_%d" % time.time_ns(), 1, 0, 0, 1)
    result("still here, told: " + text, {"input_tokens": 1, "output_tokens": 1}, by, 0.5)
'''


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def prepare(name):
    """A throwaway data folder with the stand-ins in place. Call before importing mwp. Returns the test folder."""
    tmp = Path(os.path.realpath(tempfile.mkdtemp(prefix=f"mwp-{name}-test-")))
    data = tmp / "data"
    data.mkdir()
    codex = tmp / "fake" / "codex-cli" / "codex"
    claude = tmp / "fake" / "claude.app" / "Contents" / "MacOS" / "claude"
    for path, text in ((codex, CODEX), (claude, CLAUDE)):
        path.parent.mkdir(parents=True)
        path.write_text(text)
        path.chmod(0o755)
    os.environ.update({"MWP_DATA": str(data), "MWP_RUN_ROOT": str(tmp / "runs"), "MWP_PROXY_PORT": str(free_port()),
                       "MWP_CODEX": str(codex), "MWP_BESIDE_LOOK_S": "0.5",
                       # the play-testing browser is the real one, where it's installed
                       "MWP_PLAYTEST_ROOT": os.environ.get("MWP_PLAYTEST_ROOT") or str(ROOT / "data" / "engines" / "playtest")})
    (data / "settings.json").write_text(json.dumps({"claude_code": str(claude), "only_when_quiet": False}))
    (data / "openrouter-models.json").write_text(json.dumps({"data": [
        {"id": "anthropic/claude-test-1", "name": "Anthropic: Claude Test 1", "created": NOW - 86400, "context_length": 200000,
         "pricing": {"prompt": "0.000008", "completion": "0.00004", "input_cache_read": "0.0000002", "input_cache_write": "0.00001"}},
        {"id": "openai/gpt-test-1", "name": "OpenAI: GPT Test 1", "created": NOW - 2 * 86400, "context_length": 272000,
         "pricing": {"prompt": "0.000002", "completion": "0.00001", "input_cache_read": "0.0000001"}}]}))
    sys.path.insert(0, str(ROOT))
    return tmp


def patch():
    """Stand-in sign-ins and models, a Mac that's always quiet and cool, and no network for the isolation self-test (it
    reaches the provider's host)."""
    from mwp import config, frontier, quiet, sandbox, usage, worker
    from mwp.engines import hosted
    config.ensure_dirs()
    quiet.check = lambda *a, **k: {"quiet": True, "reasons": [], "too_hot": False}
    usage.reading = lambda account, *a, **k: None   # no reading of a plan's usage: the stand-ins have none
    frontier.status = lambda provider: {"provider": provider, "signed_in": True, "installed": True}
    frontier.claude_token = lambda account="claude": "sk-ant-oat01-" + "Q" * 60
    frontier.has_sign_in = lambda account: account in ("claude", "chatgpt")
    home = frontier.codex_home()
    home.mkdir(parents=True, exist_ok=True)
    if not (home / "auth.json").exists():
        (home / "auth.json").write_text(json.dumps({"tokens": {"access_token": "eyJ" + "a" * 30 + "." + "b" * 30 + "." + "c" * 30,
                                                               "refresh_token": "rt-" + "o" * 30, "account_id": "acct-1"}}))

    def models(provider):
        model, name = (("claude-test-1", "Claude Test 1") if provider == "claude" else ("gpt-test-1", "GPT Test 1"))
        return [{"id": model, "name": name, "context_length": 200000, "released": NOW - 86400,
                 "efforts": ["low", "medium", "high", "xhigh", "max"], "hosted": True, "provider": provider,
                 "base_model": f"{'anthropic' if provider == 'claude' else 'openai'}/{model}",
                 "quantization": None, "storage_gb": None}]
    hosted.models = models
    sandbox.selftest = lambda run_dir, check_proxy=False, gate_host=None: (
        True, [{"check": f"reach {gate_host} through the gate", "result": "pass", "exit_code": 0}])
    worker.notify = lambda *a, **k: None


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    patch()
    from mwp import cli
    sys.exit(cli.main())
