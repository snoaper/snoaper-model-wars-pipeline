"""Checks several accounts per plan: each has its own place for its sign-in, its own floor, usage and tokens; a run
uses the signed-in account whose usage resets soonest, skipping any under its floor or held; and a round that meets
one account's limit is redone on another. No real sign-in is used.  Run: python3 tests/accounts_test.py"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-accounts-test-"))
os.environ["MWP_DATA"] = str(TMP / "data")
sys.path.insert(0, str(ROOT))
from mwp import codex, config, frontier, keychain, queue, usage, worker  # noqa: E402

# never the real Keychain: an in-memory stand-in, with the same name check
KC = {}
keychain.has = lambda s, a: (keychain._names(s, a), (s, a) in KC)[1]
keychain.get = lambda s, a: (keychain._names(s, a), KC.get((s, a)))[1]
keychain.remove = lambda s, a: (keychain._names(s, a), KC.pop((s, a), None) is not None)[1]

config.ensure_dirs()
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok or not detail else f": {detail}"))


# --- the accounts themselves
check("a plan starts with one account, named after the plan", [a["id"] for a in frontier.accounts("chatgpt")] == ["chatgpt"])
a2, why = frontier.add_account("chatgpt", "Work")
a3, _ = frontier.add_account("chatgpt")
check("adding accounts numbers them", (a2, a3) == ("chatgpt-2", "chatgpt-3"), (a2, a3, why))
acc = frontier.accounts("chatgpt")
check("...with the name given, or Account N", [a["label"] for a in acc] == ["Account 1", "Work", "Account 3"], acc)
frontier.rename_account("chatgpt", "Personal")
check("any account can be renamed", frontier.accounts("chatgpt")[0]["label"] == "Personal")
check("each account has its own Codex folder",
      len({frontier.codex_home(a["id"]) for a in acc}) == 3 and frontier.codex_home() == config.DATA / "frontier" / "chatgpt" / "codex-home")
check("each Claude account has its own Keychain entry",
      (frontier.claude_key("claude"), frontier.claude_key("claude-2")) == ("claude.ai", "claude.ai-2"))
check("...a name the Keychain check accepts", keychain.SAFE_NAME.fullmatch(frontier.claude_key("claude-9")) is not None)
check("each account's program gets its own folders", frontier.env("chatgpt-2")["CODEX_HOME"] == str(frontier.codex_home("chatgpt-2"))
      and frontier.env("google-2")["HOME"] == str(frontier.google_home("google-2")))
check("an unknown account is refused", frontier.sign_in("chatgpt-7")[0] is False and not frontier.is_account("chatgpt-x"))
ok, why = frontier.remove_account("chatgpt")
check("the first account can't be removed", ok is False, why)
frontier.program = lambda provider: None   # no program: sign-out has nothing to ask
ok, _ = frontier.remove_account("chatgpt-3")
check("an added account can be removed", ok and [a["id"] for a in frontier.accounts("chatgpt")] == ["chatgpt", "chatgpt-2"])
for _ in range(9):
    frontier.add_account("google")
check("at most 9 accounts a plan", len(frontier.accounts("google")) == 9 and frontier.add_account("google")[0] is None)

# --- sign-ins stay apart, and every one is kept out of what's sent
for a, tok in (("chatgpt", "first-access-token-0123456789"), ("chatgpt-2", "second-access-token-0123456789")):
    home = frontier.codex_home(a)
    (home / "auth.json").write_text(json.dumps({"tokens": {"access_token": tok, "account_id": a}}))
vals = frontier._secret_values()
check("every account's sign-in is looked for in what's sent",
      b"first-access-token-0123456789" in vals and b"second-access-token-0123456789" in vals)
run_dir = TMP / "run"
codex.write_home_chatgpt(run_dir, "gpt-6.3-astra", "high", account="chatgpt-2")
check("a run gets the sign-in of the account it uses",
      json.loads((run_dir / "codex-home" / "auth.json").read_text())["tokens"]["account_id"] == "chatgpt-2")

# --- floors and tokens, per account
config.save_settings({"usage_floor_chatgpt": 15, "usage_floors": {"chatgpt-2": 25}})
check("the first account's floor is the plan's setting; others have their own",
      (usage.floor_for("chatgpt"), usage.floor_for("chatgpt-2"), usage.floor_for("claude-2")) == (15.0, 25.0, 10.0))
ledger = TMP / "ledger.jsonl"
now = time.time()
ledger.write_text("\n".join(json.dumps(x) for x in [
    {"run_id": "r1", "engine": "chatgpt", "at": now, "tokens": {"total": 100}},
    {"run_id": "r2", "engine": "chatgpt", "account": "chatgpt-2", "at": now, "tokens": {"total": 200}},
    {"run_id": "r3", "engine": "chatgpt", "account": "chatgpt", "at": now, "tokens": {"total": 400}}]) + "\n")
check("tokens used, per account (a run from before accounts counts as the first's)",
      usage.tokens_used("chatgpt", ledger=ledger, account="chatgpt")["all"]["tokens"] == 500
      and usage.tokens_used("chatgpt", ledger=ledger, account="chatgpt-2")["all"]["tokens"] == 200
      and usage.tokens_used("chatgpt", ledger=ledger)["all"]["tokens"] == 700)

# --- which account a run uses: the one whose usage resets soonest
NOW = 1797800000.0
DAY = 86400


def W(name, used, resets, model=None):
    return dict(name=name, used_pct=used, resets_at=resets, **({"model": model} if model else {}))


readings = {}
read = lambda a: readings.get(a, {})
signed = lambda a: a in ("chatgpt", "chatgpt-2")
config.save_settings({"usage_floor_chatgpt": 10, "usage_floors": {}})
readings["chatgpt"] = {"windows": [W("5-hour window", 10, NOW + 3600), W("This week", 30, NOW + 5 * DAY)]}
readings["chatgpt-2"] = {"windows": [W("5-hour window", 10, NOW + 4 * 3600), W("This week", 30, NOW + 2 * DAY)]}
p = usage.pick_account("chatgpt", "gpt-6.3-astra", now=NOW, read=read, signed=signed)
check("the account whose (weekly) usage resets first is used", p["account"] == "chatgpt-2" and "resets soonest" in p["why"], p)
readings["chatgpt-2"]["windows"][1]["used_pct"] = 95
p = usage.pick_account("chatgpt", "gpt-6.3-astra", now=NOW, read=read, signed=signed)
check("...unless it's under its floor: then the next", p["account"] == "chatgpt", p)
readings["chatgpt"]["windows"][0]["used_pct"] = 97
p = usage.pick_account("chatgpt", "gpt-6.3-astra", now=NOW, read=read, signed=signed)
check("every account under its floor: none, and the first free again is named",
      p["account"] is None and p["low"]["account"] == "chatgpt" and p["low"]["resets_at"] == NOW + 3600, p)
readings["chatgpt"]["windows"][0]["used_pct"] = 10
readings["chatgpt-2"]["windows"][1]["used_pct"] = 30
usage.hold_account("chatgpt-2", NOW + 3 * 3600, "chatgpt's usage limit was reached")
real_time = time.time
time.time = lambda: NOW   # the hold is checked against now
p = usage.pick_account("chatgpt", "gpt-6.3-astra", now=NOW, read=read, signed=signed)
check("an account held after a limit is skipped", p["account"] == "chatgpt", p)
time.time = real_time
usage.HOLDS_FILE.unlink()
readings["chatgpt-2"] = {}
p = usage.pick_account("chatgpt", "gpt-6.3-astra", now=NOW, read=read, signed=signed)
check("an account with no reading yet comes after one with a reading", p["account"] == "chatgpt", p)
readings["chatgpt-2"] = {"windows": [W("GPT-6.3 Astra: This week", 20, NOW + DAY, model="GPT-6.3 Astra")]}
p = usage.pick_account("chatgpt", "gpt-6.3-astra", now=NOW, read=read, signed=signed)
q = usage.pick_account("chatgpt", "gpt-6.2-sol", now=NOW, read=read, signed=signed)
check("a model's own limit counts only for that model", p["account"] == "chatgpt-2" and q["account"] == "chatgpt", (p, q))
p = usage.pick_account("chatgpt", "gpt-6.3-astra", now=NOW, read=read, signed=lambda a: a == "chatgpt-2")
check("an account that isn't signed in isn't used", p["account"] == "chatgpt-2", p)
check("no account signed in: none, with nothing to wait for",
      usage.pick_account("claude", "x", now=NOW, read=read, signed=lambda a: False)["account"] is None)

# --- the worker: a round that meets one account's limit is redone on another
prompt = ROOT / "prompts" / "site" / "bakery-digital-twin.md"
jid, _ = queue.add("gpt-6.3-astra", str(prompt), "high", engine="chatgpt")
other, _ = queue.add("gpt-6.3-astra", str(ROOT / "prompts" / "site" / "ball-launcher-physics.md"), "high", engine="chatgpt")
queue.move(other, "top")
LIMIT = {"status": "failed", "status_detail": "usage limit", "validation": {"passed": True}, "purge": {"done": True},
         "plan_limit": {"hit": True, "resets_at": time.time() + 4 * 3600, "message": "You've hit your usage limit"},
         "account": "chatgpt-2"}
worker.run_job = lambda *a, **k: (dict(LIMIT), TMP)
worker.notify = lambda *a, **k: None
picks = iter([{"account": "chatgpt", "label": "Personal", "low": None, "why": "Personal"}])
real_pick = usage.pick_account
usage.pick_account = lambda engine, model, **k: next(picks)
said = []
out = worker.run_one(queue.get(jid), None, log=said.append)
j = queue.get(jid)
check("a round that meets one account's limit is redone on another, first in line",
      out == "waiting" and j["status"] == "queued" and queue.waiting_order()[0]["id"] == jid, (out, j["status"]))
check("...without using up an attempt, saying why", j["attempts"] == 0 and "redoing it on Personal" in j["detail"], j["detail"])
check("...the account that met it is held until its limit resets", usage.held("chatgpt-2") is not None
      and abs(usage.held("chatgpt-2")["until"] - LIMIT["plan_limit"]["resets_at"]) < 1)
check("...and the plan's other rounds don't wait", queue.get(other)["status"] == "queued" and not queue.get(other)["not_before"])
usage.pick_account = lambda engine, model, **k: {"account": None, "label": None, "why": "",
                                                 "low": {"resets_at": time.time() + 3600, "account": "chatgpt"}}
out = worker.run_one(queue.get(jid), None, log=said.append)
j = queue.get(jid)
check("every account at its limit: the round and the plan's others wait for the first one free",
      out == "waiting" and j["status"] == "waiting" and j["not_before"] < time.time() + 3700
      and queue.get(other)["status"] == "waiting" and "every signed-in ChatGPT account" in j["detail"], (out, j["detail"]))
usage.pick_account = real_pick

# --- Settings: add, rename and remove accounts, and each one's floor
from mwp import dashboard  # noqa: E402
started = []
frontier.sign_in = lambda acct: (started.append(acct) or True, None)
ok, out = dashboard.frontier_action("claude", "add", {"label": "Side"})
check("Settings: adding an account starts its sign-in", ok and started == ["claude-2"]
      and [a["label"] for a in frontier.accounts("claude")] == ["Account 1", "Side"], (ok, started))
frontier.sign_in = lambda acct: (False, "Claude Code isn't on this Mac")
ok, why = dashboard.frontier_action("claude", "add", {})
check("...one whose sign-in can't start isn't left behind", not ok and len(frontier.accounts("claude")) == 2, why)
check("...an account can only be added to a plan", dashboard.frontier_action("claude-2", "add", {})[0] is False)
check("...an account that doesn't exist is refused", dashboard.frontier_action("claude-5", "sign-in", {})[0] is False)
ok, _ = dashboard.frontier_action("claude-2", "rename", {"label": "Weekend"})
check("Settings: renaming", ok and frontier.accounts("claude")[1]["label"] == "Weekend")
ok, why = dashboard.save_settings({"usage_floors": {"claude-2": 30}})
check("Settings: an added account's floor is saved", ok and usage.floor_for("claude-2") == 30.0, why)
check("...not for an account that isn't there", dashboard.save_settings({"usage_floors": {"claude-6": 30}})[0] is False)
check("...nor the first account's (that's the plan's setting)", dashboard.save_settings({"usage_floors": {"claude": 30}})[0] is False)
check("...a whole percentage 0 to 90", dashboard.save_settings({"usage_floors": {"claude-2": 95}})[0] is False
      and dashboard.save_settings({"usage_floors": {"claude-2": 12.5}})[0] is False)
ok, _ = dashboard.frontier_action("claude-2", "remove", {})
check("Settings: removing an account", ok and len(frontier.accounts("claude")) == 1
      and "claude-2" not in (config.settings().get("usage_floors") or {}))

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
