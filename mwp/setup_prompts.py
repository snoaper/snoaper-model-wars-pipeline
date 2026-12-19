"""The Setup prompt beside each publishing choice in Settings: full instructions for a coding agent (Claude Code,
Codex or another) to set the pipeline up that way on this Mac.

The words are in docs/setup-prompts/, so anyone can read them on GitHub. This fills in this Mac's pipeline folder,
the dashboard's address and what's set now. Nothing secret goes in: no token, no fingerprint, no account id.
"""
import re

from . import config

DIR = config.PROJECT / "docs" / "setup-prompts"
FILES = {"off": "keep-on-this-mac.md", "cloudflare": "my-cloudflare.md", "site": "my-website.md"}
REPO = "https://github.com/snoaper/snoaper-model-wars-pipeline"
_COMMENT = re.compile(r"<!--.*?-->\s*", re.S)


def _read(name):
    return _COMMENT.sub("", (DIR / name).read_text(encoding="utf-8")).strip()


def now_set(s, has_token):
    """What's set now, in a few plain lines, without anything secret."""
    choice = {"off": "keep results on this Mac", "cloudflare": "publish to my own Cloudflare",
              "site": "publish to my own website"}.get(s.get("publish"), s.get("publish"))
    lines = [f"- Where results go: {choice}", f"- Uploading: {'on' if s.get('upload_on') else 'off'}"]
    for key, label in (("upload_endpoint", "Upload address"), ("upload_catalog", "Site catalog"),
                       ("site_page", "Results page"), ("cloudflare_url", "My Cloudflare results address")):
        if s.get(key):
            lines.append(f"- {label}: {s[key]}")
    if s.get("upload_endpoint"):
        lines.append(f"- Upload token in the Keychain for that address: {'yes' if has_token else 'no'}")
    lines.append(f"- Round prompts from: {s.get('prompts_from')}")
    lines.append(f"- This machine's name on result cards: {s.get('machine')}")
    return "\n".join(lines)


def prompt(mode, dashboard, settings=None, has_token=None):
    """The whole prompt for one choice: off, cloudflare or site."""
    if mode not in FILES:
        raise ValueError("choose off, cloudflare or site")
    if settings is None:
        settings = config.settings()
    if has_token is None:
        from . import upload
        has_token = upload.has_token()
    text = _read(FILES[mode]).replace("{{common}}", _read("common.md"))
    fill = {"folder": str(config.PROJECT), "dashboard": dashboard.rstrip("/"), "repo": REPO,
            "now": now_set(settings, has_token)}
    text = re.sub(r"\{\{(\w+)\}\}", lambda m: fill[m.group(1)], text)
    return text + "\n"
