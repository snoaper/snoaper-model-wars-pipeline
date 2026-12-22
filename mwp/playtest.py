"""The play-testing browser: a headless browser inside the run's sandbox, so a model can play, photograph and film its
own build, alone or as several players at once (asked for 22 December 2026).

The sandbox gives a run no GPU and no window server, and Chrome's headless shell needs neither: it draws WebGL on the CPU
(SwiftShader). playwright-core drives it from Node. install() puts pinned copies of all three in data/engines/playtest;
a run that gets the browser (sandbox.py, browser=True) may read those and nothing else new. What the model uses, the
`playtest` command and require("playtest"), is mwp/playtest_kit, which stage() copies into the run.
"""
import base64
import fcntl
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

from . import config

# MWP_PLAYTEST_ROOT: a copy installed somewhere else (the tests use it).
ROOT = Path(os.path.realpath(os.environ.get("MWP_PLAYTEST_ROOT") or config.DATA / "engines" / "playtest"))
KIT = Path(__file__).resolve().parent / "playtest_kit"
ROOMS_CORE = config.PROJECT / "site-worker" / "rooms-core.js"   # the rules of a room: the same file the live site runs

NODE_VERSION = "26.15.1"
# From nodejs.org's own list, https://nodejs.org/dist/v26.15.1/SHASUMS256.txt, read on 22 December 2026.
NODE_SHA256 = {"arm64": "61736b6519adcc3142aba5a7cffe0763cd750f96b58a27ea4c95f109d9fe6515",
               "x64": "e03baed9ebdf74d98987bff133984d3546458ace517fe6669c6e995ff0c61a32"}
CORE_VERSION = "1.66.1"
# npm's published integrity for playwright-core 1.66.1 (Apache-2.0), a base64 SHA-512.
CORE_SHA512 = "lP5efAl+gYWinAxY57w9Nmrx84KG5xTxwNkMp+wygEFVXHLLjSIoVqRqW0DgJlLcTdr4qOKjyiyMb3tLHxJBAg=="

# What the sandbox allows it beyond reading and mapping app_roots(), and nothing else (found on 22 December 2026 from the
# kernel's own log of what it refused, then by leaving out one rule at a time):
# - its processes find each other through a Mach service named after the browser's process id: without that it aborts;
# - it reads the notification centre's shared memory as it starts: version 161 works without that too, but always asks;
# - frames pass between its processes as IOSurfaces: without them there's no WebGL and there are no pictures.
# None of these gives it a GPU or a window.
SANDBOX_RULES = r"""
;; the play-testing browser (playtest.py)
(allow mach-register mach-lookup (global-name-regex #"^org\.chromium\.Chromium\.MachPortRendezvousServer\.[0-9]+$"))
(allow ipc-posix-shm-read-data (ipc-posix-name "apple.shm.notification_center"))
(allow iokit-open-user-client (iokit-user-client-class "IOSurfaceRootUserClient"))
"""


class PlaytestError(RuntimeError):
    pass


# ---------- what's installed ----------

def _arch():
    return "arm64" if platform.machine() == "arm64" else "x64"


def _node_dir():
    return ROOT / f"node-v{NODE_VERSION}-darwin-{_arch()}"


def _core_dir():
    return ROOT / f"playwright-core-{CORE_VERSION}" / "node_modules" / "playwright-core"


def _browser_named():
    """(revision, version) of the headless shell the installed playwright-core names, or None."""
    try:
        browsers = json.loads((_core_dir() / "browsers.json").read_text())["browsers"]
        b = next(b for b in browsers if b["name"] == "chromium-headless-shell")
        return str(b["revision"]), b["browserVersion"]
    except (OSError, ValueError, KeyError, StopIteration):
        return None


def _browser_in(folder):
    """The headless shell's program in one of Playwright's browser folders, or None if it isn't all there."""
    if not (folder / "INSTALLATION_COMPLETE").is_file():
        return None
    return next((p for p in folder.glob("chrome-headless-shell-mac-*/chrome-headless-shell") if p.is_file()), None)


def _browser_dir():
    named = _browser_named()
    return ROOT / "browsers" / f"chromium_headless_shell-{named[0]}" if named else None


def node():
    p = _node_dir() / "bin" / "node"
    return p if p.is_file() else None


