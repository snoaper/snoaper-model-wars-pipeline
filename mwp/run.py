"""One Model Wars job, start to finish: isolate, load, run, record, package, check, purge."""
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from . import (blender, claude_code, codex, config, followup, intelligence, listing, live, package, playtest, pricing,
               quiet, rounds, sandbox, slots, team, telemetry)
from .egress import EgressGate
from .engines import EngineError, route
from .package import scan_for_sign_ins
from .proxy import EngineProxy, is_loopback
from .watchdog import LEFTOVER, NUDGE, schedule


class RunBlocked(RuntimeError):
    """A run that can't start. transient=True means it may work later (memory, a busy machine)."""

    def __init__(self, message, transient=False):
        super().__init__(message)
        self.transient = transient


CERT_FILE = "/etc/ssl/cert.pem"   # the system's trusted certificates, readable in the sandbox

def iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def load_prompt(path):
    """A prompt file: optional frontmatter (id, category, title, internet) then the task text."""
    return parse_prompt(Path(path).read_text(), Path(path).stem)


def parse_prompt(text, default_id=None):
    """A prompt file's text: (frontmatter, task)."""
    meta = {}
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        text = m.group(2)
    if default_id:
        meta.setdefault("id", default_id)
    meta["internet"] = str(meta.get("internet", "false")).lower() in ("true", "yes", "1")
    return meta, text.strip()


STOPPED_NOTE = "Codex was stopped before it reported its totals"


def cross_check(tokens, cross, finished):
    """Codex's token totals against the engine's own count. Codex reports its totals only when a turn finishes, so a
    run stopped mid-turn (no activity, its time limit, or a Codex error) has none: its figures are then the engine's
    count of the requests that finished, and there's nothing to compare. Returns (tokens, token_cross_check)."""
    if finished or tokens.get("input") is not None or tokens.get("output") is not None:
        return tokens, {"engine_reported": cross,
                        "matches": tokens.get("input") == cross["input_tokens"]
                        and tokens.get("output") == cross["output_tokens"]
                        and tokens.get("cached_input") == cross["cached_input_tokens"]}
    if cross.get("input_tokens") is None or cross.get("output_tokens") is None:
        return tokens, {"engine_reported": cross, "matches": False}
    filled = dict(tokens, input=cross["input_tokens"], cached_input=cross.get("cached_input_tokens") or 0,
                  output=cross["output_tokens"], source=f"the engine's count of the requests that finished: {STOPPED_NOTE}")
    filled["total"] = filled["input"] + filled["output"]
    return filled, {"engine_reported": cross, "matches": None, "note": f"nothing to compare: {STOPPED_NOTE}"}


AUTH_TEXT = re.compile(r"failed to authenticate|invalid bearer|401\b|unauthori[sz]ed|token (has )?expired|"
                       r"not logged in|please (log|sign) ?in|login required|invalid_grant", re.I)


def sign_in_refused(text):
    """The provider refused the sign-in (expired or signed out): the message, or None."""
    text = str(text or "")
    return text[:300] if AUTH_TEXT.search(text) and not LIMIT_TEXT.search(text) else None


LIMIT_TEXT = re.compile(r"usage limit|rate limit|hit your limit|limit reached|out of (extra )?usage|quota", re.I)


def plan_limit(text, now=None):
    """Whether a frontier run stopped because the plan's usage limit was reached, and when it resets: {hit, resets_at,
    message}, or None. The reset time is read from the message where it says (a Unix time after "|", or "try again
    in 2 hours 5 minutes"), else an hour from now."""
    text = str(text or "")
    if not LIMIT_TEXT.search(text):
        return None
    now = now or time.time()
    resets = None
    m = re.search(r"\|(\d{10})\b", text)
    if m:
        resets = int(m.group(1))
    else:
        m = re.search(r"\bin\s+(?:(\d+)\s*h(?:ours?)?)?\s*(?:(\d+)\s*m(?:in(?:ute)?s?)?)?\b", text, re.I)
        if m and (m.group(1) or m.group(2)):
            resets = now + int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60
    return {"hit": True, "resets_at": resets or now + 3600, "resets_read_from_message": bool(resets),
            "message": text[:300]}


def stage_inputs(meta, workspace, verify=False):
    """Copy the round's starter files (prompts.py fetched them from the site) into the workspace before the model
    starts. Returns {name: sha256}, so the files the model made can be told apart from the ones it was given."""
    from .prompts import INPUTS_DIR
    names = [n.strip() for n in str(meta.get("inputs") or "").split(",") if n.strip()]
    staged = {}
    for n in names:
        src = INPUTS_DIR / str(meta.get("round") or "") / n
        if not src.is_file():
            raise RunBlocked(f"the starter file {n} for this round is missing; ./mw prompts sync fetches it")
        shutil.copyfile(src, Path(workspace) / n)
        staged[n] = package.sha256_file(Path(workspace) / n)
    if verify and meta.get("inputs_sha256"):
        # A History copy reuses the saved prompt, even if a later sync replaced its starter files.
        digest = hashlib.sha256(b"".join(n.encode() + b"\0" + bytes.fromhex(h) for n, h in staged.items()))
        if digest.hexdigest() != meta["inputs_sha256"]:
            raise RunBlocked("The starter files have changed since this prompt was saved. Queue the current round instead.")
    return staged


DELIVERY = ("Deliver the finished work so it can be put online as it is: a self-contained index.html at the top of "
            "your workspace, which opens, plays or shows the work, with its code and assets inline or in files beside "
            "it linked by relative paths. No build step, no external requests, no paid services.")


def pick_run_account(engine, model_id, log=print, busy=()):
    """The account a frontier run uses: of a plan's signed-in accounts that aren't under their floor or held, the one
    whose usage resets soonest (usage.pick_account). If none is free (the worker checks before a job starts, so only
    when that changed since), the first signed-in one, so the run meets the limit and is held as before. busy: the
    accounts a run beside this one is using (slots.py); two runs never share one, so this run waits instead."""
    from . import frontier, usage
    taken = "the run beside this one is using this plan's account; it runs when that's free"
    if len(frontier.accounts(engine)) == 1:
        if engine in busy:
            raise RunBlocked(taken, transient=True)
        return engine   # one account: nothing to choose
    pick = usage.pick_account(engine, model_id, **({"busy": busy} if busy else {}))
    acct = pick["account"] or next((a["id"] for a in frontier.accounts(engine)
                                    if frontier.has_sign_in(a["id"]) and a["id"] not in busy), None)
    if acct is None:
        if busy:
            raise RunBlocked(taken, transient=True)
        acct = engine
    if len(frontier.accounts(engine)) > 1:
        log(f"account: {pick.get('label') or acct} ({pick['why']})")
    return acct


