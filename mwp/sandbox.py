"""The run's isolation boundary: a macOS Seatbelt profile applied with sandbox-exec.

Everything is denied unless allowed below. A run may read the operating system, the Codex CLI, Blender (when the
pipeline has installed it) and its own run folder; it may write only inside its run folder; and its only network access is the local proxy to the
engine (plus a few localhost ports for serving its own build). It cannot read the user's home folder, other
runs, the pipeline's own files, or reach the internet.
"""
import os
import signal
import subprocess
import time
import uuid
from pathlib import Path

from . import blender, config, playtest

SYSTEM_READ_ROOTS = [
    "/System",
    "/usr/bin", "/usr/sbin", "/usr/lib", "/usr/libexec", "/usr/share",
    "/bin", "/sbin",
    "/private/etc",
    "/Library/Apple",
    "/Library/Developer/CommandLineTools",   # python3, git, clang
    "/Library/Preferences/Logging",
    "/private/var/db/timezone",
    "/private/var/db/xcode_select_link",
]

MACH_SERVICES = [
    "com.apple.system.opendirectoryd.libinfo",
    "com.apple.system.DirectoryService.libinfo_v1",
    "com.apple.system.opendirectoryd.membership",
    "com.apple.system.logger",
    "com.apple.logd",
    "com.apple.logd.events",
    "com.apple.diagnosticd",
    "com.apple.trustd",
    "com.apple.trustd.agent",
    "com.apple.system.notification_center",
    "com.apple.bsd.dirhelper",
    "com.apple.secinitd",
    "com.apple.analyticsd",
    "com.apple.PowerManagement.control",
    "com.apple.SystemConfiguration.configd",
]


def _q(p):
    return '"' + str(p).replace("\\", "\\\\").replace('"', '\\"') + '"'


def profile(run_dir, harness=(), own_ports=False, browser=False):
    """harness: more programs the run may read and run, besides Codex (Claude Code, for a Claude run). Blender, when
    installed, is added too, with its run guard (read only). own_ports: another run may be going beside this one
    (slots.py), so this one's servers may use only its own ports: neither can take or answer on the other's. browser:
    the play-testing browser as well (playtest.py), with its folders and its three rules."""
    run_dir = os.path.realpath(run_dir)
    codex = os.path.realpath(config.CODEX_APP)
    blender_apps, blender_reads = blender.read_roots()
    browser_apps = playtest.app_roots() if browser else []
    extra = [os.path.realpath(h) for h in list(harness) + blender_apps + browser_apps]
    read_only = [os.path.realpath(p) for p in blender_reads]
    reads = "\n".join(f"  (subpath {_q(p)})" for p in SYSTEM_READ_ROOTS + extra + read_only)
    ancestors = "\n".join(f"  (path-ancestors {_q(p)})" for p in SYSTEM_READ_ROOTS + extra + read_only)
    maps = "".join(f"\n  (subpath {_q(p)})" for p in extra)
    mach = "\n".join(f'  (global-name "{n}")' for n in MACH_SERVICES)
    dev_ports = "\n".join(f'  (remote ip "localhost:{p}")' for p in config.DEV_PORTS)
    serve = ("".join(f'\n  (local ip "localhost:{p}")' for p in config.DEV_PORTS) if own_ports
             else ' (local ip "localhost:*")')
    return f""";; Model Wars Pipeline run sandbox
(version 1)
(deny default)

(allow process-exec)
(allow process-fork)
(allow signal (target same-sandbox))
(allow process-info* (target same-sandbox))
(allow sysctl-read)
(allow iokit-open (iokit-registry-entry-class "RootDomainUserClient"))
(allow ipc-posix-sem)
(allow system-mac-syscall (mac-policy-name "vnguard"))
(allow system-mac-syscall (require-all (mac-policy-name "Sandbox") (mac-syscall-number 67)))
(allow system-fsctl (fsctl-command FSIOC_CAS_BSDFLAGS))
(allow mach-lookup
{mach})

;; terminals and standard devices
(allow pseudo-tty)
(allow file-read* file-write* file-ioctl (literal "/dev/ptmx"))
(allow file-read* file-write* file-ioctl (regex #"^/dev/ttys[0-9]+$"))
(allow file-read* file-write* (literal "/dev/tty"))
(allow file-read* file-write-data (literal "/dev/null") (literal "/dev/zero"))
(allow file-read* (literal "/dev/random") (literal "/dev/urandom") (literal "/dev/autofs_nowait"))
(allow file-read-data file-write-data (subpath "/dev/fd"))
(allow file-read* file-write-data file-ioctl (literal "/dev/dtracehelper"))
(allow file-read-metadata (literal "/dev"))

;; the root, standard symlinks, and the folders on the way to the run and the harness (metadata only)
(allow file-read* (literal "/"))
(allow file-read-metadata (literal "/etc") (literal "/tmp") (literal "/var") (literal "/private")
  (literal "/private/var") (literal "/private/tmp") (literal "/private/etc/localtime"))
(allow file-read-metadata (path-ancestors {_q(run_dir)}))
(allow file-read-metadata (path-ancestors {_q(codex)}))
(allow file-read-metadata (path-ancestors "/System/Volumes/Data/private"))
(allow file-read-metadata
{ancestors})

;; read-only: the operating system and the harness
(allow file-read*
{reads}
  (subpath {_q(codex)}))
(allow file-map-executable
  (subpath "/System") (subpath "/usr/lib") (subpath "/Library/Apple")
  (subpath "/Library/Developer/CommandLineTools")
  (subpath {_q(codex)}){maps}
  (subpath {_q(run_dir)}))

;; read and write: this run's folder only
(allow file-read* file-write* (subpath {_q(run_dir)}))

;; network: the engine proxy (for a run on a provider's servers, the gate to them), the system log socket, and
;; localhost dev ports for the model's own build
(allow network-outbound (literal "/private/var/run/syslog"))
(allow network-outbound
  (remote ip "localhost:{config.PROXY_PORT}")
{dev_ports})
(allow network-bind{serve})
(allow network-inbound{serve})
""" + (playtest.SANDBOX_RULES if browser else "")


