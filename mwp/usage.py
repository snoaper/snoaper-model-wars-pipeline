"""Usage for Settings: what each signed-in plan has used and has left, and the tokens the pipeline's runs used on it.

- ChatGPT: Codex reports the plan's limits itself (its app server's account/rateLimits/read): each window's share used,
  when it resets, and any credit balance. Read live, at most every five minutes unless asked again.
- Claude: the pipeline's sign-in is a run-only token, which Anthropic's usage page refuses (it needs profile access).
  Claude Code reports the plan's limits during every run instead (its rate_limit_event); the latest is kept here.
- Google: Antigravity's own `usage` command, once signed in.
- Hugging Face: the account and the token's name and permission (whoami), never the token itself.
- Tokens used: every run's tokens from the ledger, for each plan: today, the last 7 days and all time.

A plan can have several accounts (frontier.accounts): each has its own reading, floor and tokens used, keyed by its
account id (the first account's id is the plan's name, so "chatgpt" is still ChatGPT's first account). A run uses the
signed-in account whose usage resets soonest, of those not under their floor or held (pick_account).

Nothing here returns a sign-in or a token.
"""
import datetime as dt
import json
import os
import re
import select
import subprocess
import threading
import time
import urllib.error
import urllib.request

from . import config, frontier, keychain

TTL_S = 300
CLAUDE_FILE = frontier.ROOT / "claude" / "usage.json"   # the first Claude account's; claude_file() for any
HOLDS_FILE = frontier.ROOT / "holds.json"               # accounts held back after a limit or a refused sign-in
PLANS = {"free": "Free", "go": "Go", "plus": "Plus", "pro": "Pro", "promax": "Pro Max", "team": "Team",
         "business": "Business", "enterprise": "Enterprise", "edu": "Edu"}
WINDOWS = {"five_hour": "5-hour window", "seven_day": "This week", "seven_day_opus": "This week, Opus models",
           "seven_day_sonnet": "This week, Sonnet models"}
_cache, _lock = {}, threading.Lock()


class UsageError(Exception):
    pass


def window_name(key=None, mins=None):
    if key in WINDOWS:
        return WINDOWS[key]
    if mins:
        mins = int(mins)
        if mins == 10080:
            return "This week"
        if mins % 1440 == 0:
            return "Today" if mins == 1440 else f"{mins // 1440}-day window"
        if mins % 60 == 0:
            return f"{mins // 60}-hour window"
        return f"{mins}-minute window"
    return str(key or "Limit").replace("_", " ").capitalize()


def _clean(e):
    msg = str(e)[:200] or type(e).__name__
    return "couldn't read it" if frontier._SECRETISH.search(msg) else msg


def _cached(key, fn, fresh, since=0):
    """fn's answer, kept TTL_S seconds; asked again when fresh, or when the sign-in changed after it was kept (since)."""
    now = time.time()
    with _lock:
        hit = _cache.get(key)
        if hit and not fresh and now - hit[0] < TTL_S and hit[0] >= since:
            return hit[1]
    try:
        value = fn()
    except Exception as e:  # a slow or missing source shows as a short message, never as a broken Settings panel
        value = {"error": _clean(e)}
    with _lock:
        _cache[key] = (now, value)
    return value


def forget(key):
    with _lock:
        _cache.pop(key, None)


# ---------- ChatGPT, through Codex ----------

