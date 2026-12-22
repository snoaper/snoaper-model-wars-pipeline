"""Tests the pipeline's upload against tests/mock_site.py, with made-up bundles in a throwaway data folder.

    python3 tests/upload_test.py
Nothing touches the real data folder, the Keychain or snoaper.uk.
"""
import hashlib
import json
import os
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-upload-test-"))
os.environ["MWP_DATA"] = str(TMP / "data")
sys.path.insert(0, str(ROOT))
from mwp import config, keychain, listing, upload  # noqa: E402  (after MWP_DATA is set)

SITE = json.loads((ROOT / "tests" / "site-catalog-sample.json").read_text())
ROUND = next(r for r in SITE["rounds"] if r["id"] == "one-prompt-youtube-games")
TOKEN = secrets.token_hex(16)  # a throwaway token for the stand-in site only
passed = failed = 0
servers = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"ok   {name}")
    else:
        failed += 1
        print(f"FAIL {name} {detail}")


# 0. Settings: someone who has just downloaded the pipeline gets uploading off, and nothing set up.
check("a new install has uploading off", config.settings()["upload_on"] is False
      and upload.configured() == (False, "uploading is off (dashboard Settings > Publishing)") and config.settings()["publish"] == "off")
check("a new install takes its prompts from snoaper.uk", config.settings()["prompts_from"].startswith("https://snoaper.uk/"))
config.save_settings({"machine": "TEST-01", "not_a_setting": 1, "upload_token_sha256": "abc"})
_saved = json.loads(config.SETTINGS_FILE.read_text())
check("settings keep only known keys", "not_a_setting" not in _saved and _saved.get("machine") == "TEST-01")
config.SETTINGS_FILE.write_text("{ not json")
check("a broken settings file falls back to the defaults", config.settings()["machine"] == "MAC-01")
config.SETTINGS_FILE.unlink()
(config.DATA / "upload.json").write_text(json.dumps({"endpoint": "https://example.com/api/model-wars/runs",
                                                   "catalog_url": "https://example.com/model-wars/catalog.json",
                                                   "token_sha256": "f" * 64}))
check("the old upload.json is read as settings", config.settings()["upload_on"] is True
      and config.settings()["upload_endpoint"] == "https://example.com/api/model-wars/runs"
      and upload.settings()["keychain_account"] == "example.com")
(config.DATA / "upload.json").unlink()
for bad in ("has a space in it", "short", "x" * 600, "tok\nen-with-newline-123", "token;rm -rf ~ 1234"):
    try:
        keychain.put(keychain.HF_SERVICE, keychain.HF_ACCOUNT, bad)
        check(f"the Keychain refuses {bad[:20]!r}", False)
    except keychain.KeychainError:
        check(f"the Keychain refuses {bad[:20]!r}", True)


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def site(*flags):
    port = free_port()
    store = TMP / f"site-{port}"
    p = subprocess.Popen([sys.executable, str(ROOT / "tests" / "mock_site.py"), "--port", str(port), "--store",
                          str(store), *flags], env={**os.environ, "MOCK_SITE_TOKEN": TOKEN})
    servers.append(p)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    os.environ["MWP_UPLOAD_ENDPOINT"] = f"http://127.0.0.1:{port}/api/model-wars/runs"
    os.environ["MWP_UPLOAD_CATALOG"] = f"http://127.0.0.1:{port}/model-wars/catalog.json"
    os.environ["MWP_UPLOAD_TOKEN"] = TOKEN
    return port, store


def sha(b):
    return hashlib.sha256(b).hexdigest()