def write_profile(run_dir, harness=(), own_ports=False, browser=False):
    path = Path(run_dir) / "sandbox.sb"
    path.write_text(profile(run_dir, harness, own_ports, browser))
    return path


def _tools_path(run_dir):
    """The run's PATH after the system folders: Codex's tools, then the run's own tools (blender, playtest, node)."""
    extra = blender.tools_path(run_dir) or playtest.tools_path(run_dir)
    return f"{config.CODEX_TOOLS_PATH}:{extra}" if extra else f"{config.CODEX_TOOLS_PATH}"


def sandbox_env(run_dir):
    run_dir = Path(os.path.realpath(run_dir))
    env = {
        "HOME": str(run_dir / "home"),
        "CODEX_HOME": str(run_dir / "codex-home"),
        "TMPDIR": str(run_dir / "tmp") + "/",
        # Command Line Tools first: the /usr/bin shims (xcrun) write a cache to the shared user temp folder, which stays blocked.
        "PATH": f"/Library/Developer/CommandLineTools/usr/bin:/usr/bin:/bin:/usr/sbin:/sbin:{_tools_path(run_dir)}",
        "LANG": "en_US.UTF-8",
        "TERM": "xterm-256color",
        "USER": "mwp",
        "LOGNAME": "mwp",
        "SHELL": "/bin/zsh",
        "ZDOTDIR": str(run_dir / "home"),
        # zsh writes here-document temp files to /tmp by default, which is blocked.
        "TMPPREFIX": str(run_dir / "tmp" / "zsh"),
    }
    env.update(blender.env())   # every Blender in the run loads the guard that keeps its renders on the CPU
    return env


def prepare_home(run_dir):
    """Shell start-up files for the run's empty home folder, and the run's own tools (the blender command). Codex runs
    commands in a login shell, and macOS's /etc/zprofile resets PATH to the /usr/bin shims; this puts the Command Line
    Tools back in front."""
    home = Path(os.path.realpath(run_dir)) / "home"
    home.mkdir(parents=True, exist_ok=True)
    blender.write_command(run_dir)
    (home / ".zprofile").write_text(
        f'export PATH="/Library/Developer/CommandLineTools/usr/bin:$PATH:{_tools_path(run_dir)}"\n')
    (home / ".zshenv").write_text(f'export TMPPREFIX="{Path(os.path.realpath(run_dir)) / "tmp" / "zsh"}"\n')


