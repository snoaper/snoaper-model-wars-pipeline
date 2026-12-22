"""Publishing to your own Cloudflare account, in four steps (dashboard Settings > Publishing). Optional: the pipeline
runs and keeps every result on this Mac without any of it.

1. Node. Cloudflare's setup tool, wrangler, runs on Node, so it has to be installed.
2. Sign in. `wrangler login` opens Cloudflare's own sign-in page in the browser. Nothing is copied or pasted.
3. Set up. Makes the storage (an R2 bucket and a D1 database), deploys the Worker on the account's free workers.dev
   address in standalone mode (it serves your results page itself, so no website is needed), and makes the upload
   token. The token goes into the Keychain; the Worker gets only its fingerprint.
4. Test and turn on. Reads the upload API with the token, the catalog and the results page, then turns uploading on.

Steps 2 to 4 run in the background; status() says where each one is. Every step can be run again: what exists is
reused, so a step that stopped halfway is simply pressed again.
"""
import glob
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config, keychain

NAME = "model-wars-results"          # the Worker, R2 bucket and D1 database it makes
WRANGLER = "wrangler@4.176.0"        # the version this was tested with
NODE_MIN = 20
WORKER_DIR = config.PROJECT / "site-worker"
SITE_CONFIG = WORKER_DIR / "wrangler.standalone.local.toml"   # made by step 3; Git ignores *.local.toml
WORK_DIR = config.DATA / "cloudflare"                         # where wrangler runs, away from any config file
LOG = config.LOGS / "cloudflare-setup.log"
API_PATH = "/api/model-wars/runs"
CATALOG_PATH = "/model-wars/catalog.json"
DASH = "https://dash.cloudflare.com/"


class SetupError(RuntimeError):
    pass


# ---------- step 1: Node ----------

def _node_candidates():
    home = str(Path.home())
    found = [shutil.which("npx")]
    found += ["/opt/homebrew/bin/npx", "/usr/local/bin/npx", home + "/.local/lib/node/bin/npx",
              home + "/.local/bin/npx", home + "/.volta/bin/npx"]
    found += sorted(glob.glob(home + "/.nvm/versions/node/*/bin/npx"), reverse=True)
    return [p for p in found if p]


def node():
    """{"ok", "npx", "version", "why"}: the first npx found, with the version of the node beside it."""
    for npx in _node_candidates():
        if not os.access(npx, os.X_OK):
            continue
        node_bin = os.path.join(os.path.dirname(npx), "node")
        try:
            v = subprocess.run([node_bin, "--version"], capture_output=True, text=True, timeout=20).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            continue
        m = re.match(r"v(\d+)\.", v)
        if not m:
            continue
        if int(m.group(1)) < NODE_MIN:
            return {"ok": False, "npx": npx, "version": v,
                    "why": f"Node {v} is too old for Cloudflare's tool: install Node {NODE_MIN} or newer"}
        return {"ok": True, "npx": npx, "version": v, "why": None}
    return {"ok": False, "npx": None, "version": None, "why": "Node isn't installed"}


# ---------- running wrangler ----------

def _env(npx, account_id=None):
    env = {
        "HOME": str(Path.home()),
        "PATH": os.path.dirname(npx) + ":/usr/bin:/bin:/usr/sbin:/sbin",
        "WRANGLER_SEND_METRICS": "false",
        "WRANGLER_HIDE_BANNER": "true",
        "NO_COLOR": "1",
        "FORCE_COLOR": "0",
        "LANG": "en_US.UTF-8",
    }
    if account_id:
        env["CLOUDFLARE_ACCOUNT_ID"] = account_id
    return env


def _log(text):
    try:
        config.LOGS.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text.rstrip() + "\n")
    except OSError:
        pass


