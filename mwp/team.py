"""A team of agents in one run (asked for 22 December 2026).

Every other round is one agent. In a round whose conditions allow helpers (rounds.py), the model leads: it starts
helper agents through its own harness, gives each a part of the work, and puts the result together. Codex has its
spawn_agent tools and Claude Code its Agent tool. Both get the same terms: this many helpers working at once, all in the
run's one workspace and sandbox, each the run's own model at the run's own effort.

What makes it a fair measurement is counting every agent. Neither harness's usual total does: Codex's turn.completed
and Claude Code's result usage are the lead's alone. So:
- Codex keeps a session file per agent (a team's thread isn't ephemeral), with one record for every reply from OpenAI. Each
  reply is counted once, by its id. Codex's own total leaves out the replies it used to shorten a long conversation
  (compaction), which cost tokens all the same, so they're counted here. The lead's other replies must add up to Codex's
  own total for the lead. (Checked on 46 compacted sessions on this Mac, 22 December 2026: exact in every one.)
- Claude Code's result has modelUsage, which covers every agent, with the cost. Its stream says who was started.

A run's record keeps the team: how many helpers, how many at once, how deep, and the models and efforts they used. A
helper on any other model would make it another model's work, so a run with one doesn't pass its checks.
"""
import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path

DEPTH = 2   # helpers can start helpers of their own, and those start no more


def note(helpers):
    """What a team run is told, word for word the same for every model."""
    return (f"You lead a team in this run: start helper agents with your agent tool, and give each one a part of the work. "
            f"Up to {helpers} can work at the same time, and you can start more as others finish. A helper can start helpers "
            f"of its own, but those must not start any. Every agent works in this same workspace, on your own model and "
            f"effort, and all their tokens count as yours. Wait for every helper before you finish, and stop every server "
            f"and browser you started.")


# ---------- Codex: its settings, and every agent's own records ----------

CODEX_TOOLS = ["spawn_agent", "send_message", "followup_task", "wait_agent", "interrupt_agent", "list_agents"]


def codex_agents(helpers, model_id, effort):
    """The [agents] settings for a Codex run: off, or a team whose helpers are the run's own model and effort."""
    if not helpers:
        return "enabled = false"
    return (f"enabled = true\nmax_concurrent_threads_per_session = {helpers}\n"
            f'default_subagent_model = "{model_id}"\ndefault_subagent_reasoning_effort = "{effort}"')


def codex_features(helpers):
    """Codex's agent tools for a team run. Hiding the overrides takes the model and effort settings off its
    spawn_agent tool, so a helper can only be the run's own model (seen in the request Codex 0.179.0 sends)."""
    return ("\n\n[features.multi_agent_v2]\nenabled = true\nexpose_spawn_agent_model_overrides = false" if helpers else "")


COUNTED = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens", "reasoning_output_tokens")
_WANTED = (b'"token_usage_record"', b'"session_meta"', b'"turn_context"', b'"task_started"', b'"task_complete"',
           b'"turn_aborted"', b'"compacted"')


