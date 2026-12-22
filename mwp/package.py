"""Packaging the build and checking the bundle before anything is deleted."""
import hashlib
import json
import os
import zipfile
from pathlib import Path

from . import team


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def entry_page(paths):
    """The page a build is played from: index.html at the top if there is one, otherwise the only HTML page at the
    top (a model asked for "a game" may name it void.html). None when neither is true."""
    top = [p for p in paths if "/" not in p]
    index = next((p for p in top if p.lower() == "index.html"), None)
    if index:
        return index
    pages = [p for p in top if p.lower().endswith((".html", ".htm"))]
    return pages[0] if len(pages) == 1 else None


def snapshot(root):
    """Every file the model left in its workspace: path, size and hash. Symlinks are recorded, not followed."""
    root = Path(root)
    files = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        for name in sorted(filenames):
            p = Path(dirpath) / name
            rel = p.relative_to(root).as_posix()
            if p.is_symlink():
                files.append({"path": rel, "symlink_to": os.readlink(p)})
            elif p.is_file():
                files.append({"path": rel, "bytes": p.stat().st_size, "sha256": sha256_file(p)})
    return files


def scan_for_sign_ins(workspace, files, bundle, shapes=False):
    """Look for a frontier sign-in in the build (workspace files) and in the run's own files (its events, logs and
    prompt), before anything is zipped or kept. Bundle files that hold one are deleted at once. Returns what was found,
    by file name only. shapes: also anything shaped like a sign-in (for runs that had one to hand)."""
    from . import frontier
    blobs = {}
    for f in files:
        if "symlink_to" in f:
            continue
        try:
            blobs["build: " + f["path"]] = (Path(workspace) / f["path"]).read_bytes()
        except OSError:
            pass
    for p in Path(bundle).iterdir():
        # The checkpoint's uncompressed files were scanned before review.
        if p.is_file() and p.name != "before-review.zip":
            blobs[p.name] = p.read_bytes()
    found = frontier.find_secrets(blobs, shapes=shapes)
    for item in found:
        if not item["file"].startswith("build: "):
            (Path(bundle) / item["file"]).unlink(missing_ok=True)
    return found


def make_zip(root, dest, files):
    root = Path(root)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for f in files:
            if "sha256" in f:
                z.write(root / f["path"], f["path"])
    return {"path": Path(dest).name, "bytes": Path(dest).stat().st_size, "sha256": sha256_file(dest)}


def verify_zip(zip_path, files):
    """Re-open the zip and check every file in it matches the workspace snapshot."""
    problems = []
    want = {f["path"]: f["sha256"] for f in files if "sha256" in f}
    with zipfile.ZipFile(zip_path) as z:
        bad = z.testzip()
        if bad:
            problems.append(f"zip member {bad} is corrupt")
        got = {}
        for info in z.infolist():
            got[info.filename] = hashlib.sha256(z.read(info)).hexdigest()
    if set(got) != set(want):
        problems.append(f"zip has {len(got)} files, workspace had {len(want)}")
    for k, v in want.items():
        if got.get(k) != v:
            problems.append(f"{k} differs between workspace and zip")
    return problems


REQUIRED = [
    ("run_id",), ("status",), ("prompt", "id"), ("prompt", "category"), ("prompt", "sha256"),
    ("model", "id"), ("effort", "requested"), ("effort", "verified"),
    ("harness", "name"), ("harness", "version"),
    ("engine", "name"), ("engine", "version"), ("engine", "backend"), ("engine", "nodes"), ("engine", "tp_size"),
    ("machine", "label"), ("machine", "chip"), ("machine", "memory_gb"), ("machine", "macos_version"),
    ("timing", "elapsed_seconds"), ("timing", "submitted_at"),
    ("tokens", "input"), ("tokens", "cached_input"), ("tokens", "output"), ("tokens", "total"),
    ("cost", "price_basis"),
    ("isolation", "selftest_passed"),
    ("build", "file_count"),
]


