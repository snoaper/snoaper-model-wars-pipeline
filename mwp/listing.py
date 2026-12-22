"""Turns a checked run into a result card for snoaper.uk/model-wars, in the site's own catalog format.

A run is listed under a round only when the prompt it was sent is exactly that round's prompt (the same sha256).
Anything else is still uploaded and playable, but not listed, and the reason is recorded.
"""
import hashlib
import html
import io
import json
import re
import zipfile

from . import config, team

SECTION_KINDS = {"games": "Game", "images": "Image", "audio": "Audio", "video": "Video", "engineering": "Project",
                 "design": "Design", "digital-twin": "Digital twin"}
EFFORTS = {"none": "None", "minimal": "Minimal", "low": "Low", "medium": "Medium", "high": "High",
           "xhigh": "Extra High", "max": "Max"}
ENGINES = {"exo": "exo", "ollama": "Ollama", "chatgpt": "ChatGPT", "claude": "Claude", "google": "Google"}
HARNESS = {"claude": "Claude Code"}   # every other engine is driven by Codex CLI
PROVIDER = {"chatgpt": "OpenAI", "claude": "Anthropic", "google": "Google"}
MACHINE = config.MACHINE  # this machine's name on cards (Settings; on snoaper.uk, buildMachines in catalog.js)
ROUND_ID = re.compile(r"^[a-z0-9-]{1,140}$")  # the site's rule for ids
NAMES = config.DATA / "model-names.json"  # optional {"model id": "name to show on the site"}


def normalise_prompt(text):
    return str(text or "").replace("\r\n", "\n").strip()


def prompt_sha(text):
    return hashlib.sha256(normalise_prompt(text).encode()).hexdigest()


# The boundary paragraph the site's round prompts carried until 19 December. It isn't part of the task: the pipeline
# appends it (and its delivery rules) to every run itself, out of sight. The Worker strips it the same way.
BOUNDARY_START = "This is an independent Model Wars run."


def task_of(text):
    """A prompt's task: the prompt without the boundary paragraph, wherever it sits."""
    paragraphs = normalise_prompt(text).split("\n\n")
    return "\n\n".join(p for p in paragraphs if not p.startswith(BOUNDARY_START)).strip()


def task_sha(text):
    return hashlib.sha256(task_of(text).encode()).hexdigest()


def result_id(run_id):
    rid = re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", ("mwp-" + run_id).lower())).strip("-")
    return rid[:140].rstrip("-")


QUANT_TAG = re.compile(r"(latest|nvfp4|mxfp4|fp4|fp8|bf16|fp16|f16|f32|mlx|gguf|i?q\d\w*|\d+bit)", re.I)


def model_name(model):
    """The name shown on the site: an override from data/model-names.json, else a tidy version of the model's name
    (qwen4:35b-a3b -> Qwen4 35B-A3B; Qwen3.6-35B-A3B-4bit -> Qwen3.6 35B-A3B)."""
    names = json.loads(NAMES.read_text()) if NAMES.exists() else {}
    if names.get(model.get("id")):
        return names[model["id"]]
    if model.get("hosted") and model.get("name"):
        return model["name"]   # a frontier model's own name, as its provider writes it: GPT-6.3-Astra, Claude Fable 5.2
    name = (model.get("name") or model.get("id") or "").split("/")[-1]
    if ":" in name:
        base, tag = name.split(":", 1)
        # The quantisation is shown on its own after the name, so it comes out of the tag here:
        # inkling-2-mini:26b-a5b-nvfp4 -> Inkling-2-mini 26B-A5B (· NVFP4); "latest" says nothing, so it goes too.
        parts = [x for x in tag.split("-") if not QUANT_TAG.fullmatch(x)]
        tag = "-".join(parts)
        return f"{base[:1].upper()}{base[1:]} {tag.upper()}".strip()
    q = model.get("quantization")
    if q and name.lower().endswith("-" + q.lower()):
        name = name[:-len(q) - 1]
    return name.replace("-", " ", 1) if "-" in name else name


QUANT_WORDS = {"bf16": "BF16", "f16": "F16", "fp16": "FP16", "f32": "F32", "fp8": "FP8"}


def quant_label(q):
    """How a quantisation is shown: MLX's "4bit" as 4-bit, GGUF and FP4 levels in capitals (Q4_K_M, NVFP4, MXFP4)."""
    if not q:
        return None
    q = str(q).strip()
    m = re.fullmatch(r"(\d+)[-_ ]?bits?", q, re.I)
    if m:
        return f"{m.group(1)}-bit"
    return QUANT_WORDS.get(q.lower(), q.upper())


def display_name(model):
    """The model's name with its quantisation: "Qwen4 35B-A3B · NVFP4", "Qwen3.6 35B-A3B · 4-bit"."""
    q = quant_label(model.get("quantization"))
    return f"{model_name(model)} · {q}" if q else model_name(model)


def build_title(zip_bytes, entry):
    """The <title> of the build's entry page, if it has one."""
    try:
        page = zipfile.ZipFile(io.BytesIO(zip_bytes)).read(entry).decode("utf-8", "replace")
    except (KeyError, zipfile.BadZipFile):
        return None
    m = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    title = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""
    return title[:120] or None