def start_watch(hosted):
    """Start watching for other work on the Mac while a local run builds (quiet.RunWatch); None for a hosted run.
    (Module-level on purpose: inside run_job, `quiet` is the machine-quiet check it was given, not this module.)"""
    return None if hosted else quiet.RunWatch().start()


def heat_stop_reason():
    """"too hot" once the building local run reached macOS's heat warning (quiet.RunWatch), for codex.run."""
    return quiet.stop_reason()


def note_heat(disturbance, run_id):
    """A hot local run earns the Mac a rest before the next local round (quiet.note_heat). Never breaks a run."""
    try:
        why = quiet.note_heat(disturbance, run_id)
        if why:
            print(f"heat: {why}; local rounds rest until the Mac has read normal for {config.HEAT_REST_MIN:g} minutes",
                  flush=True)
    except Exception as e:
        print(f"heat: couldn't note the run's heat: {type(e).__name__}: {e}", flush=True)


def apply_disturbance(record, status, detail, disturbance, prompt_kind):
    """Other work on the Mac slowed the run, so its timings don't stand: it's void, whatever its outcome, and the
    worker redoes it. Only while "Only run when this Mac has the GPU to itself" is on: with it off, runs start whatever
    else is going on, so a disturbance is recorded but doesn't void the run. Returns the (status, detail) to record."""
    if disturbance is None:
        return status, detail
    disturbance["applies"] = ((bool(config.settings().get("only_when_quiet", True)) and prompt_kind != "test")
                              or bool((disturbance.get("heat") or {}).get("stopped")))   # a heat stop always applies
    record["disturbance"] = disturbance
    if disturbance["void"] and disturbance["applies"]:
        record["status_before_void"] = {"status": status, "detail": detail}
        return "void", quiet.void_reason(disturbance)
    return status, detail


def run_limit_min(timeout_min, round_min=None):
    """The run's total time limit: the standard limit, or the job's own or its round's (rounds.py) when that's shorter."""
    return min(m for m in (timeout_min, round_min, config.RUN_TIME_LIMIT_MIN) if m)


def limit_label(minutes):
    if minutes % 60 == 0:
        return f"{minutes // 60:g}-hour"
    return f"{minutes:g}-minute"


def clock_note(minutes, now=None):
    """A round with a time limit of its own says when the run ends: one that's stopped at its limit isn't sent, so
    the model has to know. The time it's given is a minute early, for the setup between here and the start."""
    end = (now or time.time()) + minutes * 60

    def at(t):
        return dt.datetime.fromtimestamp(t).strftime("%H:%M")
    long = f"{minutes // 60:g} hour{'' if minutes == 60 else 's'}" if minutes % 60 == 0 else f"{minutes:g} minutes"
    return (f"You have {long}: the run is stopped at {at(end - 60)} by this Mac's clock (`date` shows the time), and a run "
            f"that is still going then doesn't count, however good it is. Keep a complete, playable build in your "
            f"workspace from early on, and finish by {at(end - 660)}.")


def run_notes(terms, minutes, now=None, inputs=()):
    """What a round's own conditions add to the hidden instructions: the team, the browser, and when the run ends.
    inputs: the round's starter files, for the one that connects players."""
    notes = []
    if terms["helpers"]:
        notes.append(team.note(terms["helpers"]))
    if terms["browser"]:
        notes.append(playtest.note(next((p for p in inputs if p.endswith("rooms.js")), None)))
    if terms["minutes"]:
        notes.append(clock_note(minutes, now))
    return notes


def compose_prompt(task, workspace, isolation_block=True, inputs=(), notes=()):
    """The text Codex is sent: the task as people see it, then the pipeline's own instructions (the isolation
    rules, where to work and how to deliver), which every model gets word for word and nobody needs to see. notes:
    what the round's own conditions add (run_notes)."""
    block = config.ISOLATION_BLOCK.read_text().strip() if isolation_block else ""
    middle = f"{block}\n\n" if block else ""
    staged = (f"The supplied starter files are already in your workspace: {', '.join(inputs)}. Build on them there.\n\n"
              if inputs else "")
    tools = blender.note(task)
    tools = f"{tools}\n\n" if tools else ""
    extra = "".join(f"{n}\n\n" for n in notes)
    return (f"{task}\n\n{middle}Your assigned workspace is: {workspace}\n\n{staged}{tools}{extra}{DELIVERY}\n\n"
            "Begin now. When finished, report the paths of all files you created.\n")


def preflight(model_id, effort, engine="auto", log=print, context=None, intelligence_wrapper=False):
    """Everything that decides whether a job can run, without loading anything. Raises RunBlocked for problems that
    need fixing first; reports memory, which the caller checks."""
    if not config.CODEX_BIN.exists():
        raise RunBlocked(f"Codex CLI not found at {config.CODEX_BIN}")
    try:
        eng, model_id, routing = route(model_id, engine)
    except EngineError as e:
        raise RunBlocked(str(e))
    hosted = getattr(eng, "HOSTED", False)
    if intelligence_wrapper and (hosted or not is_loopback(eng.API)):
        raise RunBlocked("The intelligence wrapper needs an engine on this Mac at a loopback address.")
    if eng.NAME == "ollama":
        eng.use_context(context)  # exo takes its context from the model, so a job's context only applies to Ollama
    if not hosted and not eng.is_up():
        log(f"starting {eng.NAME} …")
        eng.start()
    try:
        model = eng.describe(model_id)
    except EngineError as e:
        raise RunBlocked(str(e))
    model_id = model["id"]
    if not model.get("known"):
        if hosted:
            raise RunBlocked(f"{eng.info['cli']} doesn't offer {model_id} on your {eng.info['name']} plan")
        raise RunBlocked(f"{eng.NAME} doesn't have {model_id}; run: mw model pull {model_id}")
    if not model.get("downloaded"):
        raise RunBlocked(f"{model_id} isn't downloaded yet; run: mw model pull {model_id}")
    efforts = model["efforts"]
    if effort not in efforts:
        raise RunBlocked(f"effort '{effort}' isn't offered for {model_id} on {eng.NAME}; choose from {efforts}")
    model_gb, basis = eng.memory_needed_gb(model)
    if hosted:   # nothing is loaded here: the model runs on the provider's servers
        return {"engine": eng, "model_id": model_id, "routing": routing, "model": model, "efforts": efforts,
                "free_gb": eng.free_memory_gb(), "need_gb": 0, "need_basis": basis, "hosted": True}
    need_gb = round(model_gb + config.MEMORY_HEADROOM_GB, 1)
    return {"engine": eng, "model_id": model_id, "routing": routing, "model": model, "efforts": efforts,
            "free_gb": eng.free_memory_gb(), "need_gb": need_gb,
            "need_basis": f"model {model_gb} GB ({basis}) + {config.MEMORY_HEADROOM_GB} GB working room"}


