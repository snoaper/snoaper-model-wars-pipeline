"""Tests the four Publishing steps (mwp/cloudflare.py) with stand-ins for Cloudflare's tool, Node and the Keychain.

    python3 tests/cloudflare_test.py
Nothing touches a Cloudflare account, the real Keychain or the real data folder.
"""
import json
import os
import stat
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="mwp-cloudflare-test-"))
BIN, STATE, KEYS = TMP / "bin", TMP / "state", TMP / "keychain"
for d in (BIN, STATE, KEYS):
    d.mkdir()
os.environ["MWP_DATA"] = str(TMP / "data")
os.environ["PATH"] = f"{BIN}:/usr/bin:/bin:/usr/sbin:/sbin"


def script(name, body):
    p = BIN / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)


script("node", "echo v22.11.0\n")
# Cloudflare's tool, pretended: state files say what the account has.
script("npx", f'''ST="{STATE}"
shift 2
echo "$*" >> "$ST/calls"
case "$1 $2" in
  "whoami --json") if [ -f "$ST/in" ]; then echo '{{"loggedIn":true,"accounts":[{{"id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","name":"Test"}}]}}'; else echo '{{"loggedIn":false}}'; exit 1; fi ;;
  "login "|"login") touch "$ST/in"; echo "Successfully logged in." ;;
  "r2 bucket") if [ -f "$ST/r2-off" ]; then echo "Please enable R2 through the Cloudflare Dashboard. [code: 10042]" >&2; exit 1; fi
               if [ -f "$ST/bucket" ]; then echo "already exists [code: 10004]" >&2; exit 1; fi; touch "$ST/bucket" ;;
  "d1 list") if [ -f "$ST/db" ]; then echo '[{{"uuid":"11111111-2222-3333-4444-555555555555","name":"model-wars-results"}}]'; else echo '[]'; fi ;;
  "d1 create") touch "$ST/db" ;;
  "d1 execute") echo ok ;;
  "deploy -c") cp "$3" "$ST/deployed.toml"; echo "Deployed"; echo "  https://model-wars-results.tester.workers.dev" ;;
  *) echo "unexpected $*" >&2; exit 2 ;;
esac
''')
# The Keychain, pretended: one file per item. `security -i` reads its command from stdin, as the real one does.
script("security", f'''K="{KEYS}"
echo "$@" >> "{TMP}/security-argv"
item() {{ s=""; a=""; while [ $# -gt 0 ]; do case "$1" in -s) s="$2"; shift;; -a) a="$2"; shift;; esac; shift; done; echo "$K/${{s}}__${{a}}"; }}
case "$1" in
  -i) read line; set -- $line; f=$(item "$@"); echo "$line" | sed -E 's/.* -w ([^ ]+).*/\\1/' > "$f"; exit 0;;
  find-generic-password) shift; f=$(item "$@"); [ -s "$f" ] || exit 44; case " $* " in *" -w "*) cat "$f";; *) echo item;; esac; exit 0;;
  delete-generic-password) shift; f=$(item "$@"); [ -f "$f" ] || exit 44; rm "$f"; exit 0;;
esac
exit 1
''')

sys.path.insert(0, str(ROOT))
from mwp import cloudflare, config, dashboard, upload  # noqa: E402  (after MWP_DATA and PATH are set)

cloudflare.SITE_CONFIG = TMP / "wrangler.standalone.local.toml"   # not the real site-worker folder
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


def raises(fn):
    try:
        fn(lambda m: None)
    except cloudflare.SetupError as e:
        return str(e)
    return None


config.ensure_dirs()
check("a new install keeps results on this Mac", config.settings()["publish"] == "off" and not upload.settings()["on"])
check("Node is found, with its version", cloudflare.node()["ok"] and cloudflare.node()["version"] == "v22.11.0")
st = cloudflare.status()
check("before signing in, step 1 is done and step 2 isn't", st["node"]["ok"] and not st["signin"]["ok"])
check("Set up needs a sign-in first", "Sign in" in (raises(cloudflare.set_up) or ""))

cloudflare.sign_in(lambda m: None)
st = cloudflare.status(fresh=True)
check("signing in finishes step 2 and picks the only account",
      st["signin"]["ok"] and st["signin"]["account_id"] == "a" * 32, st["signin"])

(STATE / "r2-off").touch()
why = raises(cloudflare.set_up)
check("R2 turned off gets a plain next step", why and "Turn on R2" in why and "Set up again" in why, why)
(STATE / "r2-off").unlink()