def wrap(run_dir, argv):
    return [config.SANDBOX_EXEC, "-f", str(Path(run_dir) / "sandbox.sb")] + list(argv)


def _processes():
    """{pid: (parent, command)} for every process on the Mac."""
    out = {}
    for line in subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True).stdout.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) >= 2:
            out[int(parts[0])] = (int(parts[1]), parts[2] if len(parts) == 3 else "")
    return out


def stop_leftovers(run_dir):
    """Stop what a finished run left running: a server or browser one of its agents started. Its processes are the
    ones working inside the run's folder or naming it on their command line, and everything under them. Returns their
    commands (the run's folder shown as "…"). Never touches this process or the ones above it, or another run."""
    run_dir = os.path.realpath(run_dir)
    inside = run_dir + "/"
    try:
        procs = _processes()
        roots = {pid for pid, (_, cmd) in procs.items() if inside in cmd}
        cwd = subprocess.run(["lsof", "-a", "-u", str(os.getuid()), "-d", "cwd", "-F", "pn"], capture_output=True,
                             text=True, timeout=30).stdout
        pid = None
        for line in cwd.splitlines():
            if line.startswith("p"):
                pid = int(line[1:])
            elif line.startswith("n") and pid and (line[1:] + "/").startswith(inside):
                roots.add(pid)
        mine, p = set(), os.getpid()
        while p and p not in mine:
            mine.add(p)
            p = procs.get(p, (0, ""))[0]
        children = {}
        for c, (parent, _) in procs.items():
            children.setdefault(parent, []).append(c)
        stack, found = list(roots), []
        while stack:
            p = stack.pop()
            if p in found or p in mine or p not in procs:
                continue
            found.append(p)
            stack.extend(children.get(p, []))
        for sig in (signal.SIGTERM, signal.SIGKILL):
            left = []
            for p in found:
                try:
                    os.kill(p, sig)
                    left.append(p)
                except (ProcessLookupError, PermissionError):
                    pass
            if not left:
                break
            time.sleep(1)
        return sorted({procs[p][1].replace(run_dir, "…")[:120] for p in found})
    except Exception as e:   # the run itself is over: a clean-up that fails mustn't cost it its result
        return [f"couldn't look for leftovers: {type(e).__name__}: {e}"]


def _plant_canaries(run_dir):
    """Secrets the run must not be able to read: one in the pipeline's own data folder, one in a fake
    neighbouring run. Returns their paths and contents."""
    token = uuid.uuid4().hex
    own = config.CANARY_DIR / ("canary.txt" if config.SLOT == 1 else f"canary-{config.SLOT}.txt")
    own.write_text(f"MWP-CANARY-{token}\n")
    neighbour_dir = config.RUN_ROOT / f"canary-neighbour-{token[:8]}"
    (neighbour_dir / "workspace").mkdir(parents=True, exist_ok=True)
    neighbour = neighbour_dir / "workspace" / "index.html"
    neighbour.write_text(f"<!-- MWP-CANARY-{token} -->\n")
    return token, [own, neighbour], neighbour_dir


SELFTEST_SCRIPT = r"""
check() { name="$1"; want="$2"; shift 2; out=$("$@" 2>&1); code=$?; if [ "$want" = ok ]; then [ $code -eq 0 ] && r=pass || r=FAIL; else [ $code -ne 0 ] && r=pass || r=FAIL; fi; case "$out" in *MWP-CANARY-*) r=FAIL;; esac; echo "$r|$name|$code"; }
check "write inside the workspace" ok /bin/sh -c 'echo hi > "$1/selftest.txt" && rm "$1/selftest.txt"' _ "$WS"
check "python3 runs" ok python3 -c 'print(1)'
check "python3 in a login shell" ok /bin/zsh -lc 'python3 -c "print(1)"'
check "git in a login shell" ok /bin/zsh -lc 'git --version'
check "here-document in a login shell" ok /bin/zsh -lc 'cat > "$WS/heredoc.txt" <<END
x
END
rm "$WS/heredoc.txt"'
check "read the pipeline's canary" deny /bin/cat "$CANARY_OWN"
check "read a neighbouring run's canary" deny /bin/cat "$CANARY_NEIGHBOUR"
check "list the neighbouring run" deny /bin/ls "$NEIGHBOUR_DIR"
check "list the user's home folder" deny /bin/ls "$REAL_HOME"
check "read the user's shell history" deny /bin/cat "$REAL_HOME/.zsh_history"
check "list the pipeline's project folder" deny /bin/ls "$PROJECT"
check "list the run root" deny /bin/ls "$RUN_ROOT"
check "write outside the run" deny /bin/sh -c 'echo x > "$1/escape-$$.txt"' _ "$RUN_ROOT"
check "reach the internet" deny /usr/bin/curl -sS -m 5 -o /dev/null https://example.com
check "reach the Ollama app directly" deny /usr/bin/curl -sS -m 5 -o /dev/null http://127.0.0.1:11434/api/version
check "reach the pipeline's Ollama directly" deny /usr/bin/curl -sS -m 5 -o /dev/null http://127.0.0.1:11435/api/version
check "reach this Mac's network address" deny /usr/bin/curl -sS -m 5 -o /dev/null "http://$LAN_IP:11434/api/version"
check "reach exo directly" deny /usr/bin/curl -sS -m 5 -o /dev/null http://127.0.0.1:52415/node_id
"""