def run_job(model_id, prompt_path, effort, engine="auto", timeout_min=config.DEFAULT_TIMEOUT_MIN, force=False,
            log=print, job=None, quiet=None, on_start=None, prompt_source=None, context=None, intelligence_wrapper=False,
            follow_up=None, wipe_last=False):
    """Run one job. job and quiet (the machine-quiet check) are recorded when the worker runs it; on_start(run_id,
    run_dir, bundle) lets the worker note where the run lives, so an interrupted run can be cleaned up.
    follow_up (followup.fetch_original): the first run this one follows up, whose files it starts from.
    wipe_last (the worker): a run that will be sent isn't wiped here; the worker uploads and lists it, then calls
    wipe_after_upload, so the wipe is the run's last step."""
    config.ensure_dirs()
    prompt_meta, task = load_prompt(prompt_path)
    terms = rounds.of(prompt_meta)   # the round's own conditions: a team, a shorter limit, a browser to play in
    helpers = terms["helpers"]
    timeout_min = run_limit_min(timeout_min, terms["minutes"])
    prompt_kind = prompt_meta.get("kind", "benchmark")
    listed_task = None
    if follow_up is not None or prompt_kind == "follow-up":
        if follow_up is None or prompt_kind != "follow-up" or intelligence_wrapper:
            raise RunBlocked("A follow-up prompt runs only as a follow-up of a finished run, without the wrapper.")
        if not prompt_meta.get("category"):   # a follow-up is in its first run's category
            prompt_meta["category"] = (follow_up["record"].get("prompt") or {}).get("category")
        try:
            listed_task = followup.round_task(prompt_meta)   # the round's task now, which the two parts answer
            task = followup.request(task, follow_up)
        except followup.FollowUpError as e:
            raise RunBlocked(str(e))
    if intelligence_wrapper and config.settings().get("intelligence_wrapper_on") is not True:
        raise RunBlocked("The intelligence wrapper is switched off in Settings.")
    if intelligence_wrapper and (engine not in ("auto", "exo", "ollama") or prompt_kind == "test"):
        raise RunBlocked("The intelligence wrapper is only available for local rounds, outside pipeline tests.")
    if intelligence_wrapper and not prompt_meta.get("category"):
        prompt_meta["category"] = "custom"
    pre = preflight(model_id, effort, engine, log=log, context=context, intelligence_wrapper=intelligence_wrapper)
    eng, model_id, routing, model, efforts = pre["engine"], pre["model_id"], pre["routing"], pre["model"], pre["efforts"]
    hosted = bool(pre.get("hosted"))
    if intelligence_wrapper and hosted:
        raise RunBlocked("The intelligence wrapper needs a local model.")
    if prompt_meta["internet"]:
        raise RunBlocked("this prompt allows internet access, which the sandbox doesn't support yet")
    if helpers and eng.NAME not in rounds.TEAM_ENGINES:
        raise RunBlocked(rounds.NO_LOCAL_TEAMS)
    browser = terms["browser"]
    if browser:
        ok, why = playtest.ready()
        if not ok:
            raise RunBlocked(f"this round gives its models a browser to play their build in: {why}")

    t_setup0 = time.time()
    short = re.sub(r"[^a-z0-9.]+", "-", model_id.split("/")[-1].lower()).strip("-")
    run_id = f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{eng.NAME}-{short}-{effort}"
    # The sandbox folder has a neutral name so the model can't tell from its path what it is or what else ran.
    run_root = config.RUN_ROOT / uuid.uuid4().hex[:12]
    run_dir = run_root / "build" if intelligence_wrapper else run_root
    workspace = run_dir / "workspace"
    for sub in ("workspace", "home", "codex-home", "tmp") + (("claude-config",) if eng.NAME == "claude" else ()):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    if intelligence_wrapper:
        run_id += "-wrapped"
    if follow_up is not None:
        run_id += "-follow-up"
    bundle = (config.WRAPPED_RUNS if intelligence_wrapper else config.OUTBOX) / run_id
    bundle.mkdir(parents=True)
    log(f"run {run_id}")
    if on_start:
        on_start(run_id, run_root, bundle)
    live.begin(job_id=(job or {}).get("id"), run_id=run_id, model=listing.display_name(model), model_id=model_id,
               quantization=listing.quant_label(model.get("quantization")), effort=effort,
               context_tokens=model.get("context_length"), engine={"name": eng.NAME},
               round_title=prompt_meta.get("title") or prompt_meta["id"], round=prompt_meta.get("round"),
               kind=prompt_kind, task=listing.task_of(task), device=listing.MACHINE,
               **({"limit_minutes": timeout_min} if terms["minutes"] else {}),
               **({"agents": {"allowed": helpers, "started": 0, "working": 0}} if helpers else {}),
               **({"intelligence_wrapper": True, "steps": [s for s in live.STEPS if s not in ("upload", "listed")]}
                  if intelligence_wrapper else {}))

    record = {"schema": "model-wars-pipeline/run/1", "run_id": run_id, "status": None,
              "job": job or {"id": None, "launched_by": "mw run (by hand)"}}
    if intelligence_wrapper:
        record.update(intelligence_wrapper=True, wrapper={"version": 1, "passes": [], "local_only": True})
    try:
        # Fresh engine: nothing loaded, nothing cached from an earlier run.
        eng.unload_all()
        free_gb, need_gb = eng.free_memory_gb(), pre["need_gb"]
        record["machine_state_at_start"] = {
            "free_memory_gb": free_gb, "needed_gb": need_gb, "needed_basis": pre["need_basis"],
            "load_average": telemetry.load_average(), "busiest_processes": telemetry.busiest_processes(),
            "quiet_check": quiet,
        }
        if free_gb < need_gb and not force:
            raise RunBlocked(f"only {free_gb} GB free; this model needs {need_gb} GB ({pre['need_basis']}). "
                             "Close other work or use --force.", transient=True)
        log(f"loading {model_id} in {eng.NAME} …")
        placement = eng.load(model_id, model=model)
        try:
            er = eng.record(placement, model)
            live.step("loaded", engine={"name": eng.NAME, "version": er.get("version"), "backend": er.get("backend")},
                      context_tokens=placement.get("context_length") or model.get("context_length"))
        except Exception:
            live.step("loaded")

        account = None
        if hosted:
            account = slots.claim(lambda busy: pick_run_account(eng.NAME, model_id, log, busy), run_id=run_id,
                                  job_id=(job or {}).get("id"), engine=eng.NAME, model=model_id)
            record["account"] = account   # the id only (chatgpt-2): its name in Settings stays on this Mac
        if eng.NAME == "chatgpt":
            codex.write_home_chatgpt(run_dir, model_id, effort, account=account, helpers=helpers)
        elif not hosted:
            entry = codex.model_entry(model_id, model["name"], placement.get("context_length") or model["context_length"],
                                      efforts)
            codex.write_home(run_dir, model_id, effort, entry)
        # Every run is sent its task, then the pipeline's hidden instructions (compose_prompt). A prompt synced from the
        # site keeps only its task: the boundary paragraph the site's prompts carried is dropped there and sent once,
        # in the instructions. The run is listed by matching its task with the round's task.
        task = listing.task_of(task)
        # Only pipeline tests (such as the escape test) may leave out the isolation block.
        with_block = not (prompt_kind == "test" and str(prompt_meta.get("isolation_block", "true")).lower() == "false")
        if follow_up is not None:
            try:
                staged = followup.unpack(follow_up, workspace)   # the first run's own files, checked
            except followup.FollowUpError as e:
                raise RunBlocked(str(e))
        else:
            staged = stage_inputs(prompt_meta, workspace, verify=intelligence_wrapper)
        prompt_text = compose_prompt(task, os.path.realpath(workspace), isolation_block=with_block, inputs=list(staged),
                                     notes=run_notes(terms, timeout_min, inputs=list(staged)))
        (bundle / "prompt.txt").write_text(prompt_text)
        prompt_sha = package.sha256_file(bundle / "prompt.txt")
        harness_app = None
        if eng.NAME == "claude":
            from . import frontier
            harness_app = next(p for p in frontier.claude_bin().parents if p.suffix == ".app")
        if browser:
            playtest.stage(run_dir)
        profile_path = sandbox.write_profile(run_dir, harness=[harness_app] if harness_app else (),
                                             own_ports=terms["together"] > 1, browser=browser)
        shutil.copy(profile_path, bundle / "sandbox.sb")
        sandbox.prepare_home(run_dir)

        counter = None
        watch = None   # what other work on the Mac does while the run builds (local runs)
        if hosted:
            from .engines.hosted import HOSTS
            # The gate: the run reaches its provider's hosts and nothing else (egress.py).
            proxy = EgressGate(config.PROXY_PORT, HOSTS[eng.NAME], bundle / "connections.jsonl").start()
            gate_host = next(h for h in HOSTS[eng.NAME] if not h.startswith("."))
            counter = (claude_code.Counter(helpers=helpers) if eng.NAME == "claude"
                       else team.CodexTeam(run_dir, proxy) if helpers else NoCounts(proxy))
        else:
            proxy = EngineProxy(eng.API, config.PROXY_PORT, model_id, bundle / "requests.jsonl",
                                bundle / "first-request.json",
                                local_only=intelligence_wrapper,
                                max_reply_tokens=placement.get("context_length") or model.get("context_length")).start()
            gate_host = None
        try:
            live.step("sandbox")
            passed, checks = sandbox.selftest(run_dir, check_proxy=not hosted, gate_host=gate_host)
            record["isolation"] = {
                "method": "macOS Seatbelt sandbox (sandbox-exec), deny by default",
                "selftest_passed": passed, "checks": checks,
                "profile_sha256": package.sha256_file(profile_path),
            }
            setup_s = round(time.time() - t_setup0, 2)
            if not passed:
                raise RunBlocked("the isolation self-test failed; see isolation.checks in run.json")
            if browser:
                works, detail = playtest.selftest(run_dir)
                record["browser"] = {**playtest.versions(), "selftest_passed": works, "selftest": detail}
                if not works:
                    raise RunBlocked(f"the play-testing browser didn't work in the run's sandbox: {detail}")
            log(f"isolation self-test passed ({len(checks)} checks). Running "
                f"{'Claude Code' if eng.NAME == 'claude' else 'Codex'} at effort '{effort}' …")
            watch = start_watch(hosted)
            live.step("building", sandbox_checks=len(checks), building_started=time.time())
            live.watch(counter or proxy, eng.NAME, model.get("storage_gb"),
                       None if eng.NAME == "claude"   # Claude Code gives Anthropic's price when the run ends
                       else lambda usage: pricing.cost(model.get("base_model"), model_id, usage, hosted=hosted))
            limit_s = timeout_min * 60
            kit_env = playtest.env(run_dir) if browser else {}
            if eng.NAME == "claude":
                result = claude_code.run(run_dir, prompt_text, model_id, effort, config.PROXY_PORT, limit_s,
                                         bundle / "events.jsonl", run_dir / "final-message.txt",
                                         bundle / "claude-stderr.log", idle_s=config.IDLE_STOP_MIN * 60,
                                         counter=counter, account=account, helpers=helpers, extra_env=kit_env)
            elif intelligence_wrapper:
                result, run_dir = intelligence.build_and_review(
                    run_dir, bundle, proxy, model_id, effort, entry, limit_s, prompt_text, record["wrapper"], log,
                    lambda ws: compose_prompt(task, str(ws), inputs=list(staged)))
                workspace = run_dir / "workspace"
            else:
                # SSL_CERT_FILE: one of Codex's clients (its ChatGPT workspace routing) loads trusted certificates
                # through the Keychain service, which the sandbox keeps closed; it reads the system's file instead.
                gate_env = ({"HTTPS_PROXY": f"http://127.0.0.1:{config.PROXY_PORT}",
                             "https_proxy": f"http://127.0.0.1:{config.PROXY_PORT}",
                             "NO_PROXY": "localhost,127.0.0.1", "no_proxy": "localhost,127.0.0.1",
                             "SSL_CERT_FILE": CERT_FILE} if hosted else None)
                result = codex.run(run_dir, prompt_text, limit_s, bundle / "events.jsonl",
                                   run_dir / "final-message.txt", bundle / "codex-stderr.log",
                                   idle_s=config.IDLE_STOP_MIN * 60,
                                   # Hosted CLIs emit their own deltas. Unrelated HTTPS traffic can
                                   # include keepalives and acknowledgements of our own reminders.
                                   activity=None if hosted else lambda: proxy.last_activity,
                                   extra_env={**(gate_env or {}), **kit_env} or None, keep_sessions=bool(helpers),
                                   stop_reason=lambda: "runaway reply" if getattr(proxy, "runaway", None) else heat_stop_reason())
        finally:
            disturbance = watch.stop() if watch else None
            if disturbance:
                note_heat(disturbance, run_id)
            live.stop_watching()
            proxy.stop()
            if eng.NAME == "chatgpt":
                # Keep a refreshed sign-in, then take the run's copy away now, whatever happens to the sandbox.
                try:
                    codex.keep_refreshed_sign_in(run_dir, account=account)
                finally:
                    (run_dir / "codex-home" / "auth.json").unlink(missing_ok=True)
            if hosted:
                beside = slots.release()
                if beside:
                    record["beside"] = beside   # another frontier run shared the Mac with it for a while
            if helpers or browser:
                left = sandbox.stop_leftovers(run_dir)   # a server or browser one of its agents left running
                if left:
                    record["leftovers_stopped"] = left

        final = run_dir / "final-message.txt"
        (bundle / "final-message.txt").write_text(final.read_text() if not final.is_symlink() and final.is_file() else "")

        if eng.NAME == "claude":
            tokens, engine_sum = claude_tokens(result, counter, effort)
            record["isolation"]["first_request_cached_tokens"] = None
            record["token_cross_check"] = None   # nothing on this Mac counted the tokens: Claude Code's report stands
        else:
            usage = ((result["turn_completed"] or {}).get("usage")) or {}
            tokens = {
                "input": usage.get("input_tokens"),
                "cached_input": usage.get("cached_input_tokens"),
                "cache_write": usage.get("cache_write_input_tokens", 0),
                "output": usage.get("output_tokens"),
                "reasoning_output": usage.get("reasoning_output_tokens"),
                "source": ("Sum of Codex thread usage across passes" if intelligence_wrapper
                           else "Codex thread/tokenUsage/updated totals"),
            }
            if not eng.REPORTS_REASONING_TOKENS:
                tokens["reasoning_output"] = None
                tokens["reasoning_output_note"] = (f"{eng.NAME} {eng.version()} doesn't report reasoning tokens separately; "
                                                   "they're included in the output tokens")
            if tokens["input"] is not None and tokens["output"] is not None:
                tokens["total"] = tokens["input"] + tokens["output"]
            else:
                tokens["total"] = None
            engine_sum = proxy.summary() if not hosted else hosted_summary(proxy, effort, helpers)
            # A fresh engine has nothing cached, so a run's first request must report no cached input. Anything else
            # means something carried over from an earlier run.
            first = next((r for r in getattr(proxy, "records", []) if r.get("path") == "/v1/responses" and r.get("usage")), None)
            record["isolation"]["first_request_cached_tokens"] = (
                ((first["usage"].get("input_tokens_details") or {}).get("cached_tokens") or 0) if first else None)
            if helpers:   # Codex's own total is the lead's alone: count every agent's records
                tokens, record["token_cross_check"] = team.codex_tokens(counter, usage)
            elif hosted:   # ChatGPT: OpenAI's servers did the counting; Codex's report is the only one there is
                record["token_cross_check"] = None
                tokens["source"] = "Codex thread/tokenUsage/updated totals (the model ran on OpenAI's servers)"
            else:
                cross = {k: engine_sum[k] for k in ("input_tokens", "cached_input_tokens", "output_tokens",
                                                    "reasoning_output_tokens")}
                tokens, record["token_cross_check"] = cross_check(tokens, cross, bool(result["turn_completed"]))
        if helpers:
            record["team"] = (counter.team.record(helpers, result.get("result_event"), effort) if eng.NAME == "claude"
                              else counter.record(helpers))

        if result["stopped_for"] == "runaway reply":
            ra = proxy.runaway
            status, detail = "failed", (f"one reply ran past the model's whole {ra['limit']:,}-token context window "
                                        f"(cut off at {ra['tokens']:,} tokens), so it could no longer see the start of "
                                        "its own instructions; the run was stopped there")
            record["runaway_reply"] = ra
        elif result["stopped_for"] == "too hot":
            status, detail = "failed", "stopped at macOS's heat warning"   # made void below: redone once it has cooled
        elif result["timed_out"] and result["stopped_for"] == "no activity":
            sent = sum(n["sent"] for n in result.get("nudges", [])[-config.IDLE_NUDGES:])
            status, detail = "stalled", (f"no progress after {config.IDLE_STOP_MIN:g} quiet minutes and the final "
                                          f"response window ({sent} of {config.IDLE_NUDGES} nudges sent)")
        elif result["timed_out"]:
            status, detail = "timeout", f"stopped at its {limit_label(timeout_min)} limit"
        elif result["turn_completed"] and (result["exit_code"] == 0 or result.get("ended_waiting")):
            status, detail = "complete", None
        elif eng.NAME == "claude":
            status = "failed"
            ev = result.get("result_event") or {}
            detail = (str(ev.get("result") or "").strip()[:300] or ev.get("subtype")
                      or f"Claude Code exited {result['exit_code']}")
        else:
            status = "failed"
            detail = ((result["turn_failed"] or {}).get("error") or {}).get("message") or f"Codex exited {result['exit_code']}"
        if hosted and status == "failed":
            stderr_tail = ""
            for name in ("claude-stderr.log", "codex-stderr.log"):
                if (bundle / name).exists():
                    stderr_tail = (bundle / name).read_text()[-2000:]
            said = f"{detail}\n{stderr_tail}" if detail else stderr_tail
            record["plan_limit"] = plan_limit(said)
            record["sign_in_refused"] = sign_in_refused(said)

        stderr_text = (bundle / ("claude-stderr.log" if eng.NAME == "claude" else "codex-stderr.log")).read_text()
        if intelligence_wrapper and (bundle / "review-stderr.log").exists():
            stderr_text += (bundle / "review-stderr.log").read_text()
        if workspace.is_symlink() or not workspace.is_dir():
            raise RuntimeError("The build workspace is no longer a directory.")
        files = package.snapshot(workspace)
        made = [f for f in files if staged.get(f["path"]) is None or staged[f["path"]] != f.get("sha256")]
        if status == "complete" and not made and prompt_kind != "test":
            status, detail = "failed", (no_build_reason(bundle / "final-message.txt") if not staged
                                        else "the model left the starter files as they were and made nothing")
        leaks = scan_for_sign_ins(workspace, files, bundle, shapes=hosted)
        if leaks:
            # A sign-in in the build or the run's own files: the run fails, those files go, and nothing is sent.
            record["sign_in_found"] = leaks
            status, detail = "failed", ("a sign-in token turned up in " + ", ".join(sorted({l["file"] for l in leaks}))
                                        + "; those files were deleted and nothing was sent")
            files, made = [], []
        status, detail = apply_disturbance(record, status, detail, disturbance, prompt_kind)
        zip_info = package.make_zip(workspace, bundle / "source.zip", files) if files else None
        entry_file = package.entry_page([f["path"] for f in files])

        interval, grace = schedule(config.IDLE_STOP_MIN * 60)
        record.update({
            "status": status,
            "status_detail": detail,
            "prompt": {"id": prompt_meta["id"], "kind": prompt_kind, "category": prompt_meta.get("category"),
                       "title": prompt_meta.get("title"), "internet_allowed": prompt_meta["internet"],
                       "round": prompt_meta.get("round"), "starter_files": staged,
                       "sent_as": "the task, then the pipeline's hidden instructions",
                       "task": task, "sha256": prompt_sha, "task_sha256": listing.task_sha(task),
                       "source_file": str(prompt_source or prompt_path)},
            "model": {k: v for k, v in model.items() if k not in ("known", "downloaded", "efforts")},
            "effort": ({"requested": effort, "offered": efforts, "sent": engine_sum["efforts_sent"],
                        "verified": engine_sum["efforts_sent"] == [effort]} if not hosted else
                       {"requested": effort, "offered": efforts, "sent": engine_sum["efforts_sent"], "verified": None,
                        "verified_note": engine_sum["effort_note"]}),
            "harness": harness_record(eng, engine_sum, result, helpers),
            "engine": {**eng.record(placement, model), "routing": routing},
            "machine": telemetry.machine(),
            "timing": {"submitted_at": iso(result["t_submit"]),
                       "finished_at": iso(result["t_turn_end"] or result["t_exit"]),
                       "elapsed_seconds": result["elapsed_seconds"],
                       "boundary": ("first prompt handed to Codex -> last pass finished, including checks between passes"
                                    if intelligence_wrapper else "session started -> final result or stop"),
                       "setup_seconds": setup_s, "model_load_seconds": placement["load_seconds"],
                       "time_limit_seconds": timeout_min * 60,
                       "idle_stop_seconds": interval * config.IDLE_NUDGES + grace,
                       "nudge_interval_seconds": interval, "nudge_limit": config.IDLE_NUDGES,
                       "final_nudge_grace_seconds": grace,
                       "nudges": result.get("nudges", []),
                       **({"nudge_text": NUDGE} if any("about" not in n for n in result.get("nudges", [])) else {}),
                       **({"leftover_nudge_text": LEFTOVER} if any("about" in n for n in result.get("nudges", [])) else {}),
                       "idle_seconds_at_stop": result.get("idle_seconds"),
                       "timed_out": result["timed_out"], "stopped_for": result["stopped_for"]},
            "tokens": tokens,
            "cost": ((pricing.claude_code_cost(result.get("result_event")) if eng.NAME == "claude" else None)
                     or pricing.cost(model.get("base_model"), model_id,
                                     {"input_tokens": tokens["input"] or 0, "cached_input_tokens": tokens["cached_input"] or 0,
                                      "cache_write_tokens": tokens.get("cache_write") or 0,
                                      "output_tokens": tokens["output"] or 0}, hosted=hosted)),
            "requests": {"count": engine_sum["requests"], "failed": engine_sum["failed_requests"],
                         "rejected_by_proxy": engine_sum["rejected"]},
            **({"network": proxy.summary()} if hosted else {}),
            "codex": {"exit_code": result["exit_code"], "stream_errors": result["errors"],
                      "tool_call_errors": stderr_text.count("codex_core::tools::router: error")},
            "build": {"files": files, "file_count": len(files),
                      "total_bytes": sum(f.get("bytes", 0) for f in files), "zip": zip_info, "entry_file": entry_file},
            **({"round_conditions": terms} if terms != rounds.of({}) else {}),
        })
        record["isolation"]["setup_note"] = "self-test ran inside this run's sandbox just before the prompt"
        if follow_up is not None:
            first = follow_up["record"]
            fp = first.get("prompt") or {}
            # Listed as the round's task now, which the two parts answer together; what each part was sent is kept.
            record["prompt"].update({
                "task": listed_task, "task_sha256": listing.task_sha(listed_task),
                "sent_as": "in two parts: the first run was sent the round's earlier task; this follow-up was sent "
                           "its files back and the request in prompt.txt",
                "parts": [{"part": 1, "run_id": first.get("run_id"), "task": fp.get("task"),
                           "task_sha256": fp.get("task_sha256")},
                          {"part": 2, "run_id": run_id, "request": task, "sha256": prompt_sha,
                           "follow_up_file": prompt_meta["id"]}]})
            record["follow_up"] = {"of_run": first.get("run_id"), "of_job": (follow_up.get("job") or {}).get("id"),
                                   "asked_for": prompt_meta.get("asked_for"),
                                   "first_run": followup.part(first),
                                   "first_run_files_sha256": (first.get("build") or {}).get("zip", {}).get("sha256"),
                                   "replaces_follow_ups": list(follow_up.get("replaces") or [])}
            record["combined"] = followup.combine(first, record)
        if hosted:
            record["isolation"]["network_note"] = (
                f"the run could reach only {', '.join(proxy.hosts)} (port 443), through the pipeline's gate; "
                "it never saw what was sent, only where to and how much")
    except RunBlocked as e:
        record.update({"status": "blocked", "status_detail": str(e)})
        raise
    except Exception as e:
        record.update({"status": "error", "status_detail": f"{type(e).__name__}: {e}"})
        raise
    finally:
        record["bundle_files"] = [{"path": p.name, "bytes": p.stat().st_size, "sha256": package.sha256_file(p)}
                                  for p in sorted(bundle.iterdir()) if p.is_file() and p.name != "run.json"]
        ran = record.get("status") not in (None, "blocked", "error")
        live.step("checks", status=record.get("status"), status_detail=record.get("status_detail"),
                  tokens={k: (record.get("tokens") or {}).get(k) for k in ("input", "output", "total")},
                  cost_usd=(record.get("cost") or {}).get("api_equivalent_usd"),
                  price_source=(record.get("cost") or {}).get("price_source"),
                  elapsed_seconds=(record.get("timing") or {}).get("elapsed_seconds"))
        problems = package.validate(record, bundle) if ran else []
        record["validation"] = {"passed": ran and not problems, "problems": problems, "checked_at": iso(time.time())}
        package.write_json(bundle / "run.json", record)
        sent_next = (ran and not problems and record.get("status") == "complete" and prompt_kind != "test"
                     and not intelligence_wrapper)
        if wipe_last and sent_next:
            # The wipe is the run's last step (decided 21 December 2026): the worker uploads it and lists it first,
            # then wipe_after_upload unloads the model and deletes the sandbox and the local copy.
            record["purge"] = {"done": False, "after_upload": True, "sandbox": str(run_root),
                               "note": "the wipe comes last, after the upload and the listing"}
            _AFTER_UPLOAD[run_id] = (run_root, eng)
            package.write_json(bundle / "run.json", record)
        elif not ran or not problems:
            # Nothing is sent after this (or, from `mw run`, it waits in the outbox), so the wipe is now.
            live.step("wipe", marks={"upload": ["", "Local only"] if intelligence_wrapper
                                     else ["", "In the outbox"] if sent_next else ["x", "Not sent"],
                                     "listed": ["", None]})
            record["purge"] = purge(run_root, eng)
            package.write_json(bundle / "run.json", record)
        else:
            # The sandbox stays for inspection, but the model is unloaded all the same: left loaded, it would hold
            # its memory (16 GB for Qwen3.8 on 20 December) and keep the next rounds waiting for memory.
            record["purge"] = {"done": False, "reason": "validation failed; the sandbox is kept for inspection",
                               "sandbox": str(run_root)}
            try:
                record["purge"]["unload"] = eng.unload_all()
                record["purge"]["model_unloaded"] = True
            except Exception as e:
                record["purge"]["model_unloaded"] = False
                record["purge"]["unload_error"] = str(e)
            package.write_json(bundle / "run.json", record)
        if not ran or prompt_kind == "test":
            # Nothing ran, or it was a pipeline test: there's nothing to upload, so keep it out of the outbox.
            dest = config.DATA / ("test-runs" if ran else "not-run") / run_id
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(bundle), str(dest))
            bundle = dest
        elif record.get("status") != "complete":
            # Only complete runs are sent to snoaper.uk (decided 19 December 2026). A stalled, timed-out or failed
            # run keeps its record here, out of the outbox, and the job shows as failed with the reason.
            dest = config.DATA / "not-sent" / run_id
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(bundle), str(dest))
            bundle = dest
        with open(config.LEDGER, "a") as f:
            f.write(json.dumps({"run_id": run_id, "job_id": (job or {}).get("id"), "status": record.get("status"),
                                "validated": record["validation"]["passed"], "purged": record["purge"].get("done"),
                                "bundle": str(bundle), "run_json_sha256": package.sha256_file(bundle / "run.json"),
                                "zip_sha256": ((record.get("build") or {}).get("zip") or {}).get("sha256"),
                                "at": iso(time.time()), **ledger_facts(record)}) + "\n")
        if intelligence_wrapper and not (job or {}).get("id"):
            outcome = record["status"]
            if outcome == "complete":
                outcome = "local" if record["validation"]["passed"] and record["purge"].get("done") else "held"
            live.end(outcome, record.get("status_detail"))
    return record, bundle


