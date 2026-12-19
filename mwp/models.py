"""The dashboard's Models list: every model the pipeline is working on, each with an on/off switch.

The list fills itself: a model is on it once discovery has found it or a job names it. Switching a model off means
it's no longer worked on:
- its rounds waiting in the queue are removed from it (cancelled, with OFF_NOTE as the reason). Its finished runs,
  their results and History aren't touched;
- discovery doesn't test it or queue rounds for it;
- a round of it that's already running finishes.
Switching it back on puts the rounds the switch removed back in the queue, in their old places.

The models switched off are the setting models_off in data/settings.json: discovery's name for a model it found
(flint-1.1), or the model id for one queued by hand (qwen4:35b-a3b).
"""
from pathlib import Path

from . import config, queue

DISCOVERY_SOURCES = ("discovery test: ", "discovery: ")
OFF_NOTE = "removed from the queue: its model is switched off in Models"


def off():
    """The models switched off."""
    return set(config.settings().get("models_off") or [])


def set_on(key, on):
    """Switch a model on or off. Returns the models switched off afterwards."""
    key = str(key or "").strip()
    if not key or len(key) > 300 or not isinstance(on, bool):
        raise ValueError("say which model, and on: true or false")
    now = off()
    if on:
        now.discard(key)
    else:
        now.add(key)
    config.save_settings({"models_off": sorted(now)})
    return sorted(now)


def discovery_key(source):
    """The discovery model a job was queued for, from its source ("discovery: flint-1.1 (first look)"), or None."""
    s = source or ""
    for p in DISCOVERY_SOURCES:
        if s.startswith(p):
            return s[len(p):].replace(" (first look)", "").strip() or None
    return None


def key_of(job, by_model=None):
    """A job's entry in the Models list: the discovery model it belongs to, else its model id."""
    return discovery_key(job["source"]) or (by_model or {}).get(job["model"]) or job["model"]


def by_model():
    """Discovery's names for the builds it chose: {model id: discovery name}."""
    from . import discover
    return {r["model_id"]: r["key"] for r in discover.models() if r.get("model_id")}


def checker():
    """A function job -> True when that job's model is switched off. Reads the switches once, for a whole pass."""
    switched = off()
    if not switched:
        return lambda job: False
    names = by_model()
    return lambda job: key_of(job, names) in switched or job["model"] in switched


def remove_rounds():
    """Take every waiting round of a switched-off model out of the queue. Returns how many, by Models list entry.
    Only queued, waiting and blocked rounds: running, finished and History are left alone."""
    switched_off, names, gone = checker(), by_model(), {}
    with queue.connect() as db:
        jobs = db.execute("SELECT * FROM jobs WHERE status IN ('queued', 'waiting', 'blocked')").fetchall()
    for j in jobs:
        if switched_off(j):
            queue.finish(j["id"], "cancelled", OFF_NOTE)
            k = key_of(j, names)
            gone[k] = gone.get(k, 0) + 1
    return gone


def restore_rounds(key):
    """Put back the rounds the switch took out of the queue for this model (Models list entry). Returns how many.
    A round already queued again some other way isn't doubled."""
    names = by_model()
    with queue.connect() as db:
        removed = db.execute("SELECT * FROM jobs WHERE status = 'cancelled' AND detail = ?", (OFF_NOTE,)).fetchall()
        back, files = 0, set()
        for j in removed:
            if key_of(j, names) != key and j["model"] != key:
                continue
            twin = db.execute("SELECT 1 FROM jobs WHERE id != ? AND model = ? AND engine = ? AND effort = ?"
                              " AND prompt_sha256 = ? AND status IN ('queued', 'waiting', 'running', 'held')",
                              (j["id"], j["model"], j["engine"], j["effort"], j["prompt_sha256"])).fetchone()
            if twin:
                continue
            db.execute("UPDATE jobs SET status = 'queued', detail = NULL, finished_at = NULL, not_before = 0 WHERE id = ?",
                       (j["id"],))
            queue._event(db, j["id"], "back in the queue", "its model was switched back on in Models")
            back += 1
            files.add(j["prompt_file"])
    for f in files:                                    # a round whose prompt changed while it was out of the queue
        if f and Path(f).is_file():
            queue.refresh_prompt(f)
    return back


def switch(key, on):
    """The Models list's switch: save it, then take the model's rounds out of the queue or put them back.
    Returns how many rounds moved."""
    set_on(key, on)
    return restore_rounds(str(key).strip()) if on else sum(remove_rounds().values())


def is_off(key=None, model_id=None):
    s = off()
    return bool((key and key in s) or (model_id and model_id in s))
