"""The harness for Claude models: Claude Code, run headless (claude -p) inside the run's sandbox, signed in with the
Claude sign-in from Settings, reaching only Anthropic's API through the run's gate (egress.py).

It gets the same tools a Codex run has: a shell, reading and editing files. No web search or fetch, other agents,
skills, MCP servers, hooks, plugins, memory or saved sessions. In a team round (team.py) it also gets the Agent tool. Its
tokens come from Claude Code's own report: each reply's usage while it runs, and the totals in its result when it
finishes.
"""
import hashlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path

from . import config, frontier, sandbox, team, usage
from .watchdog import Watchdog

TOOLS = "Bash,Read,Write,Edit,Glob,Grep"


class Counter:
    """Tokens and speed while Claude Code runs, read from its stream, in the shape live.py reads from the engine
    proxy. Each reply (message id) reports its usage; the latest report for a reply counts. In a team round the helpers'
    replies come through the same stream, each marked with the call that started its agent, and are counted too."""

    def __init__(self, activity=None, helpers=0):
        self._lock = threading.Lock()
        self.replies = {}      # message id -> usage
        self.speeds = []
        self._active = {}      # agent -> [message id, first delta time, last delta time, deltas]; None is the lead
        self.last_activity = 0.0
        self._activity = activity
        self.team = team.ClaudeTeam() if helpers else None
        self._answering = False   # the lead is in a turn: from its first event to its result

    def event(self, ev, t):
        with self._lock:
            kind = ev.get("type")
            who = ev.get("parent_tool_use_id")
            # A queued nudge can produce a user echo, connection traffic and CLI status events
            # even if the model never answers. Only model output and actual tool work count, a helper's too.
            progress = (
                kind == "assistant"
                or (kind == "stream_event" and (ev.get("event") or {}).get("type") == "content_block_delta")
                or (kind == "system" and ev.get("subtype") in ("task_started", "task_notification"))
                or (kind == "user" and any(isinstance(c, dict) and c.get("type") == "tool_result"
                                            for c in (ev.get("message") or {}).get("content") or []))
            )
            if progress:
                self.last_activity = t
            if kind == "result":
                self._answering = False
            elif kind in ("assistant", "stream_event") and who is None:
                self._answering = True
            if kind == "assistant":
                msg = ev.get("message") or {}
                if msg.get("id") and msg.get("usage"):
                    self.replies[msg["id"]] = dict(self.replies.get(msg["id"]) or {}, **msg["usage"])
            elif kind == "system" and self.team:
                self.team.event(ev, t)
            elif kind == "stream_event":
                se = ev.get("event") or {}
                st = se.get("type")
                if st == "message_start":
                    msg = se.get("message") or {}
                    self._active[who] = [msg.get("id"), None, None, 0]
                    if msg.get("id") and msg.get("usage"):
                        self.replies[msg["id"]] = dict(msg["usage"])
                elif st == "content_block_delta" and self._active.get(who):
                    a = self._active[who]
                    a[1] = a[1] or t
                    a[2] = t
                    a[3] += 1
                elif st == "message_delta" and self._active.get(who):
                    mid, t0, t1, n = self._active[who]
                    out = (se.get("usage") or {}).get("output_tokens")
                    if mid and out is not None:
                        self.replies[mid] = dict(self.replies.get(mid) or {}, output_tokens=out)
                        if t0 and t1 and t1 - t0 >= 1 and out >= 20:
                            self.speeds.append(round(out / (t1 - t0), 1))
                elif st == "message_stop":
                    self._active.pop(who, None)
            return progress

    def working(self):
        """Whether any agent is still at it: the lead in a turn, or a helper that hasn't finished."""
        with self._lock:
            return self._answering or bool(self.team and self.team.live()["working"])

    def live(self):
        with self._lock:
            u = list(self.replies.values())
            streams = [list(a) for a in self._active.values()]
            agents = self.team.live() if self.team else None
        fresh = sum(x.get("input_tokens") or 0 for x in u)
        write = sum(x.get("cache_creation_input_tokens") or 0 for x in u)
        read = sum(x.get("cache_read_input_tokens") or 0 for x in u)
        out = sum(x.get("output_tokens") or 0 for x in u)
        # pieces per second while replies stream: one agent's, or every agent's added up
        rates = [a[3] / (a[2] - a[1]) for a in streams if a[1] and a[2] and a[2] - a[1] >= 1 and a[3] >= 20]
        now = round(sum(rates), 1) if rates else None
        seen = self.speeds + ([now] if now else [])
        inp = fresh + write + read
        got = {"input": inp, "output": out, "total": inp + out, "cached_input": read, "cache_write": write,
               "speed_now": now if now is not None else (self.speeds[-1] if self.speeds else None),
               "speed_lowest": min(seen) if seen else None, "speed_highest": max(seen) if seen else None,
               "streaming": bool(streams), "requests": len(u)}
        return dict(got, agents=agents) if agents else got


