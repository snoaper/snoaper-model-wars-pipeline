"""The worker: runs queued jobs one at a time, only when the machine is quiet, and uploads each checked run. (A round
can allow two frontier models to build it at once: Beside, below.)

1. Takes the run lock, so only one run happens at a time (mw run and mw escapetest take it too).
2. Cleans up after any run that was cut off: stops its leftover processes, sets its partial bundle aside under
   data/interrupted/, deletes its sandbox, unloads the engines and queues the job again.
3. Uploads any checked bundles still waiting in the outbox.
4. Until the queue is empty: runs the machine-quiet check; if the machine isn't quiet, waits and looks again (up to
   WORKER_WAIT_MIN minutes, then leaves the rest for the next day). Otherwise picks the first job whose model fits
   in free memory, runs it, records the outcome on the job, and uploads the run.
5. Stops the engines it started, and sends one notification with what happened.

The dashboard's buttons (asked for 19 December): Start runs `mw daily` straight away; Stop after this run lets the
running job finish (checks, upload, wipe) and then stops, before the next job; Emergency stop stops the run now,
throws its partial work away and puts its job back in the queue.
"""
import datetime as dt
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import config, live, models, queue, quiet, rounds, sandbox, slots, upload
from .engines import ENGINES
from .run import RunBlocked, preflight, run_job, wipe_after_upload

LOCK = config.DATA / "run.lock"
WORKER_STATE = config.DATA / "worker.json"
STOP_AFTER = config.DATA / "stop-after-run"     # present: finish the running job, then stop
RUN_BUTTON = config.DATA / "run-button.json"    # the process the dashboard's Run button started
STOPPED_AS_ASKED = "stopped after the run, as asked"


def _read_worker_state():
    """What an earlier worker that was cut off left behind (None if it finished properly)."""
    try:
        return json.loads(WORKER_STATE.read_text())
    except (FileNotFoundError, ValueError):
        return None


def stamp(msg):
    print(f"{dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  {msg}", flush=True)


def notify(text, title="Snoaper Model Wars Pipeline"):
    """A macOS notification, plus a line in data/logs/alerts.log."""
    config.ensure_dirs()
    with open(config.LOGS / "alerts.log", "a") as f:
        f.write(f"{dt.datetime.now().isoformat(timespec='seconds')}  {text}\n")
    script = f"display notification {json.dumps(text)} with title {json.dumps(title)}"
    subprocess.run(["osascript", "-e", script], capture_output=True)


@contextmanager
def run_lock(wait_s=0, log=stamp):
    """Hold the pipeline's run lock. Yields False if another run still holds it after wait_s seconds."""
    config.ensure_dirs()
    f = open(LOCK, "a+")
    t0 = time.time()
    while True:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            if time.time() - t0 >= wait_s:
                f.close()
                yield False
                return
            log("another run is in progress; waiting for it to finish …")
            time.sleep(min(60, max(1, wait_s)))
    f.seek(0)
    f.truncate()
    f.write(str(os.getpid()))
    f.flush()
    try:
        yield True
    finally:
        try:
            f.seek(0)
            f.truncate()   # an empty lock file means nobody holds it (status() reads the holder's pid from it)
        except OSError:
            pass
        fcntl.flock(f, fcntl.LOCK_UN)
        f.close()


def _kept_sandboxes():
    """Sandboxes kept on purpose, because a run's checks failed: they stay for inspection."""
    kept = {j["kept_sandbox"] for j in queue.jobs(["held"]) if j["kept_sandbox"]}
    for run_json in config.DATA.glob("*/*/run.json"):
        try:
            purge = json.loads(run_json.read_text()).get("purge") or {}
        except ValueError:
            continue
        if purge.get("sandbox") and not purge.get("done") and not purge.get("after_upload"):
            kept.add(purge["sandbox"])   # a sandbox waiting for its upload's wipe isn't kept: a cut-off run's goes
    return kept


def _cut_off(job, out):
    """A running job whose run was cut off: set its partial bundle aside and queue it again, unless it's out of
    attempts. Adds what it did to out."""
    if job["bundle"] and Path(job["bundle"]).exists():
        dest = config.DATA / "interrupted" / Path(job["bundle"]).name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(job["bundle"], dest)
        out.setdefault("bundles_set_aside", []).append(str(dest))
    again = job["attempts"] < job["max_attempts"]
    queue.update(job["id"], event="interrupted", note=f"run {job['run_id']} was cut off",
                 status="queued" if again else "failed",
                 detail=f"run {job['run_id']} was cut off" + ("" if again else "; out of attempts"))
    out.setdefault("jobs_requeued" if again else "jobs_failed", []).append(job["id"])


