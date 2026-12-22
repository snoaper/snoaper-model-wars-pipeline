"""Automatic upload to your site (snoaper.uk for ours). Plain code, no AI involved: the worker calls it after every
checked run.

The contract the site's Worker offers is in docs/UPLOAD.md. In short, for each run:
1. PUT every bundle file to {endpoint}/{run_id}/files/{name}, and every file of the build (taken out of
   source.zip) to {endpoint}/{run_id}/build/{path}, then PUT run.json to {endpoint}/{run_id}.
2. Read it all back: the record must match field by field, every file must match its sha256, and the build must
   load from its play address.
3. If the run's prompt is exactly a site round's prompt, PUT its result card to {endpoint}/{run_id}/listing. It goes
   live at once, with no approval step; the live catalog is then read to check the card is there.
4. Only then delete the local bundle (and any review copy of the build), and write a ledger line with the receipt.
If anything fails, nothing is deleted and the bundle stays in the outbox, to be tried again on the next worker run.

Settings (on or off, the upload address, the site's catalog) live in data/settings.json, set in the dashboard's
Settings panel. The token is in the Keychain (mwp/keychain.py), never in a file; the site keeps only its sha256, and
data/settings.json keeps the same fingerprint to show. For tests, MWP_UPLOAD_ENDPOINT, MWP_UPLOAD_CATALOG and
MWP_UPLOAD_TOKEN override (and turn uploading on).
"""
import hashlib
import io
import json
import os
import secrets
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from . import checks, config, keychain, listing, package, screenshot

SETTINGS = config.SETTINGS_FILE
CONTENT_TYPES = {".json": "application/json", ".jsonl": "application/x-ndjson", ".zip": "application/zip",
                 ".txt": "text/plain; charset=utf-8", ".log": "text/plain; charset=utf-8",
                 ".sb": "text/plain; charset=utf-8"}


class UploadError(RuntimeError):
    pass


def settings():
    """The upload settings now: {"on", "endpoint" (empty when uploading is off), "catalog_url", "keychain_service",
    "keychain_account"}. The token's Keychain account is the upload address's host, so a new site needs its own."""
    st = config.settings()
    on = bool(st["upload_on"]) and st["publish"] != "off"
    endpoint, catalog = st["upload_endpoint"].strip(), st["upload_catalog"].strip()
    if os.environ.get("MWP_UPLOAD_ENDPOINT"):
        on, endpoint = True, os.environ["MWP_UPLOAD_ENDPOINT"]
    if os.environ.get("MWP_UPLOAD_CATALOG"):
        catalog = os.environ["MWP_UPLOAD_CATALOG"]
    host = urllib.parse.urlsplit(endpoint).hostname or "upload"
    return {"on": on, "endpoint": endpoint if on else "", "address": endpoint, "catalog_url": catalog,
            "keychain_service": keychain.UPLOAD_SERVICE, "keychain_account": host}


def configured():
    """(True, None) when uploading is on with an address and a token, else (False, what's missing)."""
    s = settings()
    if not s["on"]:
        return False, "uploading is off (dashboard Settings > Publishing)"
    if not s["endpoint"]:
        return False, "no upload address set (dashboard Settings)"
    if not s["catalog_url"]:
        return False, "no site catalog address set (dashboard Settings)"
    if not _token(s):
        return False, f"no upload token for {s['keychain_account']} (dashboard Settings: make one or add your own)"
    return True, None


def has_token():
    """Whether a token is set for the current upload address, without reading it."""
    if os.environ.get("MWP_UPLOAD_TOKEN"):
        return True
    s = settings()
    return bool(s["address"]) and keychain.has(s["keychain_service"], s["keychain_account"])


def _token(s):
    if os.environ.get("MWP_UPLOAD_TOKEN"):
        return os.environ["MWP_UPLOAD_TOKEN"]
    return keychain.get(s["keychain_service"], s["keychain_account"])


def _keep_fingerprint(token):
    digest = hashlib.sha256(token.encode()).hexdigest()
    config.save_settings({"upload_token_sha256": digest, "upload_token_set_at": time.strftime("%Y-%m-%dT%H:%M:%S")})
    return digest


