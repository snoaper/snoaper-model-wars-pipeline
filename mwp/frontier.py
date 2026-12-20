"""Frontier models through your own subscriptions: ChatGPT (with Codex CLI), Claude (with Claude Code) and Google
(with Antigravity CLI).

Each program signs in its own way, started from the dashboard's Settings, and keeps its sign-in apart from your own
copy of that program:
- ChatGPT: Codex's own login, kept in the pipeline's Codex folder (data/frontier/chatgpt/codex-home/auth.json), not in
  your ~/.codex;
- Claude: Claude Code's `setup-token`, a one-year sign-in for scripts, kept in the macOS Keychain (service
  "model-wars-pipeline-claude") and never written to a file;
- Google: Antigravity's own login, run with the pipeline's own home folder (data/frontier/google/home).

Each plan can have several accounts. The first keeps the places above, and its id is the plan's own name
("chatgpt"); each one added after it ("chatgpt-2", "claude-3", "google-2") has places of its own: a Codex folder in
data/frontier/<plan>/accounts/<id>/, a Keychain entry "claude.ai-<n>", a home folder. Runs use one account at a time,
picked by usage.pick_account.

Nothing here prints, logs or sends a sign-in anywhere: what the dashboard sees is whether each is signed in, the sign-in
page's address while a sign-in is under way, and plain messages.
"""
import fcntl
import json
import os
import shutil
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

MAX_ACCOUNTS = 9   # per plan
_ACCOUNT = re.compile(r"(chatgpt|claude|google)(?:-([2-9]))?")


def provider_of(account):
    """chatgpt-2 → chatgpt. Raises ValueError for anything that isn't an account id."""
    m = _ACCOUNT.fullmatch(str(account or ""))
    if not m:
        raise ValueError("unknown account")
    return m.group(1)


def is_account(account):
    return bool(_ACCOUNT.fullmatch(str(account or "")))


def accounts(provider):
    """Every account of this plan, the first one first: [{"id", "label", "first"}]."""
    s = config.settings()
    extra = [a for a in (s.get("accounts") or {}).get(provider) or []
             if is_account(a) and a != provider and provider_of(a) == provider]
    labels = s.get("account_labels") or {}
    out = [{"id": provider, "first": True}] + [{"id": a, "first": False} for a in dict.fromkeys(extra)]
    for i, a in enumerate(out):
        a["label"] = str(labels.get(a["id"]) or f"Account {i + 1}")[:40]
    return out


def add_account(provider, label=None):
    """Make a place for another account of this plan (signed in next, by sign_in). Returns (id, why)."""
    if provider not in PROVIDERS:
        return None, "unknown plan"
    have = [a["id"] for a in accounts(provider)]
    if len(have) >= MAX_ACCOUNTS:
        return None, f"{PROVIDERS[provider]['name']} already has {MAX_ACCOUNTS} accounts"
    n = max([int(a.split("-")[1]) for a in have if "-" in a] + [1]) + 1
    acct = f"{provider}-{n}"
    s = config.settings()
    extra = dict(s.get("accounts") or {})
    extra[provider] = [a for a in extra.get(provider) or [] if a != acct] + [acct]
    ch = {"accounts": extra}
    if label and str(label).strip():
        ch["account_labels"] = dict(s.get("account_labels") or {}, **{acct: str(label).strip()[:40]})
    config.save_settings(ch)
    return acct, None


def rename_account(account, label):
    label = str(label or "").strip()[:40]
    if not is_account(account):
        return False, "unknown account"
    labels = dict(config.settings().get("account_labels") or {})
    if label:
        labels[account] = label
    else:
        labels.pop(account, None)
    config.save_settings({"account_labels": labels})
    return True, None


