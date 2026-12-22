"""The harness: Codex CLI, run headless inside the sandbox against the engine proxy."""
import copy
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import config, sandbox, team
from .watchdog import Watchdog

# Everything a Model Wars run doesn't need is switched off, so every model gets the same, minimal tool set:
# a shell, file editing and image viewing. No web search, other agents, apps, plugins, browsers or memory.
DISABLED_FEATURES = [
    "multi_agent_v2", "goals", "apps", "plugins", "remote_plugin", "plugin_sharing",
    "browser_use", "browser_use_external", "in_app_browser", "computer_use", "image_generation",
    "memories", "external_agent_memory_import", "hooks", "daemon_auto_start", "daemon_updates",
    "skill_mcp_dependency_install", "shell_snapshot",
]


def _features(helpers=0):
    """The [features] lines: everything above off. A team round (team.py) gets Codex's own agent tools back."""
    return "\n".join(f"{f} = false" for f in disabled_features(helpers)) + team.codex_features(helpers)


def disabled_features(helpers=0):
    return [f for f in DISABLED_FEATURES if not (helpers and f == "multi_agent_v2")]


def version():
    p = subprocess.run([str(config.CODEX_BIN), "--version"], capture_output=True, text=True, timeout=30)
    return p.stdout.strip() or None


def model_entry(model_id, display_name, context_window, efforts):
    entry = copy.deepcopy(json.loads(config.CODEX_MODEL_TEMPLATE.read_text()))
    entry.update({
        "slug": model_id,
        "display_name": display_name,
        "description": "Model Wars Pipeline model",
        "context_window": context_window,
        "max_context_window": context_window,
        "default_reasoning_level": efforts[-1] if efforts else None,
        "supported_reasoning_levels": [{"effort": e, "description": e} for e in efforts],
    })
    return entry


def write_home(run_dir, model_id, effort, entry):
    home = Path(run_dir) / "codex-home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "models.json").write_text(json.dumps({"models": [entry]}, indent=1))
    features = "\n".join(f"{f} = false" for f in DISABLED_FEATURES)
    (home / "config.toml").write_text(f'''# Written by Model Wars Pipeline for one run. Deleted with the run.
model = "{model_id}"
model_provider = "mwp"
model_reasoning_effort = "{effort}"
approval_policy = "never"
# The outer macOS sandbox is the boundary; Codex's own sandbox can't nest inside it.
sandbox_mode = "danger-full-access"
web_search = "disabled"
check_for_update_on_startup = false
notify = []
model_catalog_json = "{home / 'models.json'}"

[history]
persistence = "none"

[agents]
enabled = false

[model_providers.mwp]
name = "Model Wars Pipeline engine proxy"
base_url = "http://127.0.0.1:{config.PROXY_PORT}/v1"
wire_api = "responses"

[features]
{features}
''')
    return home


def write_home_chatgpt(run_dir, model_id, effort, account=None, helpers=0):
    """Codex's settings for a ChatGPT run: OpenAI's own provider, signed in with the account's ChatGPT sign-in from
    Settings (a copy of it in the run's Codex folder, deleted with the run), the same switched-off features and tools.
    helpers: a team round, whose lead may have this many helper agents at once."""
    from . import frontier
    home = Path(run_dir) / "codex-home"
    home.mkdir(parents=True, exist_ok=True)
    src = frontier.codex_home(account or "chatgpt") / "auth.json"
    if not src.is_file():
        raise FileNotFoundError("ChatGPT isn't signed in: sign in under Settings > Sign-ins")
    shutil.copyfile(src, home / "auth.json")
    os.chmod(home / "auth.json", 0o600)
    (home / "config.toml").write_text(f'''# Written by Model Wars Pipeline for one run. Deleted with the run.
model = "{model_id}"
model_provider = "openai"
model_reasoning_effort = "{effort}"
forced_login_method = "chatgpt"
cli_auth_credentials_store = "file"
approval_policy = "never"
# The outer macOS sandbox is the boundary; Codex's own sandbox can't nest inside it.
sandbox_mode = "danger-full-access"
web_search = "disabled"
check_for_update_on_startup = false
notify = []

[analytics]
enabled = false

[history]
persistence = "none"

[agents]
{team.codex_agents(helpers, model_id, effort)}

[features]
{_features(helpers)}
''')
    return home