def recover(log=stamp):
    """Clean up after runs that were cut off. Call only while holding the run lock (so no run is in progress)."""
    out = {"processes_stopped": [], "jobs_requeued": [], "sandboxes_deleted": [], "bundles_set_aside": []}
    # A leftover run process names a run folder (the run root plus a 12-character run id) on its command line, or
    # works inside one. Codex runs each command in its own process group, so stop every process under it too.
    # A second run's own process (mw beside) outlives a worker that was cut off, so it's stopped here as well.
    run_path = re.compile(re.escape(str(config.RUN_ROOT)) + r"/[0-9a-f]{12}(/|\b)")
    ps = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True).stdout.splitlines()
    parents, commands = {}, {}
    for line in ps:
        parts = line.strip().split(None, 2)
        if len(parts) >= 2:
            parents[int(parts[0])] = int(parts[1])
            commands[int(parts[0])] = parts[2] if len(parts) == 3 else ""
    mine, p = set(), os.getpid()
    while p and p not in mine:   # this worker and everything above it
        mine.add(p)
        p = parents.get(p)
    roots = {pid for pid, cmd in commands.items() if run_path.search(cmd) or _mw_kind(cmd) == "beside"}
    cwd = subprocess.run(["lsof", "-a", "-d", "cwd", "-F", "pn"], capture_output=True, text=True).stdout
    pid = None
    for line in cwd.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and pid and (line[1:] + "/").startswith(str(config.RUN_ROOT) + "/") \
                and line[1:].rstrip("/") != str(config.RUN_ROOT):
            roots.add(pid)
    children = {}
    for c, par in parents.items():
        children.setdefault(par, []).append(c)
    stack, found = list(roots), set()
    while stack:
        p = stack.pop()
        if p in found or p in mine:
            continue
        found.add(p)
        stack.extend(children.get(p, []))
    out["processes_stopped"] = sorted(found)

    def _signal(pid, sig):
        try:
            os.kill(pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
    for pid in out["processes_stopped"]:
        _signal(pid, signal.SIGTERM)
    if out["processes_stopped"]:
        time.sleep(3)
        for pid in out["processes_stopped"]:
            _signal(pid, signal.SIGKILL)
    for job in queue.jobs(["running"]):
        _cut_off(job, out)
    slots.clear()
    kept = _kept_sandboxes()
    if config.RUN_ROOT.exists():
        for d in config.RUN_ROOT.iterdir():
            if d.is_dir() and str(d) not in kept:
                shutil.rmtree(d, ignore_errors=True)
                out["sandboxes_deleted"].append(d.name)
    crashed = _read_worker_state()
    for name, eng in ENGINES.items():
        try:
            if eng.is_up() and (name != "ollama" or eng.started_by_mw()):
                eng.unload_all()
                if crashed is not None and name not in crashed.get("engines_before", []):
                    eng.stop()   # started by a worker that was cut off: nothing else wants it running
                    out.setdefault("engines_stopped", []).append(name)
        except Exception as e:
            log(f"couldn't unload {name}: {e}")
    WORKER_STATE.unlink(missing_ok=True)
    if any(out.values()):
        log(f"cleaned up after an interrupted run: {out}")
    return out


def _upload_status(bundle, kind, log, delete_after=True):
    if kind == "test":
        return "not uploaded (pipeline test)"
    ok, why = upload.configured()
    if not ok:
        return f"waiting in the outbox: {why}"
    try:
        got = upload.publish(Path(bundle), delete_after=delete_after, log=log)
        if got.get("listed"):
            return f"uploaded, verified and listed under {got['listed']['round']}"
        return f"uploaded and verified, not listed: {got.get('not_listed_because')}"
    except Exception as e:
        notify(f"Upload of {Path(bundle).name} failed: {e}")
        return f"upload failed, kept in the outbox: {e}"


def voids_in_a_row(job_id):
    """How many of the job's latest runs in a row were void (a Retry or a run that counted ends the count)."""
    n = 0
    for e in queue.events(job_id, 200):
        if e["event"] == "void":
            n += 1
        elif e["event"] in ("retry", "done", "failed", "stopped", "blocked"):
            break
    return n


def free_leftovers(log=stamp):
    """Between runs, no model should be loaded in the pipeline's engines. One that is (a run that ended without
    unloading it) holds memory the next round needs: unload it. Your own Ollama app isn't touched. Returns the
    engines that had one."""
    freed = []
    for name, eng in ENGINES.items():
        try:
            if not eng.is_up() or (name == "ollama" and not eng.started_by_mw()):
                continue
            has = bool(eng.loaded()) if name == "ollama" else bool(eng.state("instances") or eng.model_processes())
            if has:
                eng.unload_all()
                freed.append(name)
        except Exception as e:
            log(f"couldn't unload {name}: {e}")
    return freed


def run_one(job, q, log=stamp):
    """Run one job and record the outcome on it."""
    attempt = queue.start(job["id"], os.getpid())
    if attempt is None:
        return "cancelled"   # removed while the worker was checking the machine or the engine
    job = queue.get(job["id"])  # claim first, then read the settings the dashboard can no longer change
    wrapped = bool(job["intelligence_wrapper"])
    prompt_file = config.DATA / "job-prompts" / f"{job['id']}.md"
    prompt_file.parent.mkdir(parents=True, exist_ok=True)
    prompt_file.write_text(job["prompt_text"])
    info = {"id": job["id"], "attempt": attempt, "launched_by": os.environ.get("MWP_LAUNCHED_BY", "mw worker"),
            "queued_at": job["created_at"], "source": job["source"]}
    if wrapped:
        info.update(intelligence_wrapper=True, wrapper_of=job["wrapper_of"])

    def on_start(run_id, run_dir, bundle):
        queue.update(job["id"], run_id=run_id, run_dir=str(run_dir), bundle=str(bundle))

    log(f"job #{job['id']}: {job['model']} · {job['prompt_id']} · effort {job['effort']} (attempt {attempt})")
    try:
        follow_up = None
        if job["follow_up_of"] is not None:
            # A follow-up starts from the first run's own files, fetched back and checked against this Mac's ledger.
            from . import followup
            info["follow_up_of"] = job["follow_up_of"]
            try:
                first = queue.get(job["follow_up_of"])
                follow_up = followup.fetch_original(dict(first) if first else {"id": job["follow_up_of"]})
                # Earlier follow-ups of the same run that were listed: this one's card replaces theirs.
                follow_up["replaces"] = [j["run_id"] for j in queue.follow_ups_of(job["follow_up_of"])
                                         if j["id"] != job["id"] and j["status"] == "done" and j["run_id"]]
            except followup.FollowUpError as e:
                raise RunBlocked(str(e))
        record, bundle = run_job(job["model"], str(prompt_file), job["effort"], engine=job["engine"],
                                 timeout_min=job["timeout_min"], log=log, job=info, quiet=q, on_start=on_start,
                                 prompt_source=job["prompt_file"], context=job["context"], intelligence_wrapper=wrapped,
                                 follow_up=follow_up, wipe_last=True)
    except RunBlocked as e:
        live.end("waiting" if e.transient else "blocked", str(e), job_id=job["id"])
        if e.transient:
            queue.wait(job["id"], str(e))
        else:
            queue.finish(job["id"], "blocked", str(e))
        log(f"job #{job['id']} {'waiting' if e.transient else 'blocked'}: {e}")
        return "waiting" if e.transient else "blocked"
    except Exception as e:
        live.end("error", f"{type(e).__name__}: {e}", job_id=job["id"])
        state = queue.fail_or_retry(job["id"], f"{type(e).__name__}: {e}")
        log(f"job #{job['id']} hit a pipeline error ({type(e).__name__}: {e}); {state}")
        if state == "failed":
            notify(f"Job #{job['id']} failed after {attempt} attempts: {type(e).__name__}: {e}"[:200])
        return state
    finally:
        prompt_file.unlink(missing_ok=True)

    v, purge = record["validation"], record.get("purge") or {}
    limit = record.get("plan_limit")
    if record.get("sign_in_refused") and not limit and purge.get("done") and record["status"] != "complete":
        # The provider refused the sign-in (it expired, or was signed out): not the model's fault. This plan's jobs
        # wait, and are tried again every 6 hours, until it's signed in again under Settings.
        limit = {"resets_at": time.time() + 6 * 3600, "message": record["sign_in_refused"], "sign_in": True}
    if limit and purge.get("done") and record["status"] != "complete":
        # The subscription's usage limit, not the model: this job and the engine's other jobs wait until it resets,
        # without using up an attempt. The run's record stays in data/not-sent; nothing was sent.
        until = float(limit["resets_at"])
        when = dt.datetime.fromtimestamp(until).strftime("%H:%M on %-d %B")
        reason = (f"{job['engine']} refused its sign-in: sign in again under Settings > Sign-ins (tried again at {when})"
                  if limit.get("sign_in") else f"the {job['engine']} plan's usage limit was reached; waiting until {when}")
        # Several accounts: only the one the run used waits. If another is free, the round is redone on it now.
        account = record.get("account") or job["engine"]
        other = None
        try:
            from . import frontier, usage
            several = len(frontier.accounts(job["engine"])) > 1
            usage.hold_account(account, until, reason)
            if several:
                other = usage.pick_account(job["engine"], job["model"])
        except Exception as e:
            log(f"couldn't hold the account or look for another ({type(e).__name__}: {e})")
        if other and other.get("account") and other["account"] != account:
            label = next((a["label"] for a in frontier.accounts(job["engine"]) if a["id"] == account), account)
            moved = f"{label}: {reason}; redoing it on {other['label']}"
            queue.update(job["id"], event="plan limit", note=limit.get("message"), status="queued", not_before=0,
                         attempts=max(0, attempt - 1), worker_pid=None, detail=moved)
            queue.move(job["id"], "top")
            live.end("waiting", moved, job_id=job["id"])
            log(f"job #{job['id']}: {moved}")
            return "waiting"
        if other and other.get("low"):
            until = min(until, float(other["low"]["resets_at"]))   # the first account that's free again
            when = dt.datetime.fromtimestamp(until).strftime("%H:%M on %-d %B")
            reason = f"every signed-in {PLAN_NAMES.get(job['engine'], job['engine'])} account is at its limit, under " \
                     f"its floor or held; waiting until {when}"
        queue.update(job["id"], event="plan limit", note=limit.get("message"), status="waiting", not_before=until,
                     attempts=max(0, attempt - 1), worker_pid=None, detail=reason)
        held = hold_engine(job["engine"], until, reason, skip=job["id"])
        live.end("waiting", reason, job_id=job["id"])
        notify(f"Job #{job['id']}: {reason}" + (f" ({held} more {job['engine']} jobs wait too)" if held else ""))
        log(f"job #{job['id']}: {reason}; {held} other {job['engine']} jobs wait too")
        return "waiting"
    if record["status"] == "void" and purge.get("done"):
        # Other work on the Mac disturbed the run, so its timings don't stand (decided 20 December 2026): nothing was
        # sent, and it's redone first in line without using up an attempt. MAX_VOIDS in a row, and it waits in History,
        # where Retry puts it back.
        reason = record.get("status_detail") or "void: other work on this Mac disturbed the run"
        voids = voids_in_a_row(job["id"]) + 1
        if voids >= config.MAX_VOIDS:
            said = reason.replace(", and it's redone first in line", "")
            why = f"{said}. Void {voids} times in a row, so it waits here"
            queue.finish(job["id"], "failed", why, result="void", bundle=str(bundle), upload="not sent")
            queue.update(job["id"], event="void", note=reason)
            live.end("void", why, job_id=job["id"])
            notify(f"Job #{job['id']}: {why}"[:200])
            log(f"job #{job['id']}: {why}")
            return "failed"
        queue.update(job["id"], event="void", note=reason, status="queued", detail=f"redoing it: {reason}",
                     attempts=max(0, attempt - 1), worker_pid=None, not_before=0, result="void", bundle=str(bundle))
        queue.move(job["id"], "top")
        live.end("void", reason, job_id=job["id"])
        log(f"job #{job['id']} {reason} (void {voids} of {config.MAX_VOIDS})")
        return "void"
    if v["passed"] and purge.get("done") and record["status"] != "complete" and job["prompt_kind"] != "test":
        # Only complete runs are sent. One try: it isn't put back in the queue; `mw retry` does that.
        why = record.get("status_detail") or "it did not finish"
        reason = f"{why if record['status'] == 'failed' else record['status'] + ': ' + why}; nothing was sent"
        queue.finish(job["id"], "failed", reason, result=record["status"], bundle=str(bundle), upload="not sent")
        live.end("failed", reason, job_id=job["id"])
        notify(f"Job #{job['id']} failed: {reason}"[:200])
        log(f"job #{job['id']} failed: {reason}. mw retry {job['id']} puts it back in the queue")
        return "failed"
    if v["passed"] and (purge.get("done") or purge.get("after_upload")):
        if wrapped or record.get("intelligence_wrapper"):
            note = "kept locally (intelligence wrapper)"
            live.end("local", note, job_id=job["id"])
            queue.finish(job["id"], "done", note, result=record["status"], bundle=str(bundle), upload=note)
            log(f"job #{job['id']} done: {note} in {bundle}")
            return "done"
        live.step("upload")
        last = bool(purge.get("after_upload"))
        upload_state = _upload_status(bundle, job["prompt_kind"], log, delete_after=not last)
        listed = upload_state.startswith("uploaded, verified and listed")
        if listed:
            live.step("listed")
        if last:
            # The last step: list it, then delete it (decided 21 December 2026). An upload that didn't finish keeps
            # its bundle in the outbox for the next worker run; the sandbox and the model go either way.
            sent = upload_state.startswith("uploaded")
            live.step("wipe", marks={} if listed else {"listed": ["", "Not listed"]} if sent
                      else {"upload": ["x", "Not sent"], "listed": ["", None]})
            wiped = wipe_after_upload(record["run_id"], bundle, keep_bundle=not sent)
            if not wiped.get("done") and sent:
                upload_state += f"; the wipe didn't finish: {wiped}"
                notify(f"Job #{job['id']}: the wipe after its upload didn't finish"[:200])
            log(f"job #{job['id']}: wiped {'(local copy kept in the outbox)' if not sent else ''}".rstrip())
        live.end("listed" if listed else "stored" if upload_state.startswith("uploaded") else "not sent", upload_state, job_id=job["id"])
        queue.finish(job["id"], "done", f"{record['status']}; {upload_state}", result=record["status"],
                     bundle=str(bundle), upload=upload_state)
        log(f"job #{job['id']} done: {record['status']} in {record['timing']['elapsed_seconds']} s; {upload_state}")
        return "done"
    detail = "; ".join(v["problems"]) or f"purge incomplete: {purge}"
    queue.finish(job["id"], "held", detail, result=record.get("status"), bundle=str(bundle),
                 kept_sandbox=purge.get("sandbox"))
    live.end("held", detail, job_id=job["id"])
    notify(f"Job #{job['id']} is held: its checks before delete failed. {detail[:120]}")
    log(f"job #{job['id']} held: {detail}")
    return "held"


def hold_engine(engine, until, reason, skip=None, model=None):
    """Make every queued job for this engine (or only this model's) wait until `until` (a plan's usage limit).
    Returns how many."""
    n = 0
    for j in queue.jobs(["queued", "waiting"]):
        if j["engine"] == engine and j["id"] != skip and (j["not_before"] or 0) < until \
                and (model is None or j["model"] == model):
            queue.update(j["id"], status="waiting", not_before=until, detail=reason)
            n += 1
    return n


PLAN_NAMES = {"chatgpt": "ChatGPT", "claude": "Claude", "google": "Google"}


def below_plan_floor(job, log):
    """A frontier job whose plan has less usage left than Settings keeps back (10% unless changed) doesn't start: it
    waits until that window resets, and so do the plan's other jobs (only this model's, for a limit the model has to
    itself). Returns whether it waits."""
    if job["engine"] not in PLAN_NAMES:
        return False
    now_job = queue.get(job["id"]) or job
    if (now_job["not_before"] or 0) > time.time():
        return True   # held earlier in this pass, with the rest of its plan
    try:
        from . import frontier, usage
        several = len(frontier.accounts(job["engine"])) > 1
        pick = usage.pick_account(job["engine"], job["model"])
    except Exception as e:
        log(f"couldn't read the {PLAN_NAMES[job['engine']]} plan's usage ({type(e).__name__}: {e}); running anyway")
        return False
    low = pick.get("low")
    if pick.get("account") or not low:
        return False   # an account is free (or none is signed in, which the run itself reports)
    until = float(low["resets_at"])
    when = dt.datetime.fromtimestamp(until).strftime("%H:%M on %-d %B")
    if low.get("held"):
        what = f"{low['label']}: {low['window']}" if several else low["window"]
        reason = f"{what}; waiting until {when}" if "waiting until" not in what else what
    elif several:
        reason = (f"every signed-in {PLAN_NAMES[job['engine']]} account is under its floor or held; the first is free "
                  f"again at {when} ({low['label']}: {low['left_pct']:g}% left in {low['window']}, under its "
                  f"{low['floor']:g}%)")
    else:
        reason = (f"the {PLAN_NAMES[job['engine']]} plan has {low['left_pct']:g}% left ({low['window']}), under the "
                  f"{low['floor']:g}% kept back in Settings; waiting until {when}")
    queue.update(job["id"], event="usage floor", status="waiting", not_before=until, detail=reason)
    held = hold_engine(job["engine"], until, reason, skip=job["id"], model=job["model"] if low["model_only"] else None)
    log(f"job #{job['id']}: {reason}" + (f" ({held} more wait too)" if held else ""))
    return True


def _after_job(job_id, log):
    """Model discovery queues a new model's rounds once its test task has passed (or tries its other build)."""
    try:
        from . import discover
        discover.on_job_finished(job_id, log=log)
    except Exception as e:
        log(f"discovery couldn't act on job #{job_id}: {type(e).__name__}: {e}")


# ---------- two frontier runs at once ----------

def may_share(job):
    """Whether a job may build at the same time as another: its round allows two at once (rounds.py), and its model
    runs on its provider's servers. A local model always has this Mac to itself."""
    return (not queue.local(job) and job["engine"] in rounds.TEAM_ENGINES and not job["intelligence_wrapper"]
            and rounds.of_text(job["prompt_text"])["together"] > 1)


class Beside:
    """A second frontier run next to the worker's own (asked for 22 December 2026: "allow 2 models to build at the same
    time when both are online only"). It's a process of its own, `mw beside`, in slot 2 (slots.py), so each run has its
    own gate, ports and live record. It does its whole job, upload included, and the worker waits for it before it
    runs anything that may not share the Mac.

    While the worker's own run builds, a thread looks for a second one every BESIDE_LOOK_S seconds: the first waiting
    job that may share and whose plan has an account the first run isn't using. Between runs, the worker's loop does
    its own looking."""

    def __init__(self, may_start, log=stamp):
        self.may_start, self.log = may_start, log
        self.proc, self.job_id = None, None
        self.ended = []          # [(job id, outcome)] the worker hasn't taken in yet
        self._later = {}         # job id -> when to try it again, for one that couldn't run beside the first
        self._lock = threading.RLock()

    def running(self):
        """The second run's job id while it goes, or None. Notes the outcome of one that has just ended."""
        with self._lock:
            if self.proc is None:
                return None
            if self.proc.poll() is None:
                return self.job_id
            jid, code, self.proc, self.job_id = self.job_id, self.proc.returncode, None, None
            job = queue.get(jid)
            if job["status"] == "running" and job["worker_pid"] not in (None, os.getpid()):
                out = {}   # its process died in mid-run: only its own things are cleaned up, not the run beside it
                if job["run_dir"]:
                    sandbox.stop_leftovers(job["run_dir"])
                    shutil.rmtree(job["run_dir"], ignore_errors=True)
                _cut_off(job, out)
                self.log(f"job #{jid}: the second run's process ended by itself (code {code}): {out}")
            status = queue.get(jid)["status"]
            outcome = "waiting" if status == "queued" else status
            if outcome == "waiting":
                self._later[jid] = time.time() + config.WORKER_RECHECK_S
            self.ended.append((jid, outcome))
            self.log(f"job #{jid}: the second run is over ({outcome})")
            return None

    def take_ended(self):
        """[(job id, outcome)] of second runs that ended since the last call."""
        with self._lock:
            self.running()
            got, self.ended = self.ended, []
            return got

    def look(self, first_id):
        """Start a second run beside job first_id, if one is ready. Returns its job id, or None."""
        with self._lock:
            if self.running() or not self.may_start():
                return None
            switched_off = models.checker()
            for j in queue.ready():
                if (j["id"] == first_id or self._later.get(j["id"], 0) > time.time() or switched_off(j)
                        or not self.can_join(j)):
                    continue
                try:
                    preflight(j["model"], j["effort"], j["engine"], log=self.log, context=j["context"])
                except RunBlocked:
                    continue   # the worker's own turn at it says why
                return self._start(j)
            return None

    def can_join(self, job):
        """Whether a job may go beside the run that's building now, on an account that run isn't using."""
        if not may_share(job):
            return False
        try:
            from . import usage
            return bool(usage.pick_account(job["engine"], job["model"], busy=slots.in_use())["account"])
        except Exception as e:
            self.log(f"job #{job['id']}: couldn't check for a free account ({type(e).__name__}: {e})")
            return False

    def _start(self, job):
        self.log(f"job #{job['id']}: {job['model']} starts beside the run that's building (both on their providers' servers)")
        self.proc = subprocess.Popen(beside_command(job["id"]), cwd=str(config.PROJECT), stdin=subprocess.DEVNULL,
                                     env=dict(os.environ, MWP_SLOT="2"))
        self.job_id = job["id"]
        return self.job_id

    @contextmanager
    def while_building(self, job):
        """While the worker's own run builds, look for a second one to go beside it."""
        if not may_share(job):
            yield
            return
        over = threading.Event()

        def watch():
            while not over.wait(config.BESIDE_LOOK_S):
                # Only once the first run has its account: until then its claim could still go either way.
                if any(s["job_id"] == job["id"] for s in slots.running()):
                    try:
                        self.look(job["id"])
                    except Exception as e:
                        self.log(f"couldn't start a second run: {type(e).__name__}: {e}")
        t = threading.Thread(target=watch, daemon=True)
        t.start()
        try:
            yield
        finally:
            over.set()
            t.join()

    def wait(self):
        """Until the second run is over: the worker never ends, or starts work that can't share, before that."""
        while self.running():
            time.sleep(1)


def beside_command(job_id):
    return [sys.executable, "-I", str(config.PROJECT / "mw"), "beside", "--job", str(job_id)]


def second_run(job_id, log=stamp):
    """`mw beside --job N`: the second of two runs, started by the worker that holds the run lock (Beside)."""
    try:
        holder = int(LOCK.read_text().strip() or 0)
    except (FileNotFoundError, ValueError):
        holder = 0
    if config.SLOT != 2 or not holder or holder != os.getppid():
        log("mw beside is started by the worker while a frontier run builds; it does nothing by itself")
        return 2
    job = queue.get(job_id)
    if not job or not may_share(job):
        log(f"job #{job_id} may not share the Mac with another run")
        return 2

    def said(msg):
        log(f"second run: {msg}")
    run_one(job, dict(quiet.check(), beside=True), said)
    return 0


def work(wait_min=None, max_jobs=None, until=None, skip_quiet=False, log=stamp):
    """Run the queue until it's empty, or until the machine has stayed busy (or short of memory) for wait_min minutes
    in a row. until ("HH:MM") stops it starting new jobs after that time of day."""
    wait_min = config.WORKER_WAIT_MIN if wait_min is None else wait_min
    stop_at = None
    if until:
        h, m = (int(x) for x in until.split(":"))
        stop_at = dt.datetime.now().replace(hour=h, minute=m, second=0, microsecond=0)
        if stop_at <= dt.datetime.now():
            stop_at += dt.timedelta(days=1)
    summary = {"ran": [], "outcomes": {}, "stopped_because": None, "uploads": None}
    STOP_AFTER.unlink(missing_ok=True)   # a request from an earlier run doesn't carry over
    with run_lock(wait_s=wait_min * 60, log=log) as got:
        if not got:
            summary["stopped_because"] = "another run held the lock the whole time"
            log(summary["stopped_because"])
            return summary
        recover(log)
        engines_before = {n for n, e in ENGINES.items() if e.is_up()}
        WORKER_STATE.write_text(json.dumps({"pid": os.getpid(), "started_at": dt.datetime.now().isoformat(),
                                            "engines_before": sorted(engines_before)}))
        uploaded, failed = upload.publish_pending(log=log)
        summary["uploads"] = {"uploaded": uploaded, "waiting": failed}
        if uploaded or failed:
            log(f"outbox: {len(uploaded)} uploaded, {len(failed)} still waiting")
        waiting_since = None
        beside = Beside(lambda: not STOP_AFTER.exists() and not (stop_at and dt.datetime.now() >= stop_at)
                        and (max_jobs is None or len(summary["ran"]) + 2 <= max_jobs), log)

        def take_in():
            """Second runs that have ended count like the worker's own."""
            for jid, outcome in beside.take_ended():
                summary["ran"].append(jid)
                summary["outcomes"][jid] = outcome
                _after_job(jid, log)

        def waited_too_long():
            nonlocal waiting_since
            waiting_since = waiting_since or time.time()
            return time.time() - waiting_since >= wait_min * 60

        try:
            while True:
                take_in()
                second = beside.running()
                if STOP_AFTER.exists():
                    summary["stopped_because"] = STOPPED_AS_ASKED
                    break
                if max_jobs is not None and len(summary["ran"]) + bool(second) >= max_jobs:
                    summary["stopped_because"] = f"ran the maximum of {max_jobs} jobs"
                    break
                if stop_at and dt.datetime.now() >= stop_at:
                    summary["stopped_because"] = f"it's past {until}, when no new job may start"
                    break
                models.remove_rounds()   # a model switched off in the Models list isn't worked on: its rounds leave
                switched_off = models.checker()   # the queue (any queued since, too); the filter is a second guard
                jobs = [j for j in queue.ready() if not switched_off(j)]
                if not queue.wrapper_on():   # the Settings switch is off: a wrapped job waits until it's on again
                    for j in (j for j in jobs if j["intelligence_wrapper"]):
                        queue.wait(j["id"], queue.WRAPPER_OFF)
                    jobs = [j for j in jobs if not j["intelligence_wrapper"]]
                jobs = hold_local(jobs)
                had_local = any(queue.local(j) for j in jobs)
                jobs, rest = hold_for_rest(jobs)
                if second:   # a second run is still building: only a job that may share the Mac with it goes now
                    jobs = [j for j in jobs if j["id"] != second and beside.can_join(j)]   # (it may not have claimed its own yet)
                    if not jobs:
                        _nap(min(10, config.BESIDE_LOOK_S))
                        continue
                if rest and had_local and not jobs:   # only local rounds are left, and the Mac is cooling down
                    log(f"{rest}. Looking again in {config.WORKER_RECHECK_S // 60} min.")
                    _nap(config.WORKER_RECHECK_S)
                    continue
                if not jobs:
                    paused = queue.local_paused()
                    later = [j for j in queue.jobs(["queued", "waiting"])
                             if j["not_before"] > time.time() and not switched_off(j) and not (paused and queue.local(j))]
                    soonest = min((j["not_before"] for j in later), default=None)
                    if soonest and soonest - time.time() < wait_min * 60:
                        _nap(max(1, soonest - time.time()))
                        continue
                    summary["stopped_because"] = "the queue is empty" if not later else "only retries for later remain"
                    break
                q = quiet.check()
                shares = bool(second) and not q.get("too_hot")   # what's going on is the second run, which allows it
                if shares:
                    q["beside"] = True
                busy_ok = shares or skip_quiet or not config.settings().get("only_when_quiet", True)   # read each time: applies at the next check
                if must_wait(q, busy_ok, skip_quiet):
                    busy_ok = False   # a hot Mac holds the round even when Settings let rounds share the Mac
                if busy_ok and not q["quiet"] and not shares:
                    q["skipped"] = ("the quiet check was skipped for this run (mw worker --skip-quiet), so its timings may be skewed"
                                    if skip_quiet else "'Only run when this Mac has the GPU to itself' is off in Settings, so this run shared the Mac "
                                    "with other work and its timings may be slower than on a quiet Mac")
                    log("machine not quiet, but " + ("the check is skipped" if skip_quiet else "Settings let rounds run when the Mac is busy")
                        + ": " + "; ".join(q["reasons"]))
                if not q["quiet"] and not busy_ok:
                    reason = "machine not quiet: " + "; ".join(q["reasons"])
                    for j in jobs:
                        queue.wait(j["id"], reason)
                    if waited_too_long():
                        summary["stopped_because"] = reason
                        break
                    log(f"{reason}. Looking again in {config.WORKER_RECHECK_S // 60} min.")
                    _nap(config.WORKER_RECHECK_S)
                    continue
                pick = None
                for j in jobs:
                    if below_plan_floor(j, log):
                        continue
                    try:
                        pre = preflight(j["model"], j["effort"], j["engine"], log=log, context=j["context"],
                                        intelligence_wrapper=bool(j["intelligence_wrapper"]))
                    except RunBlocked as e:
                        if not queue.block_if_waiting(j["id"], str(e)):
                            continue  # the dashboard removed it during preflight
                        summary["outcomes"][j["id"]] = "blocked"
                        log(f"job #{j['id']} blocked: {e}")
                        _after_job(j["id"], log)
                        continue
                    if pre["free_gb"] >= pre["need_gb"]:
                        pick = j
                        break
                    queue.wait(j["id"], f"memory: {pre['free_gb']} GB free, needs {pre['need_gb']} GB")
                if pick is None:
                    if not [j for j in queue.ready() if not switched_off(j)]:
                        continue
                    freed = free_leftovers(log)
                    if freed:   # a model left loaded from an earlier run was holding the memory: look again now
                        log(f"unloaded a model left loaded in {', '.join(freed)}; looking again now")
                        continue
                    if waited_too_long():
                        summary["stopped_because"] = "not enough free memory for any queued job"
                        break
                    log(f"not enough free memory for any queued job. Looking again in {config.WORKER_RECHECK_S // 60} min.")
                    _nap(config.WORKER_RECHECK_S)
                    continue
                waiting_since = None
                with beside.while_building(pick):
                    outcome = run_one(pick, q, log)
                if outcome == "cancelled":
                    continue
                summary["ran"].append(pick["id"])
                summary["outcomes"][pick["id"]] = outcome
                _after_job(pick["id"], log)
        finally:
            if beside.running():
                log(f"waiting for the second run (job #{beside.job_id}) to finish")
            beside.wait()
            take_in()
            for name, eng in ENGINES.items():
                if name not in engines_before and eng.is_up():
                    try:
                        eng.unload_all()
                    except Exception:
                        pass
                    eng.stop()
            WORKER_STATE.unlink(missing_ok=True)
            if summary["stopped_because"] == STOPPED_AS_ASKED:
                STOP_AFTER.unlink(missing_ok=True)
    left = len(queue.jobs(["queued", "waiting"]))
    log(f"worker finished: {summary['stopped_because']}. Ran {len(summary['ran'])} jobs: {summary['outcomes']}")
    if summary["ran"] or (summary["stopped_because"] or "").startswith(("machine not quiet", "not enough")):
        done = sum(1 for o in summary["outcomes"].values() if o == "done")
        why = summary["stopped_because"]
        n = len(summary["ran"])
        notify(f"Ran {n} job{'' if n == 1 else 's'} ({done} done). {why[0].upper() + why[1:]}."
               + (f" {left} still queued." if left else ""))
    return summary


# ---------- the dashboard's Run, Stop after this run and Emergency stop ----------

def _nap(seconds):
    """Sleep, but wake early if someone asked the worker to stop after this run."""
    end = time.time() + seconds
    while time.time() < end and not STOP_AFTER.exists():
        time.sleep(min(2, max(0.05, end - time.time())))


def _command(pid):
    if not pid:
        return ""
    return subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()


def _mw_kind(cmd):
    """'daily', 'worker', 'run' … for a pipeline command line of this project, else None."""
    m = re.search(re.escape(str(config.PROJECT / "mw")) + r"\s+(\w+)", cmd)
    return m.group(1) if m else None


def status():
    """Is a run going? The run lock names its holder (the worker, or a single mw run); the Run button's process
    covers the seconds before it takes the lock (syncing prompts)."""
    out = {"running": False, "pid": None, "kind": None, "since": None, "button_pid": None,
           "stop_after": STOP_AFTER.exists()}
    try:
        pid = int(LOCK.read_text().strip() or 0)
    except (FileNotFoundError, ValueError):
        pid = 0
    kind = _mw_kind(_command(pid))
    if kind and kind != "dashboard":
        out.update(running=True, pid=pid, kind=kind)
    try:
        b = json.loads(RUN_BUTTON.read_text())
        if _mw_kind(_command(b["pid"])):
            out.update(running=True, button_pid=b["pid"], kind=out["kind"] or "starting")
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        pass
    state = _read_worker_state()
    if out["running"]:
        out["since"] = (state or {}).get("started_at")
    return out


def start_from_button():
    """The dashboard's Start button: run the queue now (mw worker), the next job first, kept awake. Syncing prompts
    and finding new models stay with the 06:00 daily run (decided 19 December 2026: Start just takes the next job)."""
    st = status()
    if st["running"]:
        return False, "the pipeline is already running"
    config.ensure_dirs()
    STOP_AFTER.unlink(missing_ok=True)
    logf = open(config.LOGS / "daily.log", "a")
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_GB.UTF-8", "HOME": os.environ.get("HOME", ""),
           **{k: v for k, v in os.environ.items() if k.startswith("MWP_")},   # e.g. a test's own data folder
           "MWP_LAUNCHED_BY": "the dashboard's Start button"}
    p = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-s", sys.executable, "-I", str(config.PROJECT / "mw"), "worker"],
                         cwd=str(config.PROJECT), stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
                         env=env, start_new_session=True)
    logf.close()
    threading.Thread(target=p.wait, daemon=True).start()   # no zombie when it ends
    RUN_BUTTON.write_text(json.dumps({"pid": p.pid, "at": time.time()}))
    return True, p.pid