def bundle(run_id, prompt_text, round_id=None, title="Gravity Flip", page="index.html", entry="index.html", task=None,
           status="complete"):
    """A checked bundle as the pipeline leaves it in the outbox, with a two-file build. entry=None is a record from
    before the pipeline picked a page other than index.html."""
    d = config.OUTBOX / run_id
    d.mkdir(parents=True)
    build = {page: f"<!doctype html><title>{title}</title><script src='js/game.js'></script>".encode(),
             "js/game.js": b"console.log('flip')\n"}
    with zipfile.ZipFile(d / "source.zip", "w") as z:
        for name, data in build.items():
            z.writestr(name, data)
    (d / "prompt.txt").write_text(prompt_text)
    (d / "events.jsonl").write_text('{"type":"turn.completed"}\n')
    files = [{"path": n, "bytes": (d / n).stat().st_size, "sha256": sha((d / n).read_bytes())}
             for n in ("source.zip", "prompt.txt", "events.jsonl")]
    record = {
        "schema": "model-wars-pipeline/run/1", "run_id": run_id, "status": status,
        "prompt": {"id": "test", "kind": "benchmark", "round": round_id, "sha256": sha(prompt_text.encode()),
                   **({"task": task, "task_sha256": listing.task_sha(task)} if task is not None else {})},
        "model": {"id": "qwen4:35b-a3b", "name": "qwen4:35b-a3b", "quantization": "nvfp4"},
        "effort": {"requested": "high"},
        "engine": {"name": "ollama", "version": "0.40.24", "backend": "MLX", "context_length": 131072},
        "timing": {"elapsed_seconds": 187.59, "finished_at": "2026-12-19T10:03:08.120Z"},
        "tokens": {"input": 514714, "cached_input": 504914, "output": 25514, "total": 540228},
        "cost": {"api_equivalent_usd": 0.0113, "price_basis": "OpenRouter list price for qwen/qwen4-35b-a3b"},
        "build": {"files": [{"path": n, "bytes": len(b), "sha256": sha(b)} for n, b in build.items()],
                  "file_count": 2, "entry_file": entry},
        "bundle_files": files,
        "validation": {"passed": True},
    }
    (d / "run.json").write_text(json.dumps(record, indent=2))
    return d


def catalog_card(run_id):
    with urllib.request.urlopen(os.environ["MWP_UPLOAD_CATALOG"]) as r:
        data = json.loads(r.read())
    rnd = next(r for r in data["rounds"] if r["id"] == ROUND["id"])
    return next((x for x in rnd["results"] if x.get("id") == listing.result_id(run_id)), None)


def ledger():
    return [json.loads(l) for l in config.LEDGER.read_text().splitlines()] if config.LEDGER.exists() else []


config.ensure_dirs()
round_prompt = listing.normalise_prompt(ROUND["prompt"])
noop = lambda *a, **k: None

# 1. A run of the round's exact prompt: stored, read back, playable, listed, then deleted locally.
port, store = site()
b = bundle("20261219-100000-ollama-qwen4-35b-a3b-high", round_prompt, ROUND["id"])
got = upload.publish(b, log=noop)
check("a run of a round's prompt is listed", (got.get("listed") or {}).get("round") == ROUND["id"], got)
card = catalog_card(b.name)
check("the live catalog shows its card", card is not None)
check("the card has the run's numbers",
      card and card["seconds"] == 188 and card["tokens"] == 540228 and card["costMicros"] == 11300, card)
check("the card names the model, effort, machine and harness",
      card and (card["model"], card["effort"], card["buildMachine"], card["harness"]) ==
      ("Qwen4 35B-A3B", "High", "MAC-01", "Codex → Ollama"), card)
check("the card's title is the build's <title>", card and card["title"] == "Gravity Flip", card)
check("the card says when its run finished, for its age on the page",
      card and card.get("completedAt") == "2026-12-19T10:03:08.120Z", card)
check("the card's link is the build's play address", card and card["url"] == f"http://127.0.0.1:{port}/play/{b.name}/")
check("the build's files are stored", (store / b.name / "build" / "js" / "game.js").read_bytes() == b"console.log('flip')\n")
check("the local copy is deleted", not b.exists() and got.get("local_copy_deleted") is True)
check("the ledger has the receipt", ledger()[-1]["run_id"] == b.name and ledger()[-1]["build_files_verified"] == 2)

