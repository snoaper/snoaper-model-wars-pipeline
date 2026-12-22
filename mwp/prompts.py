"""Copies the site's round prompts into prompts/site/, one file per round, so runs can be listed under their round.

Each file's text is the round's prompt exactly as the site has it (snoaper.uk by default: Settings > Prompts). A run sends only its task (the prompt without
the boundary paragraph, see listing.task_of), followed by the pipeline's hidden instructions, and is listed by its
task. `wrapper: none` marks a file as a site prompt. Only reads the public catalog; nothing is queued.

A round can list starter files (its "inputs": paths or addresses on the catalog's own site), such as a starter page
or the Three.js library. They're downloaded to prompts/site/inputs/<round>/ and put in each run's workspace before
the model starts. The prompt file names them and keeps a hash of them, so a changed starter counts as a changed prompt.

A round can also ask for its own way of being run (its "run": a team of agents, a shorter limit, a browser to play the
build in; rounds.py). Those go into the prompt file too, so they count as part of the prompt.
"""
import hashlib
import json
import re
import shutil
import urllib.error
import urllib.parse
import urllib.request

from . import config, listing, rounds

SITE_DIR = config.PROJECT / "prompts" / "site"
INPUTS_DIR = SITE_DIR / "inputs"
INPUT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
INPUT_MAX_BYTES = 5_000_000


class _Follow(urllib.request.HTTPRedirectHandler):
    """Follows redirects on the same site only, 308 included (Cloudflare Pages sends one for …/index.html, and
    Python 3.9 doesn't follow it by itself). A redirect to another site is refused before anything is sent there."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlparse(newurl)[:2] != urllib.parse.urlparse(req.full_url)[:2]:
            raise urllib.error.HTTPError(req.full_url, code, "it redirects to another site", headers, fp)
        return super().redirect_request(req, fp, 307 if code == 308 else code, msg, headers, newurl)

    http_error_308 = urllib.request.HTTPRedirectHandler.http_error_307


def _fetch(url):
    req = urllib.request.Request(url, headers={"user-agent": "model-wars-pipeline"})
    with urllib.request.build_opener(_Follow).open(req, timeout=60) as r:
        data = r.read(INPUT_MAX_BYTES + 1)
    if len(data) > INPUT_MAX_BYTES:
        raise ValueError(f"{url} is over {INPUT_MAX_BYTES // 1_000_000} MB")
    return data


def fetch_inputs(catalog, paths):
    """A round's starter files: [(name, bytes)], each from the catalog's own site."""
    base = urllib.parse.urlparse(catalog)
    out, names = [], set()
    for p in paths:
        url = urllib.parse.urljoin(catalog, str(p))
        u = urllib.parse.urlparse(url)
        name = u.path.rsplit("/", 1)[-1]
        if (u.scheme, u.netloc) != (base.scheme, base.netloc):
            raise ValueError(f"starter file {p} isn't on {base.netloc}")
        if not INPUT_NAME.match(name) or name in names:
            raise ValueError(f"starter file {p} has an unusable or repeated name")
        names.add(name)
        out.append((name, _fetch(url)))
    return out


def catalog_url():
    import os
    return os.environ.get("MWP_PROMPTS_FROM") or config.settings()["prompts_from"]


def sync(url=None, log=print, refresh_queue=True):
    """Write prompts/site/<round>.md for every round. Returns {"added": [...], "changed": [...], "same": n,
    "gone": [...]}; a file whose round has left the site is kept and reported."""
    url = url or catalog_url()
    req = urllib.request.Request(url, headers={"user-agent": "model-wars-pipeline"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = json.loads(r.read())
    SITE_DIR.mkdir(parents=True, exist_ok=True)
    out = {"added": [], "changed": [], "same": 0, "gone": [], "failed": []}
    seen = set()
    for rnd in data.get("rounds") or []:
        rid, prompt = rnd.get("id"), listing.normalise_prompt(rnd.get("prompt"))
        if not isinstance(rid, str) or not listing.ROUND_ID.match(rid) or not prompt:
            continue
        seen.add(rid)
        title = " ".join(str(rnd.get("title") or rid).split())
        try:
            terms = rounds.frontmatter(rnd.get("run"))
        except ValueError as e:   # a condition this version doesn't know: never run the round without it
            out["failed"].append(f"{rid}: {e}")
            log(f"prompts: {rid}: {e}; its prompt is left as it was")
            continue
        inputs = rnd.get("inputs") if isinstance(rnd.get("inputs"), list) else []
        files = []
        if inputs:
            try:
                files = fetch_inputs(url, inputs)
            except (OSError, ValueError) as e:
                out["failed"].append(f"{rid}: {e}")
                log(f"prompts: {rid}: couldn't fetch its starter files ({e}); its prompt is left as it was")
                continue
        extra = ""
        if files:
            digest = hashlib.sha256(b"".join(n.encode() + b"\0" + hashlib.sha256(d).digest() for n, d in files)).hexdigest()
            extra = f"inputs: {', '.join(n for n, _ in files)}\ninputs_sha256: {digest}\n"
        text = ("---\n"
                f"id: site-{rid}\n"
                f"category: {rnd.get('section') or 'games'}\n"
                f"title: {title}\n"
                f"round: {rid}\n"
                "wrapper: none\n"
                "internet: false\n"
                f"source: {url}\n"
                f"{extra}"
                f"{terms}"
                "---\n"
                f"{prompt}\n")
        f = SITE_DIR / f"{rid}.md"
        old = f.read_text() if f.exists() else None
        folder = INPUTS_DIR / rid
        kept = all((folder / n).is_file() and (folder / n).read_bytes() == d for n, d in files)
        if old == text and kept:
            out["same"] += 1
            continue
        if folder.exists():
            shutil.rmtree(folder)
        if files:
            folder.mkdir(parents=True)
            for n, d in files:
                (folder / n).write_bytes(d)
        if old == text:                                   # only its starter files had gone; put back
            out["same"] += 1
            continue
        f.write_text(text)
        out["changed" if old is not None else "added"].append(rid)
        if old is not None and refresh_queue:
            from . import queue
            moved = queue.refresh_prompt(f)
            if moved:
                out.setdefault("refreshed", {})[rid] = moved
                log(f"prompts: {rid} changed on the site; {len(moved)} waiting job(s) will run the new version")
    out["gone"] = sorted(p.stem for p in SITE_DIR.glob("*.md") if p.stem not in seen)
    return out
