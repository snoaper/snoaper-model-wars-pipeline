"""Follow-ups: when a round asks for more after models have already done it (the 5 kg tower's G-code, 21 December
2026), the finished runs aren't redone. Each model is sent its own work back with a follow-up request, in a new sealed
run that starts from the files its first run made. The follow-up's card on the site then shows the two parts' time,
tokens and cost added together, and takes the place of the first run's card (whose files stay stored).

The model doesn't remember its first run: every run's sandbox, and the conversation in it, is deleted when it ends.
It gets its files back, and the follow-up request quotes the round's prompt as it had it.

A follow-up prompt file (prompts/follow-ups/) has kind: follow-up, the round it adds to, and round_task_sha256: the
task the round asks for now, which the two parts together answer. A follow-up only runs while the round's prompt here
is that task, so its card can only be listed against the wording it was written for. Its text quotes the first run's
task where it says {original_task}.
"""
import hashlib
import io
import json
import zipfile
from pathlib import Path

from . import config, listing

DIR = config.PROJECT / "prompts" / "follow-ups"
PLACEHOLDER = "{original_task}"


class FollowUpError(RuntimeError):
    pass


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def ledger_hashes(run_id):
    """What this Mac recorded about a run when it finished: run.json's and source.zip's sha256."""
    found = {}
    if config.LEDGER.exists():
        for line in config.LEDGER.read_text().splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("run_id") == run_id and d.get("status") and d.get("run_json_sha256"):
                found = {"run_json": d["run_json_sha256"], "zip": d.get("zip_sha256")}
    return found


def fetch_original(job):
    """The first run's record and its build (source.zip), from its bundle here if it's still here, else from the
    upload service, checked against the hashes this Mac recorded. Returns {"job", "record", "zip"}."""
    run_id = job.get("run_id")
    if not run_id or job.get("status") != "done":
        raise FollowUpError(f"job #{job.get('id')} hasn't finished a run, so it has nothing to follow up")
    want = ledger_hashes(run_id)
    if not want:
        raise FollowUpError(f"this Mac has no record of {run_id} in its ledger")
    bundle = Path(job["bundle"]) if job.get("bundle") else None
    if bundle and (bundle / "run.json").is_file() and (bundle / "source.zip").is_file():
        raw, zip_bytes = (bundle / "run.json").read_bytes(), (bundle / "source.zip").read_bytes()
    else:
        from . import upload
        import urllib.parse
        s = upload.settings()
        base = "/" + urllib.parse.quote(run_id, safe="")
        try:
            _, raw = upload._request(s, "GET", base)
            _, zip_bytes = upload._request(s, "GET", base + "/files/source.zip")
        except upload.UploadError as e:
            raise FollowUpError(f"couldn't fetch {run_id} back from the upload service: {e}")
    if _sha(raw) != want["run_json"]:
        raise FollowUpError(f"{run_id}'s run.json doesn't match the hash this Mac recorded when the run ended")
    record = json.loads(raw)
    z = (record.get("build") or {}).get("zip") or {}
    if _sha(zip_bytes) != z.get("sha256") or (want.get("zip") and want["zip"] != z.get("sha256")):
        raise FollowUpError(f"{run_id}'s source.zip doesn't match its hash")
    return {"job": job, "record": record, "zip": zip_bytes}


def unpack(original, workspace):
    """Put the first run's files in the workspace, each checked against run.json. Returns {name: sha256}."""
    files = {f["path"]: f["sha256"] for f in (original["record"].get("build") or {}).get("files") or []}
    z = zipfile.ZipFile(io.BytesIO(original["zip"]))
    names = sorted(n for n in z.namelist() if not n.endswith("/"))
    if names != sorted(files):
        raise FollowUpError("the first run's source.zip doesn't hold exactly its build's files")
    root = Path(workspace).resolve()
    staged = {}
    for name in names:
        parts = name.split("/")
        if name.startswith("/") or any(p in ("", ".", "..") or "\\" in p for p in parts):
            raise FollowUpError(f"the first run's build has a file with an unsafe path: {name!r}")
        data = z.read(name)
        if _sha(data) != files[name]:
            raise FollowUpError(f"{name} in the first run's source.zip doesn't match its hash")
        dest = (root / name).resolve()
        if root not in dest.parents:
            raise FollowUpError(f"{name} would land outside the workspace")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        staged[name] = files[name]
    return staged


def round_task(meta):
    """The round's task as this Mac has it now (prompts/site/<round>.md), checked against the follow-up's
    round_task_sha256."""
    from .prompts import SITE_DIR
    from .run import load_prompt
    rid = meta.get("round")
    path = SITE_DIR / f"{rid}.md"
    if not rid or not path.is_file():
        raise FollowUpError(f"this Mac doesn't have the round {rid}'s prompt; ./mw prompts syncs it")
    _, text = load_prompt(path)
    task = listing.task_of(text)
    if listing.task_sha(task) != meta.get("round_task_sha256"):
        raise FollowUpError(f"the round {rid}'s prompt isn't the one this follow-up was written for "
                            "(round_task_sha256); sync the prompts, or update the follow-up")
    return task


def request(template, original):
    """The follow-up's task: its text, quoting the first run's task."""
    first = listing.task_of(((original["record"].get("prompt") or {}).get("task")) or "")
    if not first:
        raise FollowUpError("the first run's record has no task to quote")
    if PLACEHOLDER not in template:
        raise FollowUpError(f"the follow-up's text needs {PLACEHOLDER} where it quotes the first run's task")
    return template.replace(PLACEHOLDER, first)


def _num(*xs):
    return sum(x for x in xs if isinstance(x, (int, float))) if any(isinstance(x, (int, float)) for x in xs) else None


def part(record):
    """One part's own figures, as its record has them."""
    t, c, tm = record.get("tokens") or {}, record.get("cost") or {}, record.get("timing") or {}
    return {"run_id": record.get("run_id"),
            "tokens": {k: t.get(k) for k in ("input", "cached_input", "output", "reasoning_output", "total")},
            "cost_usd": c.get("api_equivalent_usd"), "price_source": c.get("price_source"),
            "elapsed_seconds": tm.get("elapsed_seconds"), "finished_at": tm.get("finished_at")}


def combine(first, second):
    """The two parts' figures added together, for the card."""
    a, b = part(first), part(second)
    tokens = {k: _num(a["tokens"].get(k), b["tokens"].get(k)) for k in a["tokens"]}
    return {"how": "the first run's figures and the follow-up's, added together",
            "tokens": tokens, "cost_usd": _num(a["cost_usd"], b["cost_usd"]),
            "elapsed_seconds": _num(a["elapsed_seconds"], b["elapsed_seconds"]),
            "parts": [a, b]}


def note(record):
    """The card's line about the two parts, or ''."""
    fu = record.get("follow_up") or {}
    if not fu:
        return ""
    return ("Built in two parts by the same model: first the round's earlier prompt, then a follow-up run that was "
            f"given its own files back and asked for {fu.get('asked_for') or 'more'}. "
            "The time, tokens and cost are the two parts added together.")
