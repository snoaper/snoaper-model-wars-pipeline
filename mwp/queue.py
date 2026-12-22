"""The job queue: one job is one model, one prompt, one effort level and an optional intelligence wrapper.

A job keeps a copy of the exact prompt text it was queued with, so editing a prompt file later doesn't change a
job that's waiting. Every change of state is also written to the events table, with the reason.

Job states:
  queued       waiting its turn
  waiting      its turn came, but the machine wasn't quiet or memory was short; tried again later
  running      in progress
  done         ran, was checked and purged (the model's own result, complete/failed/timeout, is in `result`)
  held         ran, but the checks before delete failed; the sandbox was kept for inspection
  blocked      can't run until something is fixed (model not downloaded, effort not offered, …)
  failed       the pipeline itself failed, after its retries
  cancelled    removed from the queue
"""
import hashlib
import json
import os
import sqlite3
import time
from pathlib import Path

from . import config, rounds

DB = config.DATA / "queue.db"
READY = ("queued", "waiting")
OPEN = ("queued", "waiting", "running")
WRAPPER_HELP = "the intelligence wrapper is only available for local rounds, excluding pipeline tests"
WRAPPER_OFF = "the intelligence wrapper is switched off in Settings"
LOCAL_OFF = "local models are paused in Settings (Run local models on this Mac): only frontier models run"
LOCAL_ENGINES = ("auto", "ollama", "exo")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    source TEXT,
    model TEXT NOT NULL,
    engine TEXT NOT NULL DEFAULT 'auto',
    effort TEXT NOT NULL,
    timeout_min INTEGER NOT NULL,
    priority INTEGER NOT NULL DEFAULT 0,
    prompt_id TEXT NOT NULL,
    prompt_kind TEXT,
    prompt_file TEXT,
    prompt_sha256 TEXT NOT NULL,
    prompt_text TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 2,
    not_before REAL NOT NULL DEFAULT 0,
    run_id TEXT,
    run_dir TEXT,
    bundle TEXT,
    result TEXT,
    upload TEXT,
    kept_sandbox TEXT,
    context INTEGER,
    worker_pid INTEGER,
    started_at TEXT,
    finished_at TEXT,
    released TEXT,
    intelligence_wrapper INTEGER NOT NULL DEFAULT 0,
    wrapper_of INTEGER,
    follow_up_of INTEGER
);
CREATE TABLE IF NOT EXISTS events (
    job_id INTEGER,
    at TEXT NOT NULL,
    event TEXT NOT NULL,
    detail TEXT
);
"""


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def connect():
    config.ensure_dirs()
    db = sqlite3.connect(DB, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    upgrades = {"context": "INTEGER", "released": "TEXT", "intelligence_wrapper": "INTEGER NOT NULL DEFAULT 0",
                "wrapper_of": "INTEGER", "follow_up_of": "INTEGER"}
    if not upgrades.keys() <= {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}:
        # A dashboard and a worker can open the same old queue together. Check again under the write lock.
        with db:
            db.execute("BEGIN IMMEDIATE")
            cols = {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}
            for name, kind in upgrades.items():
                if name not in cols:
                    db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {kind}")
    # A worker left running across an update would ignore the new column and publish the job as usual.
    # Only a wrapper-aware worker performs both state changes in start(), in a single transaction.
    db.execute("""CREATE TRIGGER IF NOT EXISTS require_wrapper_worker BEFORE UPDATE OF status ON jobs
                  WHEN NEW.status = 'running' AND NEW.intelligence_wrapper = 1
                       AND OLD.status NOT IN ('claiming_wrapper', 'running')
                  BEGIN SELECT RAISE(ABORT, 'Restart the worker to run intelligence wrapper trials'); END""")
    return db


def _event(db, job_id, event, detail=None):
    db.execute("INSERT INTO events (job_id, at, event, detail) VALUES (?, ?, ?, ?)",
               (job_id, now_iso(), event, detail if detail is None or isinstance(detail, str) else json.dumps(detail)))


def local(job):
    """A round that runs on this Mac's GPU (Ollama or exo), not on a frontier provider's servers."""
    return job["engine"] in LOCAL_ENGINES


def local_paused():
    """Settings > Run local models on this Mac is off: local rounds wait and only frontier ones are worked on."""
    return config.settings().get("local_runs_on", True) is False


def wrapper_on():
    """The Settings switch for the whole feature. Off (the default): nothing can be queued with the wrapper."""
    return config.settings().get("intelligence_wrapper_on") is True


def can_wrap(job):
    """Keep the extra turns on a single local model. Discovery's smoke tests always run normally."""
    return job["engine"] in ("auto", "ollama", "exo") and job["prompt_kind"] != "test"