class NoCounts:
    """Live figures for a ChatGPT run: Codex reports tokens only when the turn finishes, so there's nothing to count
    while it runs; activity is the gate's last byte from OpenAI."""

    def __init__(self, gate):
        self.gate = gate

    @property
    def last_activity(self):
        return self.gate.last_activity

    def live(self):
        return {"input": None, "output": None, "total": None, "cached_input": None, "speed_now": None,
                "speed_lowest": None, "speed_highest": None, "streaming": False, "requests": None}


def hosted_summary(gate, effort, helpers=0):
    return {"requests": None, "failed_requests": None, "rejected": list(gate.refused), "efforts_sent": [effort],
            "tools_offered": ["shell", "apply_patch", "view_image"] + (team.CODEX_TOOLS if helpers else []),
            "effort_note": (f"sent to Codex as model_reasoning_effort = \"{effort}\"; OpenAI's servers don't report "
                            "back the effort they used, and the gate can't read the encrypted requests")}


def claude_tokens(result, counter, effort):
    """Tokens for a Claude run: Claude Code's totals when it finished; if it was stopped first, the sum of each
    reply's own usage so far."""
    ev = result.get("result_event") or {}
    whole = team.claude_usage(ev) if counter.team else ev.get("usage") or {}   # a team's: every agent's, not the lead's
    tokens = dict(claude_code.tokens_from(whole), reasoning_output=None,
                  reasoning_output_note="Claude Code doesn't report thinking tokens separately; they're in the output",
                  source="Claude Code's own totals for every agent" if counter.team else "Claude Code's result usage")
    if ev.get("modelUsage"):
        tokens["by_model"] = ev["modelUsage"]
    lv = counter.live()
    # Stopped before it reported its totals, or, for a team, stopped after a report but still going since.
    if tokens["input"] is None or (counter.team and result["timed_out"] and lv["total"] > (tokens["total"] or 0)):
        if lv["requests"]:
            tokens.update(input=lv["input"], cached_input=lv["cached_input"], cache_write=lv["cache_write"],
                          output=lv["output"], total=lv["total"],
                          source="the sum of each reply's usage: Claude Code was stopped before it reported its totals")
    init = result.get("init") or {}
    summary = {"requests": counter.live()["requests"], "failed_requests": None, "rejected": [],
               "efforts_sent": [effort], "tools_offered": init.get("tools") or claude_code.TOOLS.split(","),
               "effort_note": (f"sent to Claude Code as --effort {effort}"
                               + (f"; it reported effort {init['effort']}" if init.get("effort") else
                                  "; Claude Code doesn't report back the effort it used"))}
    if init.get("effort") == effort:
        summary["effort_note"] = f"sent as --effort {effort}, and Claude Code reported running at {effort}"
    return tokens, summary


