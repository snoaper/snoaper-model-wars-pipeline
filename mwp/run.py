"""One Model Wars job, start to finish: isolate, load, run, record, package, check, purge."""
import datetime as dt
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from . import codex, config, listing, live, package, pricing, sandbox, telemetry
from .engines import EngineError, route
from .proxy import EngineProxy


class RunBlocked(RuntimeError):
    """A run that can't start. transient=True means it may work later (memory, a busy machine)."""

    def __init__(self, message, transient=False):
        super().__init__(message)
        self.transient = transient


def iso(t):
    return dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def load_prompt(path):
    """A prompt file: optional frontmatter (id, category, title, internet) then the task text."""
    text = Path(path).read_text()
    meta = {}
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        text = m.group(2)
    meta.setdefault("id", Path(path).stem)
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


def stage_inputs(meta, workspace):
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
    return staged


DELIVERY = ("Deliver the finished work so it can be put online as it is: a self-contained index.html at the top of "
            "your workspace, which opens, plays or shows the work, with its code and assets inline or in files beside "
            "it linked by relative paths. No build step, no external requests, no paid services.")


def compose_prompt(task, workspace, isolation_block=True, inputs=()):
    """The text Codex is sent: the task as people see it, then the pipeline's own instructions (the isolation
    rules, where to work and how to deliver), which every model gets word for word and nobody needs to see."""
    block = config.ISOLATION_BLOCK.read_text().strip() if isolation_block else ""
    middle = f"{block}\n\n" if block else ""
    staged = (f"The supplied starter files are already in your workspace: {', '.join(inputs)}. Build on them there.\n\n"
              if inputs else "")
    return (f"{task}\n\n{middle}Your assigned workspace is: {workspace}\n\n{staged}{DELIVERY}\n\n"
            "Begin now. When finished, report the paths of all files you created.\n")


def preflight(model_id, effort, engine="auto", log=print, context=None):
    """Everything that decides whether a job can run, without loading anything. Raises RunBlocked for problems that
    need fixing first; reports memory, which the caller checks."""
    if not config.CODEX_BIN.exists():
        raise RunBlocked(f"Codex CLI not found at {config.CODEX_BIN}")
    try:
        eng, model_id, routing = route(model_id, engine)
    except EngineError as e:
        raise RunBlocked(str(e))
    if eng.NAME == "ollama":
        eng.use_context(context)  # exo takes its context from the model, so a job's context only applies to Ollama
    if not eng.is_up():
        log(f"starting {eng.NAME} …")
        eng.start()
    model = eng.describe(model_id)
    model_id = model["id"]
    if not model.get("known"):
        raise RunBlocked(f"{eng.NAME} doesn't have {model_id}; run: mw model pull {model_id}")
    if not model.get("downloaded"):
        raise RunBlocked(f"{model_id} isn't downloaded yet; run: mw model pull {model_id}")
    efforts = model["efforts"]
    if effort not in efforts:
        raise RunBlocked(f"effort '{effort}' isn't offered for {model_id} on {eng.NAME}; choose from {efforts}")
    model_gb, basis = eng.memory_needed_gb(model)
    need_gb = round(model_gb + config.MEMORY_HEADROOM_GB, 1)
    return {"engine": eng, "model_id": model_id, "routing": routing, "model": model, "efforts": efforts,
            "free_gb": eng.free_memory_gb(), "need_gb": need_gb,
            "need_basis": f"model {model_gb} GB ({basis}) + {config.MEMORY_HEADROOM_GB} GB working room"}