def _duplicate(db, job, wrapped, again=False, skip_id=0):
    """The two modes may be compared on the same task. --again allows another finished run in one mode."""
    same = db.execute(
        "SELECT id, status FROM jobs WHERE model = ? AND engine = ? AND effort = ? AND prompt_sha256 = ?"
        " AND intelligence_wrapper = ? AND id != ? AND status NOT IN ('cancelled', 'failed', 'blocked')"
        " AND (? = 0 OR status IN ('queued', 'waiting', 'running', 'held')) ORDER BY id DESC LIMIT 1",
        (job["model"], job["engine"], job["effort"], job["prompt_sha256"], wrapped, skip_id, again)).fetchone()
    if same:
        mode = "with" if wrapped else "without"
        return f"job #{same['id']} is already {same['status']} for this model, prompt version and effort {mode} the wrapper"


def _enqueue(db, job, wrapped, again=False, wrapper_of=None, follow_up_of=None):
    why = _duplicate(db, job, wrapped, again)
    if why:
        return None, why
    priority = job["priority"]
    if wrapper_of is not None or follow_up_of is not None:  # Put it first without renumbering other jobs.
        priority = db.execute("SELECT COALESCE(MAX(priority), 0) + 1 FROM jobs"
                              " WHERE status IN ('queued', 'waiting')").fetchone()[0]
    cur = db.execute(
        "INSERT INTO jobs (created_at, source, model, engine, effort, timeout_min, priority, prompt_id, prompt_kind,"
        " prompt_file, prompt_sha256, prompt_text, status, context, released, intelligence_wrapper, wrapper_of,"
        " follow_up_of)"
        " VALUES (:now, :source, :model, :engine, :effort, :timeout_min, :priority, :prompt_id, :prompt_kind,"
        " :prompt_file, :prompt_sha256, :prompt_text, 'queued', :context, :released, :intelligence_wrapper, :wrapper_of,"
        " :follow_up_of)",
        dict(job, now=now_iso(), priority=priority, intelligence_wrapper=wrapped, wrapper_of=wrapper_of,
             follow_up_of=follow_up_of))
    _event(db, cur.lastrowid, "queued", job["source"])
    if wrapped:
        _event(db, cur.lastrowid, "intelligence wrapper", f"on for a copy of job #{wrapper_of}" if wrapper_of else "on")
    return cur.lastrowid, None


def add(model, prompt_path, effort, engine="auto", timeout_min=config.DEFAULT_TIMEOUT_MIN, priority=0,
        source="by hand", again=False, context=None, released=None, intelligence_wrapper=False):
    """Queue one job. Returns (job id, None), or (None, reason) when an identical job is already queued or done."""
    from .run import load_prompt
    text = Path(prompt_path).read_text()
    meta, _ = load_prompt(prompt_path)
    job = dict(model=model, engine=engine, effort=effort, timeout_min=timeout_min, source=source, priority=priority,
               prompt_id=meta["id"], prompt_kind=meta.get("kind", "benchmark"), prompt_file=str(prompt_path),
               prompt_text=text, prompt_sha256=hashlib.sha256(text.encode()).hexdigest(), context=context, released=released)
    if not isinstance(intelligence_wrapper, bool):
        return None, "intelligence_wrapper must be true or false"
    if rounds.of(meta)["helpers"] and engine not in rounds.TEAM_ENGINES:
        return None, rounds.NO_LOCAL_TEAMS
    if intelligence_wrapper:
        from . import models
        if not wrapper_on():
            return None, WRAPPER_OFF
        if not can_wrap(job):
            return None, WRAPPER_HELP
        if models.checker()(job):
            return None, "the model is switched off in Models"
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        return _enqueue(db, job, intelligence_wrapper, again)


def _job(db, job_id):
    if type(job_id) is int and 0 < job_id < 2**63:
        return db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def set_intelligence_wrapper(job_id, enabled):
    """Change this job alone. A running job has already committed to a mode."""
    from . import models
    if not isinstance(enabled, bool):
        return None, "enabled must be true or false"
    if enabled and not wrapper_on():
        return None, WRAPPER_OFF   # switching it off on a job is always allowed
    switched_off = models.checker()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        job = _job(db, job_id)
        if not job or job["status"] not in READY:
            return None, f"job #{job_id} isn't waiting, so its wrapper can't change"
        if not can_wrap(job):
            return None, WRAPPER_HELP
        if switched_off(job):
            return None, "the model is switched off in Models"
        if bool(job["intelligence_wrapper"]) == enabled:
            return job_id, None
        if job["wrapper_of"] is not None:
            return None, "remove the wrapped copy to keep only the original run"
        # A previous completed run must not prevent undoing the choice on an explicit --again job.
        why = _duplicate(db, job, enabled, again=True)
        if why:
            return None, why
        db.execute("UPDATE jobs SET intelligence_wrapper = ? WHERE id = ?", (enabled, job_id))
        _event(db, job_id, "intelligence wrapper", "on" if enabled else "off")
        return job_id, None