def keep_refreshed_sign_in(run_dir, account=None):
    """Codex refreshes the ChatGPT sign-in while it works: keep the newer one for the account the run used, if the
    run's copy is still a sign-in (the same account, a later refresh), so the next run starts from it."""
    from . import frontier
    run_copy = Path(run_dir) / "codex-home" / "auth.json"
    kept = frontier.codex_home(account or "chatgpt") / "auth.json"
    try:
        new, old = json.loads(run_copy.read_text()), json.loads(kept.read_text())
    except (OSError, ValueError):
        return False
    same_account = ((new.get("tokens") or {}).get("account_id") == (old.get("tokens") or {}).get("account_id")
                    and (new.get("tokens") or {}).get("refresh_token"))
    if new != old and same_account and str(new.get("last_refresh") or "") > str(old.get("last_refresh") or ""):
        tmp = kept.with_suffix(".tmp")
        tmp.write_text(json.dumps(new, indent=2))
        os.chmod(tmp, 0o600)
        os.replace(tmp, kept)
        return True
    return False


# The app server exposes one live, steerable turn over stdin/stdout. Keep the public events and measurements
# compatible with codex exec, without saving unrelated RPCs (e.g. account and device notifications).
_USAGE = {"inputTokens": "input_tokens", "cachedInputTokens": "cached_input_tokens",
          "cacheWriteInputTokens": "cache_write_input_tokens", "outputTokens": "output_tokens",
          "reasoningOutputTokens": "reasoning_output_tokens"}
_ITEMS = {"agentMessage": "agent_message", "commandExecution": "command_execution", "fileChange": "file_change",
          "imageView": "image_view", "reasoning": "reasoning", "plan": "plan", "contextCompaction": "context_compaction",
          "subAgentActivity": "sub_agent_activity", "collabAgentToolCall": "collab_tool_call"}  # a team's lead
_DELTAS = {"item/agentMessage/delta", "item/plan/delta", "item/reasoning/textDelta",
           "item/reasoning/summaryTextDelta", "item/commandExecution/outputDelta", "item/fileChange/outputDelta"}


def _item(item):
    """Just the model's work. In particular a userMessage can be an echo of our own nudge."""
    kind = _ITEMS.get(item.get("type"))
    if not kind:
        return None
    fields = ("id", "text", "command", "status", "changes", "path", "summary", "kind", "agentPath", "tool", "prompt")
    out = {k: item[k] for k in fields if k in item}
    if kind == "command_execution":
        out.update(aggregated_output=item.get("aggregatedOutput"), exit_code=item.get("exitCode"))
    return dict(out, type=kind)


class _Turn:
    """One thread (ephemeral, unless its session files are kept) and one turn. Steer targets the exact turn or fails
    without starting another one."""

    def __init__(self, process, workspace, prompt, keep=False):
        self.p, self.workspace, self.prompt, self.keep = process, workspace, prompt, keep
        self.thread = self.turn = None
        self._reply = threading.Condition()
        self._accepted = None
        self._request = 3  # ids 1 to 3 are initialize, thread/start and turn/start

    def send(self, method, params, request=None):
        msg = {"method": method, "params": params}
        if request is not None:
            msg["id"] = request
        self.p.stdin.write((json.dumps(msg) + "\n").encode())
        self.p.stdin.flush()

    def response(self, msg):
        """Complete the handshake, or tell the watchdog whether the server accepted a steering request."""
        req, error = msg["id"], msg.get("error")
        if msg.get("method"):  # never grant an unexpected server request
            raise ValueError(f"Unexpected Codex request: {msg['method']}")
        if req not in (1, 2, 3):
            with self._reply:
                if req == self._request:
                    self._accepted = not error and (msg.get("result") or {}).get("turnId") == self.turn
                    self._reply.notify_all()
            if error:
                return {"type": "nudge.rejected", "message": error["message"]}
        elif error:
            raise ValueError(error["message"])
        elif req == 1:
            self.send("initialized", {})
            self.send("thread/start", {"cwd": str(self.workspace), "ephemeral": not self.keep}, 2)
        elif req == 2:
            thread = msg["result"]["thread"]
            if bool(thread.get("ephemeral")) == self.keep:
                raise ValueError("Codex did not open " + ("a thread that keeps its session files" if self.keep
                                                          else "an ephemeral thread"))
            self.thread = thread["id"]
            self.send("turn/start", {"threadId": self.thread, "input": [{"type": "text", "text": self.prompt}]}, 3)
            return {"type": "thread.started", "thread_id": self.thread}
        else:
            self.turn = msg["result"]["turn"]["id"]
            return {"type": "turn.started"}

    def nudge(self, text):
        with self._reply:
            if not self.turn or self.p.poll() is not None:
                return False
            self._request += 1
            self._accepted = None
            try:
                self.send("turn/steer", {"threadId": self.thread, "expectedTurnId": self.turn,
                                         "input": [{"type": "text", "text": text}]}, self._request)
            except (OSError, ValueError):
                return False
            # This is the local CLI's acknowledgement, never a wait for a model response.
            self._reply.wait_for(lambda: self._accepted is not None or not self.turn, timeout=0.5)
            return self._accepted is True

    def close(self):
        with self._reply:
            self.turn = None
            self._reply.notify_all()
            try:
                self.p.stdin.close()
            except OSError:
                pass