def _when(text):
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class CodexTeam:
    """Every agent of a Codex run, read from the session files as Codex writes them. read() takes in what's new, so it
    can be asked every couple of seconds while the run builds (live(), in the shape live.py expects)."""

    def __init__(self, run_dir, gate=None):
        self.folder = Path(run_dir) / "codex-home" / "sessions"
        self.gate = gate
        self._lock = threading.Lock()
        self._read = {}      # file -> [bytes taken in, the start of a line that isn't finished yet, its agent's id]
        self.replies = {}    # response id -> {"agent", "model", "usage", "t"}
        self.compactions = set()   # the ids of replies that shortened an agent's conversation
        self.agents = {}     # thread id -> {"path", "depth", "efforts", "models", "working", "first", "last"}
        self.problems = []

    @property
    def last_activity(self):
        return self.gate.last_activity if self.gate else 0

    def read(self):
        with self._lock:
            files = sorted(self.folder.rglob("*.jsonl")) if self.folder.is_dir() else []
            for f in files:
                at = self._read.setdefault(f, [0, b"", None])
                try:
                    with open(f, "rb") as fh:
                        fh.seek(at[0])
                        new = fh.read()
                except OSError:
                    continue
                at[0] += len(new)
                lines = (at[1] + new).split(b"\n")
                at[1] = lines.pop()
                for line in lines:
                    if any(w in line[:400] for w in _WANTED):
                        try:
                            self._take(at, json.loads(line))
                        except ValueError:
                            self.problems.append(f"{f.name}: a line that isn't JSON")
        return self

    def _take(self, at, row):
        kind, p, t = row.get("type"), row.get("payload") or {}, _when(row.get("timestamp"))
        if kind == "session_meta":
            if at[2] is not None:
                return   # a helper that starts with its parent's conversation also carries the parent's own first line
            at[2] = p.get("id")
            spawn = (((p.get("source") or {}).get("subagent") or {}).get("thread_spawn") or {}
                     if isinstance(p.get("source"), dict) else {})
            self.agents.setdefault(at[2], {"path": spawn.get("agent_path") or "/root", "depth": spawn.get("depth") or 0,
                                           "efforts": set(), "models": set(), "working": True, "first": t, "last": t})
            return
        agent = self.agents.get(at[2])
        if agent is None:
            return
        if kind == "token_usage_record":
            rid, usage = p.get("response_id"), p.get("usage") or {}
            if not rid or usage.get("input_tokens") is None or usage.get("output_tokens") is None:
                self.problems.append("a reply with no id or no token count")
                return
            who = p.get("thread_id") or at[2]
            if rid not in self.replies:
                self.replies[rid] = {"agent": who, "model": p.get("model"), "usage": usage, "t": t}
            mine = self.agents.get(who, agent)
            if p.get("model"):
                mine["models"].add(p["model"])
            mine["last"] = max(mine["last"] or 0, t or 0) or None
        elif kind == "turn_context":
            if p.get("effort"):
                agent["efforts"].add(p["effort"])
        elif kind == "compacted":
            if p.get("compaction_response_id"):
                self.compactions.add(p["compaction_response_id"])
        elif kind == "event_msg" and p.get("type") in ("task_started", "task_complete", "turn_aborted"):
            agent["working"] = p["type"] == "task_started"
            agent["last"] = max(agent["last"] or 0, t or 0) or None

    def total(self, only=None, compactions=True):
        """Every agent's tokens added up (or one agent's), each reply once; compactions=False leaves those out."""
        with self._lock:
            rows = [r["usage"] for i, r in self.replies.items()
                    if (only is None or r["agent"] == only) and (compactions or i not in self.compactions)]
        return {k: sum(int(u.get(k) or 0) for u in rows) for k in COUNTED}

    def lead(self):
        return next((i for i, a in self.agents.items() if not a["depth"]), None)

    def live(self):
        self.read()
        t = self.total()
        helpers = [a for a in self.agents.values() if a["depth"]]
        inp, out = t["input_tokens"], t["output_tokens"]
        return {"input": inp, "output": out, "total": inp + out, "cached_input": t["cached_input_tokens"],
                "speed_now": None, "speed_lowest": None, "speed_highest": None, "streaming": False,
                "requests": len(self.replies),
                "agents": {"started": len(helpers), "working": sum(1 for a in helpers if a["working"])}}

    def record(self, helpers):
        """The team, for the run's record."""
        self.read()
        rows = []
        for i, a in self.agents.items():
            t = self.total(only=i)
            rows.append({"name": a["path"], "depth": a["depth"], "models": sorted(a["models"]),
                         "efforts": sorted(a["efforts"]), "input_tokens": t["input_tokens"],
                         "cached_input_tokens": t["cached_input_tokens"], "output_tokens": t["output_tokens"],
                         "started_at": a["first"], "last_seen_at": a["last"]})
        rows.sort(key=lambda r: (r["depth"] > 0, r["started_at"] or 0))
        team = [r for r in rows if r["depth"]]
        return {"helpers_allowed": helpers, "helpers_started": len(team),
                "most_at_once": most_at_once([(r["started_at"], r["last_seen_at"]) for r in team]),
                "deepest": max([r["depth"] for r in team], default=0),
                "models": sorted({r["model"] for r in self.replies.values() if r["model"]}),
                "efforts": sorted({e for r in rows for e in r["efforts"]}),
                "counted_from": "every agent's own Codex session file, each reply once",
                "compactions": len(self.compactions & set(self.replies)),
                "problems": self.problems[:10], "agents": rows}


