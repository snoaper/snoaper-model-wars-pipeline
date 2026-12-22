"""Checks frontier runs (ChatGPT through Codex CLI, Claude through Claude Code) without a real sign-in or network:
the gate lets a run reach only its provider's hosts; Claude Code gets its sign-in through a pipe, never in its
environment; tokens, cost and the record come from the CLI's own report; a sign-in that turns up in a build or log
fails the run and is never kept or sent; a plan's usage limit is read with its reset time; Codex's refreshed ChatGPT
sign-in is kept and the run's copy deleted. Stand-in programs play Claude Code and Codex, inside the real sandbox.
Run: python3 tests/frontier_run_test.py"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(os.path.realpath(tempfile.mkdtemp(prefix="mwp-frontier-test-")))
DATA = TMP / "data"
DATA.mkdir()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


FAKE_CODEX = TMP / "fake" / "codex-cli" / "codex"
FAKE_CLAUDE = TMP / "fake" / "claude.app" / "Contents" / "MacOS" / "claude"
os.environ.update({"MWP_DATA": str(DATA), "MWP_RUN_ROOT": str(TMP / "runs"), "MWP_PROXY_PORT": str(free_port()),
                   "MWP_CODEX": str(FAKE_CODEX)})
sys.path.insert(0, str(ROOT))

TOKEN = "sk-ant-oat01-" + "Q" * 30 + "test" + "Z" * 30     # a stand-in Claude sign-in, shaped like the real thing
ACCESS = "eyJ" + "a" * 30 + ".eyJ" + "b" * 30 + "." + "c" * 30   # a stand-in ChatGPT sign-in
NOW = int(time.time())

# ---- the stand-in programs (they run inside the real sandbox, with the system's python3) ----
FAKE_CLAUDE.parent.mkdir(parents=True)
FAKE_CLAUDE.write_text(r'''#!/usr/bin/python3 -I
import json, os, sys
if "--version" in sys.argv:
    print("9.9.9 (Claude Code)"); sys.exit(0)
assert sys.argv[sys.argv.index("--input-format") + 1] == "stream-json"
prompt = json.loads(sys.stdin.readline())["message"]["content"]
fd = os.environ.get("CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR")
token = os.read(int(fd), 4096).decode() if fd else ""
env_clean = not any(token and token in v for v in os.environ.values()) and "CLAUDE_CODE_OAUTH_TOKEN" not in os.environ
proxy = os.environ.get("HTTPS_PROXY", "")
args = sys.argv
model = args[args.index("--model") + 1]; effort = args[args.index("--effort") + 1]; tools = args[args.index("--tools") + 1]
def out(ev): print(json.dumps(ev), flush=True)
out({"type": "system", "subtype": "init", "model": model, "tools": tools.split(","), "mcp_servers": []})
if "WAIT_FOR_NUDGE" in prompt:
    reminder = json.loads(sys.stdin.readline())
    assert reminder["type"] == "user" and reminder["message"]["content"] not in prompt
    out(reminder)
if "LIMIT" in prompt:
    out({"type": "result", "subtype": "success", "is_error": True, "result": "Claude AI usage limit reached|%d", "usage": {}})
    sys.exit(1)
page = "<!doctype html><title>Fake build</title><p>hello</p>"
if "LEAK" in prompt:
    page += "<!-- " + token + " -->"
open("index.html", "w").write(page)
for mid, (i, cw, cr, o) in (("msg_1", (12, 3000, 0, 400)), ("msg_2", (8, 200, 3000, 600))):
    out({"type": "stream_event", "event": {"type": "message_start", "message": {"id": mid, "usage": {"input_tokens": i, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": 1}}}})
    for _ in range(3):
        out({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "x"}}})
    out({"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": o}}})
    out({"type": "stream_event", "event": {"type": "message_stop"}})
    out({"type": "assistant", "message": {"id": mid, "usage": {"input_tokens": i, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr, "output_tokens": o}}})
out({"type": "result", "subtype": "success", "is_error": False, "num_turns": 2,
     "result": "made index.html" + (" TOKEN_OK" if token == "%TOKEN%" else " TOKEN_WRONG") + (" ENV_CLEAN" if env_clean else " ENV_HAS_TOKEN") + (" PROXY_SET" if proxy else ""),
     "usage": {"input_tokens": 20, "cache_creation_input_tokens": 3200, "cache_read_input_tokens": 3000, "output_tokens": 1000},
     "modelUsage": {model: dict({"inputTokens": 20, "outputTokens": 1000}, **({"costUSD": 0.1234, "costBasis": "list"} if "PRICED" in prompt else {}))},
     **({"total_cost_usd": 0.1234} if "PRICED" in prompt else {})})
'''.replace("%d", str(NOW + 7200)).replace("%TOKEN%", TOKEN))
FAKE_CLAUDE.chmod(0o755)

FAKE_CODEX.parent.mkdir(parents=True)
FAKE_CODEX.write_text((ROOT / "tests" / "mock_codex.py").read_text() + r'''
prompt = start()
home = os.environ["CODEX_HOME"]
cfg = open(os.path.join(home, "config.toml")).read()
auth_path = os.path.join(home, "auth.json")
auth = json.load(open(auth_path))
auth["last_refresh"] = "2099-01-01T00:00:00Z"
auth["tokens"]["refresh_token"] = "rt-refreshed-" + "r" * 30
json.dump(auth, open(auth_path, "w"))
open("index.html", "w").write("<!doctype html><title>Fake ChatGPT build</title>")
ok = ('model_provider = "openai"' in cfg and 'forced_login_method = "chatgpt"' in cfg and os.environ.get("HTTPS_PROXY")
      and os.path.isfile(os.environ.get("SSL_CERT_FILE", "")) and open(os.environ["SSL_CERT_FILE"]).read(10))
finish("made index.html" + (" CONFIG_OK" if ok else " CONFIG_WRONG"),
       inputTokens=5000, cachedInputTokens=3000, outputTokens=700, reasoningOutputTokens=300)
''')
FAKE_CODEX.chmod(0o755)

(DATA / "settings.json").write_text(json.dumps({"claude_code": str(FAKE_CLAUDE)}))
(DATA / "openrouter-models.json").write_text(json.dumps({"data": [
    {"id": "anthropic/claude-test-1", "name": "Anthropic: Claude Test 1", "created": NOW - 86400, "context_length": 200000,
     "pricing": {"prompt": "0.000008", "completion": "0.00004", "input_cache_read": "0.0000002", "input_cache_write": "0.00001"}},
    {"id": "openai/gpt-test-1", "name": "OpenAI: GPT Test 1", "created": NOW - 2 * 86400, "context_length": 272000,
     "pricing": {"prompt": "0.000002", "completion": "0.00001", "input_cache_read": "0.0000001"}},
]}))

from mwp import claude_code, codex, config, egress, frontier, run, sandbox  # noqa: E402  (after the environment)
from mwp.engines import hosted  # noqa: E402

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


# ---------- the gate ----------
check("the gate allows a provider's own host", egress.allowed("api.anthropic.com", ["api.anthropic.com"]))
check("...and a host under one written with a leading dot",
      egress.allowed("cloudcode-pa.googleapis.com", [".googleapis.com"]))
check("...but not a look-alike", not egress.allowed("api.anthropic.com.evil.example", ["api.anthropic.com"])
      and not egress.allowed("evilgoogleapis.com", [".googleapis.com"]))

up_a, up_b = socket.socketpair()   # the "provider": whatever is sent through comes back upper-cased
threading.Thread(target=lambda: [up_b.sendall(d.upper()) for d in iter(lambda: up_b.recv(1024), b"")], daemon=True).start()
gport = free_port()
gate = egress.EgressGate(gport, ["api.anthropic.com"], TMP / "gate.jsonl", connect=lambda h, p: up_a).start()


def ask(text):
    with socket.create_connection(("127.0.0.1", gport), timeout=5) as c:
        c.sendall(text)
        time.sleep(0.2)
        got = c.recv(4096)
        if b" 200 " in got:
            c.sendall(b"ping")
            time.sleep(0.2)
            got += c.recv(4096)
        return got


r1 = ask(b"CONNECT api.anthropic.com:443 HTTP/1.1\r\nHost: api.anthropic.com:443\r\n\r\n")
check("the gate opens a tunnel to an allowed host on port 443", b"200 Connection Established" in r1 and b"PING" in r1, r1)
r2 = ask(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
check("...refuses any other host", r2.startswith(b"HTTP/1.1 403"), r2)
r3 = ask(b"CONNECT api.anthropic.com:80 HTTP/1.1\r\n\r\n")
check("...refuses another port, even on an allowed host", r3.startswith(b"HTTP/1.1 403"), r3)
r4 = ask(b"GET http://api.anthropic.com/ HTTP/1.1\r\nHost: api.anthropic.com\r\n\r\n")
check("...and refuses plain http", r4.startswith(b"HTTP/1.1 403"), r4)
time.sleep(0.3)
gate.stop()
sm = gate.summary()
check("...and logs what it allowed and refused", sm["hosts_used"] == ["api.anthropic.com"]
      and "example.com:443" in sm["refused"] and len((TMP / "gate.jsonl").read_text().splitlines()) == 4, sm)
check("the gate records the last provider reply", gate.last_activity > 0)

# ---------- reading a plan's usage limit ----------
lim = run.plan_limit("Claude AI usage limit reached|1766190000", now=1766180000)
check("a usage limit with a Unix reset time is read", lim and lim["resets_at"] == 1766190000 and lim["resets_read_from_message"])
lim = run.plan_limit("You've hit your usage limit. Try again in 2 hours 5 minutes.", now=1000)
check("...and one that says how long to wait", lim and lim["resets_at"] == 1000 + 2 * 3600 + 5 * 60)
lim = run.plan_limit("rate limit exceeded", now=1000)
check("...and one with no time waits an hour", lim and lim["resets_at"] == 4600 and not lim["resets_read_from_message"])
check("an ordinary error isn't a usage limit", run.plan_limit("the model wrote no files") is None)

# ---------- Claude Code's tokens ----------
check("Claude Code's usage becomes input (all three kinds), cached and output",
      claude_code.tokens_from({"input_tokens": 20, "cache_creation_input_tokens": 3200, "cache_read_input_tokens": 3000,
                               "output_tokens": 1000})
      == {"input": 6220, "cached_input": 3000, "cache_write": 3200, "output": 1000, "total": 7220})

# ---------- the sign-in scan ----------
real_values = frontier._secret_values
frontier._secret_values = lambda: [TOKEN.encode(), ACCESS.encode()]
found = frontier.find_secrets({"a.html": b"<p>" + TOKEN.encode() + b"</p>", "b.txt": b"nothing here",
                               "c.js": b"const t = 'sk-ant-api03-" + b"k" * 30 + b"';"})
check("the scan finds this Mac's own sign-in, and anything shaped like one, by file name only",
      [f["file"] for f in found] == ["a.html", "c.js"] and TOKEN not in json.dumps(found), found)
check("...and without shapes, only this Mac's own",
      [f["file"] for f in frontier.find_secrets({"c.js": b"sk-ant-api03-" + b"k" * 30}, shapes=False)] == [])

# ---------- a Claude run, start to finish ----------
frontier.status = lambda provider: {"provider": provider, "signed_in": True, "installed": True}
frontier.claude_token = lambda account="claude": TOKEN
real_models = hosted.models


def fake_models(provider):
    if provider == "claude":
        return [{"id": "claude-test-1", "name": "Claude Test 1", "context_length": 200000, "released": NOW - 86400,
                 "efforts": ["low", "medium", "high", "xhigh", "max"], "base_model": "anthropic/claude-test-1",
                 "hosted": True, "provider": "claude", "quantization": None, "storage_gb": None}]
    return [{"id": "gpt-test-1", "name": "GPT Test 1", "context_length": 272000, "released": NOW - 2 * 86400,
             "efforts": ["low", "medium", "high"], "base_model": "openai/gpt-test-1",
             "hosted": True, "provider": "chatgpt", "quantization": None, "storage_gb": None}]


hosted.models = fake_models
sandbox.selftest = lambda run_dir, check_proxy=False, gate_host=None: (
    True, [{"check": f"reach {gate_host} through the gate", "result": "pass", "exit_code": 0}])


def prompt(name, text):
    time.sleep(1.1)   # a run's id carries the second it started
    p = TMP / f"{name}.md"
    p.write_text(f"---\nid: {name}\ncategory: games\ntitle: {name}\n---\n{text}\n")
    return p


def files_under(path):
    return {str(p): p.read_bytes() for p in Path(path).rglob("*") if p.is_file()}


config.ensure_dirs()
rec, bundle = run.run_job("claude-test-1", str(prompt("plain", "Make a page.")), "high", engine="claude", timeout_min=5,
                          log=lambda m: None)
final = (bundle / "final-message.txt").read_text()
check("a Claude run completes and passes its checks", rec["status"] == "complete" and rec["validation"]["passed"],
      (rec["status"], rec.get("status_detail"), rec["validation"]))
timing = rec["timing"]
check("a responsive run records the schedule and gets no reminders",
      (timing["nudge_limit"], timing["nudge_interval_seconds"], timing["final_nudge_grace_seconds"],
       timing["idle_stop_seconds"], timing["nudges"]) == (4, 300, 30, 1230, []), timing)
check("...Claude Code read its sign-in from the pipe, and it was in nobody's environment",
      "TOKEN_OK" in final and "ENV_CLEAN" in final, final)
check("...and it was told to use the gate", "PROXY_SET" in final, final)
check("...its tokens are Claude Code's own totals", rec["tokens"]["input"] == 6220 and rec["tokens"]["output"] == 1000
      and rec["tokens"]["cache_write"] == 3200 and rec["tokens"]["total"] == 7220, rec["tokens"])
want = (20 * 8 + 3000 * 0.2 + 3200 * 10 + 1000 * 40) / 1e6
check("...its cost prices cache writes as cache writes, and says no API money was spent",
      abs(rec["cost"]["api_equivalent_usd"] - round(want, 4)) < 1e-9 and "subscription" in rec["cost"]["price_basis"],
      rec["cost"])
check("...priced from OpenRouter when Claude Code gives no cost of its own",
      rec["cost"].get("price_source") == "openrouter", rec["cost"])
rec_p, bundle_p = run.run_job("claude-test-1", str(prompt("priced", "PRICED Make a page.")), "high", engine="claude",
                              timeout_min=5, log=lambda m: None)
check("a Claude run's cost is Claude Code's own figure at Anthropic's list price, when it gives one",
      rec_p["cost"]["api_equivalent_usd"] == 0.1234 and rec_p["cost"]["price_source"] == "anthropic"
      and "Anthropic API list price" in rec_p["cost"]["price_basis"] and "no API money" in rec_p["cost"]["price_basis"],
      rec_p["cost"])
led = [json.loads(l) for l in config.LEDGER.read_text().splitlines() if l.strip()]
mine = [l for l in led if l.get("run_id") == rec_p["run_id"] and "event" not in l]
check("...and the ledger says where the price came from",
      bool(mine) and mine[-1].get("cost_usd") == 0.1234 and mine[-1].get("price_source") == "anthropic", mine[-1:])
from mwp import pricing  # noqa: E402
check("...a cost Claude Code gives at another basis, or none, isn't used",
      pricing.claude_code_cost({"total_cost_usd": 1.0, "modelUsage": {"m": {"costBasis": "subscription"}}}) is None
      and pricing.claude_code_cost({"modelUsage": {"m": {"costBasis": "list"}}}) is None
      and pricing.claude_code_cost(None) is None
      and pricing.claude_code_cost({"total_cost_usd": 0.5, "modelUsage": {"a": {"costBasis": "list"},
                                                                         "b": {"costBasis": "list"}}})["price_source_model"] == "a, b")
check("...the effort it was sent is recorded, with why it can't be verified",
      rec["effort"]["verified"] is None and "--effort high" in rec["effort"]["verified_note"], rec["effort"])
check("...the harness is Claude Code, on the Claude subscription",
      rec["harness"]["name"] == "Claude Code" and rec["harness"]["version"] == "9.9.9"
      and "Claude subscription" in rec["harness"]["sign_in"], rec["harness"])
check("...the engine is Anthropic's servers", rec["engine"]["hosted"] and rec["engine"]["backend"] == "Anthropic's servers")
check("...the record lists the gate's hosts", rec["network"]["allowed_hosts"] == ["api.anthropic.com"], rec.get("network"))
check("...it's in the outbox, and its sandbox is gone", bundle.parent == config.OUTBOX and rec["purge"]["done"]
      and not list((TMP / "runs").glob("*/workspace")), rec["purge"])
check("...and the sign-in is in none of its files", not any(TOKEN.encode() in b for b in files_under(bundle).values()))
check("the live figures counted each reply", rec["requests"]["count"] == 2, rec["requests"])

saved_idle = config.IDLE_STOP_MIN
try:
    config.IDLE_STOP_MIN = 2 / 60   # exercise the actual worker with a short interval
    nudged, folder = run.run_job("claude-test-1", str(prompt("waiting", "WAIT_FOR_NUDGE. Make a page.")),
                                 "high", engine="claude", timeout_min=1, log=lambda m: None)
finally:
    config.IDLE_STOP_MIN = saved_idle
timing = json.loads((folder / "run.json").read_text())["timing"]
check("the delivered nudge is recorded separately from the benchmark prompt",
      nudged["status"] == "complete" and len(timing["nudges"]) == 1 and timing["nudges"][0]["sent"]
      and timing["nudge_text"] in (folder / "events.jsonl").read_text()
      and timing["nudge_text"] not in (folder / "prompt.txt").read_text(), timing)

rec, bundle = run.run_job("claude-test-1", str(prompt("leaky", "LEAK. Make a page.")), "high", engine="claude",
                          timeout_min=5, log=lambda m: None)
check("a build holding the sign-in fails the run", rec["status"] == "failed" and "sign-in token" in rec["status_detail"]
      and rec["sign_in_found"], (rec["status"], rec.get("status_detail")))
check("...nothing of the build is kept, nothing waits to be sent, and the sign-in is in none of its files",
      not (bundle / "source.zip").exists() and bundle.parent.name == "not-sent"
      and not any(TOKEN.encode() in b for b in files_under(bundle).values())
      and not any(TOKEN.encode() in b for b in files_under(TMP / "runs").values()), bundle)

rec, bundle = run.run_job("claude-test-1", str(prompt("limited", "LIMIT. Make a page.")), "high", engine="claude",
                          timeout_min=5, log=lambda m: None)
check("a run stopped by the plan's usage limit says so, with the reset time",
      rec["status"] == "failed" and (rec.get("plan_limit") or {}).get("resets_at") == NOW + 7200, rec.get("plan_limit"))

# ---------- a ChatGPT run ----------
home = frontier.codex_home()
(home / "auth.json").write_text(json.dumps({"tokens": {"access_token": ACCESS, "refresh_token": "rt-" + "o" * 30,
                                                       "account_id": "acct-1"}, "last_refresh": "2026-12-19T00:00:00Z"}))
rec, bundle = run.run_job("gpt-test-1", str(prompt("chat", "Make a page.")), "high", engine="chatgpt", timeout_min=5,
                          log=lambda m: None)
final = (bundle / "final-message.txt").read_text()
check("a ChatGPT run completes through Codex, on OpenAI's own provider, through the gate",
      rec["status"] == "complete" and "CONFIG_OK" in final and rec["validation"]["passed"],
      (rec["status"], rec.get("status_detail"), final, rec["validation"]))
check("...its tokens are Codex's, reasoning included", rec["tokens"]["input"] == 5000
      and rec["tokens"]["reasoning_output"] == 300 and rec["token_cross_check"] is None, rec["tokens"])
check("...the refreshed sign-in is kept for the next run",
      json.loads((home / "auth.json").read_text())["tokens"]["refresh_token"].startswith("rt-refreshed-"))
check("...and no copy of it is left in the run", not list((TMP / "runs").rglob("auth.json")))
check("...or in what's sent", not any(ACCESS.encode() in b for b in files_under(bundle).values()))

frontier._secret_values = real_values
hosted.models = real_models
print(f"\n{passed} passed, {failed} failed  (test folder: {TMP})")
sys.exit(1 if failed else 0)
