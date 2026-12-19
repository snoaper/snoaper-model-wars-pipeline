"""Copies the site's round prompts into prompts/site/, one file per round, so runs can be listed under their round.

Each file's text is the round's prompt exactly as the site has it (snoaper.uk by default: Settings > Prompts). A run sends only its task (the prompt without
the boundary paragraph, see listing.task_of), followed by the pipeline's hidden instructions, and is listed by its
task. `wrapper: none` marks a file as a site prompt. Only reads the public catalog; nothing is queued.
"""
import json
import urllib.request

from . import config, listing

SITE_DIR = config.PROJECT / "prompts" / "site"


def catalog_url():
    import os
    return os.environ.get("MWP_PROMPTS_FROM") or config.settings()["prompts_from"]


def sync(url=None, log=print):
    """Write prompts/site/<round>.md for every round. Returns {"added": [...], "changed": [...], "same": n,
    "gone": [...]}; a file whose round has left the site is kept and reported."""
    url = url or catalog_url()
    req = urllib.request.Request(url, headers={"user-agent": "model-wars-pipeline"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read())
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    out = {"added": [], "changed": [], "same": 0, "gone": []}
    seen = set()
    for rnd in data.get("rounds") or []:
        rid, prompt = rnd.get("id"), listing.normalise_prompt(rnd.get("prompt"))
        if not isinstance(rid, str) or not listing.ROUND_ID.match(rid) or not prompt:
            continue
        seen.add(rid)
        title = " ".join(str(rnd.get("title") or rid).split())
        text = ("---\n"
                f"id: site-{rid}\n"
                f"category: {rnd.get('section') or 'games'}\n"
                f"title: {title}\n"
                f"round: {rid}\n"
                "wrapper: none\n"
                "internet: false\n"
                f"source: {url}\n"
                "---\n"
                f"{prompt}\n")
        f = SITE_DIR / f"{rid}.md"
        old = f.read_text() if f.exists() else None
        if old == text:
            out["same"] += 1
            continue
        f.write_text(text)
        out["changed" if old is not None else "added"].append(rid)
    out["gone"] = sorted(p.stem for p in SITE_DIR.glob("*.md") if p.stem not in seen)
    return out