# 1b. A round with automatic checks (mwp/checks.py): the card carries how many passed and each check; when the
# checks can't run, the card is listed without them and the ledger says why. (tests/checks_test.py runs real checks.)
_has, _run = upload.checks.has, upload.checks.run
ITEMS = [{"name": "No air", "pass": True, "expected": "8.83 m", "got": "8.83 m"},
         {"name": "With air", "pass": False, "expected": "38.57 m", "got": "40.78 m"}]
seen = []
upload.checks.has = lambda rid: True
upload.checks.run = lambda url, rid: seen.append((url, rid)) or {"ok": True, "passed": 1, "total": 2, "items": ITEMS,
                                                                 "version": "abc123def456"}
b = bundle("20261219-100010-ollama-qwen4-35b-a3b-high", round_prompt, ROUND["id"])
got = upload.publish(b, log=noop)
card = catalog_card(b.name)
check("a round's checks run against the build's play address",
      seen == [(f"http://127.0.0.1:{port}/play/{b.name}/", ROUND["id"])], seen)
check("the card carries the check results",
      card and card.get("checks") == {"passed": 1, "total": 2, "items": ITEMS, "version": "abc123def456"}, card)
check("the ledger keeps the check results", (ledger()[-1].get("checks") or {}).get("passed") == 1, ledger()[-1].get("checks"))
# ...and when the tool was wrong, not the build, a listed card has its picture and checks done again.
_shoot = upload.send_screenshot
upload.checks.run = lambda url, rid: {"ok": True, "passed": 2, "total": 2, "items": [dict(i, **{"pass": True}) for i in ITEMS],
                                      "version": "abc123def456"}
upload.send_screenshot = lambda s, run_id, play, names, log=print: {"ok": True, "url": play + "again.jpg"}
again = upload.recheck(b.name, log=noop)
upload.send_screenshot = _shoot
now = catalog_card(b.name) or {}
check("a card is rechecked: its new checks and picture are on it", again["card_verified"] and now.get("checks", {}).get("passed") == 2
      and str(now.get("thumbnail")).endswith("again.jpg"), now)
check("...with nothing else changed", {k: v for k, v in now.items() if k not in ("checks", "thumbnail")}
      == {k: v for k, v in card.items() if k not in ("checks", "thumbnail")}, now)
check("...and the ledger keeps what it said before", ledger()[-1].get("event") == "recheck"
      and ledger()[-1]["checks_before"]["passed"] == 1, ledger()[-1])
upload.checks.run = lambda url, rid: {"ok": False, "why": "the page didn't load"}
b = bundle("20261219-100020-ollama-qwen4-35b-a3b-high", round_prompt, ROUND["id"])
got = upload.publish(b, log=noop)
card = catalog_card(b.name)
check("when the checks can't run, the card is listed without them and the ledger says why",
      card is not None and "checks" not in card and ledger()[-1].get("checks") == {"ok": False, "why": "the page didn't load"},
      (card, ledger()[-1].get("checks")))
upload.checks.has, upload.checks.run = _has, _run

# 2. A run of the pipeline's own prompt: stored and playable, not listed, still deleted locally.
b = bundle("20261219-100100-ollama-qwen4-35b-a3b-high", "Make a short game.\n\nYour assigned workspace is: /x")
got = upload.publish(b, log=noop)
check("a run of a prompt that isn't a round's isn't listed",
      got.get("listed") is None and "isn't exactly any round's task" in (got.get("not_listed_because") or ""), got)
check("...but it's stored and deleted locally", (store / b.name / "record.json").exists() and not b.exists())

# 3. A round whose prompt changed after the run: not listed, with the reason.
b = bundle("20261219-100200-ollama-qwen4-35b-a3b-high", round_prompt + " (older wording)", ROUND["id"])
got = upload.publish(b, log=noop)
check("a run of an older version of the round's prompt isn't listed",
      got.get("listed") is None and "has changed since this run" in (got.get("not_listed_because") or ""), got)

# 3b. Only complete runs are sent: a stalled run is refused, stays here, and isn't waiting in the outbox.
b = bundle("20261219-100300-ollama-qwen4-35b-a3b-high", round_prompt, ROUND["id"], status="stalled")
try:
    upload.publish(b, log=noop)
    check("a stalled run isn't sent", False)