cloudflare.set_up(lambda m: None)
s = config.settings()
url = "https://model-wars-results.tester.workers.dev"
check("Set up saves the site's addresses",
      s["cloudflare_url"] == url and s["upload_endpoint"] == url + "/api/model-wars/runs"
      and s["upload_catalog"] == url + "/model-wars/catalog.json" and s["site_page"] == url + "/", s)
check("Set up leaves uploading off until the test", s["publish"] == "cloudflare" and s["upload_on"] is False)
tok_file = KEYS / "model-wars-pipeline-upload__model-wars-results.tester.workers.dev"
token = tok_file.read_text().strip() if tok_file.exists() else ""
check("the upload token is in the Keychain for the new address", len(token) == 64)
deployed = (STATE / "deployed.toml").read_text()
import hashlib  # noqa: E402
check("the Worker gets the token's fingerprint, never the token",
      hashlib.sha256(token.encode()).hexdigest() in deployed and token not in deployed)
check("the Worker is set up standalone, on the right storage",
      'STANDALONE = "1"' in deployed and 'main = "index.js"' in deployed and 'bucket_name = "model-wars-results"' in deployed
      and 'database_id = "11111111-2222-3333-4444-555555555555"' in deployed and 'account_id = "' + "a" * 32 + '"' in deployed)
ROOMS = ('[[durable_objects.bindings]]\nname = "ROOMS"\nclass_name = "Room"\n',
         '[[migrations]]\ntag = "rooms-1"\nnew_sqlite_classes = ["Room"]\n')
site = ROOT / "site-worker"
check("the Worker gets its rooms, by the names the code uses",
      all(b in deployed for b in ROOMS) and "export class Room " in (site / "room.js").read_text()
      and 'export { Room } from "./room.js";' in (site / "index.js").read_text()
      and "env.ROOMS" in (site / "worker.js").read_text())
template, guide = (site / "wrangler.toml").read_text(), (ROOT / "docs" / "UPLOAD.md").read_text()
check("...and so do the template for your own site, and the lines the docs say to add",
      all(b in template and b in guide for b in ROOMS))
check("the token never appears in any command's arguments",
      token not in (TMP / "security-argv").read_text() and token not in (STATE / "calls").read_text())
check("settings keep only the fingerprint", token not in config.SETTINGS_FILE.read_text())

cloudflare.set_up(lambda m: None)   # pressed again: everything that exists is reused
check("pressing Set up again keeps the same token", tok_file.read_text().strip() == token)
calls = (STATE / "calls").read_text().splitlines()
check("pressing Set up again doesn't make a second database", sum(c.startswith("d1 create") for c in calls) == 1)

# Step 4 against a stand-in for the new site.
answers = {}
cloudflare._get = lambda u, token=None, timeout=30: answers.get((u, bool(token)), (404, b""))
answers[(url + "/api/model-wars/runs", True)] = (401, b"")
why = raises(cloudflare.test_and_turn_on)
check("a site that refuses the token is reported", why and "doesn't accept" in why, why)
check("...and uploading stays off", not upload.settings()["on"])
answers.update({(url + "/api/model-wars/runs", True): (200, b'{"runs":[]}'),
                (url + "/model-wars/catalog.json", False): (200, b'{"rounds":[]}'), (url + "/", False): (200, b"<html>")})
cloudflare.test_and_turn_on(lambda m: None)
check("a working site turns uploading on", upload.settings()["on"] and upload.configured()[0], upload.configured())
check("step 4 shows as done", cloudflare.status()["live"]["ok"])

# Switching where results go, as the Settings panel does.
ok, out = dashboard.save_settings({"publish": "off"})
check("choosing 'keep on this Mac' turns uploading off", ok and not upload.settings()["on"])
ok, out = dashboard.save_settings({"publish": "cloudflare"})
check("choosing your Cloudflare again brings its addresses back",
      ok and config.settings()["upload_endpoint"] == url + "/api/model-wars/runs" and not config.settings()["upload_on"])
ok, out = dashboard.save_settings({"publish": "elsewhere"})
check("an unknown choice is refused", not ok)
check("an install set up before the choice existed counts as 'my own website'", (
    config.SETTINGS_FILE.write_text(json.dumps({"upload_on": True, "upload_endpoint": "https://example.com/api/model-wars/runs"})),
    config.settings()["publish"] == "site")[1])

check("the error for a missing workers.dev address is plain",
      "workers.dev address" in cloudflare._explain("You need to register a workers.dev subdomain before publishing"))

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