def _codex_rate_limits(timeout=25, account="chatgpt"):
    """Codex's account/rateLimits/read answer, asked of its app server with one of the pipeline's ChatGPT sign-ins."""
    p = subprocess.Popen([str(frontier.program("chatgpt")), "app-server"], env=frontier.env(account),
                         cwd=str(frontier.codex_home(account)), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.DEVNULL, text=True, bufsize=1)
    deadline = time.time() + timeout

    def send(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def answer(want):
        while time.time() < deadline:
            ready, _, _ = select.select([p.stdout], [], [], 0.5)
            if not ready:
                continue
            line = p.stdout.readline()
            if not line:
                break
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("id") == want:
                if o.get("error"):
                    raise UsageError(str((o["error"] or {}).get("message") or "Codex refused")[:200])
                return o.get("result") or {}
        raise UsageError("Codex didn't answer in time")

    try:
        send({"method": "initialize", "id": 0, "params": {"clientInfo": {
            "name": "model-wars-pipeline", "title": "Model Wars Pipeline", "version": "1"}}})
        answer(0)
        send({"method": "initialized"})
        send({"method": "account/rateLimits/read", "id": 1})
        return answer(1)
    finally:
        p.terminate()
        try:
            p.wait(5)
        except subprocess.TimeoutExpired:
            p.kill()


def chatgpt_from(r):
    rl = r.get("rateLimits") or {}
    windows = []

    def add(limit, prefix="", model=None):
        for k in ("primary", "secondary"):
            w = limit.get(k)
            if w:
                windows.append({"name": prefix + window_name(mins=w.get("windowDurationMins")),
                                "used_pct": w.get("usedPercent"), "resets_at": w.get("resetsAt"),
                                **({"model": model} if model else {})})
    add(rl)
    for lid, other in (r.get("rateLimitsByLimitId") or {}).items():
        if lid != rl.get("limitId") and isinstance(other, dict):
            add(other, f"{other.get('limitName') or lid}: ", model=other.get("normalModelSlug") or other.get("limitName") or lid)
    c = rl.get("credits") or {}
    credits = None
    if c.get("unlimited"):
        credits = {"unlimited": True}
    elif c.get("hasCredits") and c.get("balance") is not None:
        credits = {"balance": round(float(c["balance"]), 2)}
    plan = rl.get("planType")
    return {"plan": PLANS.get(plan, str(plan).capitalize()) if plan else None, "windows": windows, "credits": credits,
            "limit_reached": bool(rl.get("rateLimitReachedType")) or r.get("ordinaryUsageAllowed") is False,
            "as_of": time.time(), "from": "ChatGPT, through Codex"}


def chatgpt(account="chatgpt"):
    return chatgpt_from(_codex_rate_limits(account=account))


# ---------- Claude, from Claude Code's own reports during runs ----------

def claude_file(account="claude"):
    return CLAUDE_FILE if account == "claude" else frontier.account_dir(account) / "usage.json"


def note_claude(info, at=None, model=None, account="claude"):
    """Keep the plan's limits that Claude Code reported in a run (its rate_limit_event's rate_limit_info), with the
    model the run used: a limit some models have to themselves is that model's. Kept for the account the run used."""
    if not isinstance(info, dict):
        return
    path = claude_file(account)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"at": at or time.time(), "info": info, "model": model}))
    os.replace(tmp, path)


def model_name(model_id):
    """claude-fable-5-2 → Claude Fable 5.2."""
    parts = str(model_id or "").split("-")
    words, nums = [w for w in parts if not w.isdigit()], [w for w in parts if w.isdigit()]
    return " ".join(w.capitalize() for w in words) + (" " + ".".join(nums) if nums else "")


def _pct(u):
    """Claude Code gives each window's use as a share (0.5 is half); a value over 1 is taken as a percentage."""
    if u is None:
        return None
    u = float(u)
    return round(u * 100 if u <= 1 else u, 1)


def claude(account="claude"):
    try:
        d = json.loads(claude_file(account).read_text())
    except (OSError, ValueError):
        return {"windows": [], "as_of": None, "from": None,
                "note": "Shows after the first Claude run: Claude Code reports the plan's limits while it runs."}
    info = d.get("info") or {}
    order = ["five_hour", "seven_day", "seven_day_opus", "seven_day_sonnet"]
    unified = dict(info.get("unifiedWindows") or {})
    claimed = (info.get("usageScopes") or {}).get("claimed")
    # A model with a weekly limit of its own: the scope the run counted toward ("claimed"), shown under that model's
    # name. seven_day_overage_included is that same limit seen as a window, so it isn't shown twice.
    own = unified.pop("seven_day_overage_included", None)
    windows = [{"name": ("This week, all models" if k == "seven_day" and (claimed or own) else window_name(key=k)),
                "used_pct": _pct(w.get("utilization")), "resets_at": w.get("resetsAt"), "status": w.get("status")}
               for k, w in sorted(unified.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else 99)
               if isinstance(w, dict)]
    mine = claimed or own
    if isinstance(mine, dict):
        who = model_name(d["model"]) + "'s own limit" if d.get("model") else "the model's own limit"
        windows.append({"name": "This week, " + who, "used_pct": _pct(mine.get("utilization")),
                        "resets_at": mine.get("resets_at", mine.get("resetsAt")),
                        "status": "rejected" if mine.get("at_limit") else mine.get("status", "allowed"),
                        "model": d.get("model") or "an unknown model"})
    if not windows and info.get("rateLimitType"):
        windows = [{"name": window_name(key=info["rateLimitType"]), "used_pct": None, "resets_at": info.get("resetsAt"),
                    "status": info.get("status")}]
    extra = info.get("overageStatus")
    return {"windows": windows, "limit_reached": info.get("status") == "rejected",
            "extra_usage": None if extra is None else ("in use" if info.get("isUsingOverage")
                                                       else "off" if extra == "rejected" else "available"),
            "as_of": d.get("at"), "from": "Claude Code, during the last Claude run"}