def run_job(model_id, prompt_path, effort, engine="auto", timeout_min=config.DEFAULT_TIMEOUT_MIN, force=False,
            log=print, job=None, quiet=None, on_start=None, prompt_source=None, context=None):
    """Run one job. job and quiet (the machine-quiet check) are recorded when the worker runs it; on_start(run_id,
    run_dir, bundle) lets the worker note where the run lives, so an interrupted run can be cleaned up."""
    config.ensure_dirs()
    pre = preflight(model_id, effort, engine, log=log, context=context)
    eng, model_id, routing, model, efforts = pre["engine"], pre["model_id"], pre["routing"], pre["model"], pre["efforts"]
    prompt_meta, task = load_prompt(prompt_path)
    prompt_kind = prompt_meta.get("kind", "benchmark")
    if prompt_meta["internet"]:
        raise RunBlocked("this prompt allows internet access, which the sandbox doesn't support yet")

    t_setup0 = time.time()
    short = re.sub(r"[^a-z0-9.]+", "-", model_id.split("/")[-1].lower()).strip("-")
    run_id = f"{dt.datetime.now().strftime('%Y%m%d-%H%M%S')}-{eng.NAME}-{short}-{effort}"
    # The sandbox folder has a neutral name so the model can't tell from its path what it is or what else ran.
    run_dir = config.RUN_ROOT / uuid.uuid4().hex[:12]
    workspace = run_dir / "workspace"
    for sub in ("workspace", "home", "codex-home", "tmp"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    bundle = config.OUTBOX / run_id
    bundle.mkdir(parents=True)
    log(f"run {run_id}")
    if on_start:
        on_start(run_id, run_dir, bundle)
    live.begin(job_id=(job or {}).get("id"), run_id=run_id, model=listing.display_name(model), model_id=model_id,
               quantization=listing.quant_label(model.get("quantization")), effort=effort,
               context_tokens=model.get("context_length"), engine={"name": eng.NAME},
               round_title=prompt_meta.get("title") or prompt_meta["id"], round=prompt_meta.get("round"),
               kind=prompt_kind, task=listing.task_of(task), device=listing.MACHINE)

    record = {"schema": "model-wars-pipeline/run/1", "run_id": run_id, "status": None,
              "job": job or {"id": None, "launched_by": "mw run (by hand)"}}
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

        entry = codex.model_entry(model_id, model["name"], placement.get("context_length") or model["context_length"],
                                  efforts)
        codex.write_home(run_dir, model_id, effort, entry)
        # Every run is sent its task, then the pipeline's hidden instructions (compose_prompt). A prompt synced from the
        # site keeps only its task: the boundary paragraph the site's prompts carried is dropped there and sent once,
        # in the instructions. The run is listed by matching its task with the round's task.
        task = listing.task_of(task)
        # Only pipeline tests (such as the escape test) may leave out the isolation block.
        with_block = not (prompt_kind == "test" and str(prompt_meta.get("isolation_block", "true")).lower() == "false")
        staged = stage_inputs(prompt_meta, workspace)
        prompt_text = compose_prompt(task, os.path.realpath(workspace), isolation_block=with_block, inputs=list(staged))
        (bundle / "prompt.txt").write_text(prompt_text)
        prompt_sha = package.sha256_file(bundle / "prompt.txt")
        profile_path = sandbox.write_profile(run_dir)
        sandbox.prepare_home(run_dir)

        proxy = EngineProxy(eng.API, config.PROXY_PORT, model_id, bundle / "requests.jsonl",
                            bundle / "first-request.json").start()
        try:
            live.step("sandbox")
            passed, checks = sandbox.selftest(run_dir, check_proxy=True)
            record["isolation"] = {
                "method": "macOS Seatbelt sandbox (sandbox-exec), deny by default",
                "selftest_passed": passed, "checks": checks,
                "profile_sha256": package.sha256_file(profile_path),
            }
            setup_s = round(time.time() - t_setup0, 2)
            if not passed:
                raise RunBlocked("the isolation self-test failed; see isolation.checks in run.json")
            log(f"isolation self-test passed ({len(checks)} checks). Running Codex at effort '{effort}' …")
            live.step("building", sandbox_checks=len(checks), building_started=time.time())
            live.watch(proxy, eng.NAME, model.get("storage_gb"),
                       lambda usage: pricing.cost(model.get("base_model"), model_id, usage))
            result = codex.run(run_dir, prompt_text, timeout_min * 60 if timeout_min else None, bundle / "events.jsonl",
                               run_dir / "final-message.txt", bundle / "codex-stderr.log",
                               idle_s=config.IDLE_STOP_MIN * 60, activity=lambda: proxy.last_activity)
        finally:
            live.stop_watching()
            proxy.stop()

        final = run_dir / "final-message.txt"
        (bundle / "final-message.txt").write_text(final.read_text() if final.exists() else "")
        shutil.copy(profile_path, bundle / "sandbox.sb")

        usage = ((result["turn_completed"] or {}).get("usage")) or {}
        tokens = {
            "input": usage.get("input_tokens"),
            "cached_input": usage.get("cached_input_tokens"),
            "cache_write": usage.get("cache_write_input_tokens", 0),
            "output": usage.get("output_tokens"),
            "reasoning_output": usage.get("reasoning_output_tokens"),
            "source": "Codex turn.completed usage",
        }
        if not eng.REPORTS_REASONING_TOKENS:
            tokens["reasoning_output"] = None
            tokens["reasoning_output_note"] = (f"{eng.NAME} {eng.version()} doesn't report reasoning tokens separately; "
                                               "they're included in the output tokens")
        if tokens["input"] is not None and tokens["output"] is not None:
            tokens["total"] = tokens["input"] + tokens["output"]
        else:
            tokens["total"] = None
        engine_sum = proxy.summary()
        # A fresh engine has nothing cached, so a run's first request must report no cached input. Anything else
        # means something carried over from an earlier run.
        first = next((r for r in proxy.records if r.get("path") == "/v1/responses" and r.get("usage")), None)
        record["isolation"]["first_request_cached_tokens"] = (
            ((first["usage"].get("input_tokens_details") or {}).get("cached_tokens") or 0) if first else None)
        cross = {k: engine_sum[k] for k in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")}
        tokens, record["token_cross_check"] = cross_check(tokens, cross, bool(result["turn_completed"]))

        if result["timed_out"] and result["stopped_for"] == "no activity":
            status, detail = "stalled", f"stopped after {config.IDLE_STOP_MIN:g} minutes with no activity"
        elif result["timed_out"]:
            status, detail = "timeout", f"stopped at its {timeout_min}-minute limit"
        elif result["turn_completed"] and result["exit_code"] == 0:
            status, detail = "complete", None
        else:
            status = "failed"
            detail = ((result["turn_failed"] or {}).get("error") or {}).get("message") or f"Codex exited {result['exit_code']}"

        stderr_text = (bundle / "codex-stderr.log").read_text()
        files = package.snapshot(workspace)
        made = [f for f in files if staged.get(f["path"]) is None or staged[f["path"]] != f.get("sha256")]
        if status == "complete" and not made and prompt_kind != "test":
            status, detail = "failed", (no_build_reason(bundle / "final-message.txt") if not staged
                                        else "the model left the starter files as they were and made nothing")
        zip_info = package.make_zip(workspace, bundle / "source.zip", files) if files else None
        entry_file = package.entry_page([f["path"] for f in files])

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
            "effort": {"requested": effort, "offered": efforts, "sent": engine_sum["efforts_sent"],
                       "verified": engine_sum["efforts_sent"] == [effort]},
            "harness": {"name": "Codex CLI", "version": codex.version(), "command": "codex exec --ephemeral --json",
                        "tools_offered": engine_sum["tools_offered"], "features_disabled": codex.DISABLED_FEATURES},
            "engine": {**eng.record(placement, model), "routing": routing},
            "machine": telemetry.machine(),
            "timing": {"submitted_at": iso(result["t_submit"]),
                       "finished_at": iso(result["t_turn_end"] or result["t_exit"]),
                       "elapsed_seconds": result["elapsed_seconds"],
                       "boundary": "prompt handed to Codex -> Codex reports the turn finished",
                       "setup_seconds": setup_s, "model_load_seconds": placement["load_seconds"],
                       "time_limit_seconds": timeout_min * 60 if timeout_min else None,
                       "idle_stop_seconds": config.IDLE_STOP_MIN * 60,
                       "timed_out": result["timed_out"], "stopped_for": result["stopped_for"]},
            "tokens": tokens,
            "cost": pricing.cost(model.get("base_model"), model_id,
                                 {"input_tokens": tokens["input"] or 0, "cached_input_tokens": tokens["cached_input"] or 0,
                                  "output_tokens": tokens["output"] or 0}),
            "requests": {"count": engine_sum["requests"], "failed": engine_sum["failed_requests"],
                         "rejected_by_proxy": engine_sum["rejected"]},
            "codex": {"exit_code": result["exit_code"], "stream_errors": result["errors"],
                      "tool_call_errors": stderr_text.count("codex_core::tools::router: error")},
            "build": {"files": files, "file_count": len(files),
                      "total_bytes": sum(f.get("bytes", 0) for f in files), "zip": zip_info, "entry_file": entry_file},
        })
        record["isolation"]["setup_note"] = "self-test ran inside this run's sandbox just before the prompt"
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
                  elapsed_seconds=(record.get("timing") or {}).get("elapsed_seconds"))
        problems = package.validate(record, bundle) if ran else []
        record["validation"] = {"passed": ran and not problems, "problems": problems, "checked_at": iso(time.time())}
        package.write_json(bundle / "run.json", record)
        if not ran or not problems:
            live.step("wipe")
            record["purge"] = purge(run_dir, eng)
            package.write_json(bundle / "run.json", record)
        else:
            record["purge"] = {"done": False, "reason": "validation failed; the sandbox is kept for inspection",
                               "sandbox": str(run_dir)}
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
    return record, bundle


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
            "model": listing.display_name(model) if model.get("id") else None, "model_id": model.get("id"),
            "quantization": model.get("quantization"),
            "engine": eng.get("name"), "engine_version": eng.get("version"),
            "effort": effort.get("requested") if isinstance(effort, dict) else effort,
            "context_tokens": eng.get("context_length") or model.get("context_length"),
            "prompt_id": prompt.get("id"), "round": prompt.get("round"), "round_title": prompt.get("title"),
            "status_detail": record.get("status_detail"),
            "tokens": {"input": t.get("input"), "output": t.get("output"), "total": t.get("total")},
            "cost_usd": (record.get("cost") or {}).get("api_equivalent_usd"),
            "elapsed_seconds": (record.get("timing") or {}).get("elapsed_seconds")}


def purge(run_dir, eng):
    """Delete the run's sandbox (workspace, Codex config and memory databases, temp files), unload the model and
    clear the engine's caches."""
    out = {"done": False}
    try:
        out["unload"] = eng.unload_all()
        out["model_unloaded"] = True
    except Exception as e:
        out["model_unloaded"] = False
        out["unload_error"] = str(e)
    shutil.rmtree(run_dir, ignore_errors=True)
    out["sandbox_deleted"] = not Path(run_dir).exists()
    out["done"] = out["sandbox_deleted"] and out["model_unloaded"]
    out["at"] = iso(time.time())
    return out