except upload.UploadError as e:
    check("a stalled run isn't sent", "only complete runs are sent" in str(e), e)
check("...nothing of it reaches the site", not (store / b.name).exists())
check("...it's kept here", b.exists())
check("...and the outbox doesn't offer it for upload", b not in upload.pending())
shutil.rmtree(b)

# 4. The site accepts the card but the catalog doesn't show it: kept for another try.
site("--hide-listings")
b = bundle("20261219-100300-ollama-qwen4-35b-a3b-high", round_prompt, ROUND["id"])
try:
    upload.publish(b, log=noop)
    check("a card missing from the live catalog fails the upload", False)
except upload.UploadError as e:
    check("a card missing from the live catalog fails the upload", "doesn't show it" in str(e), e)
check("...and the bundle is kept", b.exists())

# 5. A site that stores a file wrongly: kept, nothing listed.
_, store5 = site("--corrupt")
b = bundle("20261219-100400-ollama-qwen4-35b-a3b-high", round_prompt, ROUND["id"])
try:
    upload.publish(b, log=noop)
    check("a file stored wrongly fails the read-back", False)
except upload.UploadError as e:
    check("a file stored wrongly fails the read-back", "doesn't match its hash" in str(e), e)
check("...the bundle is kept and nothing is listed", b.exists() and not (store5 / b.name / "listing.json").exists())

# 6. A wrong token is refused before anything is stored.
_, store6 = site()
os.environ["MWP_UPLOAD_TOKEN"] = "wrong"
b = bundle("20261219-100500-ollama-qwen4-35b-a3b-high", round_prompt, ROUND["id"])
try:
    upload.publish(b, log=noop)
    check("a wrong token is refused", False)
except upload.UploadError as e:
    check("a wrong token is refused", "401" in str(e), e)
check("...and nothing is stored", not (store6 / b.name).exists() and b.exists())
os.environ["MWP_UPLOAD_TOKEN"] = TOKEN

# 7. A build with an unsafe path is refused before anything is sent.
b = bundle("20261219-100600-ollama-qwen4-35b-a3b-high", round_prompt, ROUND["id"])
rec = json.loads((b / "run.json").read_text())
with zipfile.ZipFile(b / "source.zip", "w") as z:
    z.writestr("../escape.html", b"x")
rec["build"]["files"] = [{"path": "../escape.html", "bytes": 1, "sha256": sha(b"x")}]
for f in rec["bundle_files"]:
    if f["path"] == "source.zip":
        f["sha256"] = sha((b / "source.zip").read_bytes())
(b / "run.json").write_text(json.dumps(rec))
try:
    upload.publish(b, log=noop)
    check("a build file with an unsafe path is refused", False)
except upload.UploadError as e:
    check("a build file with an unsafe path is refused", "unsafe path" in str(e), e)
check("...and nothing is stored", not (store6 / b.name).exists())

# 8. Taking a card off the site.
site()
b = bundle("20261219-100700-ollama-qwen4-35b-a3b-high", round_prompt, ROUND["id"])
upload.publish(b, log=noop)
check("a listed card shows", catalog_card(b.name) is not None)
upload.unlist(b.name)
check("an unlisted card is gone from the catalog", catalog_card(b.name) is None)

# 9. A model that names its only page void.html (job #1, 19 December): checked and listed from that page.
port, store = site()
b = bundle("20261219-100800-exo-qwen3.6-35b-a3b-4bit-high", round_prompt, ROUND["id"], page="void.html", entry=None)
got = upload.publish(b, log=noop)
card = catalog_card(b.name)
check("a build whose only page is void.html is listed", (got.get("listed") or {}).get("round") == ROUND["id"], got)
check("...its card links to that page", card and card["url"] == f"http://127.0.0.1:{port}/play/{b.name}/void.html", card)
check("...and its title comes from that page", card and card["title"] == "Gravity Flip", card)