# ---------- Google, through Antigravity ----------

_NAME_KEYS = ("displayName", "modelName", "label", "quotaName", "metric", "name", "model", "id")
_MODEL_KEYS = {"displayName", "modelName", "model"}
_RESET_KEYS = ("resetTime", "resetsAt", "resetAt", "reset_time", "resets_at", "reset_at")


def _when(v):
    if isinstance(v, (int, float)):
        return v / 1000 if v > 1e12 else v
    if isinstance(v, str):
        try:
            return dt.datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def quota_windows(data, limit=12):
    """Quota entries anywhere in Antigravity's JSON: each one's name, share used and reset time, where it says."""
    out = []

    def used_of(o):
        if o.get("remainingFraction", o.get("remaining_fraction")) is not None:
            return round((1 - float(o.get("remainingFraction", o.get("remaining_fraction")))) * 100, 1)
        for k in ("usedPercent", "used_percent", "usagePercent", "percentUsed"):
            if o.get(k) is not None:
                return round(float(o[k]), 1)
        if o.get("utilization") is not None:
            return _pct(o["utilization"])
        lim = o.get("limit")
        if isinstance(lim, (int, float)) and lim > 0:
            if isinstance(o.get("remaining"), (int, float)):
                return round((lim - o["remaining"]) / lim * 100, 1)
            if isinstance(o.get("used"), (int, float)):
                return round(o["used"] / lim * 100, 1)
        return None

    def walk(o, label, model=None):
        if len(out) >= limit:
            return
        if isinstance(o, dict):
            own = next((str(o[k]) for k in _NAME_KEYS if isinstance(o.get(k), str) and o[k]), None)
            name = own or label
            # a quota that names its model (here or in the entry it sits in) is that model's; one named only by its
            # key applies to every model
            if own and _MODEL_KEYS & set(o) and own.lower() not in ("quota", "total", "overall"):
                model = own
            try:
                used = used_of(o)
            except (TypeError, ValueError):
                used = None
            if used is not None:
                reset = next((_when(o[k]) for k in _RESET_KEYS if o.get(k) is not None), None)
                out.append({"name": name or "Quota", "used_pct": max(0.0, min(100.0, used)), "resets_at": reset,
                            **({"model": model} if model else {})})
                return
            for k, v in o.items():
                walk(v, name if name != label else str(k), model)
        elif isinstance(o, list):
            for v in o:
                walk(v, label, model)
    walk(data, None)
    return out


_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def google(account="google"):
    prog = frontier.program("google")
    run = lambda *a: subprocess.run([str(prog), "usage", *a], env=frontier.env(account),
                                    cwd=str(frontier.google_home(account)), capture_output=True, text=True, timeout=40)
    r = run("--json")
    if r.returncode != 0:
        lines = [l.strip() for l in _ANSI.sub("", r.stderr + r.stdout).splitlines() if l.strip()]
        raise UsageError(lines[-1][:200] if lines else "Antigravity couldn't read the usage")
    try:
        windows = quota_windows(json.loads(r.stdout))
    except ValueError:
        windows = []
    lines = []
    if not windows:
        t = run()
        lines = [l.rstrip() for l in _ANSI.sub("", t.stdout).splitlines() if l.strip()][:12]
    return {"windows": windows, "lines": lines, "as_of": time.time(), "from": "Google, through Antigravity"}


# ---------- Hugging Face ----------

def huggingface():
    token = keychain.hf_token()
    if not token:
        return None
    req = urllib.request.Request("https://huggingface.co/api/whoami-v2",
                                 headers={"Authorization": "Bearer " + token, "user-agent": "model-wars-pipeline"})
    token = None
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise UsageError("Hugging Face refused the token" if e.code in (401, 403) else f"Hugging Face answered {e.code}")
    access = ((d.get("auth") or {}).get("accessToken")) or {}
    role = access.get("role")
    return {"account": d.get("name"), "plan": "PRO" if d.get("isPro") else "Free",
            "orgs": len(d.get("orgs") or []),
            "token": {"name": access.get("displayName"),
                      "permission": {"read": "read", "write": "write", "fineGrained": "fine-grained"}.get(role, role)},
            "as_of": time.time(), "from": "Hugging Face"}