def find_round(record, catalog):
    """(round, None) for the site round this run can be listed under, else (None, why not)."""
    rounds = [r for r in (catalog or {}).get("rounds") or [] if isinstance(r, dict)]
    prompt = record.get("prompt") or {}

    def same(r):
        # A run matches a round when its task is the round's task. Runs from before 19 December sent the round's
        # whole prompt as it was, so for them the whole prompt is compared.
        if prompt.get("task_sha256") and prompt.get("task_sha256") == task_sha(r.get("prompt")):
            return True
        return prompt.get("sha256") == prompt_sha(r.get("prompt"))

    wanted = prompt.get("round")
    if wanted:
        r = next((r for r in rounds if r.get("id") == wanted), None)
        if not r:
            return None, f"the site no longer has the round {wanted}"
        if not same(r):
            return None, f"the round {wanted}'s task has changed since this run, so the run didn't do its task"
        return r, None
    r = next((r for r in rounds if same(r)), None)
    if r:
        return r, None
    return None, ("its task isn't exactly any round's task on the site (only runs of prompts synced with "
                  "`mw prompts sync` can be listed)")


def _n(x):
    return f"{x:,}" if isinstance(x, int) else "?"


def ran_busy(record):
    """Whether the run started on a Mac that wasn't quiet (Settings allowed it, or the check was skipped by hand)."""
    q = (record.get("machine_state_at_start") or {}).get("quiet_check") or {}
    return q.get("quiet") is False and bool(q.get("skipped"))


def card(record, round_, title, play_url):
    """The result card, as the site's catalog has them. A follow-up's card shows its two parts added together."""
    model, engine, tokens, cost = record["model"], record["engine"], record["tokens"], record["cost"]
    eng = ENGINES.get(engine.get("name"), engine.get("name") or "an engine")
    usd = cost.get("api_equivalent_usd")
    elapsed = (record.get("timing") or {}).get("elapsed_seconds")
    both = record.get("combined") if record.get("follow_up") else None
    if both:
        tokens, usd, elapsed = both["tokens"], both.get("cost_usd"), both.get("elapsed_seconds")
    quant = model.get("quantization")
    name = engine.get("name")
    if engine.get("hosted"):
        harness = (record.get("harness") or {})
        # "codex-cli 0.179.0" → "0.179.0": the name is said just before it
        version = re.sub(r"^(codex-cli|claude-code|antigravity)\s+", "", str(harness.get("version") or ""), flags=re.I)
        lines = [
            f"Run automatically by the Model Wars Pipeline on this Mac, in a sealed sandbox whose only network access was "
            f"{PROVIDER.get(name, 'the provider')}'s own servers.",
            f"Model run by {PROVIDER.get(name, 'its provider')} on its servers, through "
            f"{harness.get('name') or HARNESS.get(name, 'Codex CLI')} {version}".rstrip()
            + f", signed in with a {eng} subscription"
            + (f", {_n(engine.get('context_length'))}-token context" if engine.get("context_length") else "") + ".",
        ]
    else:
        lines = [
            "Run automatically by the Model Wars Pipeline on this Mac, in a sealed sandbox with no internet access.",
            f"Engine: {eng} {engine.get('version') or ''}".rstrip() + (f" ({engine['backend']})" if engine.get("backend") else "")
            + (f", {quant} weights" if quant else "")
            + (f", {_n(engine.get('context_length'))}-token context" if engine.get("context_length") else "") + ".",
        ]
    lines += [
        f"{_n(tokens.get('total'))} tokens: {_n(tokens.get('input'))} input ({_n(tokens.get('cached_input'))} cached), "
        f"{_n(tokens.get('output'))} output.",
    ]
    if cost.get("price_basis"):
        lines.append("API-equivalent cost estimated from the " + cost["price_basis"].rstrip(".") + ".")
    if ran_busy(record):
        lines.append("The Mac was busy with other work when this run started, so its time may be slower than on a "
                     "quiet Mac.")
    if record.get("team"):
        lines.append(team.sentence(record["team"], model_name(model),
                                   EFFORTS.get((record.get("effort") or {}).get("requested"), "the same")))
    if record.get("beside"):
        lines.append("Another frontier model was building on this Mac at the same time, which this round allows.")
    if both:
        from . import followup
        lines.append(followup.note(record))
    return {
        "id": result_id(record["run_id"]),
        "model": model_name(model),
        "effort": EFFORTS.get((record.get("effort") or {}).get("requested"), (record.get("effort") or {}).get("requested")),
        "title": title or (record.get("prompt") or {}).get("title") or "Untitled build",
        "kind": SECTION_KINDS.get(round_.get("section") or "games", "Project"),
        "url": play_url,
        "completedAt": (record.get("timing") or {}).get("finished_at"),
        "seconds": round(elapsed) if isinstance(elapsed, (int, float)) else None,
        "tokens": tokens.get("total") if isinstance(tokens.get("total"), int) else None,
        "costMicros": round(usd * 1_000_000) if isinstance(usd, (int, float)) else None,
        "estimatedCost": True,
        "notes": "\n".join(lines).strip(),
        "buildMachine": MACHINE,
        "harness": f"{HARNESS.get(name, 'Codex')} → {eng}",
    }
