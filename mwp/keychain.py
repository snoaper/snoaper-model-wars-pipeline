"""The pipeline's secrets, kept in the macOS Keychain and never in a file, a log or a process list.

There are two:
- the upload token, which lets the pipeline send results to your site (service "model-wars-pipeline-upload",
  account: the upload address's host name);
- a Hugging Face token, optional, for downloading models that need a Hugging Face account (service
  "model-wars-pipeline-huggingface", account "huggingface.co").

Values go in through `security -i`, which reads its command from stdin, so a token never appears in any process's
arguments. Only tokens made of letters, digits and . _ ~ + / = : - are accepted, so nothing in one can be read as
part of that command.
"""
import re
import subprocess

UPLOAD_SERVICE = "model-wars-pipeline-upload"
HF_SERVICE = "model-wars-pipeline-huggingface"
HF_ACCOUNT = "huggingface.co"
SAFE_TOKEN = re.compile(r"[A-Za-z0-9._~+/=:-]{16,512}")
SAFE_NAME = re.compile(r"[A-Za-z0-9._-]{1,200}")


class KeychainError(RuntimeError):
    pass


def _names(service, account):
    if not (SAFE_NAME.fullmatch(service or "") and SAFE_NAME.fullmatch(account or "")):
        raise KeychainError("unexpected Keychain item name")


def has(service, account):
    """True when the Keychain holds this item. Doesn't read the secret."""
    _names(service, account)
    p = subprocess.run(["security", "find-generic-password", "-s", service, "-a", account],
                       capture_output=True, text=True)
    return p.returncode == 0


def get(service, account):
    """The secret, or None. Only for the pipeline's own use: never print it or send it anywhere but its service."""
    _names(service, account)
    p = subprocess.run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                       capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else None


def put(service, account, secret):
    """Store (or replace) a secret. Raises KeychainError if it isn't a plain token or the Keychain refuses."""
    _names(service, account)
    secret = (secret or "").strip()
    if not SAFE_TOKEN.fullmatch(secret):
        raise KeychainError("that doesn't look like a token: use 16 to 512 letters, digits or . _ ~ + / = : -, "
                            "with no spaces")
    p = subprocess.run(["security", "-i"], input=f"add-generic-password -U -s {service} -a {account} -w {secret}\n",
                       capture_output=True, text=True)
    if p.returncode != 0 or get(service, account) != secret:
        raise KeychainError("couldn't store it in the Keychain: " + (p.stderr or p.stdout).strip()[:300])


def remove(service, account):
    """Delete a secret. True if there was one."""
    _names(service, account)
    p = subprocess.run(["security", "delete-generic-password", "-s", service, "-a", account],
                       capture_output=True, text=True)
    return p.returncode == 0


def hf_token():
    """The Hugging Face token, or None when none is set."""
    return get(HF_SERVICE, HF_ACCOUNT)