def tokens_from(usage):
    """Claude Code's usage (fresh input, cache writes, cache reads, output) in the pipeline's terms: input counts all
    three kinds of input, cached_input the cache reads."""
    fresh = usage.get("input_tokens")
    if fresh is None or usage.get("output_tokens") is None:
        return {"input": None, "cached_input": None, "cache_write": None, "output": None, "total": None}
    write = usage.get("cache_creation_input_tokens") or 0
    read = usage.get("cache_read_input_tokens") or 0
    inp = fresh + write + read
    return {"input": inp, "cached_input": read, "cache_write": write, "output": usage["output_tokens"],
            "total": inp + usage["output_tokens"]}


def without_pictures(o):
    """An event as the log keeps it: a picture an agent looked at is down to its size and fingerprint. A team looks at
    hundreds, and with them the first team's log was more than the website takes in one file. (Codex's log only names them.)"""
    if isinstance(o, list):
        return [without_pictures(x) for x in o]
    if not isinstance(o, dict):
        return o
    key = "base64" if isinstance(o.get("base64"), str) else "data" if o.get("type") == "base64" else None
    out = {k: v if k == key else without_pictures(v) for k, v in o.items()}
    if key and isinstance(o.get(key), str):
        out[key] = f"[left out: {len(o[key]):,} characters, sha256 {hashlib.sha256(o[key].encode()).hexdigest()}]"
    return out


def argv(model_id, effort, helpers=0):
    tools = f"{TOOLS},{team.CLAUDE_TOOLS}" if helpers else TOOLS
    return [str(frontier.claude_bin()), "-p", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--include-partial-messages",
            "--model", model_id, "--effort", effort, "--tools", tools, "--allowedTools", tools,
            "--dangerously-skip-permissions",
            "--no-session-persistence", "--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}',
            "--setting-sources", "", "--settings", json.dumps(SETTINGS)] + team.claude_args(helpers)


SETTINGS = {"includeCoAuthoredBy": False, "cleanupPeriodDays": 1, "autoUpdates": False,
            "env": {"DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1", "DISABLE_AUTOUPDATER": "1",
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}}


