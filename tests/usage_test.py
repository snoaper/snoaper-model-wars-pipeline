"""Checks the usage shown in Settings: ChatGPT's limits as Codex reports them, Claude's as Claude Code reports them in a
run, Google's quota from Antigravity's JSON in the shapes it may take, the tokens the pipeline's runs used, and that
nothing secret-looking reaches the page.  Run: python3 tests/usage_test.py"""
import datetime as dt
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-usage-test-"))
os.environ["MWP_DATA"] = str(TMP / "data")
sys.path.insert(0, str(ROOT))
from mwp import usage  # noqa: E402  (after MWP_DATA is set)

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


# ---------- ChatGPT: Codex's account/rateLimits/read answer ----------
CODEX = {"ordinaryUsageAllowed": True, "rateLimits": {
    "limitId": "codex", "primary": {"usedPercent": 1, "windowDurationMins": 10080, "resetsAt": 1798328048},
    "secondary": {"usedPercent": 40, "windowDurationMins": 300, "resetsAt": 1797730000},
    "credits": {"hasCredits": True, "unlimited": False, "balance": "2766.0070485835"}, "planType": "promax",
    "rateLimitReachedType": None},
    "rateLimitsByLimitId": {"codex": {"limitId": "codex"}, "codex_other": {
        "limitId": "codex_other", "limitName": "GPT-6.3 Astra", "primary": {"usedPercent": 12, "windowDurationMins": 10080,
                                                                           "resetsAt": 1798328048}}},
    "accountId": "an-account-id"}
c = usage.chatgpt_from(CODEX)
check("ChatGPT: the plan's name", c["plan"] == "Pro Max", c["plan"])
names = [w["name"] for w in c["windows"]]
check("ChatGPT: the weekly and 5-hour windows, and another limit under its own name",
      names == ["This week", "5-hour window", "GPT-6.3 Astra: This week"], names)
check("ChatGPT: each window's share used and reset time", c["windows"][0]["used_pct"] == 1
      and c["windows"][1]["resets_at"] == 1797730000, c["windows"])
check("ChatGPT: the credit balance, rounded", c["credits"] == {"balance": 2766.01}, c["credits"])
check("ChatGPT: the account id isn't passed on", "an-account-id" not in json.dumps(c))
check("ChatGPT: not at a limit", c["limit_reached"] is False)
hit = usage.chatgpt_from(dict(CODEX, ordinaryUsageAllowed=False, rateLimits=dict(CODEX["rateLimits"], rateLimitReachedType="primary",
                                                                                     credits={"unlimited": True})))
check("ChatGPT: a reached limit and unlimited credits show", hit["limit_reached"] and hit["credits"] == {"unlimited": True})
check("ChatGPT: an empty answer gives no windows", usage.chatgpt_from({})["windows"] == [])

# ---------- Claude: Claude Code's rate_limit_event, kept from a run ----------
check("Claude: before any run, a note says when it will show", "first Claude run" in usage.claude().get("note", ""))
INFO = {"status": "allowed", "resetsAt": 1797814800, "rateLimitType": "seven_day", "overageStatus": "rejected",
        "isUsingOverage": False,
        "unifiedWindows": {"seven_day_overage_included": {"utilization": 0.74, "resetsAt": 1797814800, "status": "allowed"},
                           "seven_day": {"utilization": 0.5, "resetsAt": 1797814800, "status": "allowed"},
                           "five_hour": {"utilization": 0.1, "resetsAt": 1797740000, "status": "allowed"}},
        "usageScopes": {"claimed": {"usage_scope": "a1b2c3d4e5f6", "utilization": 0.74, "resets_at": 1797814800,
                                    "at_limit": False}, "others": {}}}
usage.note_claude(INFO, at=1797725983, model="claude-fable-5-2")
cl = usage.claude()
names = [w["name"] for w in cl["windows"]]
check("Claude: the 5-hour window, the week for all models, then the run model's own limit (shown once)",
      names == ["5-hour window", "This week, all models", "This week, Claude Fable 5.2's own limit"], names)
