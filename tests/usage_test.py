"""Checks the usage shown in Settings: ChatGPT's limits as Codex reports them, Claude's as Claude Code reports them in a
run, Google's quota from Antigravity's JSON in the shapes it may take, the tokens the pipeline's runs used, and that
nothing secret-looking reaches the page.  Run: python3 tests/usage_test.py"""
import datetime as dt
import json
import os
import sys
import tempfile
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
check("Google: an ISO reset time becomes a timestamp",
      g[0]["resets_at"] == dt.datetime(2026, 12, 21, tzinfo=dt.timezone.utc).timestamp(), g[0])
g = usage.quota_windows({"quota": {"daily_requests": {"limit": 1000, "remaining": 900, "reset_at": 1797800000000}}})
check("Google: a limit and what's left, named by its key, with a reset in milliseconds",
      g == [{"name": "daily_requests", "used_pct": 10.0, "resets_at": 1797800000.0}], g)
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
usage.chatgpt = lambda: calls.append(1) or {"windows": [], "as_of": 1}
usage.google = lambda: (_ for _ in ()).throw(RuntimeError("refresh_token=abc123 was rejected"))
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
usage.google = lambda: (_ for _ in ()).throw(OSError("Antigravity isn't on this Mac"))
check("view: a plain error is shown as it is",
      usage.view({"google": True}, hf_set=False, fresh=True)["google"]["error"] == "Antigravity isn't on this Mac")

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