# ---------- tokens the pipeline's runs used, from the ledger ----------

def tokens_used(engine, now=None, ledger=None, account=None):
    """{"today", "week", "all"}: each {"runs", "tokens"} for this engine's runs (today is this Mac's calendar day).
    With account, only that account's runs (a run from before accounts were kept counts as the first account's)."""
    now = now or time.time()
    path = ledger or config.LEDGER
    runs, figures = {}, {}
    try:
        lines = open(path).read().splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        if e.get("event") == "figures" and e.get("run_id"):
            figures[e["run_id"]] = (e.get("tokens") or {}).get("total")
        elif "event" not in e and e.get("engine") == engine and e.get("run_id") \
                and (account is None or (e.get("account") or engine) == account):
            runs[e["run_id"]] = e
    today = dt.datetime.fromtimestamp(now).date()
    out = {k: {"runs": 0, "tokens": 0} for k in ("today", "week", "all")}
    for rid, e in runs.items():
        total = figures.get(rid)
        if total is None:
            total = (e.get("tokens") or {}).get("total")
        at = _when(e.get("at")) or now
        spans = ["all"] + (["week"] if now - at <= 7 * 86400 else []) + \
            (["today"] if dt.datetime.fromtimestamp(at).date() == today else [])
        for s in spans:
            out[s]["runs"] += 1
            out[s]["tokens"] += int(total or 0)
    return out


# ---------- the floor: a plan's models aren't used once too little is left ----------

def floor_for(account):
    """An account's floor: Settings' usage_floor_<plan> for a plan's first account, usage_floors for the others."""
    s = config.settings()
    try:
        if frontier.is_account(account) and account != frontier.provider_of(account):
            return max(0.0, float((s.get("usage_floors") or {}).get(account, 10)))
        return max(0.0, float(s.get(f"usage_floor_{account}", 10)))
    except (TypeError, ValueError):
        return 10.0


def _norm(s):
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def same_model(scope, model):
    a, b = _norm(scope), _norm(model)
    return bool(a and b) and (a in b or b in a)


def reading(account):
    """An account's usage as Settings shows it (ChatGPT's and Google's kept five minutes; Claude's from its last run).
    account: an account id, or a plan's name for its first account."""
    p = frontier.provider_of(account) if frontier.is_account(account) else None
    if p == "claude":
        return claude(account)
    fn = {"chatgpt": chatgpt, "google": google}.get(p)
    return _cached(account, lambda: fn(account), False) if fn else {}


def below_floor(engine, model, floor=None, now=None, read=None):
    """The usage window that leaves this model's plan with less than its floor, or None: {"window", "left_pct",
    "floor", "resets_at", "model_only"}. A window that has reset since it was read, or that belongs to another model,
    doesn't count. When several are under, the one that resets last (the jobs wait for all of them). No reading (an
    error, or none yet) is None: the run goes ahead, and a limit it meets still holds the jobs as before."""
    floor = floor_for(engine) if floor is None else float(floor)
    if floor <= 0:
        return None
    now = time.time() if now is None else now
    r = (read or reading)(engine) or {}
    low = None
    for w in r.get("windows") or []:
        reset = w.get("resets_at")
        if reset and reset <= now:
            continue
        if w.get("model") and not same_model(w["model"], model):
            continue
        if w.get("status") == "rejected":
            left = 0.0
        elif w.get("used_pct") is None:
            continue
        else:
            left = max(0.0, 100.0 - float(w["used_pct"]))
        if left >= floor:
            continue
        until = reset or now + 3600   # no reset time given: look again in an hour
        if low is None or until > low["resets_at"]:
            low = {"window": w.get("name") or "Limit", "left_pct": round(left, 1), "floor": floor,
                   "resets_at": until, "model_only": bool(w.get("model"))}
    return low


# ---------- several accounts: which one a run uses ----------

def _holds():
    try:
        d = json.loads(HOLDS_FILE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def hold_account(account, until, why):
    """Keep an account out of runs until `until`: it reached its plan's limit, or its sign-in was refused."""
    d = {k: v for k, v in _holds().items() if (v or {}).get("until", 0) > time.time()}
    d[account] = {"until": float(until), "why": str(why)[:300]}
    HOLDS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = HOLDS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(d))
    os.replace(tmp, HOLDS_FILE)