def wrangler(args, account_id=None, timeout=600, npx=None):
    """Run `npx wrangler ...` with no terminal attached. Returns (exit code, stdout, stderr)."""
    npx = npx or node()["npx"]
    if not npx:
        raise SetupError("Node isn't installed")
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    cmd = [npx, "--yes", WRANGLER] + list(args)
    _log("$ wrangler " + " ".join(args))
    try:
        p = subprocess.run(cmd, cwd=WORK_DIR, env=_env(npx, account_id), stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        _log("  timed out")
        raise SetupError("Cloudflare's tool took too long. Press the button again.")
    _log((p.stdout or "")[-4000:] + (p.stderr or "")[-4000:] + f"  (exit {p.returncode})")
    return p.returncode, p.stdout or "", p.stderr or ""


def _explain(out):
    """A plain sentence for the Cloudflare errors people hit, else the tool's own last line."""
    low = out.lower()
    if "enable r2" in low or "10042" in low:
        return ("Turn on R2 in your Cloudflare dashboard first (R2 Object Storage, then Get started; the free plan "
                "is enough, but Cloudflare asks for a payment method). Then press Set up again.")
    if "workers.dev subdomain" in low or "register a workers.dev" in low:
        return ("Your Cloudflare account doesn't have its free workers.dev address yet. Open Workers & Pages in your "
                "Cloudflare dashboard once to pick one, then press Set up again.")
    if "not logged in" in low or "not authenticated" in low or "authentication error" in low:
        return "Cloudflare says you're not signed in. Do step 2 again."
    if "more than one account" in low:
        return "Your sign-in has more than one Cloudflare account: pick one in step 2."
    lines = [l.strip() for l in out.splitlines() if l.strip() and not set(l.strip()) <= set("─━-═ ")]
    tail = lines[-1] if lines else "no output"
    return "Cloudflare's tool stopped: " + re.sub(r"\s+", " ", tail)[:300]


# ---------- step 2: sign in ----------

_who = {"at": 0.0, "value": None}


def whoami(fresh=False):
    """{"signed_in", "accounts": [{"id", "name"}]}, kept for a minute (it asks Cloudflare)."""
    if not fresh and _who["value"] is not None and time.time() - _who["at"] < 60:
        return _who["value"]
    n = node()
    if not n["ok"]:
        return {"signed_in": False, "accounts": []}
    try:
        code, out, _ = wrangler(["whoami", "--json"], timeout=180, npx=n["npx"])
        d = json.loads(out[out.index("{"):]) if "{" in out else {}
    except (SetupError, ValueError):
        d = {}
    value = {"signed_in": bool(d.get("loggedIn")),
             "accounts": [{"id": a.get("id"), "name": a.get("name")} for a in d.get("accounts") or []
                          if re.fullmatch(r"[0-9a-f]{32}", str(a.get("id") or ""))]}
    _who.update(at=time.time(), value=value)
    return value


def chosen_account(who=None):
    """The account to use: the one picked in Settings if it's still there, else the only one."""
    who = who or whoami()
    picked = config.settings()["cloudflare_account_id"]
    ids = [a["id"] for a in who["accounts"]]
    if picked in ids:
        return picked
    return ids[0] if len(ids) == 1 else None


def sign_in(progress):
    progress("Opening Cloudflare's sign-in page in your browser. Approve it there, then come back.")
    code, out, err = wrangler(["login"], timeout=600)
    _who["value"] = None
    who = whoami(fresh=True)
    if not who["signed_in"]:
        raise SetupError("The sign-in wasn't finished. Press Sign in again." if code else _explain(out + err))
    if len(who["accounts"]) == 1:
        config.save_settings({"cloudflare_account_id": who["accounts"][0]["id"]})
    progress("Signed in.")


# ---------- step 3: set up ----------

def _worker_config(account_id, database_id, token_sha):
    s = config.settings()
    q = json.dumps   # TOML basic strings take JSON string escapes
    return "\n".join([
        "# Made by Snoaper Model Wars Pipeline (Settings > Publishing > My own Cloudflare). Not part of the repo.",
        "# The Worker in standalone mode: your results page, the upload API and every build, on workers.dev.",
        f"name = {q(NAME)}",
        'main = "index.js"',
        'compatibility_date = "2026-11-01"',
        f"account_id = {q(account_id)}",
        "workers_dev = true",
        "preview_urls = false",
        "",
        "[vars]",
        'STANDALONE = "1"',
        f"ROUNDS_FROM = {q(s['prompts_from'])}",
        f"UPLOAD_TOKEN_SHA256 = {q(token_sha)}",
        "",
        "[[r2_buckets]]",
        'binding = "BUCKET"',
        f"bucket_name = {q(NAME)}",
        "",
        "[[d1_databases]]",
        'binding = "DB"',
        f"database_name = {q(NAME)}",
        f"database_id = {q(database_id)}",
        "",
        "# Rooms, where people play a build together (docs/UPLOAD.md). The migration stays as it is.",
        "[[durable_objects.bindings]]",
        'name = "ROOMS"',
        'class_name = "Room"',
        "",
        "[[migrations]]",
        'tag = "rooms-1"',
        'new_sqlite_classes = ["Room"]',
        "",
    ])


def _database_id(account_id):
    code, out, err = wrangler(["d1", "list", "--json"], account_id)
    if code:
        raise SetupError(_explain(out + err))
    try:
        rows = json.loads(out[out.index("["):])
    except ValueError:
        raise SetupError("Couldn't read the list of D1 databases from Cloudflare's tool")
    for r in rows:
        if r.get("name") == NAME and re.fullmatch(r"[0-9a-f-]{36}", str(r.get("uuid") or "")):
            return r["uuid"]
    return None


def _token_for_retry():
    """The token made by an earlier Set up, if the Keychain still has it for the same address."""
    host = urllib.parse.urlsplit(config.settings()["cloudflare_url"]).hostname
    if host and keychain.has(keychain.UPLOAD_SERVICE, host):
        return keychain.get(keychain.UPLOAD_SERVICE, host)
    return None


def set_up(progress):
    who = whoami()
    if not who["signed_in"]:
        raise SetupError("Sign in to Cloudflare first (step 2).")
    account = chosen_account(who)
    if not account:
        raise SetupError("Pick which Cloudflare account to use (step 2).")

    progress("Making the storage for your builds (R2)…")
    code, out, err = wrangler(["r2", "bucket", "create", NAME], account)
    if code and "already exists" not in (out + err).lower() and "10004" not in out + err:
        raise SetupError(_explain(out + err))

    progress("Making the database for your results (D1)…")
    db = _database_id(account)
    if not db:
        code, out, err = wrangler(["d1", "create", NAME], account)
        if code:
            raise SetupError(_explain(out + err))
        db = _database_id(account)
        if not db:
            raise SetupError("The D1 database was made but couldn't be found again. Press Set up again.")

    token = _token_for_retry() or secrets.token_hex(32)
    digest = hashlib.sha256(token.encode()).hexdigest()
    SITE_CONFIG.write_text(_worker_config(account, db, digest), encoding="utf-8")

    code, out, err = wrangler(["d1", "execute", NAME, "--remote", "-y", "--file", str(WORKER_DIR / "schema.sql"),
                               "-c", str(SITE_CONFIG)], account)
    if code:
        raise SetupError(_explain(out + err))

    progress("Putting your results site on Cloudflare (the Worker)…")
    code, out, err = wrangler(["deploy", "-c", str(SITE_CONFIG)], account)
    if code:
        raise SetupError(_explain(out + err))
    m = re.search(r"https://" + re.escape(NAME) + r"\.[a-z0-9-]+\.workers\.dev", out + err)
    if not m:
        raise SetupError("The Worker was deployed, but its workers.dev address wasn't in the tool's output. "
                         "Press Set up again.")
    url = m.group(0)
    host = urllib.parse.urlsplit(url).hostname

    progress("Keeping the upload token in your Keychain…")
    keychain.put(keychain.UPLOAD_SERVICE, host, token)
    config.save_settings({
        "publish": "cloudflare", "cloudflare_account_id": account, "cloudflare_url": url,
        "upload_endpoint": url + API_PATH, "upload_catalog": url + CATALOG_PATH, "site_page": url + "/",
        "upload_token_sha256": digest, "upload_token_set_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "upload_on": False,
    })
    progress("Your results site is up at " + url + "/")


# ---------- step 4: test and turn on ----------

def _get(url, token=None, timeout=30):
    h = {"user-agent": "model-wars-pipeline", "cache-control": "no-cache"}
    if token:
        h["authorization"] = "Bearer " + token
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        return None, str(getattr(e, "reason", e)).encode()


def test_and_turn_on(progress, wait_s=90):
    s = config.settings()
    url = s["cloudflare_url"]
    host = urllib.parse.urlsplit(url).hostname
    if not url or not host:
        raise SetupError("Set up your results site first (step 3).")
    token = keychain.get(keychain.UPLOAD_SERVICE, host) if keychain.has(keychain.UPLOAD_SERVICE, host) else None
    if not token:
        raise SetupError("The upload token is missing from the Keychain. Press Set up again to make a new one.")
    progress("Checking your results site…")
    deadline = time.time() + wait_s
    while True:
        code, body = _get(url + API_PATH, token)
        if code == 200 or code in (401, 503) or time.time() > deadline:
            break
        progress("Waiting for Cloudflare to start your new address (this can take a minute)…")
        time.sleep(5)
    if code is None or code >= 500 and code != 503:
        raise SetupError("Your site isn't answering yet. Cloudflare can take a few minutes for a new address; "
                         "press Test again shortly.")
    if code in (401, 503):
        raise SetupError("Your site doesn't accept this Mac's upload token. Press Set up again to fix it.")
    if code != 200:
        raise SetupError(f"The upload address answered {code}. Press Set up again.")
    code, body = _get(url + CATALOG_PATH)
    try:
        ok = code == 200 and isinstance(json.loads(body).get("rounds"), list)
    except ValueError:
        ok = False
    if not ok:
        raise SetupError("Your site can't read the round prompts yet. Check Prompts from in Settings, then press "
                         "Test again.")
    code, _ = _get(url + "/")
    if code != 200:
        raise SetupError(f"Your results page answered {code}. Press Set up again.")
    config.save_settings({"publish": "cloudflare", "upload_on": True})
    progress("Uploading is on. Finished runs will appear at " + url + "/")


# ---------- the background job and the panel's view ----------

_job = {"step": None, "running": False, "message": "", "error": None, "done": None, "at": 0.0}
_lock = threading.Lock()
STEPS = {"signin": sign_in, "setup": set_up, "test": test_and_turn_on}


def start(step):
    """Start a step in the background. Returns (ok, why)."""
    if step not in STEPS:
        return False, "no such step"
    with _lock:
        if _job["running"]:
            return False, "a step is already running"
        _job.update(step=step, running=True, message="Starting…", error=None, done=None, at=time.time())

    def progress(msg):
        with _lock:
            _job["message"] = msg

    def run():
        try:
            n = node()
            if not n["ok"]:
                raise SetupError(n["why"] + ". Do step 1 first.")
            STEPS[step](progress)
            with _lock:
                _job.update(running=False, done=step)
        except (SetupError, keychain.KeychainError) as e:
            with _lock:
                _job.update(running=False, error=str(e))
        except Exception as e:   # anything unexpected still ends the job, with a reason
            _log(f"unexpected: {type(e).__name__}: {e}")
            with _lock:
                _job.update(running=False, error=f"Something went wrong ({type(e).__name__}). The details are in "
                                                 "data/logs/cloudflare-setup.log.")
    threading.Thread(target=run, daemon=True).start()
    return True, None


def status(fresh=False):
    """What the Publishing steps show. Asks Cloudflare who is signed in (kept for a minute) unless Node is missing."""
    s = config.settings()
    n = node()
    who = whoami(fresh=fresh) if n["ok"] else {"signed_in": False, "accounts": []}
    host = urllib.parse.urlsplit(s["cloudflare_url"]).hostname
    site_ok = bool(s["cloudflare_url"] and host and keychain.has(keychain.UPLOAD_SERVICE, host)
                   and s["upload_endpoint"] == s["cloudflare_url"] + API_PATH)
    with _lock:
        job = dict(_job)
    return {
        "node": {"ok": n["ok"], "version": n["version"], "why": n["why"]},
        "signin": {"ok": who["signed_in"] and bool(chosen_account(who)), "signed_in": who["signed_in"],
                   "accounts": who["accounts"], "account_id": chosen_account(who) if who["signed_in"] else None},
        "site": {"ok": site_ok, "url": s["cloudflare_url"] or None},
        "live": {"ok": site_ok and s["publish"] == "cloudflare" and bool(s["upload_on"])},
        "job": {"step": job["step"], "running": job["running"], "message": job["message"], "error": job["error"],
                "done": job["done"]},
    }


def pick_account(account_id):
    who = whoami()
    if account_id not in [a["id"] for a in who["accounts"]]:
        return False, "that account isn't one your sign-in can use"
    config.save_settings({"cloudflare_account_id": account_id})
    return True, None
