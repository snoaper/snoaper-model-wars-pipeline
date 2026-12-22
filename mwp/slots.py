"""Two frontier runs at once, and what keeps them apart (asked for 22 December 2026).

Rounds run one at a time, except where a round allows two (rounds.py, "together"): then two models that both run on
their providers' servers may build it at the same time. A model on this Mac's GPU never shares it.

The second run is a process of its own (`mw beside`, started by the worker with MWP_SLOT=2), so nothing in memory is
shared. config.py gives slot 2 its own gate port and its own localhost ports, and the sandbox of such a run may only
open its own, so neither build can see the other's server. Two things are still shared, and are handled here:
- A plan's account. Codex renews its sign-in as it runs, and two runs renewing one sign-in could sign it out, so two
  runs never use the same account. Each run writes down the one it's using while it holds the lock.
- The canary the isolation self-test plants: each slot has its own.
"""
import fcntl
import json
import os
import time
from contextlib import contextmanager

from . import config

SLOTS = (1, 2)


def _file(slot):
    return config.DATA / f"slot-{slot}.json"


@contextmanager
def _locked():
    """One process at a time chooses an account."""
    config.ensure_dirs()
    with open(config.DATA / "slots.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (ProcessLookupError, PermissionError, TypeError, ValueError):
        return False


def _read(slot):
    try:
        s = json.loads(_file(slot).read_text())
    except (OSError, ValueError):
        return None
    return s if isinstance(s, dict) and _alive(s.get("pid")) else None


def others():
    """The runs in the other slots: [{"slot", "pid", "run_id", "job_id", "engine", "model", "account"}]."""
    return [dict(s, slot=n) for n in SLOTS if n != config.SLOT for s in [_read(n)] if s]


def busy():
    """The accounts the other slots' runs are using."""
    return {s["account"] for s in others() if s.get("account")}


def in_use():
    """Every account a run is using now, whichever slot (for the worker, choosing a second run)."""
    return {s["account"] for s in running() if s.get("account")}


def running():
    """Every run that has claimed its account and hasn't finished building, in either slot."""
    return [dict(s, slot=n) for n in SLOTS for s in [_read(n)] if s]


def claim(choose, **facts):
    """Choose this run's account and write it down in one step, so two runs starting together can't take the same
    one. choose(busy) gets the accounts in use and returns the chosen one. A run already going is told about this one
    ("beside" in its file), so both records can say they shared the Mac."""
    with _locked():
        account = choose(busy())
        running = others()
        for o in running:
            slot = o.pop("slot")
            _write(slot, dict(o, beside=(o.get("beside") or []) + [facts.get("run_id")]))
        _write(config.SLOT, {"pid": os.getpid(), "at": time.time(), "account": account, **facts,
                             "beside": [o.get("run_id") for o in running]})
    return account


def _write(slot, value):
    tmp = _file(slot).with_suffix(".tmp")
    tmp.write_text(json.dumps(value))
    os.replace(tmp, _file(slot))


def release():
    """The run's harness has ended: its account is free. Returns the runs that were going beside it at any time."""
    with _locked():
        mine = _read(config.SLOT) or {}
        _file(config.SLOT).unlink(missing_ok=True)
    return [r for r in mine.get("beside") or [] if r]


def clear():
    """After a worker that was cut off: nobody holds anything (called while holding the run lock)."""
    for n in SLOTS:
        _file(n).unlink(missing_ok=True)