def core():
    p = _core_dir()
    return p if (p / "package.json").is_file() else None


def browser():
    d = _browser_dir()
    return _browser_in(d) if d else None


def versions():
    named = _browser_named()
    return {"node": NODE_VERSION if node() else None, "playwright_core": CORE_VERSION if core() else None,
            "browser": named[1] if named and browser() else None}


def ready():
    """(True, None), or (False, why) when a run can't have the browser."""
    missing = [name for name, there in (("Node", node()), ("playwright-core", core()), ("the browser", browser()))
               if not there]
    if missing:
        return False, (f"the play-testing browser isn't installed ({', '.join(missing)} missing from {ROOT}); "
                       "run: ./mw playtest install")
    if not ROOMS_CORE.is_file():
        return False, f"the rules of a room are missing: {ROOMS_CORE}"
    return True, None


def app_roots():
    """The folders the sandbox must let the run read and map: Node's program, playwright-core and the browser."""
    if not (node() and core() and browser()):
        return []
    return [Path(os.path.realpath(p)) for p in (_node_dir() / "bin", _core_dir().parent, _browser_dir())]


# ---------- installing ----------

def _download(url, dest, algorithm, digest):
    """Fetch url into dest, and refuse it unless its hash is the pinned one."""
    h = hashlib.new(algorithm)
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, "wb") as f:
        for chunk in iter(lambda: r.read(1 << 20), b""):
            h.update(chunk)
            f.write(chunk)
    if h.digest() != digest:
        raise PlaytestError(f"{url} isn't the file that was pinned: its {algorithm} is {h.hexdigest()}")


def _unpack(archive, dest, wanted):
    """Write the archive's plain files into dest. wanted(name) gives a file's place under dest, or None to leave it."""
    with tarfile.open(archive) as t:
        for m in t:
            to = wanted(m.name) if m.isfile() else None
            if not to:
                continue
            if to.startswith("/") or ".." in to.split("/"):
                raise PlaytestError(f"{archive.name} holds a file outside its own folder: {m.name}")
            path = dest / to
            path.parent.mkdir(parents=True, exist_ok=True)
            with t.extractfile(m) as src, open(path, "wb") as out:
                shutil.copyfileobj(src, out)
            path.chmod(0o755 if m.mode & 0o100 else 0o644)


def _put_in_place(new, final):
    """Move a finished folder to its place in one step. What was there (a broken copy) goes first."""
    final.parent.mkdir(parents=True, exist_ok=True)
    if final.exists():
        old = Path(tempfile.mkdtemp(prefix=".old-", dir=ROOT))
        os.replace(final, old / final.name)
        shutil.rmtree(old, ignore_errors=True)
    os.replace(new, final)


def _install_node(tmp):
    name = _node_dir().name
    tgz = tmp / f"{name}.tar.gz"
    _download(f"https://nodejs.org/dist/v{NODE_VERSION}/{tgz.name}", tgz, "sha256", bytes.fromhex(NODE_SHA256[_arch()]))
    new = tmp / name
    keep = {f"{name}/bin/node": "bin/node", f"{name}/LICENSE": "LICENSE"}   # npm and the headers aren't needed
    _unpack(tgz, new, keep.get)
    got = subprocess.run([str(new / "bin" / "node"), "--version"], capture_output=True, text=True, timeout=60).stdout.strip()
    if got != f"v{NODE_VERSION}":
        raise PlaytestError(f"the downloaded Node says it's {got or 'nothing'}, not v{NODE_VERSION}")
    _put_in_place(new, _node_dir())


def _install_core(tmp):
    tgz = tmp / "playwright-core.tgz"
    _download(f"https://registry.npmjs.org/playwright-core/-/playwright-core-{CORE_VERSION}.tgz", tgz, "sha512",
              base64.b64decode(CORE_SHA512))
    new = tmp / "core"
    _unpack(tgz, new / "node_modules" / "playwright-core",
            lambda n: n[len("package/"):] if n.startswith("package/") else None)
    _put_in_place(new, _core_dir().parent.parent)


