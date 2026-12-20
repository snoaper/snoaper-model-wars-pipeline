"""Frontier models through your own subscriptions: ChatGPT (with Codex CLI), Claude (with Claude Code) and Google
(with Antigravity CLI).

Each program signs in its own way, started from the dashboard's Settings, and keeps its sign-in apart from your own
copy of that program:
- ChatGPT: Codex's own login, kept in the pipeline's Codex folder (data/frontier/chatgpt/codex-home/auth.json), not in
  your ~/.codex;
- Claude: Claude Code's `setup-token`, a one-year sign-in for scripts, kept in the macOS Keychain (service
  "model-wars-pipeline-claude") and never written to a file;
- Google: Antigravity's own login, run with the pipeline's own home folder (data/frontier/google/home).

Nothing here prints, logs or sends a sign-in anywhere: what the dashboard sees is whether each is signed in, the sign-in
page's address while a sign-in is under way, and plain messages.
"""
import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import termios
import threading
import time
from pathlib import Path

from . import config, keychain

ROOT = config.DATA / "frontier"
CLAUDE_SERVICE = "model-wars-pipeline-claude"
CLAUDE_ACCOUNT = "claude.ai"
CLAUDE_APP_DIR = Path.home() / "Library" / "Application Support" / "Claude" / "claude-code"
ANTIGRAVITY_DIR = config.DATA / "engines" / "antigravity"
SIGN_IN_TIMEOUT_S = 15 * 60

PROVIDERS = {
    "chatgpt": {"name": "ChatGPT", "cli": "Codex CLI",
                "note": "Runs OpenAI's newest models on your ChatGPT plan, through Codex CLI."},
    "claude": {"name": "Claude", "cli": "Claude Code",
               "note": "Runs Anthropic's newest models on your Claude plan, through Claude Code."},
    "google": {"name": "Google", "cli": "Antigravity CLI",
               "note": "Runs Google's newest Gemini models on your Google account, through Antigravity CLI."},
}

# a whole token: one followed by something that can't be part of it, so a token split across reads isn't cut short
_TOKEN = re.compile(r"sk-ant-oat\d{2}-[A-Za-z0-9_-]{20,}(?=[^A-Za-z0-9_-])")
_URL = re.compile(r"https://[^\s\"'<>]+")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[=>()][0-9A-Za-z]?")
_SECRETISH = re.compile(r"sk-ant-|token|secret|password|code_verifier", re.I)


def _version_key(name):
    return tuple(int(x) for x in re.findall(r"\d+", name)) or (0,)


def claude_bin():
    """Claude Code: the settings' path, else the newest copy the Claude desktop app keeps."""
    own = (config.settings().get("claude_code") or "").strip()
    if own:
        return Path(own)
    found = []
    if CLAUDE_APP_DIR.is_dir():
        for v in CLAUDE_APP_DIR.iterdir():
            if v.is_dir() and re.fullmatch(r"\d+(\.\d+)+", v.name):
                for b in v.glob("*/claude.app/Contents/MacOS/claude"):
                    found.append((_version_key(v.name), b))
    return max(found)[1] if found else None


def antigravity_bin():
    own = (config.settings().get("antigravity") or "").strip()
    if own:
        return Path(own)
    found = [(_version_key(v.name), v / "antigravity") for v in ANTIGRAVITY_DIR.iterdir()
             if (v / "antigravity").is_file()] if ANTIGRAVITY_DIR.is_dir() else []
    return max(found)[1] if found else None


def codex_home():
    """The pipeline's own Codex folder for ChatGPT, with the sign-in kept in a file so a run can be given it."""
    home = ROOT / "chatgpt" / "codex-home"
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    cfg = home / "config.toml"
    want = ('# Written by Model Wars Pipeline: the sign-in for ChatGPT runs.\n'
            'cli_auth_credentials_store = "file"\ncheck_for_update_on_startup = false\n')
    if not cfg.exists() or cfg.read_text() != want:
        cfg.write_text(want)
    return home


def google_home():
    home = ROOT / "google" / "home"
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    return home


def claude_home():
    home = ROOT / "claude" / "home"
    (home / "config").mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    return home


def program(provider):
    return {"chatgpt": config.CODEX_BIN, "claude": claude_bin(), "google": antigravity_bin()}[provider]