def queue_wrapped_copy(job_id):
    """Try a completed round with the wrapper, using the original saved prompt and leaving History intact."""
    from . import models
    if not wrapper_on():
        return None, WRAPPER_OFF
    switched_off = models.checker()
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        job = _job(db, job_id)
        if not job or job["status"] != "done" or job["intelligence_wrapper"]:
            return None, "choose a finished job that ran without the intelligence wrapper"
        if not can_wrap(job):
            return None, WRAPPER_HELP
        if switched_off(job):
            return None, "the model is switched off in Models"
        return _enqueue(db, job, True, wrapper_of=job_id)


def add_follow_up(job_id, prompt_path, redo=False):
    """Queue a follow-up of a finished run (followup.py): the same model, engine and effort, sent its own files back
    with the follow-up prompt. It goes first in line. redo: the same follow-up again, after one that finished (its
    card is replaced when the redo is listed). Returns (job id, None) or (None, reason)."""
    from .run import load_prompt
    text = Path(prompt_path).read_text()
    meta, _ = load_prompt(prompt_path)
    if meta.get("kind") != "follow-up":
        return None, f"{Path(prompt_path).name} isn't a follow-up prompt (kind: follow-up)"
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        first = _job(db, job_id)
        if not first or first["status"] != "done" or not first["run_id"]:
            return None, f"job #{job_id} hasn't finished a run, so it has nothing to follow up"
        if first["intelligence_wrapper"] or first["follow_up_of"] is not None:
            return None, f"job #{job_id} is a wrapper trial or a follow-up itself; follow up the first run"
        if meta.get("round") and meta["round"] != _round_of(first):
            return None, f"job #{job_id} isn't a run of the round {meta['round']}"
        dup = db.execute("SELECT id, status FROM jobs WHERE follow_up_of = ? AND prompt_sha256 = ?"
                         " AND status NOT IN ('cancelled', 'failed', 'blocked')",
                         (job_id, hashlib.sha256(text.encode()).hexdigest())).fetchone()
        if dup and not (redo and dup["status"] in ("done", "stopped", "held")):
            return None, f"job #{dup['id']} is already {dup['status']} as this follow-up of job #{job_id}"
        job = dict(model=first["model"], engine=first["engine"], effort=first["effort"],
                   timeout_min=first["timeout_min"], source=f"follow-up of job #{job_id}", priority=first["priority"],
                   prompt_id=meta["id"], prompt_kind="follow-up", prompt_file=str(prompt_path), prompt_text=text,
                   prompt_sha256=hashlib.sha256(text.encode()).hexdigest(), context=first["context"],
                   released=first["released"])
        new, why = _enqueue(db, job, False, again=True, follow_up_of=job_id)
        if new:
            _event(db, new, "follow-up", f"of job #{job_id} ({first['run_id']})" + (", redone" if redo else ""))
        return new, why


def follow_ups_of(job_id):
    """The follow-up jobs of a first run's job, oldest first."""
    with connect() as db:
        return [dict(r) for r in db.execute("SELECT * FROM jobs WHERE follow_up_of = ? ORDER BY id", (job_id,))]


def _round_of(job):
    """The site round a job's prompt belongs to (its frontmatter's round), or None."""
    from .run import parse_prompt
    return parse_prompt(job["prompt_text"])[0].get("round")


def wrapped_copies():
    """Original job id -> trial id for History."""
    with connect() as db:
        return dict(db.execute("SELECT wrapper_of, id FROM jobs WHERE wrapper_of IS NOT NULL AND intelligence_wrapper = 1"
                               " AND status IN ('queued', 'waiting', 'running', 'done', 'held', 'stopped')"))


def cancel_wrapped_copy(job_id):
    """Remove only a pending trial made from History, never its original."""
    return cancel(job_id, wrapped_copy_only=True)


def _prompt_path(p):
    """A prompt file's full path, for comparing: a relative one is relative to the project."""
    p = Path(p)
    return os.path.realpath(p if p.is_absolute() else config.PROJECT / p)