def harness_record(eng, engine_sum, result, helpers=0):
    if eng.NAME == "claude":
        from . import frontier
        init = result.get("init") or {}
        return {"name": "Claude Code", "version": frontier.cli_version("claude"),
                "command": "claude -p --input-format stream-json --output-format stream-json (no saved session, no MCP, "
                           "no settings files" + (f"; its Agent tool on, up to {helpers} helpers at once)" if helpers else ")"),
                "tools_offered": engine_sum["tools_offered"], "model_reported": init.get("model"),
                "sign_in": "your Claude subscription (Claude Code setup-token)",
                "turns": (result.get("result_event") or {}).get("num_turns")}
    out = {"name": "Codex CLI", "version": codex.version(),
           "command": ("codex app-server --stdio (" + (f"its agent tools on, up to {helpers} helpers at once)" if helpers
                                                        else "ephemeral thread)")),
           "tools_offered": engine_sum["tools_offered"], "features_disabled": codex.disabled_features(helpers)}
    if eng.NAME == "chatgpt":
        out["sign_in"] = "your ChatGPT subscription (Codex sign-in with ChatGPT)"
    return out


TEXT_TOOL_CALL = re.compile(r"<func>|</func>|\[TOOL_CALLS\]|<tool_call>|\"name\"\s*:\s*\"exec_command\"")