def most_at_once(spans):
    """The most of these (start, end) spans that overlap at any moment."""
    points = sorted([(a, 1) for a, b in spans if a and b] + [(b, -1) for a, b in spans if a and b],
                    key=lambda p: (p[0], p[1]))
    now = most = 0
    for _, d in points:
        now += d
        most = max(most, now)
    return most


def codex_tokens(team, reported):
    """(tokens, cross check) for a Codex team run. reported: Codex's turn.completed usage, which is the lead's alone,
    without its compactions, so the lead's other records must add up to it; the run's tokens are every agent's, all of
    them."""
    team.read()
    t = team.total()
    tokens = {"input": t["input_tokens"], "cached_input": t["cached_input_tokens"],
              "cache_write": t["cache_write_input_tokens"], "output": t["output_tokens"],
              "reasoning_output": t["reasoning_output_tokens"],
              "source": "every agent's own records from Codex, each reply counted once (the models ran on OpenAI's servers)"}
    tokens["total"] = tokens["input"] + tokens["output"]
    if not team.replies:
        return dict(tokens, input=None, cached_input=None, output=None, reasoning_output=None, total=None), None
    if not reported:
        return tokens, None   # stopped before Codex gave the lead's total: nothing to compare
    lead = team.total(only=team.lead(), compactions=False)
    same = all(lead[k] == int(reported.get(k) or 0) for k in ("input_tokens", "cached_input_tokens", "output_tokens"))
    return tokens, {"lead_reported": {k: reported.get(k) for k in COUNTED}, "lead_records": lead, "matches": same,
                    "note": "Codex reports the lead's own total, without the replies that shortened its conversation; "
                            "the run's tokens are every agent's records, those included"}


# ---------- Claude Code: its settings, and what its stream says about the team ----------

CLAUDE_TOOLS = "Agent,SendMessage,TaskStop"


def claude_args(helpers):
    """--forward-subagent-text: the helpers' replies come through the stream too, so their tokens show as they work."""
    return ["--forward-subagent-text"] if helpers else []


