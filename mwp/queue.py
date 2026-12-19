"""The job queue: one job is one model, one prompt and one effort level.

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
import sqlite3
import time
from pathlib import Path

from . import config

DB = config.DATA / "queue.db"
READY = ("queued", "waiting")
OPEN = ("queued", "waiting", "running")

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
    finished_at TEXT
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
    cols = {r["name"] for r in db.execute("PRAGMA table_info(jobs)")}
    if "context" not in cols:
        db.execute("ALTER TABLE jobs ADD COLUMN context INTEGER")  # per-job context window, in tokens (19 Dec 2026)
    if "released" not in cols:
        db.execute("ALTER TABLE jobs ADD COLUMN released TEXT")    # the model's release date, set by discovery (19 Dec 2026)
    return db


def _event(db, job_id, event, detail=None):
    db.execute("INSERT INTO events (job_id, at, event, detail) VALUES (?, ?, ?, ?)",
               (job_id, now_iso(), event, detail if detail is None or isinstance(detail, str) else json.dumps(detail)))


def add(model, prompt_path, effort, engine="auto", timeout_min=config.DEFAULT_TIMEOUT_MIN, priority=0,
        source="by hand", again=False, context=None, released=None):
    """Queue one job. Returns (job id, None), or (None, reason) when an identical job is already queued or done."""
    from .run import load_prompt
    text = Path(prompt_path).read_text()
    meta, _ = load_prompt(prompt_path)
    sha = hashlib.sha256(text.encode()).hexdigest()
    with connect() as db:
        same = db.execute("SELECT id, status FROM jobs WHERE model = ? AND engine = ? AND effort = ? AND prompt_sha256 = ?"
                          " AND status NOT IN ('cancelled', 'failed', 'blocked') ORDER BY id DESC",
                          (model, engine, effort, sha)).fetchone()
        if same and (same["status"] in OPEN or same["status"] == "held" or not again):
            return None, f"job #{same['id']} is already {same['status']} for this model, prompt version and effort"
        cur = db.execute(
            "INSERT INTO jobs (created_at, source, model, engine, effort, timeout_min, priority, prompt_id, prompt_kind,"
            " prompt_file, prompt_sha256, prompt_text, status, context, released)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)",
            (now_iso(), source, model, engine, effort, timeout_min, priority, meta["id"], meta.get("kind", "benchmark"),
             str(prompt_path), sha, text, context, released))
        _event(db, cur.lastrowid, "queued", source)
        return cur.lastrowid, None


def refresh_prompt(prompt_path):
    """A prompt file changed (a site round's new wording or starter files): jobs of it that haven't started yet take
    the new version, so they run what the site now asks and can be listed. Runs already made are left as they were.
    Returns the job ids changed."""
    text = Path(prompt_path).read_text()
    sha = hashlib.sha256(text.encode()).hexdigest()
    with connect() as db:
        ids = [r["id"] for r in db.execute(
            "SELECT id FROM jobs WHERE prompt_file = ? AND status IN ('queued', 'waiting', 'blocked', 'held')"
            " AND prompt_sha256 != ?", (str(prompt_path), sha))]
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
    job = get(job_id)
    if not job or job["status"] not in READY:
        return None, f"job #{job_id} isn't waiting, so its context can't change"
    update(job_id, event="context", note=str(tokens), context=int(tokens))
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
    with connect() as db:
        db.execute("UPDATE jobs SET status = 'running', attempts = attempts + 1, worker_pid = ?, started_at = ?,"
                   " detail = NULL, run_id = NULL, run_dir = NULL, bundle = NULL, result = NULL, upload = NULL"
                   " WHERE id = ?", (pid, now_iso(), job_id))
        _event(db, job_id, "started")
        return db.execute("SELECT attempts FROM jobs WHERE id = ?", (job_id,)).fetchone()["attempts"]


def wait(job_id, reason):
    """Its turn came but it couldn't run yet. Only a change of reason is written to the events table."""
    with connect() as db:
        row = db.execute("SELECT detail FROM jobs WHERE id = ?", (job_id,)).fetchone()
        db.execute("UPDATE jobs SET status = 'waiting', detail = ? WHERE id = ?", (reason, job_id))
        if not row or row["detail"] != reason:
            _event(db, job_id, "waiting", reason)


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
    """Put a finished job back in the queue with fresh attempts and its round's current wording (the prompt file as it
    is now, not the copy it last ran). top=True puts it first in line, as the dashboard's Retry button does."""
    job = get(job_id)
    if not job:
        return None, f"there is no job #{job_id}"
    if job["status"] in OPEN:
        return None, f"job #{job_id} is already {job['status']}"
    update(job_id, event="retry", note=f"was {job['status']}", status="queued", detail=None, attempts=0,
           not_before=0, run_id=None, run_dir=None, bundle=None, result=None, upload=None)
    if job["prompt_file"] and Path(job["prompt_file"]).is_file():
        refresh_prompt(job["prompt_file"])   # run what the round asks now, not the wording it last ran with
    if top:
        move(job_id, "top")
    return job_id, None


def cancel(job_id):
    job = get(job_id)
    if not job:
        return None, f"there is no job #{job_id}"
    if job["status"] not in ("queued", "waiting", "blocked"):
        return None, f"job #{job_id} is {job['status']}; only queued, waiting or blocked jobs can be removed"
    finish(job_id, "cancelled", "removed from the queue")
    return job_id, None


def counts():
    with connect() as db:
        return {r["status"]: r["n"] for r in db.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")}
