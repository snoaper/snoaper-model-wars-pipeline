"""Small, read-only checks to give the same model evidence for its review.

Inspect the entry page and a bounded number of resource paths. Never run the build or copy its text into a
diagnostic. An empty list means these checks found no issues. It gives no guarantee that the build works.
"""
import os
import posixpath
import re
import stat
from contextlib import ExitStack
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

MAX_BYTES = 1024 * 1024
CHUNK = 16 * 1024
MAX_RESOURCES = 128
MAX_FINDINGS = 8
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _local_file(root, parts):
    """Walk relative to the open workspace without following symlinks, even in intermediate directories."""
    try:
        with ExitStack() as stack:
            for part in parts[:-1]:
                root = os.open(part, DIR_FLAGS, dir_fd=root)
                stack.callback(os.close, root)
            return stat.S_ISREG(os.stat(parts[-1], dir_fd=root, follow_symlinks=False).st_mode)
    except OSError:
        return False


class _LimitReached(Exception):
    pass


class _Page(HTMLParser):
    CDATA_CONTENT_ELEMENTS = ("script", "style", "textarea", "title", "noscript", "iframe")

    def __init__(self, root):
        super().__init__()
        self.root = root
        self.findings = []
        self.resources = 0
        self.open_tag = None
        self.base = False
        self.templates = 0

    def note(self, message):
        line = f"Line {self.getpos()[0]} {message}"
        if line not in self.findings:
            self.findings.append(line)
        if len(self.findings) >= MAX_FINDINGS:
            raise _LimitReached

    def handle_endtag(self, tag):
        if tag == "template" and self.templates:
            self.templates -= 1
        if tag == self.open_tag:
            self.open_tag = None

    def handle_starttag(self, tag, attrs):
        if tag == "template":
            self.templates += 1
        if self.templates:
            return
        if tag in ("script", "style"):
            self.open_tag = tag
        if tag not in ("script", "img", "link", "audio", "video", "source", "base"):
            return
        attrs = dict(attrs)
        if tag == "link" and "stylesheet" not in (attrs.get("rel") or "").lower().split():
            return
        ref = (attrs.get("href" if tag in ("link", "base") else "src") or "").strip()
        if not ref or ref.startswith("#") or ref.lower().startswith(("data:", "blob:")):
            return
        self.resources += 1
        if self.resources > MAX_RESOURCES:
            raise _LimitReached
        if tag == "base":
            if ref not in (".", "./"):
                self.base = True
                self.note("sets a base URL, so later relative paths were not checked.")
            return
        if len(ref) > 4096:
            self.note(f"has a <{tag}> URL too long to check.")
            return
        try:
            url = urlsplit(ref.replace("\\", "/"))
            path = unquote(url.path, errors="strict")
        except ValueError:
            self.note(f"has a <{tag}> URL that could not be parsed.")
            return
        if url.scheme == "file":
            self.note(f"uses a file URL in <{tag}> instead of a relative path.")
        elif url.scheme in ("http", "https", "ftp") or url.netloc:
            self.note(f"references a network resource in <{tag}>.")
        elif not url.scheme and path and not self.base:
            parts = posixpath.normpath(path).split("/")
            if path.startswith("/") or parts[0] == "..":
                self.note(f"uses a path outside the build in <{tag}>.")
            elif len(parts) > 32 or "\0" in path:
                self.note(f"has a <{tag}> path that could not be checked.")
            elif not _local_file(self.root, parts):
                self.note(f"has no matching local file for <{tag}>.")


def inspect_build(workspace: Path) -> list[str]:
    """Give the reviewer short observations about the page the prompt asks for."""
    try:
        root = os.open(workspace, DIR_FLAGS)
    except OSError:
        return ["The workspace could not be inspected."]
    try:
        if not _local_file(root, ["index.html"]):
            return ["A regular index.html file is missing at the top of the workspace."]
        fd = os.open("index.html", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return ["The entry page is not a regular file."]
            data = f.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            return ["index.html exceeds the 1 MiB inspection limit. Its contents were not checked."]
        text = data.decode("utf-8-sig")
        if not text.strip():
            return ["index.html is empty."]
        # A long embedded image can dominate a tag. Its payload is irrelevant to resource paths and line numbers.
        text = re.sub(r"(data:[a-z0-9+./-]{0,100};base64,)[a-z0-9+/=]{4096,}", r"\1", text, flags=re.I)
        page = _Page(root)
        try:
            # Feed in small pieces. A single malformed tag with thousands of attributes can otherwise use
            # much more parser memory than the whole page. Inline scripts and styles can span many chunks.
            for start in range(0, len(text), CHUNK):
                page.feed(text[start:start + CHUNK])
                if not page.open_tag and len(page.rawdata) > CHUNK:
                    raise _LimitReached
            if page.open_tag:
                page.findings.append(f"index.html ends without a closing </{page.open_tag}> tag.")
        except _LimitReached:
            page.findings.append("The static check reached its limit before the end of index.html.")
        return page.findings
    except (OSError, ValueError, AssertionError, RecursionError, NotImplementedError):
        return ["The static check could not read or parse index.html."]
    finally:
        os.close(root)
