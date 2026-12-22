"""A round's own conditions for running it, beside its prompt (asked for 22 December 2026, for the agent-team round).

Most rounds have none: one agent, the standard time limit, one build at a time. A round on the site can ask for others
in its catalog entry:

  "run": {
    "helpers": 6,        a team: the model may have this many helper agents working at once (team.py)
    "minutes": 120,      the run's total time limit, when that's shorter than the standard one
    "together": 2,       two frontier models may build this round at the same time (worker.py)
    "browser": true,     the run gets a browser to play its own build in (playtest.py)
    "queue": "by hand"   model discovery doesn't queue this round for new models by itself
  }

prompts.sync() checks them and writes them into the prompt file's frontmatter, so a queued job keeps the conditions it
was queued with, and every model that runs the round gets the same ones. A round without them runs exactly as before.
"""
from . import config

HELPERS_MAX = 8
TOGETHER_MAX = 2
MINUTES_MIN = 10
NO_LOCAL_TEAMS = ("this round needs a team of agents, which the pipeline runs with frontier models only (ChatGPT and "
                  "Claude); a local model can't run it")
TEAM_ENGINES = ("chatgpt", "claude")


def _whole(run, key, low, high):
    v = run[key]
    if isinstance(v, bool) or not isinstance(v, int) or not low <= v <= high:
        raise ValueError(f'"run": {key} must be a whole number from {low} to {high}')
    return v


def read(run):
    """A catalog round's "run", checked: the frontmatter fields it becomes. Raises ValueError for anything this
    version of the pipeline doesn't know, so a round is never run without a condition it asks for."""
    if run is None:
        return {}
    if not isinstance(run, dict):
        raise ValueError('"run" must be an object')
    unknown = sorted(set(run) - {"helpers", "minutes", "together", "browser", "queue"})
    if unknown:
        raise ValueError(f'"run" asks for {", ".join(unknown)}, which this version of the pipeline doesn\'t know')
    out = {}
    if "helpers" in run:
        out["run_helpers"] = _whole(run, "helpers", 1, HELPERS_MAX)
    if "minutes" in run:
        out["run_minutes"] = _whole(run, "minutes", MINUTES_MIN, config.RUN_TIME_LIMIT_MIN)
    if "together" in run:
        out["run_together"] = _whole(run, "together", 1, TOGETHER_MAX)
    if "browser" in run:
        if not isinstance(run["browser"], bool):
            raise ValueError('"run": browser must be true or false')
        out["run_browser"] = run["browser"]
    if "queue" in run:
        if run["queue"] != "by hand":
            raise ValueError('"run": queue can only be "by hand"')
        out["run_queue"] = "by hand"
    return out


def frontmatter(run):
    """The lines read() adds to a prompt file's frontmatter ("" for a round with no conditions of its own)."""
    return "".join(f"{k}: {str(v).lower() if isinstance(v, bool) else v}\n" for k, v in read(run).items())


def of(meta):
    """A prompt's conditions, from its frontmatter: {"helpers", "minutes", "together", "browser", "by_hand"}."""
    def number(key, default):
        try:
            return int(meta.get(key))
        except (TypeError, ValueError):
            return default
    return {"helpers": max(0, min(number("run_helpers", 0), HELPERS_MAX)),
            "minutes": number("run_minutes", 0) or None,
            "together": max(1, min(number("run_together", 1), TOGETHER_MAX)),
            "browser": str(meta.get("run_browser", "")).lower() == "true",
            "by_hand": meta.get("run_queue") == "by hand"}


def of_text(prompt_text):
    """The conditions of a prompt file's text (a queued job keeps the text it was queued with)."""
    from .run import parse_prompt
    return of(parse_prompt(prompt_text)[0])