def env(run_dir, gate_port, token_fd):
    """The run's environment. The sign-in isn't in it: Claude Code reads it once from a pipe (token_fd), so neither
    its environment nor the shell commands it runs for the model carry it."""
    run_dir = Path(os.path.realpath(run_dir))
    e = sandbox.sandbox_env(run_dir)
    e.update({
        "CLAUDE_CONFIG_DIR": str(run_dir / "claude-config"),
        # Claude Code's own temp folder (by default /tmp/claude-<uid>, shared and outside the sandbox) goes in the run.
        "CLAUDE_CODE_TMPDIR": str(run_dir / "tmp"), "CLAUDE_TMPDIR": str(run_dir / "tmp"),
        "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR": str(token_fd),
        # The sign-in isn't in the environment, so there's nothing for Claude Code to scrub from it; with the scrub on,
        # it would also drop to asking permission, which a headless run can't answer. The sandbox is the boundary.
        "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "0",
        "HTTPS_PROXY": f"http://127.0.0.1:{gate_port}", "https_proxy": f"http://127.0.0.1:{gate_port}",
        "NO_PROXY": "localhost,127.0.0.1", "no_proxy": "localhost,127.0.0.1",
        "DISABLE_TELEMETRY": "1", "DISABLE_ERROR_REPORTING": "1", "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    })
    return e


def _session_result(previous, event):
    """The CLI reports usage per turn, while modelUsage and total_cost_usd already cover the session."""
    if not previous:
        return event
    before, current = previous.get("usage") or {}, event.get("usage") or {}
    usage = dict(current)
    for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        if key in ("input_tokens", "output_tokens") and (before.get(key) is None or current.get(key) is None):
            usage[key] = None  # incomplete counts fall back to the individual streamed replies
        else:
            usage[key] = (before.get(key) or 0) + (current.get(key) or 0)
    return dict(event, usage=usage, num_turns=(previous.get("num_turns") or 0) + (event.get("num_turns") or 0))


def run(run_dir, prompt_text, model_id, effort, gate_port, timeout_s, events_path, final_path, stderr_path,
        idle_s=None, activity=None, counter=None, token=None, account=None, helpers=0, extra_env=None):
    """Run one isolated Claude Code session, keeping input open for reminders during background work. helpers: a team
    round, whose lead may have this many helper agents at once."""
    run_dir = Path(os.path.realpath(run_dir))
    (run_dir / "claude-config").mkdir(parents=True, exist_ok=True)
    cmd = sandbox.wrap(run_dir, argv(model_id, effort, helpers))
    account = account or "claude"
    secret = token if token is not None else (frontier.claude_token(account) or "")
    rfd, wfd = os.pipe()
    os.write(wfd, secret.encode())   # far below a pipe's buffer, so this never blocks
    os.close(wfd)
    del secret
    e = env(run_dir, gate_port, rfd)
    e.update(team.claude_env(helpers, model_id, effort))
    e.update(extra_env or {})
    counter = counter or Counter(helpers=helpers)
    result = {"turn_completed": None, "turn_failed": None, "errors": [], "timed_out": False,
              "stopped_for": None, "idle_seconds": None, "init": None, "result_event": None}
    with open(events_path, "w") as ev_out, open(stderr_path, "w") as err_out:
        t_submit = time.time()
        try:
            p = subprocess.Popen(cmd, cwd=str(run_dir / "workspace"), env=e, stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=err_out, start_new_session=True, pass_fds=(rfd,))
        finally:
            os.close(rfd)
        input_lock = threading.Lock()

        def send(text):
            line = json.dumps({"type": "user", "message": {"role": "user", "content": text},
                               "parent_tool_use_id": None}) + "\n"
            with input_lock:
                if p.stdin.closed:
                    return False
                p.stdin.write(line.encode())
                p.stdin.flush()
                return True

        def close_input():
            with input_lock:
                try:
                    p.stdin.close()
                except BrokenPipeError:
                    pass

        t_done = None
        background = False
        answered = [None]   # when the model gave the answer that stands, until a command or helper starts or ends

        def finished():
            """That time, if all that keeps the session open is a command the model left in the background, such as a
            server nobody stopped. None while any agent is at work."""
            return None if counter.working() else answered[0]

        watch = Watchdog(p, result, run_dir / "workspace", t_submit, timeout_s, idle_s, activity, send, finished=finished)
        watch.start()
        try:
            send(prompt_text)
            for raw in p.stdout:
                t = time.time()
                line = raw.decode("utf-8", "replace").rstrip("\n")
                try:
                    ev = json.loads(line)
                except ValueError:
                    ev = {"type": "_unparsed", "text": line}
                if counter.event(ev, t):
                    watch.progress(t)
                kind = ev.get("type")
                if kind == "stream_event":
                    continue   # the pieces of each reply: counted for speed, not kept (the full reply follows)
                ev_out.write(json.dumps({"t": t, "event": without_pictures(ev)}) + "\n")
                ev_out.flush()
                if kind == "system" and ev.get("subtype") == "init":
                    result["init"] = {k: ev.get(k) for k in ("model", "tools", "mcp_servers", "permissionMode",
                                                             "apiKeySource", "claude_code_version", "effort")}
                elif kind == "system" and ev.get("subtype") == "background_tasks_changed":
                    background = bool(ev.get("tasks"))
                    if not result.get("ended_waiting"):   # stopping the leftover command ends it too
                        answered[0] = None
                elif kind == "rate_limit_event":
                    try:
                        usage.note_claude(ev.get("rate_limit_info"), model=model_id, account=account)   # for Settings
                    except OSError:
                        pass
                elif kind == "result":
                    # Claude emits intermediate results while a background command runs or a helper works. Its
                    # completion triggers another turn in the same session. Drain all of stdout.
                    result["result_event"] = _session_result(result["result_event"], ev)
                    failed = ev.get("is_error") or ev.get("subtype") != "success"
                    t_done = t
                    if failed:
                        result["turn_failed"], result["turn_completed"] = ev, None
                        result["errors"].append(ev.get("result") or ev.get("subtype"))
                    elif helpers or not result["turn_failed"]:   # a team's lead can go on after a turn that failed
                        result["turn_completed"], result["turn_failed"] = ev, None
                        answered[0] = answered[0] or t
                    if failed or not background:
                        close_input()
        except BrokenPipeError:
            result["errors"].append("Claude Code closed its input before receiving the prompt")
        finally:
            close_input()
            p.stdout.close()
            p.wait()
            t_exit = time.time()
            watch.close()
    if result["timed_out"]:
        t_done = None   # stopped while it was at work: an earlier turn's answer wasn't its end
    elif result.get("ended_waiting"):
        t_done = answered[0] or t_done
    final = (result["result_event"] or {}).get("result")
    # The sandbox can leave a symlink at this path. Never write through it from the host.
    Path(final_path).unlink(missing_ok=True)
    with open(final_path, "x") as f:
        f.write(final if isinstance(final, str) else "")
    result.update({"t_submit": t_submit, "t_turn_end": t_done, "t_exit": t_exit, "exit_code": p.returncode,
                   "elapsed_seconds": round((t_done or t_exit) - t_submit, 3)})
    return result
