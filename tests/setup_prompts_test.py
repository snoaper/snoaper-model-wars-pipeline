"""Checks the Setup prompts in Settings (mwp/setup_prompts.py, docs/setup-prompts/): each one is whole, says nothing
secret, and names only files and commands that exist.  Run: python3 tests/setup_prompts_test.py"""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from mwp import setup_prompts  # noqa: E402

passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name)
    else:
        failed += 1
        print("FAIL " + name + (f": {detail}" if detail else ""))


# Made-up settings, with a fingerprint and an account id that must never appear in a prompt
FINGERPRINT = "f" * 64
ACCOUNT = "a1b2c3d4e5f60718293a4b5c6d7e8f90"
SETTINGS = {"publish": "site", "upload_on": True, "upload_endpoint": "https://example.com/api/model-wars/runs",
            "upload_catalog": "https://example.com/model-wars/catalog.json", "site_page": "https://example.com/mw/",
            "upload_token_sha256": FINGERPRINT, "cloudflare_account_id": ACCOUNT, "cloudflare_url": "",
            "prompts_from": "https://snoaper.uk/model-wars/catalog.json", "machine": "TEST-MAC"}
DASH = "http://127.0.0.1:8787"
help_all = subprocess.run([str(ROOT / "mw"), "--help"], capture_output=True, text=True).stdout

for mode in ("off", "cloudflare", "site"):
    text = setup_prompts.prompt(mode, DASH, settings=SETTINGS, has_token=True)
    check(f"{mode}: every blank is filled in", "{{" not in text and "}}" not in text, re.findall(r"\{\{\w*\}\}", text))
    check(f"{mode}: the notes for people reading the file are left out", "<!--" not in text)
    check(f"{mode}: it names this Mac's pipeline folder and the dashboard",
          f"`{ROOT}`" in text and f"{DASH}/api/settings" in text)
    check(f"{mode}: it says what's set now", "- Where results go: publish to my own website" in text
          and "- Upload address: https://example.com/api/model-wars/runs" in text
          and "- Upload token in the Keychain for that address: yes" in text)
    check(f"{mode}: no fingerprint or account id in it", FINGERPRINT not in text and ACCOUNT not in text)
    check(f"{mode}: the rules are in it", "Never print, copy, log or ask me for a token or password" in text)
    missing = []
    for p in set(re.findall(r"`((?:mwp|docs|site-worker|tests|prompts)/[^`<\s*]*|README\.md|isolation-block\.txt|"
                            r"\.gitignore)`", text)):
        if not p.endswith(".local.toml") and not (ROOT / p.rstrip("/")).exists():
            missing.append(p)
    check(f"{mode}: every file it names is in the repository", not missing, missing)
    bad = []
    for top, sub in set(re.findall(r"\./mw ([a-z][a-z-]*)(?: ([a-z][a-z-]*))?", text)):
        if not re.search(rf"\b{top}\b", help_all):
            bad.append(top)
        elif sub:
            h = subprocess.run([str(ROOT / "mw"), top, "--help"], capture_output=True, text=True).stdout
            if not re.search(rf"\b{sub}\b", h):
                bad.append(f"{top} {sub}")
    check(f"{mode}: every ./mw command it names exists", not bad, bad)

try:
    setup_prompts.prompt("nope", DASH, settings=SETTINGS, has_token=True)
    check("an unknown choice is refused", False)
except ValueError:
    check("an unknown choice is refused", True)
quiet = setup_prompts.now_set(dict(SETTINGS, upload_endpoint="", publish="off", upload_on=False), False)
check("with no upload address, it doesn't mention a token", "Keychain" not in quiet and "Uploading: off" in quiet)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