check("Claude: shares become percentages", [w["used_pct"] for w in cl["windows"]] == [10.0, 50.0, 74.0], cl["windows"])
check("Claude: the reset time and when it was read", cl["windows"][2]["resets_at"] == 1797814800 and cl["as_of"] == 1797725983)
check("Claude: extra usage that's turned off says so", cl["extra_usage"] == "off", cl["extra_usage"])
check("Claude: the usage scope's id isn't passed on", "a1b2c3d4e5f6" not in json.dumps(cl))
usage.note_claude(dict(INFO, status="rejected", usageScopes={"claimed": dict(INFO["usageScopes"]["claimed"], at_limit=True)}),
                  model="claude-opus-5-5")
cl = usage.claude()
check("Claude: a limit reached shows, on the run model's own limit too",
      cl["limit_reached"] and cl["windows"][-1]["status"] == "rejected" and "Claude Opus 5.5" in cl["windows"][-1]["name"])
usage.note_claude({"status": "allowed", "rateLimitType": "five_hour", "resetsAt": 5})
check("Claude: an older report with no windows still names its limit",
      [w["name"] for w in usage.claude()["windows"]] == ["5-hour window"])
usage.note_claude({"unifiedWindows": {"seven_day": {"utilization": 30, "resetsAt": 1}}})
check("Claude: a figure over 1 is taken as a percentage already", usage.claude()["windows"][0]["used_pct"] == 30.0)
usage.note_claude("not a report")
check("Claude: something that isn't a report is ignored", usage.claude()["windows"][0]["used_pct"] == 30.0)
check("Claude: model names read well", usage.model_name("claude-mythos-5-2") == "Claude Mythos 5.2")

# ---------- Google: Antigravity's usage JSON, in the shapes it may take ----------
g = usage.quota_windows({"models": [{"displayName": "Gemini 3.5 Pro", "quotaInfo": {"remainingFraction": 0.25,
                                                                                  "resetTime": "2026-12-21T00:00:00Z"}},
                                    {"modelName": "Gemini 3.5 Flash", "usedPercent": 10}]})
check("Google: remaining fractions and used percentages, under each model's name",
      [(w["name"], w["used_pct"]) for w in g] == [("Gemini 3.5 Pro", 75.0), ("Gemini 3.5 Flash", 10.0)], g)
check("Google: each model's quota is that model's, also when its figures sit one level down",
      [w.get("model") for w in g] == ["Gemini 3.5 Pro", "Gemini 3.5 Flash"], g)
check("Google: an ISO reset time becomes a timestamp",
      g[0]["resets_at"] == dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc).timestamp(), g[0])
g = usage.quota_windows({"quota": {"daily_requests": {"limit": 1000, "remaining": 900, "reset_at": 1797800000000}}})
check("Google: a limit and what's left, named by its key, with a reset in milliseconds",
      g == [{"name": "daily_requests", "used_pct": 10.0, "resets_at": 1797800000.0}], g)
check("Google: a quota that names its model is that model's",
      [w.get("model") for w in usage.quota_windows({"models": [{"displayName": "Gemini 3.5 Pro", "usedPercent": 5}]})] == ["Gemini 3.5 Pro"])
check("Google: a share used can't go past 100", usage.quota_windows([{"name": "x", "usedPercent": 140}])[0]["used_pct"] == 100.0)
check("Google: JSON with no quota in it gives nothing", usage.quota_windows({"version": "1.6.1", "ok": True}) == [])