def refresh_prompt(prompt_path):
    """A prompt file changed (a site round's new wording or starter files): jobs of it that haven't started yet take
    the new version, so they run what the site now asks and can be listed. Finished runs and their comparison copies
    keep the original prompt.
    Returns the job ids changed."""
    text = Path(prompt_path).read_text()
    sha = hashlib.sha256(text.encode()).hexdigest()
    target = _prompt_path(prompt_path)
    with connect() as db:
        # A job keeps the path it was queued with, which may be relative to the project (prompts/site/x.md).
        ids = [r["id"] for r in db.execute(
            "SELECT id, prompt_file FROM jobs WHERE prompt_file IS NOT NULL AND wrapper_of IS NULL"
            " AND status IN ('queued', 'waiting', 'blocked', 'held') AND prompt_sha256 != ?", (sha,))
            if _prompt_path(r["prompt_file"]) == target]
        for i in ids:
            db.execute("UPDATE jobs SET prompt_text = ?, prompt_sha256 = ? WHERE id = ?", (text, sha, i))
            _event(db, i, "prompt updated", "the round's prompt changed on the site; this job now runs the new one")
    return ids


def get(job_id):
    with connect() as db:
        return db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def jobs(statuses=None, limit=200):
    with connect() as db:
        if statuses:
            q = f"SELECT * FROM jobs WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY id DESC LIMIT ?"
            return db.execute(q, (*statuses, limit)).fetchall()
        return db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


def ready():
    """Jobs that may run now, in the order they'll be tried: priority first, then oldest first."""
    with connect() as db:
        return db.execute("SELECT * FROM jobs WHERE status IN ('queued', 'waiting') AND not_before <= ?"
                          " ORDER BY priority DESC, id ASC", (time.time(),)).fetchall()


def waiting_order():
    """Every queued or waiting job, in the order the worker will take them."""
    with connect() as db:
        return db.execute("SELECT * FROM jobs WHERE status IN ('queued', 'waiting') ORDER BY priority DESC, id ASC").fetchall()


def move(job_id, where, skip=None):
    """Move a waiting job to the top or bottom, or up or down one place. The order is kept as priorities, so the
    worker takes jobs in exactly the order shown. skip(job) leaves jobs out of the order (models switched off, which
    the dashboard lists last), so up and down move past the jobs you can see."""
    order = [j["id"] for j in waiting_order() if not (skip and skip(j))]
    if job_id not in order:
        return None, f"job #{job_id} isn't waiting in the queue"
    i = order.index(job_id)
    order.pop(i)
    j = {"top": 0, "bottom": len(order), "up": max(i - 1, 0), "down": min(i + 1, len(order))}.get(where)
    if j is None:
        return None, f"can't move a job '{where}'"
    order.insert(j, job_id)
    with connect() as db:
        for rank, jid in enumerate(order):
            db.execute("UPDATE jobs SET priority = ? WHERE id = ?", (len(order) - rank, jid))
        _event(db, job_id, "moved", where)
    return job_id, None


def set_context(job_id, tokens):
    """Choose a waiting job's context window, in tokens."""
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        job = _job(db, job_id)
        if not job or job["status"] not in READY:
            return None, f"job #{job_id} isn't waiting, so its context can't change"
        if job["wrapper_of"] is not None:
            return None, "A wrapped copy keeps the original job's context"
        db.execute("UPDATE jobs SET context = ? WHERE id = ?", (int(tokens), job_id))
        _event(db, job_id, "context", str(tokens))
    return job_id, None


def events(job_id, limit=50):
    with connect() as db:
        return db.execute("SELECT * FROM events WHERE job_id = ? ORDER BY rowid DESC LIMIT ?", (job_id, limit)).fetchall()


def update(job_id, event=None, note=None, **fields):
    """Change a job's columns, and write `event` (with `note`) to the events table."""
    with connect() as db:
        if fields:
            cols = ", ".join(f"{k} = ?" for k in fields)
            db.execute(f"UPDATE jobs SET {cols} WHERE id = ?", (*fields.values(), job_id))
        if event:
            _event(db, job_id, event, note)


def start(job_id, pid):
    """Claim a job, returning its attempt number or None if it left the queue during preflight."""
    with connect() as db:
        db.execute("UPDATE jobs SET status = 'claiming_wrapper' WHERE id = ? AND intelligence_wrapper = 1"
                   " AND status IN ('queued', 'waiting')", (job_id,))
        cur = db.execute("UPDATE jobs SET status = 'running', attempts = attempts + 1, worker_pid = ?, started_at = ?,"
                         " detail = NULL, run_id = NULL, run_dir = NULL, bundle = NULL, result = NULL, upload = NULL"
                         " WHERE id = ? AND status IN ('queued', 'waiting', 'claiming_wrapper')", (pid, now_iso(), job_id))
        if not cur.rowcount:
            return None
        _event(db, job_id, "started")
        return db.execute("SELECT attempts FROM jobs WHERE id = ?", (job_id,)).fetchone()["attempts"]