def hold_local(jobs):
    """While local models are paused in Settings, their rounds wait (with the reason shown in Queue) and only the
    frontier ones are worked on. Once nothing else is left, the worker stops as for an empty queue."""
    if not queue.local_paused():
        if any(j["detail"] == queue.LOCAL_OFF for j in jobs):
            queue.unwait(queue.LOCAL_OFF)   # switched back on: drop the old reason
            return queue.ready()
        return jobs
    for j in jobs:
        if queue.local(j):
            queue.wait(j["id"], queue.LOCAL_OFF)
    return [j for j in jobs if not queue.local(j)]


def hold_for_rest(jobs):
    """While the Mac rests after a hot run (quiet.resting), local rounds wait, saying why, and frontier ones go on.
    Returns (the jobs to work on, the reason local ones wait, or None)."""
    rest = quiet.resting()
    if not rest:
        return jobs, None
    for j in jobs:
        if queue.local(j):
            queue.wait(j["id"], rest)
    return [j for j in jobs if not queue.local(j)], rest


def must_wait(q, busy_ok, skip_quiet):
    """Whether the quiet check q holds the next round. A busy Mac holds it unless Settings (or --skip-quiet) allow
    that; a hot one holds it either way, so the Mac cools between rounds. Only --skip-quiet, by hand, starts one hot."""
    return not q["quiet"] and (not busy_ok or (bool(q.get("too_hot")) and not skip_quiet))