def _install_browser(tmp):
    """playwright-core's own installer fetches the headless shell it names, into a temporary folder. It also fetches
    ffmpeg, for its video recordings, which nothing here uses: only the browser's folder is kept."""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp), "TMPDIR": str(tmp), "PLAYWRIGHT_BROWSERS_PATH": str(tmp / "browsers")}
    env.update({k: v for k, v in os.environ.items() if k.lower() in ("https_proxy", "http_proxy", "no_proxy")})
    p = subprocess.run([str(node()), str(core() / "cli.js"), "install", "--no-progress", "chromium-headless-shell"],
                       env=env, cwd=str(tmp), capture_output=True, text=True, timeout=1800)
    new = tmp / "browsers" / _browser_dir().name
    exe = _browser_in(new)
    if p.returncode != 0 or not exe:
        raise PlaytestError("playwright-core couldn't install the browser: " + (p.stderr or p.stdout).strip()[-600:])
    got = subprocess.run([str(exe), "--version"], capture_output=True, text=True, timeout=60).stdout
    if _browser_named()[1] not in got:
        raise PlaytestError(f"the downloaded browser says it's {got.strip() or 'nothing'}, not {_browser_named()[1]}")
    _put_in_place(new, _browser_dir())


def install(log=print):
    """Install what's missing: Node, playwright-core and the browser. Each is unpacked in a temporary folder and moved
    into place in one step, so a half-finished install never counts, and running it again carries on. Returns
    versions(); raises PlaytestError when something can't be installed."""
    ROOT.mkdir(parents=True, exist_ok=True)
    with open(ROOT / ".lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PlaytestError("another install is going on; try again when it's done")
        for left in [*ROOT.glob(".new-*"), *ROOT.glob(".old-*")]:   # from one that was cut off: nobody else has the lock
            shutil.rmtree(left, ignore_errors=True)
        _install_missing(log)
    return versions()


def _install_missing(log):
    for name, there, get in (
            (f"Node {NODE_VERSION}", node, _install_node),
            (f"playwright-core {CORE_VERSION}", core, _install_core),
            ("Chrome's headless shell", browser, _install_browser)):
        if there():
            log(f"{name}: already installed")
            continue
        log(f"{name}: downloading …")
        tmp = Path(tempfile.mkdtemp(prefix=".new-", dir=ROOT))
        try:
            get(tmp)
        except PlaytestError:
            raise
        except Exception as e:   # the network, the disk, or a broken archive
            raise PlaytestError(f"{name} couldn't be installed: {type(e).__name__}: {e}") from e
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        log(f"{name}: installed")


# ---------- in a run ----------

def tools_path(run_dir):
    """The run's tools folder once the kit is staged in it, else None."""
    tools = Path(os.path.realpath(run_dir)) / "tools"
    return tools / "bin" if (tools / "playtest").is_dir() else None


def _node_path(run_dir):
    """Where Node looks for modules: the run's tools folder (playtest), then playwright-core's."""
    return f"{Path(os.path.realpath(run_dir)) / 'tools'}:{_core_dir().parent}"


def stage(run_dir, ports=None):
    """Put the kit in the run, at <run>/tools/playtest, and its commands, `playtest` and `node`, in <run>/tools/bin
    beside Blender's. ports: the localhost ports this run may use. Returns the commands' folder (for PATH)."""
    ok, why = ready()
    if not ok:
        raise PlaytestError(why)
    run_dir = Path(os.path.realpath(run_dir))
    kit, commands = run_dir / "tools" / "playtest", run_dir / "tools" / "bin"
    shutil.rmtree(kit, ignore_errors=True)
    shutil.copytree(KIT, kit, ignore=shutil.ignore_patterns(".*"))
    shutil.copyfile(ROOMS_CORE, kit / "rooms-core.mjs")
    (kit / "settings.json").write_text(json.dumps({"run": str(run_dir), "ports": list(ports or config.DEV_PORTS),
                                                   "core": str(core()), "browser": str(browser())}, indent=1) + "\n")
    commands.mkdir(parents=True, exist_ok=True)
    start = f"exec {shlex.quote(str(node()))}"
    for name, what, line in (
            ("node", f"Node {NODE_VERSION} for this run", f'{start} "$@"'),
            ("playtest", "The play-testing browser for this run (playtest help)",
             f'{start} {shlex.quote(str(kit / "cli.js"))} "$@"')):
        cmd = commands / name
        cmd.write_text(f"#!/bin/zsh -f\n# {what}. require(\"playtest\") and require(\"playwright-core\") work in any script.\n"
                       f"export NODE_PATH=\"${{NODE_PATH:-{_node_path(run_dir)}}}\"\n{line}\n")
        cmd.chmod(0o755)
    return commands


def env(run_dir, ports=None):
    """What the run's environment needs: where Node finds the kit and playwright-core, and the localhost ports the run may
    use (those it was staged with, unless ports says otherwise)."""
    if not ports:
        try:
            staged = Path(os.path.realpath(run_dir)) / "tools" / "playtest" / "settings.json"
            ports = json.loads(staged.read_text())["ports"]
        except (OSError, ValueError, KeyError):
            ports = config.DEV_PORTS
    return {"NODE_PATH": _node_path(run_dir), "PLAYTEST_PORTS": ",".join(str(p) for p in ports)}


def note(players_file=None):
    """The paragraph a run with the browser is told, word for word the same for every model. players_file: the starter file
    that connects players (rooms.js), when the round has one."""
    rooms = (f" The test server has rooms for `{players_file}`, so players opened together meet in one."
             if players_file else "")
    return ("There is a browser here to play your build in while you work. `playtest look` opens index.html and gives you a "
            "picture, every error and failed request, and how much each frame draws; "
            "`playtest look --players 2 --keys \"KeyW 2s, Space\" --film 4` opens it for two players, plays those keys and "
            f"films it.{rooms} For tests of your own, `require(\"playtest\").open()` gives a Node script the same browser, "
            "with a Playwright page for each player. `playtest help` is the guide. Pictures go to $TMPDIR/shots: view them "
            "with your image tool, because the shell's `open` command can't show anything here. $TMPDIR is part of your run "
            "but isn't published with your build, so keep test scripts there too. The browser draws without a GPU, so a rich "
            "scene runs far slower in it than on a player's Mac: judge the looks, the controls and the faults here, and judge "
            "how heavy the build is by its drawing numbers, not its frame rate. At most two browsers can be open at once in "
            "this run; a third waits its turn. When you have finished, run `playtest stop` and stop any server you started "
            "yourself.")


def selftest(run_dir, ports=None, timeout_s=60):
    """Prove the kit works in this run, inside its sandbox and through a login shell, as the model will use it: a small
    page on the run's server, opened by two players in one room, must draw WebGL, get a key press, pass a message from one
    to the other and be photographed. Returns (passed, detail). Everything it starts has stopped when it returns."""
    from . import sandbox
    run_dir = Path(os.path.realpath(run_dir))
    sandbox.prepare_home(run_dir)
    t0 = time.time()
    p = subprocess.Popen(sandbox.wrap(run_dir, ["/bin/zsh", "-lc", "playtest selftest"]), cwd=str(run_dir / "workspace"),
                         env=dict(sandbox.sandbox_env(run_dir), **env(run_dir, ports)), stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    late = ""
    try:
        try:
            out, _ = p.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            late = f"it hadn't finished after {timeout_s:g} seconds"
            os.killpg(p.pid, signal.SIGKILL)
            out, _ = p.communicate()
    finally:
        stop(run_dir)
    lines = [line for line in out.splitlines() if line.strip()]
    passed = [line for line in lines if line.startswith("ok ")]
    if p.returncode == 0 and passed and not late:
        return True, f"{len(passed)} checks passed in {time.time() - t0:.1f} s"
    wrong = [line for line in lines if not line.startswith("ok ")]
    return False, "; ".join(([late] if late else []) + wrong[-6:]) or f"it ended with code {p.returncode} and said nothing"


def stop(run_dir):
    """Stop what play-testing left running in this run: its server, and any browser. They have sessions of their own, so
    they outlive the harness; call this when a run ends, before its folder goes. Returns how many were stopped."""
    run_dir = os.path.realpath(run_dir)
    ps = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    found = 0
    for line in ps.splitlines():
        pid, _, command = line.strip().partition(" ")
        if f"{run_dir}/tools/playtest/" in command or (f"={run_dir}/" in command and "playwright_chromiumdev_profile" in command):
            try:
                (os.killpg if os.getpgid(int(pid)) == int(pid) else os.kill)(int(pid), signal.SIGKILL)
                found += 1
            except (ProcessLookupError, PermissionError):
                pass
    return found
