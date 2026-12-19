"""The dashboard's Models list: every model the pipeline is working on, each with an on/off switch.

The list fills itself: a model is on it once discovery has found it or a job names it. Switching a model off means
it's no longer worked on:
- its queued rounds are skipped (kept, not deleted, so switching it back on picks them up again);
- discovery doesn't test it or queue rounds for it;
- a round of it that's already running finishes.

The models switched off are the setting models_off in data/settings.json: discovery's name for a model it found
(flint-1.1), or the model id for one queued by hand (qwen4:35b-a3b).
"""
from . import config

DISCOVERY_SOURCES = ("discovery test: ", "discovery: ")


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


def is_off(key=None, model_id=None):
    s = off()
    return bool((key and key in s) or (model_id and model_id in s))