def set_stop_after(on):
    if on:
        if not status()["running"]:
            return False, "nothing is running"
        STOP_AFTER.write_text(dt.datetime.now().isoformat(timespec="seconds"))
    else:
        STOP_AFTER.unlink(missing_ok=True)
    return True, None


def emergency_stop(log=stamp):
    """Stop the running pipeline now: the worker and everything under it, then the same clean-up as after a crash
    (its sandbox deleted, engines unloaded, its partial bundle set aside). Nothing from the run is sent. Its job goes
    to History as stopped, without using up an attempt: Retry there puts it back first in line (decided 19 December
    2026: the stopped run shouldn't quietly start again on the next Start)."""
    st = status()
    if not st["running"]:
        return False, "nothing is running"
    ps = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout.split()
    parents = {int(ps[i]): int(ps[i + 1]) for i in range(0, len(ps) - 1, 2)}
    mine, p = set(), os.getpid()
    while p and p not in mine:   # never this process or anything above it
        mine.add(p)
        p = parents.get(p)
    children = {}
    for c, par in parents.items():
        children.setdefault(par, []).append(c)
    stack, found = [x for x in (st["pid"], st["button_pid"]) if x], set()
    while stack:
        p = stack.pop()
        if p in found or p in mine:
            continue
        found.add(p)
        stack.extend(children.get(p, []))

    def alive(pid):
        try:
            os.kill(pid, 0)
            return True
        except (ProcessLookupError, PermissionError):
            return False
    for pid in found:
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
    t0 = time.time()
    while time.time() - t0 < 5 and any(alive(pid) for pid in found):
        time.sleep(0.2)
    for pid in found:
        if alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    STOP_AFTER.unlink(missing_ok=True)
    RUN_BUTTON.unlink(missing_ok=True)
    with run_lock(wait_s=20, log=log) as got:
        if not got:
            return False, "the run was stopped, but its lock is still held; the clean-up happens on the next run"
        rec = recover(log)
    back = rec.get("jobs_requeued", []) + rec.get("jobs_failed", [])
    for jid in back:
        j = queue.get(jid)
        queue.finish(jid, "stopped", "stopped with the emergency stop; nothing was sent. Retry puts it first in line",
                     worker_pid=None, attempts=max(0, (j["attempts"] if j else 1) - 1))
    live.mark_ended("stopped", "Emergency stop: the run was stopped and nothing was sent. Its job is in History, "
                               "where Retry puts it first in line")
    log(f"emergency stop: stopped {len(found)} processes; jobs stopped and put in History: {back}")
    notify("Emergency stop: the pipeline stopped" + (f"; job #{back[0]} is in History (Retry puts it first in line)."
                                                     if len(back) == 1 else f"; jobs {', '.join(f'#{j}' for j in back)} "
                                                     "are in History (Retry puts one first in line)." if back else "."))
    return True, {"processes_stopped": len(found), "jobs_stopped": back}