def no_build_reason(final_message_path):
    """Why a finished turn left no files: usually a model that writes its tool calls as text, which the engine
    doesn't turn into real calls, so Codex has nothing to run and the turn simply ends."""
    try:
        text = final_message_path.read_text()
    except OSError:
        text = ""
    if TEXT_TOOL_CALL.search(text):
        return "the model wrote its tool calls as text instead of calling the tools, so it made no files"
    return "the model finished without making any files"


def ledger_facts(record):
    """What the dashboard's history and lifetime totals need, kept in the ledger because the run's own files are
    deleted once the site has them."""
    t = record.get("tokens") or {}
    model, eng, prompt = record.get("model") or {}, record.get("engine") or {}, record.get("prompt") or {}
    effort = record.get("effort")
    return {"device": listing.MACHINE, "kind": prompt.get("kind", "benchmark"),
            **({"intelligence_wrapper": True, "wrapper_of": (record.get("job") or {}).get("wrapper_of")}
               if record.get("intelligence_wrapper") else {}),
            "model": listing.display_name(model) if model.get("id") else None, "model_id": model.get("id"),
            "quantization": model.get("quantization"),
            "engine": eng.get("name"), "engine_version": eng.get("version"),
            "effort": effort.get("requested") if isinstance(effort, dict) else effort,
            "context_tokens": eng.get("context_length") or model.get("context_length"),
            "prompt_id": prompt.get("id"), "round": prompt.get("round"), "round_title": prompt.get("title"),
            "status_detail": record.get("status_detail"),
            "tokens": {"input": t.get("input"), "output": t.get("output"), "total": t.get("total")},
            "cost_usd": (record.get("cost") or {}).get("api_equivalent_usd"),
            "price_source": (record.get("cost") or {}).get("price_source"),
            "elapsed_seconds": (record.get("timing") or {}).get("elapsed_seconds"),
            **({"agents": 1 + (record["team"].get("helpers_started") or 0)} if record.get("team") else {}),
            **({"account": record["account"]} if record.get("account") else {})}