def _get(d, keys):
    for k in keys:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def _validate_wrapper(record, bundle):
    """A completed trial must account for both independent turns, even if their totals happen to cancel out."""
    wrapper = record.get("wrapper") or {}
    passes = wrapper.get("passes") or []
    if [p.get("stage") for p in passes] != ["Build", "Review"]:
        return ["a complete intelligence wrapper trial needs a build and a review"]
    problems = []
    if _get(record, ("engine", "hosted")) or not wrapper.get("local_only"):
        problems.append("an intelligence wrapper trial must be local")
    isolation = wrapper.get("review_isolation") or {}
    profile = bundle / "review-sandbox.sb"
    if (not isolation.get("selftest_passed") or not profile.is_file()
            or sha256_file(profile) != isolation.get("profile_sha256")):
        problems.append("the review sandbox or its isolation checks could not be verified")
    for p, filename in zip(passes, ("prompt.txt", "review-prompt.txt")):
        label = p["stage"]
        if p.get("exit_code") != 0 or p.get("stopped_for") or not p.get("requests"):
            problems.append(f"{label} did not finish normally")
        if p.get("models") != [_get(record, ("model", "id"))] or p.get("efforts") != [_get(record, ("effort", "requested"))]:
            problems.append(f"{label} used a different model or effort")
        if not (bundle / filename).is_file() or sha256_file(bundle / filename) != p.get("prompt_sha256"):
            problems.append(f"{label} prompt doesn't match its saved hash")
        usage, engine = p.get("usage") or {}, p.get("engine_usage") or {}
        if any(usage.get(k) is None or usage[k] != engine.get(k)
               for k in ("input_tokens", "cached_input_tokens", "output_tokens")):
            problems.append(f"{label} token totals don't match the engine's")
    return problems


def validate(record, bundle_dir):
    """Everything that must be true before the run's sandbox may be deleted. Returns a list of problems."""
    problems = []
    hosted = bool(_get(record, ("engine", "hosted")))
    for keys in REQUIRED:
        if _get(record, keys) in (None, ""):
            # A model on its provider's servers: the effort it used isn't reported back (effort.verified_note says
            # so), and a run stopped before the CLI reported its tokens has none (only complete runs are sent).
            if hosted and keys == ("effort", "verified") and _get(record, ("effort", "verified_note")):
                continue
            if hosted and keys[0] == "tokens" and record.get("status") != "complete":
                continue
            problems.append(f"missing {'.'.join(keys)}")
    if record.get("status") == "complete":
        if not (_get(record, ("timing", "elapsed_seconds")) or 0) > 0:
            problems.append("elapsed time is not above zero")
        if not (_get(record, ("tokens", "total")) or 0) > 0:
            problems.append("total tokens is not above zero")
    if (_get(record, ("build", "file_count")) or 0) > 0 and not _get(record, ("build", "zip", "sha256")):
        problems.append("the build has files but no zip")
    t = record.get("tokens") or {}
    if None not in (t.get("input"), t.get("output"), t.get("total")) and t["input"] + t["output"] != t["total"]:
        problems.append("token total doesn't equal input + output")
    x = record.get("token_cross_check") or {}
    # matches is None only for a run stopped mid-turn, whose figures are the engine's own count (run.cross_check)
    if x and not record.get("team") and (x.get("matches") is False or (x.get("matches") is None
                                                                       and record.get("status") == "complete")):
        problems.append(f"Codex's token totals don't match the engine's: {x}")
    problems += team.problems(record)   # a team run: every agent counted, all of them the run's own model
    if _get(record, ("effort", "verified")) is False:
        problems.append("effort sent to the engine differs from the effort requested")
    if not _get(record, ("isolation", "selftest_passed")):
        problems.append("isolation self-test did not pass")
    if _get(record, ("isolation", "first_request_cached_tokens")) not in (0, None):
        problems.append("the first request reused cached input, so something carried over from an earlier run")
    bundle = Path(bundle_dir)
    if record.get("intelligence_wrapper") and record.get("status") == "complete":
        problems += _validate_wrapper(record, bundle)
    for f in (record.get("bundle_files") or []):
        p = bundle / f["path"]
        if not p.exists():
            problems.append(f"bundle file {f['path']} is missing")
        elif sha256_file(p) != f["sha256"]:
            problems.append(f"bundle file {f['path']} doesn't match its hash")
    z = _get(record, ("build", "zip"))
    if z and (bundle / z["path"]).exists():
        problems += verify_zip(bundle / z["path"], record["build"]["files"])
    prompt_file = bundle / "prompt.txt"
    if prompt_file.exists() and sha256_file(prompt_file) != _get(record, ("prompt", "sha256")):
        problems.append("saved prompt doesn't match the prompt hash")
    return problems


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, indent=2, sort_keys=False) + "\n")