def set_token(replace=False, log=print):
    """Make a new upload token, put it in the Keychain for the current upload address, and keep only its sha256 (the
    fingerprint to put on the site's Worker). The token never appears on screen, in a file or in a process list."""
    s = settings()
    if not s["address"]:
        raise UploadError("set the upload address first (dashboard Settings)")
    svc, acct = s["keychain_service"], s["keychain_account"]
    if _token(s) and not replace:
        raise UploadError(f"there's already an upload token for {acct}. To make a new one, use Replace in Settings "
                          "or `./mw upload set-token --replace`; the site then needs the new fingerprint")
    token = secrets.token_hex(32)
    try:
        keychain.put(svc, acct, token)
    except keychain.KeychainError as e:
        raise UploadError(str(e))
    return _keep_fingerprint(token)


def use_token(token):
    """Store a token you were given (by your site's owner, or one you made yourself) for the current upload address.
    Returns its fingerprint."""
    s = settings()
    if not s["address"]:
        raise UploadError("set the upload address first (dashboard Settings)")
    try:
        keychain.put(s["keychain_service"], s["keychain_account"], token)
    except keychain.KeychainError as e:
        raise UploadError(str(e))
    return _keep_fingerprint(token.strip())


def _request(s, method, path, body=None, headers=None, timeout=300):
    url = s["endpoint"].rstrip("/") + path
    h = {"authorization": f"Bearer {s.get('token') or _token(s)}", "user-agent": "model-wars-pipeline"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        raise UploadError(f"{method} {path} -> {e.code}: {e.read()[:300].decode('utf-8', 'replace')}")
    except urllib.error.URLError as e:
        raise UploadError(f"{method} {path}: the site is unreachable ({e.reason})")


def _public(url, timeout=60):
    """GET a public address (a build's play page, the live catalog). Returns (status, body, headers)."""
    req = urllib.request.Request(url, headers={"user-agent": "model-wars-pipeline", "cache-control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers
    except urllib.error.URLError as e:
        raise UploadError(f"GET {url}: unreachable ({e.reason})")


def _q(path):
    return "/".join(urllib.parse.quote(part, safe="") for part in path.split("/"))


def build_files(bundle, record):
    """The build's files, taken out of source.zip and checked against the hashes in run.json."""
    build = record.get("build") or {}
    wanted = {f["path"]: f for f in build.get("files") or []}
    z = zipfile.ZipFile(bundle / "source.zip")
    names = sorted(n for n in z.namelist() if not n.endswith("/"))
    if names != sorted(wanted):
        raise UploadError("source.zip doesn't hold exactly the build's files")
    out = []
    for name in names:
        parts = name.split("/")
        if name.startswith("/") or any(p in ("", ".", "..") or "\\" in p for p in parts):
            raise UploadError(f"the build has a file with an unsafe path: {name!r}")
        data = z.read(name)
        if _sha(data) != wanted[name]["sha256"]:
            raise UploadError(f"{name} in source.zip doesn't match its hash in run.json")
        out.append((name, data))
    return out


def sign_ins_in(bundle, record, files, build):
    """A last look for a frontier sign-in in everything about to be sent. Returns what was found, by file name."""
    from . import frontier
    blobs = {f["path"]: (bundle / f["path"]).read_bytes() for f in files}
    blobs.update({"build: " + name: data for name, data in build})
    blobs["run.json"] = (bundle / "run.json").read_bytes()
    return frontier.find_secrets(blobs, shapes=bool((record.get("engine") or {}).get("hosted")))


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _same(local, remote, path="record"):
    """Every field sent must come back unchanged (the site may add fields of its own)."""
    if isinstance(local, dict):
        if not isinstance(remote, dict):
            return [f"{path} isn't an object on the site"]
        out = []
        for k, v in local.items():
            if k not in remote:
                out.append(f"{path}.{k} is missing on the site")
            else:
                out += _same(v, remote[k], f"{path}.{k}")
        return out
    if isinstance(local, list):
        if not isinstance(remote, list) or len(local) != len(remote):
            return [f"{path} differs on the site"]
        return [p for i, (a, b) in enumerate(zip(local, remote)) for p in _same(a, b, f"{path}[{i}]")]
    return [] if local == remote else [f"{path} differs on the site"]


def _local_trial(bundle, record):
    """Keep trials private even if a bundle was copied to the outbox or selected by hand."""
    job, wrapper = record.get("job"), record.get("wrapper")
    return (record.get("intelligence_wrapper") or (isinstance(job, dict) and job.get("intelligence_wrapper"))
            or (isinstance(wrapper, dict) and wrapper.get("local_only"))
            or config.WRAPPED_RUNS.resolve() in bundle.resolve().parents)


def publish(bundle, delete_after=True, log=print):
    """Upload one bundle, read it back, list it if it's a site round's prompt, and delete the local copy once
    everything matches. Returns the ledger entry."""
    record = json.loads((bundle / "run.json").read_text())
    if _local_trial(bundle, record):
        raise UploadError("Intelligence wrapper trials stay on this Mac and cannot be uploaded")
    ok, why = configured()
    if not ok:
        raise UploadError(why)
    s = settings()
    s["token"] = _token(s)
    run_id = record["run_id"]
    base = "/" + urllib.parse.quote(run_id, safe="")
    if not (record.get("validation") or {}).get("passed"):
        raise UploadError(f"{run_id} didn't pass its checks before delete, so it isn't uploaded")
    if record.get("status") != "complete":
        raise UploadError(f"{run_id} is {record.get('status')}, not complete; only complete runs are sent")

    # 1. Check everything here first, then send the bundle, the build and then the record.
    files = [f for f in record.get("bundle_files") or []]
    for f in files:
        if "/" in f["path"] or _sha((bundle / f["path"]).read_bytes()) != f["sha256"]:
            raise UploadError(f"{f['path']} no longer matches its hash in run.json")
    build = build_files(bundle, record)
    leaks = sign_ins_in(bundle, record, files, build)
    if leaks:
        # The run's own check (run.scan_for_sign_ins) should have caught this: never send it, and move it out of the
        # outbox so it isn't tried again.
        dest = config.DATA / "not-sent" / run_id
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(bundle), str(dest))
        raise UploadError(f"{run_id} holds a sign-in token ({', '.join(sorted({l['file'] for l in leaks}))}); "
                          f"nothing was sent, and it was moved to {dest}")
    for f in files:
        data = (bundle / f["path"]).read_bytes()
        ext = os.path.splitext(f["path"])[1]
        _, body = _request(s, "PUT", f"{base}/files/{_q(f['path'])}", data,
                           {"content-type": CONTENT_TYPES.get(ext, "application/octet-stream"),
                            "x-content-sha256": f["sha256"]})
        got = json.loads(body or b"{}").get("sha256")
        if got != f["sha256"]:
            raise UploadError(f"the site stored {f['path']} with a different hash ({got})")
    for name, data in build:
        _, body = _request(s, "PUT", f"{base}/build/{_q(name)}", data, {"x-content-sha256": _sha(data)})
        if json.loads(body or b"{}").get("sha256") != _sha(data):
            raise UploadError(f"the site stored the build's {name} with a different hash")
    raw = (bundle / "run.json").read_bytes()
    _, body = _request(s, "PUT", base, raw, {"content-type": "application/json", "x-content-sha256": _sha(raw)})
    receipt = json.loads(body or b"{}")
    log(f"uploaded {run_id} ({len(files) + 1} files, {len(build)} build files); reading it back …")

    # 2. Read it all back.
    problems = []
    _, body = _request(s, "GET", base)
    problems += _same(record, json.loads(body))
    for f in files:
        _, data = _request(s, "GET", f"{base}/files/{_q(f['path'])}")
        if _sha(data) != f["sha256"]:
            problems.append(f"{f['path']} downloaded from the site doesn't match its hash")
    for name, data in build:
        _, got = _request(s, "GET", f"{base}/build/{_q(name)}")
        if _sha(got) != _sha(data):
            problems.append(f"the build's {name} downloaded from the site doesn't match its hash")
    named = (record.get("build") or {}).get("entry_file")
    entry_file = named or package.entry_page([n for n, _ in build]) or "index.html"
    # The site's preview_url already ends in the page the record names; a page found here is added to it.
    play = receipt.get("preview_url") or receipt.get("play_url")
    if play and not named and entry_file.lower() != "index.html":
        play = (receipt.get("play_url") or play).rstrip("/") + "/" + _q(entry_file)
    entry_data = dict(build).get(entry_file)
    if not play:
        problems.append("the site didn't say where the build can be played")
    else:
        status, data, _ = _public(play)
        if status != 200 or (entry_data is not None and _sha(data) != _sha(entry_data)):
            problems.append(f"the build doesn't load from {play} (HTTP {status})")
    if problems:
        raise UploadError("read-back check failed: " + "; ".join(problems[:5]))

    # 3. The result card, last, so nothing is listed before it's all safely stored.
    status, data, _ = _public(s["catalog_url"])
    if status != 200:
        raise UploadError(f"couldn't read the site's catalog (HTTP {status})")
    round_, not_listed = listing.find_round(record, json.loads(data))
    listed = None
    zip_path = bundle / "source.zip"
    title = listing.build_title(zip_path.read_bytes(), entry_file) if zip_path.exists() else None
    shot = None
    if round_:
        result = listing.card(record, round_, title, play)
        shot = send_screenshot(s, run_id, checks.address(play, round_["id"]), [n for n, _ in build], log)
        if shot.get("url"):
            result["thumbnail"] = shot["url"]
        checked = run_checks(run_id, round_["id"], play, log)
        if checked.get("ok"):
            result["checks"] = checks.card(checked)
        _request(s, "PUT", f"{base}/listing", json.dumps({"round": round_["id"], "result": result}).encode(),
                 {"content-type": "application/json"})
        status, data, headers = _public(s["catalog_url"])
        live = json.loads(data) if status == 200 else {}
        r = next((r for r in live.get("rounds") or [] if r.get("id") == round_["id"]), {})
        shown = next((x for x in r.get("results") or [] if x.get("id") == result["id"]), None)
        if shown is None:
            raise UploadError(f"the card was accepted but the live catalog doesn't show it "
                              f"({headers.get('x-model-wars-runs') if headers else 'no catalog'})")
        diff = _same(result, shown, "card")
        if diff:
            raise UploadError("the live catalog shows the card differently: " + "; ".join(diff[:5]))
        listed = {"round": round_["id"], "result_id": result["id"], "title": result["title"],
                  "catalog_verified": True}
        log(f"listed {run_id} under the round {round_['id']} as “{result['title']}”")
        first = (record.get("follow_up") or {}).get("of_run")
        if first:
            # A follow-up's card shows both parts, so the first run's card comes down (its files stay stored).
            try:
                unlist(first)
                listed["replaces"] = {"run_id": first, "unlisted": True}
                log(f"took {first}'s card down: this follow-up's card shows both parts")
            except UploadError as e:
                listed["replaces"] = {"run_id": first, "unlisted": False, "error": str(e)}
                log(f"couldn't take {first}'s card down ({e}); both cards show until it's taken down")
            # A redone follow-up: the earlier follow-ups' cards come down too.
            for earlier in (record.get("follow_up") or {}).get("replaces_follow_ups") or []:
                try:
                    unlist(earlier)
                    listed.setdefault("replaces_follow_ups", []).append({"run_id": earlier, "unlisted": True})
                    log(f"took {earlier}'s card down: this redone follow-up replaces it")
                except UploadError as e:
                    listed.setdefault("replaces_follow_ups", []).append({"run_id": earlier, "unlisted": False,
                                                                         "error": str(e)})
                    log(f"couldn't take {earlier}'s card down ({e})")
    else:
        log(f"stored {run_id} but not listed: {not_listed}")

    entry = {"event": "uploaded", "run_id": run_id, "endpoint": s["endpoint"], "receipt": receipt,
             "files_verified": len(files) + 1, "build_files_verified": len(build), "play_url": play,
             "listed": listed, "not_listed_because": None if listed else not_listed, "title": title,
             "screenshot": shot, "checks": checked if round_ else None,
             "run_json_sha256": _sha(raw), "verified_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if delete_after:
        review_copy = config.DATA / "previews" / bundle.name
        shutil.rmtree(bundle)
        shutil.rmtree(review_copy, ignore_errors=True)
        entry["local_copy_deleted"] = not bundle.exists() and not review_copy.exists()
    with open(config.LEDGER, "a") as f:
        f.write(json.dumps(entry) + "\n")
    return entry


def run_checks(run_id, round_id, play, log=print):
    """The round's checks (mwp/checks.py), run against the build's play address. Never fatal: without them the card
    is listed anyway, with the reason kept in the ledger."""
    if not checks.has(round_id):
        return {"ok": False, "why": "the round has no checks"}
    got = checks.run(play, round_id)
    if got.get("ok"):
        log(f"{run_id}: checks: {got['passed']} of {got['total']} passed"
            + "".join(f"; failed: {i['name']} (expected {i['expected']}, got {i['got']})" for i in got["items"] if not i["pass"])[:600])
    else:
        log(f"{run_id}: the checks couldn't run ({got.get('why')}); listed without them")
    return got


def send_screenshot(s, run_id, play, build_names, log=print):
    """Take the build's screenshot from its play address, store it beside the build and read it back. Never fatal:
    without a picture the card is listed anyway, with the reason kept, and `mw upload screenshots` tries again."""
    if screenshot.NAME in build_names:
        log(f"{run_id}: the build has its own {screenshot.NAME}, so no screenshot was added")
        return {"ok": False, "why": f"the build has its own {screenshot.NAME}"}
    root = screenshot.run_root(play, run_id)
    data, info = screenshot.take(play)
    if data is None:
        log(f"{run_id}: no screenshot ({info.get('why')}); listed without one")
        return {"ok": False, "why": info.get("why")}
    if info.get("flat"):
        log(f"{run_id}: the screenshot was one flat colour even after pressing a key; listed without one")
        return {"ok": False, "why": "the page was one flat colour even after pressing a key"}
    base = "/" + urllib.parse.quote(run_id, safe="")
    sha = _sha(data)
    _, body = _request(s, "PUT", f"{base}/build/{_q(screenshot.NAME)}", data,
                       {"content-type": "image/jpeg", "x-content-sha256": sha})
    if json.loads(body or b"{}").get("sha256") != sha:
        return {"ok": False, "why": "the site stored the screenshot with a different hash"}
    url = root + screenshot.NAME
    status, got, _ = _public(url)
    if status != 200 or _sha(got) != sha:
        return {"ok": False, "why": f"the screenshot doesn't load from {url} (HTTP {status})"}
    log(f"{run_id}: screenshot stored ({len(data) // 1024} KB{', after pressing a key' if info.get('pressed') else ''})")
    return {"ok": True, "url": url, "sha256": sha, "bytes": len(data), "pressed_a_key": bool(info.get("pressed")),
            "still_flat": bool(info.get("flat"))}


def add_screenshots(log=print, run_ids=None):
    """Give every listed card that has no picture its screenshot (or only the runs named). The card is sent again
    with the picture added and nothing else changed, then read back from the live catalog."""
    ok, why = configured()
    if not ok:
        raise UploadError(why)
    s = settings()
    s["token"] = _token(s)
    done = []
    # Oldest first: sending a card again moves it to the end of its round, so this keeps the cards in run order.
    for r in sorted(stored(), key=lambda r: (r.get("published_at") or "", r["run_id"])):
        run_id = r["run_id"]
        if run_ids and run_id not in run_ids:
            continue
        if not r.get("published_at") or r.get("unpublished_at"):
            continue
        base = "/" + urllib.parse.quote(run_id, safe="")
        _, body = _request(s, "GET", f"{base}/listing")
        row = json.loads(body or b"{}")
        result = row.get("result") or {}
        if result.get("thumbnail"):
            continue
        shot = send_screenshot(s, run_id, result["url"], [], log)
        if not shot.get("url"):
            done.append({"run_id": run_id, "screenshot": shot})
            continue
        diff = _send_card(s, run_id, row["round"], dict(result, thumbnail=shot["url"]))
        line = {"event": "screenshot", "run_id": run_id, "url": shot["url"], "sha256": shot["sha256"],
                "card_verified": not diff, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        with open(config.LEDGER, "a") as f:
            f.write(json.dumps(line) + "\n")
        log(f"{run_id}: card now shows its screenshot" if line["card_verified"]
            else f"{run_id}: card sent, but the live catalog shows it differently: {'; '.join(diff[:3])}")
        done.append(line)
    return done


def _send_card(s, run_id, round_id, card):
    """Send a listed card again and read it back from the live catalog. Returns what differs there: nothing when it's right."""
    _request(s, "PUT", "/" + urllib.parse.quote(run_id, safe="") + "/listing",
             json.dumps({"round": round_id, "result": card}).encode(), {"content-type": "application/json"})
    status, data, _ = _public(s["catalog_url"])
    live = json.loads(data) if status == 200 else {}
    rnd = next((x for x in live.get("rounds") or [] if x.get("id") == round_id), {})
    shown = next((x for x in rnd.get("results") or [] if x.get("id") == card["id"]), None)
    return _same(card, shown, "card") if shown is not None else ["missing"]


def recheck(run_id, log=print):
    """Take a listed card's picture and run its round's checks again, and send the card with those changed and nothing else:
    for when the tool was wrong, not the build. What the card said before is kept in the ledger."""
    ok, why = configured()
    if not ok:
        raise UploadError(why)
    s = settings()
    s["token"] = _token(s)
    _, body = _request(s, "GET", "/" + urllib.parse.quote(run_id, safe="") + "/listing")
    row = json.loads(body or b"{}")
    card = dict(row.get("result") or {})
    if not card.get("url"):
        raise UploadError(f"{run_id} isn't on a card")
    before = card.get("checks")
    shot = send_screenshot(s, run_id, checks.address(card["url"], row["round"]), [], log)
    if shot.get("url"):
        card["thumbnail"] = shot["url"]
    got = run_checks(run_id, row["round"], card["url"], log)
    if got.get("ok"):
        card["checks"] = checks.card(got)
    diff = _send_card(s, run_id, row["round"], card)
    line = {"event": "recheck", "run_id": run_id, "screenshot": shot, "checks": card.get("checks"), "checks_before": before,
            "card_verified": not diff, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    with open(config.LEDGER, "a") as f:
        f.write(json.dumps(line) + "\n")
    log(f"{run_id}: card sent again" + (f", but the live catalog shows it differently: {'; '.join(diff[:3])}" if diff else " and read back"))
    return line


def unlist(run_id):
    """Take a run's card off the site (its files stay stored)."""
    ok, why = configured()
    if not ok:
        raise UploadError(why)
    _, body = _request(settings(), "DELETE", "/" + urllib.parse.quote(run_id, safe="") + "/listing")
    return json.loads(body or b"{}")


def stored():
    """The runs the site holds, newest first."""
    ok, why = configured()
    if not ok:
        raise UploadError(why)
    _, body = _request(settings(), "GET", "")
    return json.loads(body or b"{}").get("runs") or []


def pending():
    """Checked, complete bundles in the outbox that haven't been uploaded yet, oldest first."""
    out = []
    for d in sorted(p for p in config.OUTBOX.iterdir() if p.is_dir()) if config.OUTBOX.exists() else []:
        try:
            r = json.loads((d / "run.json").read_text())
            if not _local_trial(d, r) and r.get("validation", {}).get("passed") and r.get("status") == "complete":
                out.append(d)
        except (FileNotFoundError, ValueError):
            pass
    return out


def publish_pending(log=print):
    """Upload everything waiting in the outbox. Returns (uploaded run ids, {run id: error})."""
    done, failed = [], {}
    ok, why = configured()
    if not ok:
        return done, {d.name: why for d in pending()}
    for d in pending():
        try:
            publish(d, log=log)
            done.append(d.name)
        except Exception as e:
            failed[d.name] = str(e)
    return done, failed