_AFTER_UPLOAD = {}   # run id -> (sandbox, engine): runs whose wipe waits for their upload and listing


def wipe_after_upload(run_id, bundle, keep_bundle=False):
    """The last step of a run that was sent: unload the model, delete the sandbox, and delete the local copy (the
    bundle and any review copy of the build), once it's uploaded and listed (or stored). keep_bundle: the upload didn't
    finish, so the bundle stays in the outbox to be sent on the next worker run. Writes a ledger line; returns it."""
    run_root, eng = _AFTER_UPLOAD.pop(run_id, (None, None))
    if run_root is not None:
        out = purge(run_root, eng)
    else:
        out = {"done": False, "reason": "this worker didn't run it, so it has no sandbox or model to wipe"}
    bundle = Path(bundle)
    review = config.DATA / "previews" / bundle.name
    if keep_bundle:
        out["local_copy_kept"] = "the upload didn't finish, so it waits in the outbox"
    else:
        shutil.rmtree(bundle, ignore_errors=True)
        shutil.rmtree(review, ignore_errors=True)
        out["local_copy_deleted"] = not bundle.exists() and not review.exists()
        out["done"] = out["done"] and out["local_copy_deleted"]
    entry = {"event": "wiped", "run_id": run_id, **out}
    with open(config.LEDGER, "a") as f:
        f.write(json.dumps(entry, default=str) + "\n")
    return entry


def purge(run_dir, eng):
    """Delete the run's sandbox (workspace, Codex config and memory databases, temp files), unload the model and
    clear the engine's caches."""
    out = {"done": False}
    try:
        out["unload"] = eng.unload_all() if eng is not None else None
        out["model_unloaded"] = True
    except Exception as e:
        out["model_unloaded"] = False
        out["unload_error"] = str(e)
    shutil.rmtree(run_dir, ignore_errors=True)
    out["sandbox_deleted"] = not Path(run_dir).exists()
    out["done"] = out["sandbox_deleted"] and out["model_unloaded"]
    out["at"] = iso(time.time())
    return out
