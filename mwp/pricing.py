"""API-equivalent cost: what the same tokens would cost at a hosted provider's list price.

Proposed default (still your decision): use OpenRouter's listed price for the same base model. If OpenRouter
doesn't list it, the cost is left empty with the reason, rather than estimated.
"""
import json
import re
import time
import urllib.request

from . import config

CACHE = config.DATA / "openrouter-models.json"
MAX_AGE_S = 24 * 3600


def _catalog():
    try:
        if CACHE.exists() and time.time() - CACHE.stat().st_mtime < MAX_AGE_S:
            return json.loads(CACHE.read_text())
        req = urllib.request.Request("https://openrouter.ai/api/v1/models", headers={"user-agent": "model-wars-pipeline"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read())
        CACHE.write_text(json.dumps(data))
        return data
    except Exception:
        return json.loads(CACHE.read_text()) if CACHE.exists() else None


def _norm(s):
    return re.sub(r"[^a-z0-9.]+", "-", (s or "").lower()).strip("-")


OVERRIDES = config.DATA / "model-prices.json"   # {"model id": "openrouter/id"} for a match the rules can't make
VARIANT = re.compile(r":(tee|free|batch|beta|floor|nitro|extended|thinking)$")
QUANT_PART = re.compile(r"(latest|nvfp4|mxfp4|fp4|fp8|bf16|fp16|f16|f32|mlx|gguf|i?q\d\w*|\d+bit|dwq|awq|gptq)", re.I)
SIZE_PART = re.compile(r"(e?\d+(\.\d+)?[bm]|a\d+(\.\d+)?b|\d+x\d+b)", re.I)


def _candidates(base_model, model_id):
    """The names this model could have on OpenRouter, most specific first. A local name carries things a hosted
    one doesn't: Ollama's size-and-format tag (inkling-2-mini:26b-a5b-nvfp4), or an MLX repo's quantisation
    (Qwen3.6-35B-A3B-4bit). Returns [(name, how)]; "how" says which rule made it."""
    out = []
    if base_model:
        out.append((_norm(base_model), "the model's base name"))
    last = model_id.split("/")[-1]
    if ":" in last:   # Ollama: name:tag
        name, tag = last.split(":", 1)
        parts = [x for x in tag.split("-") if not QUANT_PART.fullmatch(x)]
        if parts:
            out.append((_norm(name + "-" + "-".join(parts)), "Ollama name with its size"))
        out.append((_norm(name), "Ollama name without its tag"))
    else:             # a Hugging Face / MLX repo name
        parts = [x for x in _norm(last).split("-") if not QUANT_PART.fullmatch(x)]
        out.append(("-".join(parts), "repo name without its quantisation"))
    seen, uniq = set(), []
    for n, how in out:
        if n and n not in seen:
            seen.add(n)
            uniq.append((n, how))
    return uniq


def find_price(base_model, model_id):
    """The OpenRouter listing for this exact model, or (None, why). Names must match exactly once tidied (case,
    punctuation, the local quantisation tag); nothing is matched on a near miss, so a wrong model is never priced.
    The name without its size is accepted only when OpenRouter doesn't split that name by size (inkling-2-mini
    has one listing; qwen4 has qwen4-35b-a3b and others, so plain "qwen4" never matches). data/model-prices.json
    can name the listing by hand."""
    cat = _catalog()
    if not cat:
        return None, "OpenRouter price list unavailable"
    listings = [m for m in cat.get("data", []) if not VARIANT.search(m.get("id", ""))]
    by_slug = {}
    for m in listings:
        slug = re.sub(r"-(instruct|chat|thinking|it)$", "", _norm(m["id"].split("/")[-1]))
        by_slug.setdefault(slug, []).append(m)
    try:
        override = json.loads(OVERRIDES.read_text()).get(model_id) if OVERRIDES.exists() else None
    except ValueError:
        override = None
    if override:
        m = next((m for m in cat.get("data", []) if m.get("id") == override), None)
        return (dict(m, _matched_by=f"named by hand in {OVERRIDES.name}"), None) if m else \
            (None, f"{OVERRIDES.name} names {override}, which OpenRouter doesn't list")
    for name, how in _candidates(base_model, model_id):
        found = by_slug.get(name) or []
        if len(found) != 1:
            continue
        if how == "Ollama name without its tag" and any(
                s.startswith(name + "-") and SIZE_PART.fullmatch(s[len(name) + 1:].split("-")[0]) for s in by_slug):
            continue   # OpenRouter lists this name in several sizes: the plain name isn't enough to know which
        return dict(found[0], _matched_by=how), None
    return None, f"OpenRouter doesn't list {base_model or model_id} (no exact name match)"


def cost(base_model, model_id, usage, hosted=False):
    """What the run would have cost at the API's list price. hosted: the model ran on its provider's servers, on
    your subscription, so no API money was spent there either; cache writes (Claude's) are priced as such."""
    m, why = find_price(base_model, model_id)
    if not m:
        return {"api_equivalent_usd": None, "price_basis": why}
    p = m.get("pricing") or {}
    prompt = float(p.get("prompt") or 0)
    completion = float(p.get("completion") or 0)
    cache_read = float(p["input_cache_read"]) if p.get("input_cache_read") not in (None, "") else prompt
    cache_write = float(p["input_cache_write"]) if p.get("input_cache_write") not in (None, "", "0") else prompt
    writes = usage.get("cache_write_tokens") or 0
    fresh = max(usage["input_tokens"] - usage["cached_input_tokens"] - writes, 0)
    usd = (fresh * prompt + usage["cached_input_tokens"] * cache_read + writes * cache_write
           + usage["output_tokens"] * completion)
    def per_m(v):
        v *= 1e6
        return f"{v:.2f}" if v >= 0.01 or v == 0 else f"{v:.4f}".rstrip("0")
    return {
        "api_equivalent_usd": round(usd, 4),
        "price_basis": (f"OpenRouter list price for {m['id']} on {time.strftime('%Y-%m-%d')}: "
                        f"${per_m(prompt)}/M input, ${per_m(cache_read)}/M cached input, "
                        + (f"${per_m(cache_write)}/M cache writes, " if writes else "")
                        + f"${per_m(completion)}/M output. "
                        + ("Run on the provider's servers on a subscription plan; no API money was spent."
                           if hosted else "Local inference; no money was spent.")),
        "price_source_model": m["id"],
        "price_matched_by": m.get("_matched_by"),
        "price_source": "openrouter",
    }


def claude_code_cost(result_event):
    """Claude Code's own API-equivalent cost for a run: Anthropic's API list price for the tokens it used, which
    Claude Code works out at the end of the run (total_cost_usd, each model's costBasis "list"), cache reads and
    writes priced as such. None when it didn't give one at list price."""
    ev = result_event or {}
    usd, by_model = ev.get("total_cost_usd"), ev.get("modelUsage") or {}
    bases = {m.get("costBasis") for m in by_model.values() if isinstance(m, dict)}
    if not isinstance(usd, (int, float)) or not by_model or bases != {"list"}:
        return None
    models = ", ".join(sorted(by_model))
    return {"api_equivalent_usd": round(float(usd), 4),
            "price_basis": (f"Anthropic API list price for {models}, as Claude Code worked it out at the end of the "
                            "run (cache reads and writes priced as such). Run on Anthropic's servers on a subscription "
                            "plan; no API money was spent."),
            "price_source_model": models, "price_matched_by": "Claude Code's own report",
            "price_source": "anthropic"}
