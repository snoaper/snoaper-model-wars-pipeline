"""Progress checks and neutral reminders for one isolated model session."""
import os
import signal
import threading
import time

from . import config, live
from .progress import WorkspaceProgress


NUDGE = ("Please check whether your work is progressing. Continue the original task if unfinished. "
         "Keep active jobs running. If you are blocked, report the blocker. If finished, return your final answer.")


def schedule(idle_s):
    """Keep the four reminders evenly spaced when a deployment overrides the quiet limit."""
    interval = max(0, idle_s or 0) / config.IDLE_NUDGES
    return interval, min(config.FINAL_NUDGE_GRACE_S, interval)


class Watchdog:
    """Only real progress starts a new quiet spell. The overall deadline never moves."""

    def __init__(self, process, result, workspace, submitted, timeout_s, idle_s, activity, nudge, stop_reason=None):
        self.process, self.result = process, result
        self.deadline = submitted + timeout_s if timeout_s else None
        self.interval, self.grace = schedule(idle_s)
        self.activity, self.nudge, self.stop_reason = activity, nudge, stop_reason
        self.workspace = WorkspaceProgress(workspace)
        self.last_scan = self.last_event = self.last_activity = submitted
        self.source = "model"
        self.attempts = self.sent = 0
        self.next_at = submitted + self.interval
        self.result["nudges"] = []
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._publish()
        self.thread.start()
        return self

    def close(self):
        self.closed.set()
        if not self.result.get("timed_out"):
            self.thread.join(timeout=2)

    def progress(self, t):
        """Called by the output reader for model or tool work, never for a command acknowledgement."""
        self.last_event = t

    def _publish(self):
        live.activity(self.last_activity, self.source, self.attempts, self.sent, self.next_at, self.interval)

    def _check(self, now):
        if self.deadline and now >= self.deadline:
            return "time limit"
        why = self.stop_reason() if self.stop_reason else None
        if why:
            return why

        # A renderer can be producing frames for minutes without a model event. Scan only
        # during quiet spells, and check again immediately before every reminder and stop.
        seen = max(self.last_event, self.activity() if self.activity else 0)
        written = 0
        if seen <= self.last_activity and (now - self.last_scan >= 10 or (self.interval and now >= self.next_at)):
            written = self.workspace()
            self.last_scan = now
            seen = max(seen, self.last_event)
        if max(seen, written) > self.last_activity:
            self.last_activity = max(seen, written)
            self.source = "workspace" if written > seen else "model"
            self.attempts = self.sent = 0
            self.next_at = self.last_activity + self.interval
            self._publish()
        if not self.interval or now < self.next_at:
            return None
        if self.attempts == config.IDLE_NUDGES:
            self.result["idle_seconds"] = round(now - self.last_activity, 2)
            return "no activity"

        try:
            sent = bool(self.nudge(NUDGE))
        except (OSError, ValueError):
            sent = False  # the input pipe closed as the model was finishing
        self.attempts += 1
        self.sent += int(sent)
        self.result["nudges"].append({"t": now, "number": self.attempts, "sent": sent,
                                      "idle_seconds": round(now - self.last_activity, 2)})
        # After sleep or a delayed tick, never send a burst of missed messages.
        self.next_at = now + (self.grace if self.attempts == config.IDLE_NUDGES else self.interval)
        self._publish()
        return None

    def _run(self):
        p = self.process
        while not self.closed.is_set() and p.poll() is None:
            why = self._check(time.time())
            if why:
                if self.closed.is_set() or p.poll() is not None:
                    return
                self.result.update(timed_out=True, stopped_for=why)
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                    time.sleep(5)
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                return
            self.closed.wait(min(1, max(.05, self.next_at - time.time())) if self.interval else 1)
