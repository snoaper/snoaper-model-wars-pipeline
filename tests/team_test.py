"""Checks a round that asks for a team of agents (rounds.py, team.py): its conditions come from the site's catalog
into the prompt file, and one this version doesn't know is refused; the harness gets its agent tools back, with the
run's own model and effort for every helper; every agent's tokens are counted, once each; the record and the card say
what the team was; a team that can't be counted, or with another model in it, doesn't pass its checks; the model is
told when the run ends, and a server it leaves behind doesn't cost it the run. Any other round runs as before.
Stand-in programs play Claude Code and Codex, inside the real sandbox. Run: python3 tests/team_test.py"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import frontier_standins as standins

TMP = standins.prepare("team")
from mwp import config, discover, live, listing, package, prompts, queue, rounds, run, sandbox, team  # noqa: E402
standins.patch()

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail != "" else ""))


# ---------- a round's own conditions ----------
FULL = {"helpers": 6, "minutes": 120, "together": 2, "browser": True, "queue": "by hand"}
check("a round's conditions become frontmatter", rounds.frontmatter(FULL) ==
      "run_helpers: 6\nrun_minutes: 120\nrun_together: 2\nrun_browser: true\nrun_queue: by hand\n", rounds.frontmatter(FULL))
check("...and a round without any adds nothing", rounds.frontmatter(None) == "" and rounds.frontmatter({}) == "")
meta, _ = run.parse_prompt("---\nid: x\n" + rounds.frontmatter(FULL) + "---\nTask")
check("...and are read back from it", rounds.of(meta) ==
      {"helpers": 6, "minutes": 120, "together": 2, "browser": True, "by_hand": True}, rounds.of(meta))
check("...a prompt without them has one agent, the standard limit and the Mac to itself", rounds.of({}) ==
      {"helpers": 0, "minutes": None, "together": 1, "browser": False, "by_hand": False})
for bad in ({"helpers": 9}, {"helpers": 0}, {"helpers": True}, {"helpers": "6"}, {"minutes": 5}, {"minutes": 181},
            {"together": 3}, {"browser": "yes"}, {"queue": "first"}, {"internet": True}, [], "team"):
    try:
        rounds.read(bad)
        check(f"a condition that can't be met is refused: {bad}", False)
    except ValueError as e:
        check(f"a condition that can't be met is refused: {bad}", bool(str(e)))

prompts.SITE_DIR = TMP / "site"
prompts.INPUTS_DIR = TMP / "site" / "inputs"
discover.SITE_PROMPTS = TMP / "site"
catalog = TMP / "catalog.json"


def sync(*rnds):
    catalog.write_text(json.dumps({"rounds": list(rnds)}))
    return prompts.sync(url=catalog.as_uri(), log=lambda m: None)


plain = {"id": "plain-round", "title": "Plain", "section": "games", "prompt": "Make a page."}
big = {"id": "team-round", "title": "Team", "section": "games", "prompt": "TEAM Make a world.", "run": FULL}
got = sync(plain, big)
text = (TMP / "site" / "team-round.md").read_text()
check("the sync writes a round's conditions into its prompt file", sorted(got["added"]) == ["plain-round", "team-round"]
      and "run_helpers: 6\n" in text and rounds.of_text(text)["together"] == 2, got)
check("...and leaves other rounds' files as they were", "run_" not in (TMP / "site" / "plain-round.md").read_text())
got = sync(plain, dict(big, run=dict(FULL, minutes=90)))
check("...a changed condition counts as a changed prompt", got["changed"] == ["team-round"], got)
before = (TMP / "site" / "team-round.md").read_text()
got = sync(plain, dict(big, run=dict(FULL, robots=3)))
check("...and a condition this version doesn't know leaves the round as it was, and says so",
      any("robots" in f for f in got["failed"]) and (TMP / "site" / "team-round.md").read_text() == before, got)
sync(plain, big)

jid, why = queue.add("qwen4:35b", TMP / "site" / "team-round.md", "high", engine="ollama")
check("a local model can't be queued for a team round", jid is None and "frontier" in why, why)
jid, why = queue.add("gpt-test-1", TMP / "site" / "team-round.md", "max", engine="chatgpt")
check("...a frontier one can", bool(jid), why)
discover.first_looks, discover._json = (lambda c: set()), (lambda u: {})
ids = discover.queue_rounds({"key": "claude:claude-test-1", "model_id": "claude-test-1", "engine": "claude", "effort": "high",
                             "released": "2026-12-20", "rank": 1})
check("discovery leaves out a round that's queued by hand",
      [queue.get(i)["prompt_id"] for i in ids] == ["site-plain-round"], [queue.get(i)["prompt_id"] for i in ids])

# ---------- the instructions ----------
at = time.mktime((2026, 12, 22, 20, 0, 0, 0, 0, -1))
note = run.clock_note(120, at)
check("the model is told when the run ends, a minute early, and when to finish", "2 hours" in note and "21:59" in note
      and "21:49" in note, note)
base = run.compose_prompt("Task", "/w")
check("the instructions of a round without conditions are word for word what they were",
      run.run_notes(rounds.of({}), 180) == [] and base == run.compose_prompt("Task", "/w", notes=()), base[-300:])
extra = run.compose_prompt("Task", "/w", notes=[team.note(6), note])
check("...and a team's come before the delivery rules", extra.index("Up to 6 can work") < extra.index(note)
      < extra.index(run.DELIVERY))
check("the shortest limit counts", (run.run_limit_min(0, 120), run.run_limit_min(60, 120), run.run_limit_min(0, None),
                                    run.run_limit_min(500, 170)) == (120, 60, config.RUN_TIME_LIMIT_MIN, 170))


# ---------- runs ----------
def prompt(name, words, **conditions):
    time.sleep(1.1)   # a run's id carries the second it started
    p = TMP / f"{name}.md"
    p.write_text(f"---\nid: {name}\ncategory: games\ntitle: {name}\n{rounds.frontmatter(conditions)}---\n{words}\n")
    return str(p)


def go(engine, name, words, effort="max", stop=5, **conditions):
    """One run. stop: the job's own limit, in minutes; conditions: its round's."""
    model = "claude-test-1" if engine == "claude" else "gpt-test-1"
    rec, bundle = run.run_job(model, prompt(name, words, **conditions), effort, engine=engine, timeout_min=stop,
                              log=lambda m: None)
    try:
        said = json.loads((bundle / "final-message.txt").read_text())
    except ValueError:
        said = {}
    return rec, bundle, said


rec, bundle, said = go("chatgpt", "codex-team", "TEAM Make a world.", helpers=6, minutes=120)
check("a ChatGPT team run completes and passes its checks", rec["status"] == "complete" and rec["validation"]["passed"],
      (rec["status"], rec.get("status_detail"), rec["validation"]))
check("...Codex had its agent tools, six helpers at once, with no way to choose another model",
      said.get("v2") == "enabled = true\nexpose_spawn_agent_model_overrides = false" and "enabled = true" in said["agents"]
      and "max_concurrent_threads_per_session = 6" in said["agents"]
      and 'default_subagent_model = "gpt-test-1"' in said["agents"]
      and 'default_subagent_reasoning_effort = "max"' in said["agents"], said)
check("...and kept its session files, which the tokens are counted from", said.get("ephemeral") is False)
want = {"input": 1000 + 1500 + 2000 + 2500 + 3000 + 400, "output": 100 + 150 + 200 + 100 + 300 + 40}
check("...every agent's tokens are counted once each, forked history or not",
      (rec["tokens"]["input"], rec["tokens"]["output"]) == (want["input"], want["output"])
      and rec["tokens"]["total"] == sum(want.values()) and rec["tokens"]["cached_input"] == 1000 + 1500 + 2000 + 2500, rec["tokens"])
check("...the lead's records agree with Codex's own total", rec["token_cross_check"]["matches"] is True, rec["token_cross_check"])
usd = ((want["input"] - 7000) * 2 + 7000 * 0.1 + want["output"] * 10) / 1e6
check("...the cost covers the team", abs(rec["cost"]["api_equivalent_usd"] - round(usd, 4)) < 1e-9, rec["cost"])
tm = rec["team"]
check("...the record says who was in it", (tm["helpers_started"], tm["most_at_once"], tm["deepest"], tm["models"], tm["efforts"])
      == (3, 3, 2, ["gpt-test-1"], ["max"]) and [a["name"] for a in tm["agents"]]
      == ["/root", "/root/world", "/root/hero", "/root/hero/gait"], tm)
check("...and its conditions", rec["round_conditions"]["helpers"] == 6 and rec["timing"]["time_limit_seconds"] == 300)
check("...its session files went with its sandbox", rec["purge"]["done"] and not list((TMP / "runs").glob("*/codex-home")))
sent = (bundle / "prompt.txt").read_text()
check("...it was told about its team and its time", team.note(6) in sent and "stopped at" in sent)
lv = live.read()
check("...the live record counted the team as it worked", (lv.get("agents") or {}).get("allowed") == 6
      and lv["agents"]["started"] == 3 and lv["limit_minutes"] == 5, lv.get("agents"))
card = listing.card(rec, {"section": "games"}, "A world", "https://example.com/x/")
check("...the card says so, at Max", card["effort"] == "Max" and "team of 4 agents: a lead and 3 helpers, all GPT Test 1 at Max"
      in card["notes"] and "up to 3 helpers working at once" in card["notes"], card)
led = [json.loads(x) for x in config.LEDGER.read_text().splitlines() if rec["run_id"] in x and '"agents"' in x]
check("...and the ledger keeps the number of agents", led and led[-1]["agents"] == 4, led)

rec, bundle, said = go("chatgpt", "codex-compact", "TEAM COMPACT Make a world.", helpers=6)
check("a reply that shortened the lead's conversation counts, though Codex's own total leaves it out",
      rec["validation"]["passed"] and rec["tokens"]["input"] == want["input"] + 9000 and rec["team"]["compactions"] == 1
      and rec["tokens"]["output"] == want["output"] + 900 and rec["token_cross_check"]["matches"], (rec["tokens"], rec["validation"]))
idle, config.IDLE_STOP_MIN = config.IDLE_STOP_MIN, 0.24   # a reminder after 3.6 quiet seconds
rec, bundle, said = go("chatgpt", "codex-quiet-lead", "TEAM QUIETLEAD Make a world.", helpers=6)
check("while only a helper is at work, the run isn't quiet", rec["status"] == "complete" and rec["timing"]["nudges"] == []
      and rec["timing"]["elapsed_seconds"] > 9, (rec["status"], rec["timing"]))
config.IDLE_STOP_MIN = idle
check("...and what the lead did with its helpers is in the events", '"sub_agent_activity"' in (bundle / "events.jsonl").read_text()
      and '"agentPath": "/root/world"' in (bundle / "events.jsonl").read_text())
config.EXIT_WAIT_S, wait = 1, config.EXIT_WAIT_S
rec, bundle, said = go("chatgpt", "codex-hangs", "TEAM HANGS Make a world.", helpers=6)
check("a Codex that doesn't close when its turn is over has still finished", rec["status"] == "complete"
      and rec["validation"]["passed"] and rec["timing"]["elapsed_seconds"] < 10, (rec["status"], rec["timing"], rec["validation"]))
config.EXIT_WAIT_S = wait
rec, bundle, said = go("chatgpt", "codex-alone", "Make a page.", helpers=6)
check("a model that starts no helpers has a team of one", rec["team"]["helpers_started"] == 0
      and rec["validation"]["passed"] is False, rec["validation"])   # the stand-in kept no records: nothing to count
rec, bundle, said = go("chatgpt", "codex-mismatch", "TEAM MISMATCH Make a world.", helpers=6)
check("a team whose lead's records don't add up is held", rec["status"] == "complete" and not rec["validation"]["passed"]
      and any("don't add up" in p for p in rec["validation"]["problems"]), rec["validation"])
rec, bundle, said = go("chatgpt", "codex-other", "TEAM OTHERMODEL Make a world.", helpers=6)
check("...and so is one with another model in it", any("another model" in p and "gpt-other-1" in p
                                                        for p in rec["validation"]["problems"]), rec["validation"])

rec, bundle, said = go("claude", "claude-team", "TEAM Make a world.", helpers=6)
check("a Claude team run completes and passes its checks", rec["status"] == "complete" and rec["validation"]["passed"],
      (rec["status"], rec.get("status_detail"), rec["validation"]))
env = said.get("env") or {}
check("...Claude Code had its Agent tool, on the run's own terms", "Agent" in said["tools"].split(",")
      and "--forward-subagent-text" in said["args"] and env.get("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS") == "6"
      and env.get("CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH") == "2" and env.get("CLAUDE_CODE_SUBAGENT_MODEL") == "claude-test-1"
      and env.get("CLAUDE_CODE_SUBAGENT_EFFORT") == "max", said)
check("...its tokens are every agent's, not the lead's last turn",
      (rec["tokens"]["input"], rec["tokens"]["output"], rec["tokens"]["cached_input"], rec["tokens"]["cache_write"])
      == (3340, 420, 1000, 2300), rec["tokens"])
tm = rec["team"]
check("...and the record says who was in it", (tm["helpers_started"], tm["most_at_once"], tm["deepest"], tm["models"])
      == (3, 3, 2, ["claude-test-1"]) and [a["status"] for a in tm["agents"]] == ["completed"] * 3, tm)
log = (bundle / "events.jsonl").read_text()
check("...its log keeps the size and fingerprint of a picture a helper looked at, not the picture",
      "iVBORw0KGgo" not in log and log.count("left out: 33,000 characters, sha256 ") == 2 and '"media_type": "image/png"' in log, len(log))
rec, bundle, said = go("claude", "claude-other", "TEAM OTHERMODEL Make a world.", helpers=6)
check("...one with another model in it is held", any("claude-other-1" in p for p in rec["validation"]["problems"]), rec["validation"])
rec, bundle, said = go("claude", "claude-cut", "TEAM CUT Make a world.", stop=0.1, helpers=6)
check("a team stopped at its limit is counted from every agent's replies so far", rec["status"] == "timeout"
      and rec["tokens"]["output"] == 100 + 50 + 60 + 10 and rec["tokens"]["input"] == 1010 + 505 + 605 + 105,
      (rec["status"], rec["tokens"]))

t0 = time.time()
rec, bundle, said = go("claude", "claude-linger", "LINGER SERVER Make a page.", stop=0.15, helpers=6)
check("a model that has answered isn't failed for a server it left running", rec["status"] == "complete"
      and rec["timing"]["elapsed_seconds"] < 5 and time.time() - t0 < 60, (rec["status"], rec["timing"]))
check("...and the server is stopped with the run", any("sleep 300" in x for x in rec.get("leftovers_stopped") or []),
      rec.get("leftovers_stopped"))
config.IDLE_STOP_MIN = 0.1   # a reminder every 1.5 quiet seconds, stopped after 6
rec, bundle, said = go("claude", "claude-keeps-server", "LINGER Make a page.", effort="high")
tm = rec["timing"]
check("...nor kept open by its own answers when it's reminded of it", rec["status"] == "complete" and rec["validation"]["passed"]
      and tm["elapsed_seconds"] < 3 and 2 <= len(tm["nudges"]) <= 4 and all(n["about"] for n in tm["nudges"])
      and "still running in the background" in tm["leftover_nudge_text"] and "nudge_text" not in tm, (rec["status"], tm))
rec, bundle, said = go("claude", "claude-stops-server", "LINGER STOPS Make a page.", effort="high")
check("...and if it stops it then, the run is over at once", rec["status"] == "complete" and len(rec["timing"]["nudges"]) == 1
      and "told: You have given your final answer" in (bundle / "final-message.txt").read_text(), (rec["status"], rec["timing"]))
config.IDLE_STOP_MIN = idle
other = subprocess.Popen(["/bin/sleep", "300"], cwd=str(TMP))
check("...but nothing outside the run is", sandbox.stop_leftovers(TMP / "runs" / "nothing-here") == [] and other.poll() is None)
other.kill()

# ---------- any other round ----------
rec, bundle, said = go("chatgpt", "codex-plain", "Make a page.", effort="high")
check("a round without conditions keeps Codex as it was", said.get("ephemeral") is True and said["agents"] == "enabled = false"
      and said["v2"].startswith("false") and rec["harness"]["command"] == "codex app-server --stdio (ephemeral thread)"
      and "team" not in rec and "round_conditions" not in rec and rec["token_cross_check"] is None, said)
rec, bundle, said = go("claude", "claude-plain", "Make a page.", effort="high")
check("...and Claude Code", "Agent" not in said["tools"].split(",") and said["env"] == {} and "--forward-subagent-text" not in said["args"]
      and "team" not in rec and rec["tokens"]["output"] == 200, said)

print(f"\n{passed} passed, {failed} failed  (test folder: {TMP})")
sys.exit(1 if failed else 0)