def held(account, now=None):
    h = _holds().get(account)
    return h if h and h.get("until", 0) > (time.time() if now is None else now) else None


def resets_next(r, model, now):
    """When an account's usage resets, for choosing between accounts: its longest window's reset (the one with the
    latest reset that applies to this model, so a weekly allowance counts over a 5-hour one). None if not known."""
    times = [w.get("resets_at") for w in (r or {}).get("windows") or []
             if w.get("resets_at") and w["resets_at"] > now and not (w.get("model") and not same_model(w["model"], model))]
    return max(times) if times else None


def pick_account(engine, model, now=None, read=None, signed=None, busy=()):
    """The account a run of this plan's model uses: of the signed-in accounts that aren't under their floor or held,
    the one whose usage resets soonest, so allowance that's about to reset is used first (decided 20 December 2026).
    An account with no reading yet comes after those with one; on a tie, the earlier account. Returns {"account",
    "label", "why"}; with none usable, account is None and "low" says when the first of them is free again.
    busy: accounts the run beside this one is using (slots.py), which aren't chosen."""
    now = time.time() if now is None else now
    read = read or reading
    signed = signed or frontier.has_sign_in
    accts = [a for a in frontier.accounts(engine) if signed(a["id"])]
    if not accts:
        return {"account": None, "label": None, "low": None, "why": "no account is signed in"}
    if busy:
        accts = [a for a in accts if a["id"] not in busy]
        if not accts:
            return {"account": None, "label": None, "low": None, "why": "the run beside this one is using it"}
    usable, waits = [], []
    for i, a in enumerate(accts):
        h = held(a["id"], now)
        if h:
            waits.append({"account": a["id"], "label": a["label"], "window": h["why"], "left_pct": 0.0,
                          "floor": floor_for(a["id"]), "resets_at": h["until"], "model_only": False, "held": True})
            continue
        try:
            low = below_floor(a["id"], model, now=now, read=read)
        except Exception:
            low = None   # no reading: the run goes ahead on it, as with one account
        if low:
            waits.append(dict(low, account=a["id"], label=a["label"]))
            continue
        usable.append((i, a))
    if len(usable) > 1:   # more than one to choose from: when each one's usage resets
        ranked = []
        for i, a in usable:
            try:
                r = read(a["id"]) or {}
            except Exception:
                r = {}
            ranked.append((resets_next(r, model, now) or float("inf"), i, a))
        usable = ranked
    else:
        usable = [(float("inf"), i, a) for i, a in usable]
    if usable:
        when, _, a = min(usable)
        why = (f"{a['label']}: its usage resets soonest" if len(usable) > 1 and when != float("inf")
               else f"{a['label']}" + (" (the others are under their floor or held)" if waits else ""))
        return {"account": a["id"], "label": a["label"], "low": None, "why": why}
    first = min(waits, key=lambda w: w["resets_at"])
    return {"account": None, "label": None, "low": first, "why": "every signed-in account is under its floor or held"}


# ---------- all of it, for Settings ----------

def view(signed_in, hf_set, fresh=False):
    """signed_in: {account id: bool} (a plan's name for its first account). Each part is shown only for an account
    that's signed in. The live readings are asked at the same time, so Settings waits for the slowest one only."""
    jobs = {}
    for acct, on in signed_in.items():
        p = frontier.provider_of(acct) if frontier.is_account(acct) else None
        read = {"chatgpt": chatgpt, "google": google}.get(p)
        if on and read:
            since = (frontier.session(acct) or {}).get("ended", 0)
            jobs[acct] = (lambda acct=acct, read=read, since=since: _cached(acct, lambda: read(acct), fresh, since))
    if hf_set:
        jobs["huggingface"] = lambda: _cached("huggingface", huggingface, fresh)
    out = {}
    threads = [threading.Thread(target=lambda k=k, f=f: out.__setitem__(k, f()), daemon=True) for k, f in jobs.items()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(45)
    for k in jobs:
        out.setdefault(k, {"error": "didn't answer in time"})
    for acct, on in signed_in.items():
        if on and frontier.is_account(acct) and frontier.provider_of(acct) == "claude":
            out[acct] = claude(acct)
    for acct in list(out):
        if frontier.is_account(acct):
            p = frontier.provider_of(acct)
            several = len(frontier.accounts(p)) > 1
            out[acct] = dict(out[acct], tokens_used=tokens_used(p, account=acct if several else None),
                             floor=floor_for(acct), held=held(acct))
    return out
