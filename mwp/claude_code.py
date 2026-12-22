"""The harness for Claude models: Claude Code, run headless (claude -p) inside the run's sandbox, signed in with the
Claude sign-in from Settings, reaching only Anthropic's API through the run's gate (egress.py).

It gets the same tools a Codex run has: a shell, reading and editing files. No web search or fetch, other agents,
skills, MCP servers, hooks, plugins, memory or saved sessions. Its tokens come from Claude Code's own report: each
reply's usage while it runs, and the totals in its result when it finishes.
"""
import json
import os
import subprocess
import threading
import time
from pathlib import Path

from . import config, frontier, sandbox, usage
from .watchdog import Watchdog

TOOLS = "Bash,Read,Write,Edit,Glob,Grep"


class Counter:
    """Tokens and speed while Claude Code runs, read from its stream, in the shape live.py reads from the engine
    proxy. Each reply (message id) reports its usage; the latest report for a reply counts."""

    def __init__(self, activity=None):
        self._lock = threading.Lock()
        self.replies = {}      # message id -> usage
        self.speeds = []
        self._active = None    # (message id, first delta time, last delta time, deltas)
        self.last_activity = 0.0
        self._activity = activity

    def event(self, ev, t):
        with self._lock:
            kind = ev.get("type")
            # A queued nudge can produce a user echo, connection traffic and CLI status events
            # even if the model never answers. Only model output and actual tool work count.
            progress = (
                kind == "assistant"
                or (kind == "stream_event" and (ev.get("event") or {}).get("type") == "content_block_delta")
                or (kind == "system" and ev.get("subtype") in ("task_started", "task_notification"))
                or (kind == "user" and any(isinstance(c, dict) and c.get("type") == "tool_result"
                                            for c in (ev.get("message") or {}).get("content") or []))
            )
            if progress:
                self.last_activity = t
            if kind == "assistant":
                msg = ev.get("message") or {}
                if msg.get("id") and msg.get("usage"):
                    self.replies[msg["id"]] = dict(self.replies.get(msg["id"]) or {}, **msg["usage"])
            elif kind == "stream_event":
                se = ev.get("event") or {}
                st = se.get("type")
                if st == "message_start":
                    msg = se.get("message") or {}
                    self._active = [msg.get("id"), None, None, 0]
                    if msg.get("id") and msg.get("usage"):
                        self.replies[msg["id"]] = dict(msg["usage"])
                elif st == "content_block_delta" and self._active:
                    a = self._active
                    a[1] = a[1] or t
                    a[2] = t
                    a[3] += 1
                elif st == "message_delta" and self._active:
                    mid, t0, t1, n = self._active
                    out = (se.get("usage") or {}).get("output_tokens")
                    if mid and out is not None:
                        self.replies[mid] = dict(self.replies.get(mid) or {}, output_tokens=out)
                        if t0 and t1 and t1 - t0 >= 1 and out >= 20:
                            self.speeds.append(round(out / (t1 - t0), 1))
                elif st == "message_stop":
                    self._active = None
            return progress

    def live(self):
        with self._lock:
            u = list(self.replies.values())
            active = self._active
        fresh = sum(x.get("input_tokens") or 0 for x in u)
        write = sum(x.get("cache_creation_input_tokens") or 0 for x in u)
        read = sum(x.get("cache_read_input_tokens") or 0 for x in u)
        out = sum(x.get("output_tokens") or 0 for x in u)
        now = None
        if active and active[1] and active[2] and active[2] - active[1] >= 1 and active[3] >= 20:
            now = round(active[3] / (active[2] - active[1]), 1)   # pieces per second while a reply streams
        seen = self.speeds + ([now] if now else [])
        inp = fresh + write + read
        return {"input": inp, "output": out, "total": inp + out, "cached_input": read, "cache_write": write,
                "speed_now": now if now is not None else (self.speeds[-1] if self.speeds else None),
                "speed_lowest": min(seen) if seen else None, "speed_highest": max(seen) if seen else None,
                "streaming": bool(active), "requests": len(u)}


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


def argv(model_id, effort):
    return [str(frontier.claude_bin()), "-p", "--input-format", "stream-json", "--output-format", "stream-json",
            "--verbose", "--include-partial-messages",
            "--model", model_id, "--effort", effort, "--tools", TOOLS, "--allowedTools", TOOLS,
            "--dangerously-skip-permissions",
            "--no-session-persistence", "--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}',
            "--setting-sources", "", "--settings", json.dumps(SETTINGS)]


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
        idle_s=None, activity=None, counter=None, token=None, account=None):
    """Run one isolated Claude Code session, keeping input open for reminders during background work."""
    run_dir = Path(os.path.realpath(run_dir))
    (run_dir / "claude-config").mkdir(parents=True, exist_ok=True)
    cmd = sandbox.wrap(run_dir, argv(model_id, effort))
    account = account or "claude"
    secret = token if token is not None else (frontier.claude_token(account) or "")
    rfd, wfd = os.pipe()
    os.write(wfd, secret.encode())   # far below a pipe's buffer, so this never blocks
    os.close(wfd)
    del secret
    e = env(run_dir, gate_port, rfd)
    counter = counter or Counter()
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
        watch = Watchdog(p, result, run_dir / "workspace", t_submit, timeout_s, idle_s, activity, send)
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
                ev_out.write(json.dumps({"t": t, "event": ev}) + "\n")
                ev_out.flush()
                if kind == "system" and ev.get("subtype") == "init":
                    result["init"] = {k: ev.get(k) for k in ("model", "tools", "mcp_servers", "permissionMode",
                                                             "apiKeySource", "claude_code_version", "effort")}
                elif kind == "system" and ev.get("subtype") == "background_tasks_changed":
                    background = bool(ev.get("tasks"))
                elif kind == "rate_limit_event":
                    try:
                        usage.note_claude(ev.get("rate_limit_info"), model=model_id, account=account)   # for Settings
                    except OSError:
                        pass
                elif kind == "result":
                    # Claude emits intermediate results while a background command runs. Its
                    # completion triggers another turn in the same session. Drain all of stdout.
                    result["result_event"] = _session_result(result["result_event"], ev)
                    failed = ev.get("is_error") or ev.get("subtype") != "success"
                    if background and not failed:
                        continue
                    t_done = t
                    close_input()
                    if failed:
                        result["turn_failed"] = ev
                        result["turn_completed"] = None
                        result["errors"].append(ev.get("result") or ev.get("subtype"))
                    elif not result["turn_failed"]:
                        result["turn_completed"] = ev
        except BrokenPipeError:
            result["errors"].append("Claude Code closed its input before receiving the prompt")
        finally:
            close_input()
            p.stdout.close()
            p.wait()
            t_exit = time.time()
            watch.close()
    final = (result["result_event"] or {}).get("result")
    # The sandbox can leave a symlink at this path. Never write through it from the host.
    Path(final_path).unlink(missing_ok=True)
    with open(final_path, "x") as f:
        f.write(final if isinstance(final, str) else "")
    result.update({"t_submit": t_submit, "t_turn_end": t_done, "t_exit": t_exit, "exit_code": p.returncode,
                   "elapsed_seconds": round((t_done or t_exit) - t_submit, 3)})
    return result