def remove_account(account):
    """Sign an added account out and remove it, with its folder. The first account of a plan can only be signed out."""
    if not is_account(account):
        return False, "unknown account"
    p = provider_of(account)
    if account == p:
        return False, "the first account can be signed out, not removed"
    ok, why = sign_out(account)
    if not ok:
        return ok, why
    s = config.settings()
    extra = dict(s.get("accounts") or {})
    extra[p] = [a for a in extra.get(p) or [] if a != account]
    drop = lambda key: {k: v for k, v in (s.get(key) or {}).items() if k != account}
    config.save_settings({"accounts": extra, "account_labels": drop("account_labels"), "usage_floors": drop("usage_floors"),
                          "account_signed_in_at": drop("account_signed_in_at")})
    shutil.rmtree(account_dir(account), ignore_errors=True)
    return True, None


def account_dir(account):
    """Where an account's sign-in and usage live: data/frontier/<plan> for the first, .../accounts/<id> for others."""
    p = provider_of(account)
    return ROOT / p if account == p else ROOT / p / "accounts" / account


def claude_key(account="claude"):
    """The Keychain account name for a Claude account's sign-in: claude.ai, then claude.ai-2, claude.ai-3 … (names the Keychain check accepts)"""
    provider_of(account)
    return CLAUDE_ACCOUNT if account == "claude" else f"{CLAUDE_ACCOUNT}-{account.split('-')[1]}"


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


def codex_home(account="chatgpt"):
    """The pipeline's own Codex folder for a ChatGPT account, with the sign-in kept in a file so a run can be given it."""
    home = account_dir(account) / "codex-home"
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home.parent, 0o700)
    os.chmod(home, 0o700)
    cfg = home / "config.toml"
    want = ('# Written by Model Wars Pipeline: the sign-in for ChatGPT runs.\n'
            'cli_auth_credentials_store = "file"\ncheck_for_update_on_startup = false\n')
    if not cfg.exists() or cfg.read_text() != want:
        cfg.write_text(want)
    return home


def google_home(account="google"):
    home = account_dir(account) / "home"
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    return home


def claude_home(account="claude"):
    home = account_dir(account) / "home"
    (home / "config").mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    return home


def program(provider):
    return {"chatgpt": config.CODEX_BIN, "claude": claude_bin(), "google": antigravity_bin()}[provider]


def _env(account):
    """The environment for an account's program (an account id, or a plan's name for its first account)."""
    provider = provider_of(account)
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8", "TERM": "xterm-256color",
           "USER": os.environ.get("USER", ""), "LOGNAME": os.environ.get("LOGNAME", "")}
    if provider == "chatgpt":
        env.update(HOME=str(codex_home(account).parent), CODEX_HOME=str(codex_home(account)))
    elif provider == "claude":
        h = claude_home(account)
        env.update(HOME=str(h), CLAUDE_CONFIG_DIR=str(h / "config"), DISABLE_TELEMETRY="1",
                   CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_AUTOUPDATER="1")
    else:
        env.update(HOME=str(google_home(account)))
    return env


def _home(account):
    p = provider_of(account)
    return {"chatgpt": codex_home, "claude": claude_home, "google": google_home}[p](account)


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


def claude_token(account="claude"):
    """A Claude account's sign-in, for a run only. Never print it or send it anywhere but Anthropic."""
    return keychain.get(CLAUDE_SERVICE, claude_key(account))


def has_sign_in(account):
    """Whether an account has a sign-in here, quickly and without asking its program (for picking a run's account)."""
    p = provider_of(account)
    if p == "chatgpt":
        return (codex_home(account) / "auth.json").is_file()
    if p == "claude":
        return keychain.has(CLAUDE_SERVICE, claude_key(account))
    return account_status(account)["signed_in"]


def status(provider):
    """Whether this plan is signed in (any of its accounts), without reading any secret out; its first account's
    details, plus every account's under "accounts"."""
    each = [dict(account_status(a["id"]), id=a["id"], label=a["label"], first=a["first"]) for a in accounts(provider)]
    out = dict(each[0], provider=provider, signed_in=any(a["signed_in"] for a in each), accounts=each)
    return out


