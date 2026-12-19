"""Inference engines and the routing rule.

Every engine module offers the same calls: is_up, start, stop, version, describe, is_downloaded, download,
memory_needed_gb, free_memory_gb, load, unload_all, record; and the constants NAME, API, REPORTS_REASONING_TOKENS.

Routing rule:
1. If the job names an engine, use it.
2. An Ollama name (e.g. qwen4:35b-a3b, or hf.co/<repo>:<quant>) goes to Ollama.
3. A Hugging Face repo (e.g. mlx-community/Qwen3.6-35B-A3B-4bit) goes to exo, which is preferred because it can
   split a model across Macs, unless exo can't run its architecture yet. Then the job is refused with the reason,
   and the model should be run from its Ollama build instead.

Frontier models run on their provider's servers (hosted.py): a job names engine "chatgpt", "claude" or "google".
They aren't in ENGINES, which holds the engines that run on this Mac (started, unloaded and stopped by the worker).
"""
import json
import urllib.request
from pathlib import Path

from .. import config
from . import exo, ollama
from .base import EngineError

ENGINES = {"exo": exo, "ollama": ollama}


def hosted_engines():
    from .hosted import ENGINES as H
    return H


def is_hosted(name):
    return name in ("chatgpt", "claude", "google")


def get(name):
    return hosted_engines()[name] if is_hosted(name) else ENGINES[name]


def looks_like_ollama_name(model_id):
    if model_id.startswith("hf.co/") or model_id.startswith("ollama:"):
        return True
    last = model_id.rsplit("/", 1)[-1]
    return ":" in last or "/" not in model_id


def architecture(model_id):
    """The model_type in a Hugging Face model's config.json: from the exo download if present, else from Hugging Face."""
    local = Path.home() / ".exo" / "models" / model_id.replace("/", "--") / "config.json"
    try:
        cfg = json.loads(local.read_text()) if local.exists() else None
        if cfg is None:
            url = f"https://huggingface.co/{model_id}/raw/main/config.json"
            with urllib.request.urlopen(urllib.request.Request(url, headers={"user-agent": "model-wars-pipeline"}),
                                        timeout=20) as r:
                cfg = json.loads(r.read())
    except Exception:
        return None
    return cfg.get("model_type") or (cfg.get("text_config") or {}).get("model_type")


def route(model_id, engine="auto"):
    """Pick the engine for a model. Returns (engine module, model id for that engine, reason)."""
    if model_id.startswith("ollama:"):
        model_id, engine = model_id[len("ollama:"):], "ollama"
    if engine in ENGINES:
        return ENGINES[engine], model_id, f"engine chosen for this job: {engine}"
    if is_hosted(engine):
        h = hosted_engines()[engine]
        return h, model_id, f"a frontier model on {h.record({}, {})['backend']}, through {h.info['cli']}"
    if looks_like_ollama_name(model_id):
        return ollama, model_id, "an Ollama model name, so Ollama"
    arch = architecture(model_id)
    if arch in config.EXO_UNSUPPORTED_ARCHITECTURES:
        raise EngineError(f"exo can't run {model_id}: {config.EXO_UNSUPPORTED_ARCHITECTURES[arch]} "
                          f"(architecture {arch}). Run its Ollama build instead, with an Ollama name.")
    return exo, model_id, f"a Hugging Face model (architecture {arch or 'unknown'}) that exo can run; exo is preferred"