def run(run_dir, prompt_text, timeout_s, events_path, final_path, stderr_path, idle_s=None, activity=None,
        extra_env=None, stop_reason=None, keep_sessions=False):
    """Run one Codex turn. The clock includes CLI startup as before, and ends at the turn's completion or stop.
    keep_sessions: a team round. Codex writes a session file for every agent in the run's own Codex folder, which its
    tokens are counted from (team.py); without it nothing is kept."""
    run_dir = Path(os.path.realpath(run_dir))
    workspace = run_dir / "workspace"
    argv = sandbox.wrap(run_dir, [str(config.CODEX_BIN), "app-server", "--stdio"])
    env = sandbox.sandbox_env(run_dir)
    env.update(extra_env or {})
    result = {"turn_completed": None, "turn_failed": None, "errors": [], "timed_out": False,
              "stopped_for": None, "idle_seconds": None}
    usage, final, t_done = {}, "", None
    with open(events_path, "w") as ev_out, open(stderr_path, "w") as err_out:
        def log(t, event):
            ev_out.write(json.dumps({"t": t, "event": event}) + "\n")
            ev_out.flush()

        t_submit = time.time()
        p = subprocess.Popen(argv, cwd=str(workspace), env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=err_out, start_new_session=True)
        session = _Turn(p, workspace, prompt_text, keep_sessions)
        watch = Watchdog(p, result, workspace, t_submit, timeout_s, idle_s, activity, session.nudge, stop_reason,
                         finished=lambda: t_done if result["turn_completed"] else None).start()
        try:
            session.send("initialize", {"clientInfo": {"name": "mwp", "version": "1.0"}}, 1)
            for raw in p.stdout:
                t = time.time()
                msg = json.loads(raw)
                if "id" in msg:
                    event = session.response(msg)
                    if event:
                        log(t, event)
                    continue  # steering acknowledgements are not model activity

                method, params = msg.get("method", ""), msg.get("params") or {}
                if not session.thread or params.get("threadId") != session.thread:
                    # A helper's thread: its work keeps the run going, and its own session file says what it did.
                    if session.thread and keep_sessions and (
                            (method in _DELTAS and params.get("delta"))
                            or (method in ("item/started", "item/completed") and _item(params.get("item") or {}))):
                        watch.progress(t)
                    continue
                if method in ("item/started", "item/completed"):
                    item = _item(params["item"])
                    if item:
                        watch.progress(t)
                        log(t, {"type": method.replace("/", "."), "item": item})
                        if item["type"] == "agent_message" and method == "item/completed":
                            final = item.get("text") or ""
                elif method in _DELTAS and params.get("delta"):
                    watch.progress(t)
                elif method == "thread/tokenUsage/updated":
                    # The totals are cumulative, including work after each steering message.
                    total = params["tokenUsage"]["total"]
                    usage = {v: total[k] for k, v in _USAGE.items() if k in total}
                elif method == "error":
                    reason = params["error"]["message"]
                    result["errors"].append(reason)
                    log(t, {"type": "error", "message": reason})
                elif method == "turn/completed" and params["turn"]["id"] == session.turn:
                    t_done = t
                    turn = params["turn"]
                    if turn["status"] == "completed":
                        result["turn_completed"] = {"type": "turn.completed", "usage": usage}
                        log(t, result["turn_completed"])
                    else:
                        err = turn.get("error") or {"message": "Codex turn " + turn["status"]}
                        result["turn_failed"] = {"type": "turn.failed", "error": {"message": err["message"]}}
                        log(t, result["turn_failed"])
                    break
        except (OSError, ValueError, KeyError, TypeError) as e:
            if not result["timed_out"]:
                result["errors"].append(str(e))
                result["turn_failed"] = {"type": "turn.failed", "error": {"message": str(e)}}
                log(time.time(), result["turn_failed"])
        finally:
            session.close()
            p.stdout.close()
            try:
                p.wait(timeout=config.EXIT_WAIT_S)
            except subprocess.TimeoutExpired:   # the turn is over: what keeps the server open is a helper or a command
                result["ended_waiting"] = bool(result["turn_completed"])
                watch.stop()
                p.wait()
            t_exit = time.time()
            watch.close()

    # An untrusted command could have created a symlink here. Never follow it from the host.
    Path(final_path).unlink(missing_ok=True)
    with open(final_path, "x") as f:
        f.write(final if result["turn_completed"] else "")
    result.update({
        "t_submit": t_submit,
        "t_turn_end": t_done,
        "t_exit": t_exit,
        "exit_code": p.returncode,
        "elapsed_seconds": round((t_done or t_exit) - t_submit, 3),
    })
    return result