def account_status(account):
    """Whether one account is signed in, without reading any secret out."""
    provider = provider_of(account)
    p = program(provider)
    out = {"provider": provider, **PROVIDERS[provider], "program": str(p) if p else None,
           "installed": bool(p and Path(p).is_file()), "signed_in": False, "detail": None}
    if not out["installed"]:
        out["detail"] = f"{PROVIDERS[provider]['cli']} isn't on this Mac"
        return out
    try:
        if provider == "claude":
            out["signed_in"] = keychain.has(CLAUDE_SERVICE, claude_key(account))
            s = config.settings()
            st = s.get("claude_signed_in_at") if account == "claude" else (s.get("account_signed_in_at") or {}).get(account)
            out["detail"] = f"signed in {st[:10]}" if out["signed_in"] and st else None
        elif provider == "chatgpt":
            if not (codex_home(account) / "auth.json").is_file():
                return out   # never signed in here: no need to ask Codex
            r = subprocess.run([str(p), "login", "status"], env=_env(account), capture_output=True, text=True,
                               timeout=30)
            text = (r.stdout + r.stderr).strip()
            out["signed_in"] = r.returncode == 0 and "chatgpt" in text.lower()
            out["detail"] = ("signed in with ChatGPT" if out["signed_in"]
                             else "signed in with an API key, not ChatGPT" if r.returncode == 0 and text else None)
        else:
            r = subprocess.run([str(p), "login", "--status"], env=_env(account), capture_output=True, text=True,
                               timeout=30, cwd=str(google_home(account)))
            out["signed_in"] = r.returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        out["detail"] = f"couldn't check: {type(e).__name__}"
    return out


# ---------- signing in: the program's own login, in a terminal of its own ----------

_lock = threading.Lock()
_sessions = {}


def session(account):
    with _lock:
        s = _sessions.get(account)
        return {k: v for k, v in s.items() if not k.startswith("_")} if s else None


def _set(account, **kw):
    if kw.get("state") in ("done", "failed", "cancelled"):
        kw["ended"] = time.time()   # the dashboard checks the sign-in again after this, not its 20-second-old answer
    with _lock:
        _sessions[account].update(kw)


def sign_in(account):
    """Start an account's own sign-in (an account id, or a plan's name for its first account). Your browser opens
    on its sign-in page; the dashboard shows the page's address too, in case it doesn't. Returns (ok, why)."""
    if not is_account(account) or account not in [a["id"] for a in accounts(provider_of(account))]:
        return False, "unknown account"
    provider = provider_of(account)
    p = program(provider)
    if not (p and Path(p).is_file()):
        return False, f"{PROVIDERS[provider]['cli']} isn't on this Mac"
    with _lock:
        if any(s["state"] in ("starting", "waiting") for a, s in _sessions.items() if provider_of(a) == provider):
            # one at a time per plan: the sign-in page signs in whoever the browser is signed in as
            return False, f"a {PROVIDERS[provider]['name']} sign-in is already under way"
        _sessions[account] = {"state": "starting", "url": None, "message": "Starting the sign-in …",
                              "started": time.time(), "takes_code": provider == "claude", "_fd": None, "_pid": None}
    argv = {"chatgpt": [str(p), "login"], "claude": [str(p), "setup-token"], "google": [str(p), "login"]}[provider]
    threading.Thread(target=_drive, args=(account, argv), daemon=True).start()
    return True, None