def wait(job_id, reason):
    """Its turn came but it couldn't run yet. Only a change of reason is written to the events table."""
    with connect() as db:
        row = db.execute("SELECT detail FROM jobs WHERE id = ?", (job_id,)).fetchone()
        cur = db.execute("UPDATE jobs SET status = 'waiting', detail = ? WHERE id = ? AND status != 'cancelled'",
                         (reason, job_id))
        if cur.rowcount and (not row or row["detail"] != reason):
            _event(db, job_id, "waiting", reason)


def unwait(reason):
    """A reason that no longer holds (local runs switched back on): the jobs waiting for it go back to plain queued,
    so Queue stops saying they wait for it. Returns the job ids."""
    with connect() as db:
        ids = [r["id"] for r in db.execute("SELECT id FROM jobs WHERE status = 'waiting' AND detail = ?", (reason,))]
        for i in ids:
            db.execute("UPDATE jobs SET status = 'queued', detail = NULL WHERE id = ? AND status = 'waiting'", (i,))
            _event(db, i, "ready", "no longer waiting: " + reason)
    return ids


def block_if_waiting(job_id, reason):
    """Mark a failed preflight only if the job is still waiting when the check returns."""
    with connect() as db:
        cur = db.execute("UPDATE jobs SET status = 'blocked', detail = ?, finished_at = ?"
                         " WHERE id = ? AND status IN ('queued', 'waiting')", (reason, now_iso(), job_id))
        if not cur.rowcount:
            return False
        _event(db, job_id, "blocked", reason)
        return True


def finish(job_id, status, detail=None, **fields):
    fields.update({"status": status, "detail": detail, "finished_at": now_iso()})
    update(job_id, event=status, note=detail, **fields)


def fail_or_retry(job_id, detail, retry_after_s=600):
    """The pipeline failed (not the model). Retry once more later, unless the job is out of attempts."""
    job = get(job_id)
    if job["attempts"] < job["max_attempts"]:
        update(job_id, event="retry later", note=detail, status="queued", detail=detail,
               not_before=time.time() + retry_after_s)
        return "queued"
    finish(job_id, "failed", detail)
    return "failed"


def retry(job_id, top=False):
    """Put a finished job back in the queue with fresh attempts. A comparison keeps the original wording.
    Other jobs take the current prompt. top=True puts it first in line, as the dashboard's Retry button does."""
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        job = _job(db, job_id)
        if not job:
            return None, f"there is no job #{job_id}"
        if job["status"] in OPEN:
            return None, f"job #{job_id} is already {job['status']}"
        if job["intelligence_wrapper"]:
            # A second trial could have been queued from the original's History row since this one failed.
            why = _duplicate(db, job, True, again=True, skip_id=job_id)
            if why:
                return None, why
        db.execute("UPDATE jobs SET status = 'queued', detail = NULL, attempts = 0, not_before = 0, run_id = NULL,"
                   " run_dir = NULL, bundle = NULL, result = NULL, upload = NULL WHERE id = ?", (job_id,))
        _event(db, job_id, "retry", f"was {job['status']}")
    if job["wrapper_of"] is None and job["prompt_file"] and Path(job["prompt_file"]).is_file():
        refresh_prompt(job["prompt_file"])   # run what the round asks now, not the wording it last ran with
    if top:
        move(job_id, "top")
    return job_id, None


def cancel(job_id, wrapped_copy_only=False):
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        job = _job(db, job_id)
        if not job:
            return None, f"there is no job #{job_id}"
        if wrapped_copy_only and (job["status"] not in READY or job["wrapper_of"] is None
                                  or not job["intelligence_wrapper"]):
            return None, f"job #{job_id} isn't a waiting wrapped copy"
        if job["status"] not in ("queued", "waiting", "blocked"):
            return None, f"job #{job_id} is {job['status']}; only queued, waiting or blocked jobs can be removed"
        reason = "removed from the queue"
        db.execute("UPDATE jobs SET status = 'cancelled', detail = ?, finished_at = ? WHERE id = ?",
                   (reason, now_iso(), job_id))
        _event(db, job_id, "cancelled", reason)
        return job_id, None


def counts():
    with connect() as db:
        return {r["status"]: r["n"] for r in db.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")}