def _env(provider):
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8", "TERM": "xterm-256color",
           "USER": os.environ.get("USER", ""), "LOGNAME": os.environ.get("LOGNAME", "")}
    if provider == "chatgpt":
        env.update(HOME=str(codex_home().parent), CODEX_HOME=str(codex_home()))
    elif provider == "claude":
        h = claude_home()
        env.update(HOME=str(h), CLAUDE_CONFIG_DIR=str(h / "config"), DISABLE_TELEMETRY="1",
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1")
    else:
        env.update(HOME=str(google_home()))
    return env


env = _env   # the minimal environment each CLI is run with outside a run (sign-in, status, model lists)

_versions = {}


def cli_version(provider):
    """The CLI's version number, e.g. "2.1.353" for Claude Code (kept while this process runs)."""
    p = program(provider)
    if not p or not Path(p).is_file():
        return None
    key = str(p)
    if key not in _versions:
        try:
            r = subprocess.run([key, "--version"], env=_env(provider), capture_output=True, text=True, timeout=30,
                               stdin=subprocess.DEVNULL)
            m = re.search(r"\d+\.\d+(?:\.\d+)?(?:[-.][0-9A-Za-z.]+)?", r.stdout + r.stderr)
            _versions[key] = m.group(0) if m else None
        except (OSError, subprocess.SubprocessError):
            return None
    return _versions[key]


def claude_token():
    """The Claude sign-in, for a run only. Never print it or send it anywhere but Anthropic."""
    return keychain.get(CLAUDE_SERVICE, CLAUDE_ACCOUNT)


def status(provider):
    """Whether this provider is signed in, without reading any secret out."""
    p = program(provider)
    out = {"provider": provider, **PROVIDERS[provider], "program": str(p) if p else None,
           "installed": bool(p and Path(p).is_file()), "signed_in": False, "detail": None}
    if not out["installed"]:
        out["detail"] = f"{PROVIDERS[provider]['cli']} isn't on this Mac"
        return out
    try:
        if provider == "claude":
            out["signed_in"] = keychain.has(CLAUDE_SERVICE, CLAUDE_ACCOUNT)
            st = config.settings().get("claude_signed_in_at")
            out["detail"] = f"signed in {st[:10]}" if out["signed_in"] and st else None
        elif provider == "chatgpt":
            r = subprocess.run([str(p), "login", "status"], env=_env(provider), capture_output=True, text=True,
                               timeout=30)
            text = (r.stdout + r.stderr).strip()
            out["signed_in"] = r.returncode == 0 and "chatgpt" in text.lower()
            out["detail"] = ("signed in with ChatGPT" if out["signed_in"]
                             else "signed in with an API key, not ChatGPT" if r.returncode == 0 and text else None)
        else:
            r = subprocess.run([str(p), "login", "--status"], env=_env(provider), capture_output=True, text=True,
                               timeout=30, cwd=str(google_home()))
            out["signed_in"] = r.returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        out["detail"] = f"couldn't check: {type(e).__name__}"
    return out


# ---------- signing in: the program's own login, in a terminal of its own ----------

_lock = threading.Lock()
_sessions = {}


def session(provider):
    with _lock:
        s = _sessions.get(provider)
        return {k: v for k, v in s.items() if not k.startswith("_")} if s else None


def _set(provider, **kw):
    if kw.get("state") in ("done", "failed", "cancelled"):
        kw["ended"] = time.time()   # the dashboard checks the sign-in again after this, not its 20-second-old answer
    with _lock:
        _sessions[provider].update(kw)


def sign_in(provider):
    """Start the provider's own sign-in. Your browser opens on its sign-in page; the dashboard shows the page's
    address too, in case it doesn't. Returns (ok, why)."""
    if provider not in PROVIDERS:
        return False, "unknown provider"
    p = program(provider)
    if not (p and Path(p).is_file()):
        return False, f"{PROVIDERS[provider]['cli']} isn't on this Mac"
    with _lock:
        s = _sessions.get(provider)
        if s and s["state"] in ("starting", "waiting"):
            return False, "a sign-in is already under way"
        _sessions[provider] = {"state": "starting", "url": None, "message": "Starting the sign-in …",
                               "started": time.time(), "takes_code": provider == "claude", "_fd": None, "_pid": None}
    argv = {"chatgpt": [str(p), "login"], "claude": [str(p), "setup-token"], "google": [str(p), "login"]}[provider]
    threading.Thread(target=_drive, args=(provider, argv), daemon=True).start()
    return True, None


def send_code(provider, code):
    """Pass a code from the sign-in page to the program, for a sign-in that asks for one."""
    code = (code or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9#._~+/=-]{4,600}", code):
        return False, "that doesn't look like a sign-in code"
    with _lock:
        s = _sessions.get(provider)
        fd = s and s.get("_fd")
        if not (s and fd and s["state"] == "waiting"):
            return False, "no sign-in is waiting for a code"
    os.write(fd, code.encode() + b"\r")
    return True, None


def cancel(provider):
    with _lock:
        s = _sessions.get(provider)
        pid = s and s.get("_pid")
    if pid:
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    if s:
        _set(provider, state="cancelled", message="Sign-in cancelled")
    return True, None


def _drive(provider, argv):
    pid, fd = pty.fork()
    if pid == 0:
        cwd = {"chatgpt": codex_home(), "claude": claude_home(), "google": google_home()}[provider]
        os.chdir(str(cwd))
        os.execve(argv[0], argv, _env(provider))
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 60, 500, 0, 0))   # wide, so nothing is wrapped
    _set(provider, _fd=fd, _pid=pid, state="waiting",
         message="Your browser should open on the sign-in page. Finish signing in there.")
    buf, token, deadline = "", None, time.time() + SIGN_IN_TIMEOUT_S
    try:
        while time.time() < deadline:
            r, _, _ = select.select([fd], [], [], 0.5)
            if r:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                buf += _ANSI.sub("", chunk.decode("utf-8", "replace")).replace("\r", "")
                if provider == "claude" and not token:
                    m = _TOKEN.search(buf)
                    if m:
                        token = m.group(0)
                for u in _URL.findall(buf):
                    if any(h in u for h in ("auth.openai.com/oauth", "claude.ai/oauth", "claude.com/cai/oauth",
                                            "accounts.google.com/o/oauth2")):
                        _set(provider, url=u.rstrip(".,)"))
                buf = _TOKEN.sub("[sign-in]", buf)[-20000:]   # never keep the token in what's read
            try:
                done, _ = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                done = pid
            if done:
                break
        else:
            os.killpg(pid, signal.SIGTERM)
            _set(provider, state="failed", message="The sign-in took longer than 15 minutes, so it was stopped")
            return
    finally:
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        os.close(fd)
        _set(provider, _fd=None, _pid=None)
    if session(provider)["state"] == "cancelled":
        return
    if provider == "claude":
        if not token:
            _set(provider, state="failed", message="Claude Code finished without a sign-in. " + _last_line(buf))
            return
        try:
            keychain.put(CLAUDE_SERVICE, CLAUDE_ACCOUNT, token)
        except keychain.KeychainError as e:
            _set(provider, state="failed", message=f"Couldn't keep the sign-in in the Keychain: {e}")
            return
        finally:
            token = None
        config.save_settings({"claude_signed_in_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    st = status(provider)
    if st["signed_in"]:
        _set(provider, state="done", url=None, message=f"Signed in to {PROVIDERS[provider]['name']}")
    else:
        _set(provider, state="failed", message="The sign-in didn't finish. " + (st.get("detail") or _last_line(buf)))


def _last_line(text):
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not _SECRETISH.search(ln)
             and not _URL.search(ln)]
    return (lines[-1][:200] + ".") if lines else ""


def sign_out(provider):
    """Remove the pipeline's sign-in for this provider. Your own copies of these programs aren't touched."""
    p = program(provider)
    try:
        if provider == "claude":
            keychain.remove(CLAUDE_SERVICE, CLAUDE_ACCOUNT)
            config.save_settings({"claude_signed_in_at": ""})
        elif p and Path(p).is_file():
            args = [str(p), "logout"]
            subprocess.run(args, env=_env(provider), capture_output=True, text=True, timeout=60,
                           cwd=str(codex_home() if provider == "chatgpt" else google_home()))
    except (OSError, subprocess.SubprocessError, keychain.KeychainError) as e:
        return False, f"couldn't sign out: {e}"
    with _lock:
        _sessions.pop(provider, None)
    return True, None


def view():
    """What the Settings panel shows for each provider."""
    return {p: dict(status(p), session=session(p)) for p in PROVIDERS}


# ---------- keeping sign-ins out of what's sent ----------

# Anything shaped like a sign-in, whoever's it is: Anthropic tokens and keys, and JSON web tokens (OpenAI's sign-in).
SECRET_SHAPES = re.compile(rb"sk-ant-(?:oat|api|admin)\d{2}-[A-Za-z0-9_-]{20,}"
                           rb"|eyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}")


def _secret_values():
    """The sign-ins this Mac holds for frontier runs, as bytes, for matching only: never printed or returned."""
    vals = []
    try:
        t = claude_token()
        if t:
            vals.append(t.encode())
    except Exception:
        pass
    try:
        import json
        auth = json.loads((ROOT / "chatgpt" / "codex-home" / "auth.json").read_text())
        for k in ("access_token", "refresh_token", "id_token"):
            v = (auth.get("tokens") or {}).get(k)
            if isinstance(v, str) and len(v) >= 20:
                vals.append(v.encode())
        if isinstance(auth.get("OPENAI_API_KEY"), str) and len(auth["OPENAI_API_KEY"]) >= 20:
            vals.append(auth["OPENAI_API_KEY"].encode())
    except Exception:
        pass
    return vals


def find_secrets(blobs, shapes=True):
    """Which of blobs ({name: bytes}) hold a sign-in: one of this Mac's own, or (shapes) anything shaped like one.
    Returns the names with what was found (never the secret itself)."""
    values = _secret_values()
    found = []
    for name, data in blobs.items():
        if any(v in data for v in values):
            found.append({"file": name, "found": "one of this Mac's frontier sign-ins"})
        elif shapes and SECRET_SHAPES.search(data):
            found.append({"file": name, "found": "something shaped like a sign-in token"})
    return found