# 10. Runs since 19 December are sent the task plus the pipeline's hidden instructions, and listed by their task:
# with the site's prompt as it is today (task plus the boundary paragraph), and once the paragraph is taken off it.
sys.path.insert(0, str(ROOT))
from mwp import run as mwp_run  # noqa: E402
task = listing.task_of(ROUND["prompt"])
check("a round's task is its prompt without the boundary paragraph",
      task == "Make a short game that can go viral for YouTube games. You have one prompt to make the entire game.", task)
sent = mwp_run.compose_prompt(task, "/ws")
check("what's sent is the task, then the boundary paragraph once, then the delivery rules",
      sent.startswith(task + "\n\n" + listing.BOUNDARY_START) and sent.count(listing.BOUNDARY_START) == 1
      and "self-contained index.html" in sent, sent)
port, store = site()
b = bundle("20261219-100900-exo-qwen3.6-35b-a3b-4bit-high", sent, ROUND["id"], task=task)
got = upload.publish(b, log=noop)
check("a run of the task with hidden instructions is listed under the round",
      (got.get("listed") or {}).get("round") == ROUND["id"], got)
trimmed = json.loads(json.dumps(SITE))
next(r for r in trimmed["rounds"] if r["id"] == ROUND["id"])["prompt"] = task
(TMP / "trimmed-catalog.json").write_text(json.dumps(trimmed))
port, store = site("--catalog", str(TMP / "trimmed-catalog.json"))
b = bundle("20261219-101000-exo-qwen3.6-35b-a3b-4bit-high", sent, ROUND["id"], task=task)
got = upload.publish(b, log=noop)
check("...and still listed once the site's prompt is only the task",
      (got.get("listed") or {}).get("round") == ROUND["id"], got)
b = bundle("20261219-101100-exo-qwen3.6-35b-a3b-4bit-high", sent, ROUND["id"], task=task + " Make it 3D.")
got = upload.publish(b, log=noop)
check("a run of a different task isn't listed under the round",
      got.get("listed") is None and "task has changed" in (got.get("not_listed_because") or ""), got)

# 9. set-token, with a stand-in `security` that keeps the token in a file instead of the Keychain.
del os.environ["MWP_UPLOAD_TOKEN"]
bin_dir = TMP / "bin"
bin_dir.mkdir()
fake = bin_dir / "security"
fake.write_text(f"""#!/bin/sh
echo "$@" >> "{TMP}/security-argv.log"
if [ "$1" = "-i" ]; then
  read line; echo "$line" | sed -E 's/.* -w ([^ ]+).*/\\1/' > "{TMP}/fake-keychain"; exit 0
fi
if [ "$1" = "find-generic-password" ] && [ -s "{TMP}/fake-keychain" ]; then cat "{TMP}/fake-keychain"; exit 0; fi
exit 44
""")
fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
os.environ["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
digest = upload.set_token()
kept = (TMP / "fake-keychain").read_text().strip()
saved = json.loads(upload.SETTINGS.read_text())
check("set-token keeps only the token's sha256 in settings.json",
      saved["upload_token_sha256"] == digest == sha(kept.encode()) and kept not in upload.SETTINGS.read_text())
check("set-token never passes the token as an argument", kept not in (TMP / "security-argv.log").read_text())
check("set-token is a 64-hex-character token", len(kept) == 64 and all(c in "0123456789abcdef" for c in kept))
try:
    upload.set_token()
    check("set-token won't replace a token unless asked", False)
except upload.UploadError:
    check("set-token won't replace a token unless asked", True)
check("set-token --replace makes a new one", upload.set_token(replace=True) != digest)
own = secrets.token_urlsafe(24)
check("your own token is stored, and only its fingerprint kept", upload.use_token(own) == sha(own.encode())
      and (TMP / "fake-keychain").read_text().strip() == own and own not in upload.SETTINGS.read_text()
      and own not in (TMP / "security-argv.log").read_text())

for p in servers:
    p.terminate()
print(f"\n{passed} passed, {failed} failed  (test folder: {TMP})")
sys.exit(1 if failed else 0)