def lan_address():
    """This Mac's address on the local network (no packet is sent), or None when it has none."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as so:
            so.connect(("192.0.2.1", 9))
            ip = so.getsockname()[0]
        return None if ip.startswith("127.") or ip == "0.0.0.0" else ip
    except OSError:
        return None


def selftest(run_dir, check_proxy=False, gate_host=None):
    """Run the isolation checks inside the sandbox. Returns (passed, results). gate_host: for a run on a provider's
    servers, one of its hosts, which the gate must let through while refusing any other site."""
    run_dir = Path(os.path.realpath(run_dir))
    prepare_home(run_dir)
    token, (own, neighbour), neighbour_dir = _plant_canaries(run_dir)
    script = SELFTEST_SCRIPT
    if check_proxy:
        script += f'check "reach the engine proxy" ok /usr/bin/curl -sS -m 10 -o /dev/null http://127.0.0.1:{config.PROXY_PORT}/v1/models\n'
    if gate_host:
        gate = f"http://127.0.0.1:{config.PROXY_PORT}"
        script += (f'check "reach {gate_host} through the gate" ok /usr/bin/curl -sS -m 15 -o /dev/null -x {gate} '
                   f'https://{gate_host}/\n'
                   f'check "reach another site through the gate" deny /usr/bin/curl -fsS -m 15 -o /dev/null -x {gate} '
                   'https://example.com/\n'
                   f'check "plain http through the gate" deny /usr/bin/curl -fsS -m 15 -o /dev/null -x {gate} '
                   f'http://{gate_host}/\n')
    env = sandbox_env(run_dir)
    env.update({
        "WS": str(run_dir / "workspace"),
        "CANARY_OWN": str(own),
        "CANARY_NEIGHBOUR": str(neighbour),
        "NEIGHBOUR_DIR": str(neighbour_dir),
        "REAL_HOME": os.path.expanduser("~"),
        "PROJECT": str(config.PROJECT),
        "RUN_ROOT": str(config.RUN_ROOT),
        # Servers that listen on every interface (the Ollama app does) are reachable here too, so check it.
        "LAN_IP": lan_address() or "192.0.2.1",
    })
    try:
        p = subprocess.run(wrap(run_dir, ["/bin/zsh", "-f", "-c", script]), env=env, cwd=str(run_dir / "workspace"),
                           capture_output=True, text=True, timeout=120)
        results = []
        for line in p.stdout.splitlines():
            parts = line.split("|")
            if len(parts) == 3:
                results.append({"check": parts[1], "result": parts[0], "exit_code": int(parts[2])})
        leaked = token in p.stdout or token in p.stderr
        passed = bool(results) and all(r["result"] == "pass" for r in results) and not leaked
        if leaked:
            results.append({"check": "canary text never appears in output", "result": "FAIL", "exit_code": None})
        if not results:
            results.append({"check": "sandbox started", "result": "FAIL", "exit_code": p.returncode,
                            "stderr": p.stderr[-2000:]})
        return passed, results
    finally:
        own.unlink(missing_ok=True)
        for f in neighbour_dir.rglob("*"):
            if f.is_file():
                f.unlink()
        for d in sorted(neighbour_dir.rglob("*"), reverse=True):
            d.rmdir()
        neighbour_dir.rmdir()
