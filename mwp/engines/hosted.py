"""Frontier models on their provider's servers, through the CLI you signed in with in Settings: ChatGPT models
through Codex CLI, Claude models through Claude Code, Gemini models through Antigravity CLI.

They are "engines" only so a job can name them (engine "chatgpt", "claude" or "google"): nothing is downloaded or
loaded on this Mac, and the run's tokens come from the CLI's own report. The model list comes from the CLI where it
can say (Codex's model catalog, Antigravity's `models`), else from OpenRouter's list for that provider; release
dates and prices come from OpenRouter.
"""
import json
import re
import subprocess
import time

from .. import config, frontier, pricing, telemetry
from .base import EngineError

DAY = 86400
EFFORTS = {"chatgpt": ["low", "medium", "high", "xhigh", "max"], "claude": ["low", "medium", "high", "xhigh", "max"],
           "google": ["low", "medium", "high", "xhigh", "max"]}
OPENROUTER_PREFIX = {"chatgpt": "openai/", "claude": "anthropic/", "google": "google/"}
# Each provider's own hosts: the only places a run's gate lets it reach.
HOSTS = {
    "chatgpt": ["chatgpt.com", "auth.openai.com"],
    "claude": ["api.anthropic.com"],
    "google": [".googleapis.com", "oauth2.googleapis.com"],
}
PROVIDER_SERVERS = {"chatgpt": "OpenAI's servers", "claude": "Anthropic's servers", "google": "Google's servers"}


class Hosted:
    HOSTED = True
    API = None
    REPORTS_REASONING_TOKENS = False

    def __init__(self, name):
        self.NAME = name
        self.info = frontier.PROVIDERS[name]
        self.REPORTS_REASONING_TOKENS = name == "chatgpt"   # Codex reports them; Claude Code counts them as output

    # ---- what the worker and the queue ask every engine ----
    def is_up(self):
        return False   # there's no engine on this Mac to start, unload or stop

    def start(self):
        pass

    def stop(self):
        pass

    def started_by_mw(self):
        return False

    def unload_all(self):
        return {"nothing to unload": f"the model runs on {PROVIDER_SERVERS[self.NAME]}"}

    def free_memory_gb(self):
        return telemetry.available_memory_gb()

    def memory_needed_gb(self, model):
        return 0, f"the model runs on {PROVIDER_SERVERS[self.NAME]}"

    def is_downloaded(self, model_id):
        return True

    def download(self, model_id, log=print):
        return True

    def version(self):
        return frontier.cli_version(self.NAME)

    # ---- the model ----
    def catalog(self):
        return models(self.NAME)

    def describe(self, model_id):
        if not frontier.status(self.NAME).get("signed_in"):
            raise EngineError(f"{self.info['name']} isn't signed in: sign in under Settings > Sign-ins")
        m = next((m for m in self.catalog() if m["id"] == model_id), None)
        if not m:
            return {"id": model_id, "known": False, "downloaded": False}
        return dict(m, known=True, downloaded=True)

    def load(self, model_id, model=None):
        return {"load_seconds": 0, "context_length": (model or {}).get("context_length")}

    def record(self, placement, model):
        return {"name": self.NAME, "version": self.version(), "backend": PROVIDER_SERVERS[self.NAME],
                "hosted": True, "nodes": PROVIDER_SERVERS[self.NAME], "tp_size": "not known (the provider's own)",
                "context_length": model.get("context_length"), "harness": self.info["cli"],
                "plan": f"your {self.info['name']} subscription"}


def openrouter(provider):
    """OpenRouter's listings for this provider, newest first: {id, name, created, context_length, pricing}."""
    cat = pricing._catalog() or {}
    prefix = OPENROUTER_PREFIX[provider]
    rows = [m for m in cat.get("data", []) if m.get("id", "").startswith(prefix) and not pricing.VARIANT.search(m["id"])]
    return sorted(rows, key=lambda m: -(m.get("created") or 0))


def _tidy(name, provider):
    return re.sub(r"^(OpenAI|Anthropic|Google):\s*", "", name or "").strip()


def _match(provider, model_id):
    """The OpenRouter listing for a CLI's model id (gpt-6.3-astra, claude-fable-5-2, gemini-4-neon)."""
    key = re.sub(r"[^a-z0-9]", "", model_id.lower())
    for m in openrouter(provider):
        if re.sub(r"[^a-z0-9]", "", m["id"].split("/", 1)[1].lower()) == key:
            return m
    return None


CACHE_S = 6 * 3600


def _codex_catalog():
    """Codex's model catalog, refreshed from ChatGPT when signed in (what your plan offers), kept for six hours."""
    path = frontier.ROOT / "chatgpt" / "models.json"
    try:
        if time.time() - path.stat().st_mtime < CACHE_S:
            return json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    try:
        p = subprocess.run([str(config.CODEX_BIN), "debug", "models"], capture_output=True, text=True, timeout=60,
                           env=frontier.env("chatgpt"), stdin=subprocess.DEVNULL)
        data = json.loads(p.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        return json.loads(path.read_text()) if path.exists() else {"models": []}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return data


def models(provider):
    """The models this provider's CLI can run, newest release first, each with its release date and price."""
    out = []
    if provider == "chatgpt":
        for m in (_codex_catalog().get("models") or []):
            if m.get("visibility") != "list" or not m.get("slug"):
                continue
            o = _match(provider, m["slug"])
            efforts = [l.get("effort") for l in m.get("supported_reasoning_levels") or [] if l.get("effort")]
            out.append({"id": m["slug"], "name": m.get("display_name") or m["slug"],
                        "context_length": m.get("context_window"), "efforts": efforts or EFFORTS[provider],
                        "released": (o or {}).get("created"), "base_model": (o or {}).get("id"),
                        "hosted": True, "provider": provider, "quantization": None, "storage_gb": None})
    else:
        for o in openrouter(provider):
            slug = o["id"].split("/", 1)[1]
            if provider == "claude" and not slug.startswith("claude-"):
                continue
            if provider == "google" and not slug.startswith("gemini-"):
                continue
            mid = slug.replace(".", "-") if provider == "claude" else slug
            out.append({"id": mid, "name": _tidy(o.get("name"), provider) or mid,
                        "context_length": o.get("context_length"), "efforts": EFFORTS[provider],
                        "released": o.get("created"), "base_model": o["id"],
                        "hosted": True, "provider": provider, "quantization": None, "storage_gb": None})
    out.sort(key=lambda m: -(m.get("released") or 0))
    return out


ENGINES = {name: Hosted(name) for name in ("chatgpt", "claude", "google")}