# ---------- tokens the pipeline's runs used, from the ledger ----------
now = dt.datetime(2026, 12, 20, 12, 0).timestamp()
iso = lambda d: dt.datetime.fromtimestamp(now - d * 86400, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
ledger = TMP / "ledger.jsonl"
ledger.write_text("\n".join(json.dumps(x) for x in [
    {"run_id": "a", "engine": "claude", "at": iso(0.01), "tokens": {"total": 1000}},
    {"run_id": "b", "engine": "claude", "at": iso(3), "tokens": {"total": 2000}},
    {"run_id": "c", "engine": "claude", "at": iso(30), "tokens": {"total": None}},
    {"event": "figures", "run_id": "c", "tokens": {"total": 4000}},
    {"run_id": "d", "engine": "chatgpt", "at": iso(0.01), "tokens": {"total": 99}},
    {"event": "figures", "run_id": "a", "tokens": {"total": 1500}},
    "not json"]) + "\n{broken\n")
t = usage.tokens_used("claude", now=now, ledger=ledger)
check("tokens: today, the last 7 days and all time, for this plan only",
      t == {"today": {"runs": 1, "tokens": 1500}, "week": {"runs": 2, "tokens": 3500}, "all": {"runs": 3, "tokens": 7500}}, t)
check("tokens: a missing ledger is all zeros",
      usage.tokens_used("claude", ledger=TMP / "none.jsonl")["all"] == {"runs": 0, "tokens": 0})

# ---------- the view, the cache and what reaches the page ----------
calls = []
usage.chatgpt = lambda account="chatgpt": calls.append(1) or {"windows": [], "as_of": 1}
usage.google = lambda account="google": (_ for _ in ()).throw(RuntimeError("refresh_token=abc123 was rejected"))
usage.huggingface = lambda: {"account": "someone", "plan": "Free"}
v = usage.view({"chatgpt": True, "claude": False, "google": True}, hf_set=True)
check("view: only accounts in use are read", set(v) == {"chatgpt", "google", "huggingface"}, set(v))
check("view: each plan carries the tokens its runs used", "tokens_used" in v["chatgpt"] and "tokens_used" not in v["huggingface"])
check("view: an error that looks secret isn't shown", v["google"]["error"] == "couldn't read it", v["google"])
usage.view({"chatgpt": True}, hf_set=False)
check("view: a reading is reused for five minutes", len(calls) == 1, calls)
usage.view({"chatgpt": True}, hf_set=False, fresh=True)
check("view: Refresh reads it again", len(calls) == 2, calls)
usage.forget("chatgpt")
usage.view({"chatgpt": True}, hf_set=False)
check("view: after a sign-out it's read again", len(calls) == 3, calls)
usage.google = lambda account="google": (_ for _ in ()).throw(OSError("Antigravity isn't on this Mac"))
check("view: a plain error is shown as it is",
      usage.view({"google": True}, hf_set=False, fresh=True)["google"]["error"] == "Antigravity isn't on this Mac")

# ---------- the floor: a plan's models aren't used once too little is left ----------
NOW = 1797800000
reading = lambda windows: (lambda engine: {"windows": windows})
W = lambda name, used, reset=NOW + 3600, **kw: dict({"name": name, "used_pct": used, "resets_at": reset}, **kw)
check("floor: 10% by default for each plan", all(usage.floor_for(p) == 10 for p in ("chatgpt", "claude", "google")))
check("floor: a plan with more left than its floor is used",
      usage.below_floor("claude", "claude-fable-5-2", now=NOW, read=reading([W("This week", 50), W("Fable", 74, model="claude-fable-5-2")])) is None)
low = usage.below_floor("claude", "claude-fable-5-2", now=NOW, read=reading([W("This week", 95, NOW + 100), W("5-hour", 92, NOW + 900)]))
check("floor: under it in two windows, the jobs wait for the one that resets last",
      low == {"window": "5-hour", "left_pct": 8.0, "floor": 10.0, "resets_at": NOW + 900, "model_only": False}, low)
check("floor: exactly at the floor is still allowed",
      usage.below_floor("chatgpt", "gpt-6.3-astra", now=NOW, read=reading([W("This week", 90)])) is None)
own = [W("This week, all models", 50), W("This week, Claude Fable 5.2's own limit", 95, model="claude-fable-5-2")]
check("floor: a model's own limit holds only that model",
      usage.below_floor("claude", "claude-mythos-5-2", now=NOW, read=reading(own)) is None
      and usage.below_floor("claude", "claude-fable-5-2", now=NOW, read=reading(own))["model_only"] is True)
check("floor: ChatGPT's limit for a model matches it by name",
      usage.below_floor("chatgpt", "gpt-6.3-astra", now=NOW, read=reading([W("GPT-6.3 Astra: This week", 99, model="GPT-6.3 Astra")])) is not None
      and usage.below_floor("chatgpt", "gpt-6.2-astra", now=NOW, read=reading([W("GPT-6.3 Astra: This week", 99, model="GPT-6.3 Astra")])) is None)
check("floor: a window that has reset since it was read doesn't count",
      usage.below_floor("claude", "x", now=NOW, read=reading([W("This week", 99, NOW - 5)])) is None)
check("floor: a limit reached counts as nothing left",
      usage.below_floor("claude", "x", now=NOW, read=reading([W("This week", None, status="rejected")]))["left_pct"] == 0.0)
check("floor: with no reset time given, it looks again in an hour",
      usage.below_floor("google", "x", now=NOW, read=reading([W("Quota", 99, None)]))["resets_at"] == NOW + 3600)
check("floor: 0 uses all of it", usage.below_floor("claude", "x", floor=0, now=NOW, read=reading([W("This week", 99)])) is None)
check("floor: a reading that failed lets the run go ahead",
      usage.below_floor("chatgpt", "x", now=NOW, read=lambda e: {"error": "Codex didn't answer in time"}) is None)
cw = usage.chatgpt_from(CODEX)["windows"]
check("floor: ChatGPT's own windows apply to every model; another limit to the model it names",
      "model" not in cw[0] and cw[2]["model"] == "GPT-6.3 Astra", cw)

# the worker holds the plan's jobs (or only the model's)
from mwp import config, dashboard, frontier, queue, worker  # noqa: E402
config.ensure_dirs()
pf = TMP / "p.md"
pf.write_text("---\nid: p\ncategory: games\ntitle: P\n---\nMake a page.\n")
pf2 = TMP / "p2.md"
pf2.write_text("---\nid: p2\ncategory: games\ntitle: P2\n---\nMake another page.\n")
a, _ = queue.add("claude-fable-5-2", str(pf), "high", engine="claude")
b, _ = queue.add("claude-fable-5-2", str(pf2), "high", engine="claude")
c, _ = queue.add("claude-mythos-5-2", str(pf), "high", engine="claude")
g, _ = queue.add("gpt-6.3-astra", str(pf), "high", engine="chatgpt")
lines = []
real, real_signed = usage.below_floor, frontier.has_sign_in
frontier.has_sign_in = lambda account: True   # the stand-in plans are signed in
usage.below_floor = lambda engine, model, **k: ({"window": "This week, Claude Fable 5.2's own limit", "left_pct": 6.0, "floor": 10.0,
                                            "resets_at": time.time() + 7200, "model_only": True}
                                           if engine == "claude" and model == "claude-fable-5-2" else None)
check("worker: a job under its floor doesn't start", worker.below_plan_floor(queue.get(a), lines.append) is True)
ja, jb, jc = queue.get(a), queue.get(b), queue.get(c)
check("...it waits until the window resets, and says why", ja["status"] == "waiting" and ja["not_before"] > time.time() + 7000
      and "6% left" in ja["detail"] and "10% kept back in Settings" in ja["detail"], ja["detail"])
check("...the same model's other jobs wait too; another model's don't", jb["not_before"] == ja["not_before"] and not jc["not_before"],
      (jb["not_before"], jc["not_before"]))
check("...a job already held is skipped without a second look", worker.below_plan_floor(queue.get(b), lines.append) is True
      and len(lines) == 1, lines)
check("...jobs over their floor, and local models, start", worker.below_plan_floor(queue.get(c), lines.append) is False
      and worker.below_plan_floor(queue.get(g), lines.append) is False
      and worker.below_plan_floor(dict(queue.get(g), engine="ollama"), lines.append) is False)
usage.below_floor = lambda engine, model, **k: {"window": "This week", "left_pct": 3.0, "floor": 10.0,
                                           "resets_at": time.time() + 9000, "model_only": False}
worker.below_plan_floor(queue.get(c), lines.append)
check("...a plan-wide window holds all of that plan's jobs, not another plan's",
      queue.get(c)["not_before"] > time.time() + 8000 and not queue.get(g)["not_before"])
usage.below_floor = lambda engine, model, **k: (_ for _ in ()).throw(RuntimeError("no reading"))
check("...a reading that breaks lets the job run", worker.below_plan_floor(queue.get(g), lines.append) is False)
usage.below_floor, frontier.has_sign_in = real, real_signed

# the setting
ok, out = dashboard.save_settings({"usage_floor_claude": 25})
check("setting: a whole percentage is saved", ok and config.settings()["usage_floor_claude"] == 25 and usage.floor_for("claude") == 25.0)
check("setting: 0 is allowed", dashboard.save_settings({"usage_floor_chatgpt": 0})[0] and usage.floor_for("chatgpt") == 0)
for bad in (95, -1, 12.5, "ten", None):
    ok, why = dashboard.save_settings({"usage_floor_google": bad})
    if ok:
        break
check("setting: over 90, under 0, a fraction or not a number is refused", not ok and "percentage" in why, why)
check("setting: Settings shows each plan's floor with its usage",
      usage.view({"claude": True}, hf_set=False)["claude"]["floor"] == 25.0)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