def send_code(account, code):
    """Pass a code from the sign-in page to the program, for a sign-in that asks for one."""
    code = (code or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9#._~+/=-]{4,600}", code):
        return False, "that doesn't look like a sign-in code"
    with _lock:
        s = _sessions.get(account)
        fd = s and s.get("_fd")
        if not (s and fd and s["state"] == "waiting"):
            return False, "no sign-in is waiting for a code"
    os.write(fd, code.encode() + b"\r")
    return True, None


def cancel(account):
    with _lock:
        s = _sessions.get(account)
        pid = s and s.get("_pid")
    if pid:
        try:
            os.killpg(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    if s:
        _set(account, state="cancelled", message="Sign-in cancelled")
    return True, None


def _drive(account, argv):
    provider = provider_of(account)
    cwd, env_ = str(_home(account)), _env(account)
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execve(argv[0], argv, env_)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 60, 500, 0, 0))   # wide, so nothing is wrapped
    _set(account, _fd=fd, _pid=pid, state="waiting",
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
                        _set(account, url=u.rstrip(".,)"))
                buf = _TOKEN.sub("[sign-in]", buf)[-20000:]   # never keep the token in what's read
            try:
                done, _ = os.waitpid(pid, os.WNOHANG)
            except ChildProcessError:
                done = pid
            if done:
                break
        else:
            os.killpg(pid, signal.SIGTERM)
            _set(account, state="failed", message="The sign-in took longer than 15 minutes, so it was stopped")
            return
    finally:
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
        os.close(fd)
        _set(account, _fd=None, _pid=None)
    if session(account)["state"] == "cancelled":
        return
    if provider == "claude":
        if not token:
            _set(account, state="failed", message="Claude Code finished without a sign-in. " + _last_line(buf))
            return
        try:
            keychain.put(CLAUDE_SERVICE, claude_key(account), token)
        except keychain.KeychainError as e:
            _set(account, state="failed", message=f"Couldn't keep the sign-in in the Keychain: {e}")
            return
        finally:
            token = None
        at = time.strftime("%Y-%m-%dT%H:%M:%S")
        config.save_settings({"claude_signed_in_at": at} if account == "claude" else
                             {"account_signed_in_at": dict(config.settings().get("account_signed_in_at") or {},
                                                           **{account: at})})
    st = account_status(account)
    label = next((a["label"] for a in accounts(provider) if a["id"] == account), "")
    if st["signed_in"]:
        _set(account, state="done", url=None, message=f"Signed in to {PROVIDERS[provider]['name']}"
             + (f" ({label})" if len(accounts(provider)) > 1 else ""))
    else:
        _set(account, state="failed", message="The sign-in didn't finish. " + (st.get("detail") or _last_line(buf)))


def _last_line(text):
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not _SECRETISH.search(ln)
             and not _URL.search(ln)]
    return (lines[-1][:200] + ".") if lines else ""


def sign_out(account):
    """Remove the pipeline's sign-in for this account. Your own copies of these programs aren't touched."""
    if not is_account(account):
        return False, "unknown account"
    provider = provider_of(account)
    p = program(provider)
    try:
        if provider == "claude":
            keychain.remove(CLAUDE_SERVICE, claude_key(account))
            if account == "claude":
                config.save_settings({"claude_signed_in_at": ""})
        elif p and Path(p).is_file():
            args = [str(p), "logout"]
            subprocess.run(args, env=_env(account), capture_output=True, text=True, timeout=60, cwd=str(_home(account)))
    except (OSError, subprocess.SubprocessError, keychain.KeychainError) as e:
        return False, f"couldn't sign out: {e}"
    with _lock:
        _sessions.pop(account, None)
    return True, None


def view():
    """What the Settings panel shows for each plan: its first account's details, plus every account's."""
    out = {}
    for p in PROVIDERS:
        st = status(p)
        st["accounts"] = [dict(a, session=session(a["id"])) for a in st["accounts"]]
        out[p] = dict(st, session=session(p))
    return out


# ---------- keeping sign-ins out of what's sent ----------

# Anything shaped like a sign-in, whoever's it is: Anthropic tokens and keys, and JSON web tokens (OpenAI's sign-in).
SECRET_SHAPES = re.compile(rb"sk-ant-(?:oat|api|admin)\d{2}-[A-Za-z0-9_-]{20,}"
                           rb"|eyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}")


def _secret_values():
    """The sign-ins this Mac holds for frontier runs, as bytes, for matching only: never printed or returned."""
    vals = []
    for a in accounts("claude"):
        try:
            t = claude_token(a["id"])
            if t:
                vals.append(t.encode())
        except Exception:
            pass
    for a in accounts("chatgpt"):
        try:
            auth = json.loads((account_dir(a["id"]) / "codex-home" / "auth.json").read_text())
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