def claude_env(helpers, model_id, effort):
    """Settings that keep a Claude team on the run's terms: this many at once, two levels, and every agent (and Claude
    Code's own small background jobs) on the run's own model and effort."""
    if not helpers:
        return {}
    return {"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": str(helpers), "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH": str(DEPTH),
            "CLAUDE_CODE_SUBAGENT_MODEL": model_id, "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1",
            "CLAUDE_CODE_SUBAGENT_EFFORT": effort, "ANTHROPIC_DEFAULT_HAIKU_MODEL": model_id,
            "CLAUDE_CODE_DISABLE_AGENT_PROGRESS_SUMMARIES": "1",
            "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}   # a helper still working is waited for, however long it takes


class ClaudeTeam:
    """The helpers Claude Code started, from its stream's task events. counter.event() passes them on."""

    def __init__(self):
        self.agents = {}   # task id -> {"what", "depth", "first", "last", "status", "tokens"}

    def event(self, ev, t):
        kind = ev.get("subtype")
        if kind == "task_started" and ev.get("task_type") == "local_agent":
            self.agents[ev.get("task_id")] = {"what": str(ev.get("description") or "")[:120],
                                              "depth": ev.get("spawn_depth") or 1, "first": t, "last": t,
                                              "status": "working", "tokens": None}
        a = self.agents.get(ev.get("task_id"))
        if not a:
            return
        if kind in ("task_progress", "task_notification"):
            a["tokens"] = (ev.get("usage") or {}).get("total_tokens") or a["tokens"]
            a["last"] = t
        done = ev.get("status") if kind == "task_notification" else (ev.get("patch") or {}).get("status")
        if done and done not in ("running", "pending"):
            a["status"], a["last"] = done, t

    def live(self):
        rows = list(self.agents.values())
        return {"started": len(rows), "working": sum(1 for a in rows if a["status"] == "working")}

    def record(self, helpers, result_event, effort):
        by_model = (result_event or {}).get("modelUsage") or {}
        rows = sorted(self.agents.values(), key=lambda a: a["first"])
        return {"helpers_allowed": helpers, "helpers_started": len(rows),
                "most_at_once": most_at_once([(a["first"], a["last"]) for a in rows]),
                "deepest": max([a["depth"] for a in rows], default=0),
                "models": sorted(by_model), "efforts": [effort],
                "counted_from": "Claude Code's own totals for every agent (modelUsage)", "problems": [],
                "agents": [{"name": a["what"], "depth": a["depth"], "status": a["status"], "context_tokens": a["tokens"],
                            "started_at": a["first"], "last_seen_at": a["last"]} for a in rows]}


def claude_usage(result_event):
    """Claude Code's usage for every agent together, in the shape its result's own usage has. Its result's usage is the
    lead's last turn only; modelUsage covers the lead and every helper, over all their turns."""
    by_model = (result_event or {}).get("modelUsage") or {}
    rows = [m for m in by_model.values() if isinstance(m, dict)]
    if not rows or any(m.get("inputTokens") is None or m.get("outputTokens") is None for m in rows):
        return {}
    return {"input_tokens": sum(m["inputTokens"] for m in rows), "output_tokens": sum(m["outputTokens"] for m in rows),
            "cache_read_input_tokens": sum(m.get("cacheReadInputTokens") or 0 for m in rows),
            "cache_creation_input_tokens": sum(m.get("cacheCreationInputTokens") or 0 for m in rows)}


# ---------- the record ----------

def _plain(model_id):
    """claude-sonnet-5-6[1m] or claude-sonnet-5-6-20261210 is still claude-sonnet-5-6."""
    return re.sub(r"-20\d{6}$", "", re.sub(r"\[[^\]]*\]$", "", str(model_id or "")))


def other_models(team, model_id):
    """Models in the team's record besides the run's own."""
    return sorted(m for m in (team or {}).get("models") or [] if _plain(m) != _plain(model_id))


def problems(record):
    """What's wrong with a finished team run's record: its team must be counted, and be the run's own model."""
    team, model_id = record.get("team"), (record.get("model") or {}).get("id")
    if not team or record.get("status") != "complete":
        return []
    out = [f"the team's tokens couldn't all be counted: {p}" for p in (team.get("problems") or [])[:3]]
    if not team.get("models"):
        out.append("the team's record names no model")
    others = other_models(team, model_id)
    if others:
        out.append(f"another model did part of the work: {', '.join(others)}")
    x = record.get("token_cross_check") or {}
    if x.get("matches") is False:
        out.append("the lead agent's own records don't add up to the total Codex reported for it")
    return out


def sentence(team, model_name, effort_label):
    """The team, for the result card's notes."""
    n = team.get("helpers_started") or 0
    if not n:
        return f"A team round (up to {team.get('helpers_allowed')} helpers at once): the model chose to work alone."
    most = team.get("most_at_once") or 0
    return (f"Built by a team of {n + 1} agents: a lead and {n} helper{'' if n == 1 else 's'}, all {model_name} at "
            f"{effort_label} effort" + (f", up to {most} helpers working at once" if most > 1 else "")
            + ". Time, tokens and cost cover the whole team.")
