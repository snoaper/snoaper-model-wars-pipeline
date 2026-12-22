"""The harness: Codex CLI, run headless inside the sandbox against the engine proxy."""
import copy
import json
import os
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

from . import config, sandbox, team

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


def run(run_dir, prompt_text, timeout_s, events_path, final_path, stderr_path, idle_s=None, activity=None,
        extra_env=None, stop_reason=None, keep_sessions=False):
    """Run one Codex turn in the sandbox. Returns timing and the final usage event.

    The clock starts just before the prompt is handed to Codex and stops when Codex reports the turn finished
    (turn.completed or turn.failed), or when the run is stopped.

    It's stopped when nothing has happened for idle_s seconds: no Codex event and, through activity() (the
    engine proxy's last streamed byte), no tokens from the engine. timeout_s, if set, is a limit on the total time.
    stop_reason(), if given, names a reason to stop now (a runaway reply), or returns None.
    keep_sessions: Codex writes a session file for every agent in the run's own Codex folder (a team round's tokens are
    counted from them); without it nothing is kept.
    """
    run_dir = Path(os.path.realpath(run_dir))
    argv = sandbox.wrap(run_dir, [str(config.CODEX_BIN), "exec"] + ([] if keep_sessions else ["--ephemeral"])
                        + ["--skip-git-repo-check", "--json", "-o", str(final_path), "-"])
    env = sandbox.sandbox_env(run_dir)
    env.update(extra_env or {})
    result = {"turn_completed": None, "turn_failed": None, "errors": [], "timed_out": False,
              "stopped_for": None, "idle_seconds": None}
    with open(events_path, "w") as ev_out, open(stderr_path, "w") as err_out:
        t_submit = time.time()
        p = subprocess.Popen(argv, cwd=str(run_dir / "workspace"), env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=err_out, start_new_session=True)
        p.stdin.write(prompt_text.encode())
        p.stdin.close()
        t_done = [None]
        last_event = [t_submit]

        def idle_for():
            seen = max(last_event[0], activity() if activity else 0)
            return time.time() - seen

        def watchdog():
            deadline = t_submit + timeout_s if timeout_s else None
            while p.poll() is None:
                if deadline and time.time() >= deadline:
                    result["stopped_for"] = "time limit"
                    break
                if idle_s and idle_for() >= idle_s:
                    result["stopped_for"] = "no activity"
                    result["idle_seconds"] = round(idle_for())
                    break
                why = stop_reason() if stop_reason else None
                if why:
                    result["stopped_for"] = why
                    break
                time.sleep(1)
            if p.poll() is None and result["stopped_for"]:
                result["timed_out"] = True
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                    time.sleep(5)
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        wd = threading.Thread(target=watchdog, daemon=True)
        wd.start()
        for raw in p.stdout:
            t = time.time()
            last_event[0] = t
            line = raw.decode("utf-8", "replace").rstrip("\n")
            try:
                ev = json.loads(line)
            except ValueError:
                ev = {"type": "_unparsed", "text": line}
            ev_out.write(json.dumps({"t": t, "event": ev}) + "\n")
            ev_out.flush()
            kind = ev.get("type")
            if kind == "turn.completed":
                result["turn_completed"] = ev
                t_done[0] = t
            elif kind == "turn.failed":
                result["turn_failed"] = ev
                t_done[0] = t
            elif kind == "error":
                result["errors"].append(ev.get("message"))
        p.stdout.close()
        p.wait()
        t_exit = time.time()
    result.update({
        "t_submit": t_submit,
        "t_turn_end": t_done[0],
        "t_exit": t_exit,
        "exit_code": p.returncode,
        "elapsed_seconds": round((t_done[0] or t_exit) - t_submit, 3),
    })
    return result
