"""Checks the play-testing browser (mwp/playtest.py, mwp/playtest_kit) in the real run sandbox:
- a run without it has exactly the sandbox profile it always had; with it, only its folders and three rules are added;
- an install that's cut off, or a download that isn't the pinned file, never counts;
- staging puts the kit, the site's own rules for rooms and the commands in the run, beside Blender's, and nothing in the
  workspace; every model is told the same about it;
- the kit: turns (two at once, a third waits, a killed one frees its place), the line of keys, the server's content types
  and addresses, the same as the live site's, and rooms with two players and with nine;
- the browser: its self-test, a look with two players, a page with faults, and a look that's killed half way.
The kit needs Node, and the last part the browser too. They come from data/engines/playtest, or from the folder that
MWP_PLAYTEST_ROOT names; without them those parts are skipped, and the last line says so.
Run: python3 tests/playtest_test.py"""
import fcntl
import hashlib
import http.client
import io
import json
import os
import queue
import re
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(os.path.realpath(tempfile.mkdtemp(prefix="mwp-playtest-test-")))
INSTALLED = Path(os.path.realpath(os.environ.get("MWP_PLAYTEST_ROOT") or ROOT / "data" / "engines" / "playtest"))


def free_ports(n, start=53420):
    """Ports nobody has on either local address, away from the ones the pipeline and its runs use."""
    found = []
    for port in range(start, start + 400):
        try:
            for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
                with socket.socket(family) as s:
                    s.bind((host, port))
        except OSError:
            continue
        found.append(port)
        if len(found) == n:
            break
    return found


PROXY, *PORTS = free_ports(4)
os.environ.update({"MWP_DATA": str(TMP / "data"), "MWP_RUN_ROOT": str(TMP / "runs"), "MWP_PROXY_PORT": str(PROXY),
                   "MWP_PLAYTEST_ROOT": str(TMP / "stand-in")})
sys.path.insert(0, str(ROOT))
from mwp import blender, config, playtest, sandbox  # noqa: E402  (after the throwaway places are set)

config.ensure_dirs()
config.DEV_PORTS = PORTS

passed = failed = 0
skipped = []


def check(name, ok, detail=""):
    global passed, failed
    if ok:
        passed += 1
        print("ok   " + name, flush=True)
    else:
        failed += 1
        print("FAIL " + name + (f": {str(detail)[-1500:]}" if detail else ""), flush=True)


def refused(fn, *a):
    """The reason playtest.py gives for refusing, or None if it didn't."""
    try:
        fn(*a)
    except playtest.PlaytestError as e:
        return str(e)
    return None


def new_run(name):
    rd = config.RUN_ROOT / name
    for sub in ("workspace", "home", "codex-home", "tmp"):
        (rd / sub).mkdir(parents=True, exist_ok=True)
    return rd


def write(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def files(folder):
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else "there's no such folder"


# --- nothing installed: a run is what it was
rd = new_run("plain")
plain = sandbox.profile(rd)
check("not installed: not ready, and it says what to run", playtest.ready()[0] is False and "./mw playtest install" in playtest.ready()[1],
      playtest.ready())
check("...with nothing to add to the sandbox", playtest.app_roots() == [] and playtest.tools_path(rd) is None
      and set(playtest.versions().values()) == {None}, playtest.versions())
check("...and nothing is staged", refused(playtest.stage, rd) and not (rd / "tools").exists())
sandbox.write_profile(rd)
check("a run's profile file is its profile", (rd / "sandbox.sb").read_text() == plain)
check("a run without the browser has none of its rules",
      not any(line in plain for line in playtest.SANDBOX_RULES.strip().splitlines()), plain)

# --- installing, with stand-ins for the three downloads
data = b"the pinned file"
served = TMP / "served"
served.write_bytes(data)
check("a download with the pinned hash is taken", refused(playtest._download, served.as_uri(), TMP / "got", "sha256",
                                                         hashlib.sha256(data).digest()) is None and (TMP / "got").read_bytes() == data)
check("...and any other is refused", "isn't the file that was pinned" in str(refused(
    playtest._download, served.as_uri(), TMP / "got", "sha256", hashlib.sha256(b"another").digest())))
with tarfile.open(TMP / "bad.tar", "w") as t:
    member = tarfile.TarInfo("package/../../evil")
    member.size = 1
    t.addfile(member, io.BytesIO(b"x"))
check("an archive can't write outside its folder", "outside its own folder" in str(refused(
    playtest._unpack, TMP / "bad.tar", TMP / "unpacked", lambda n: n)) and not (TMP / "evil").exists())

arch = playtest._arch()
core = playtest.ROOT / f"playwright-core-{playtest.CORE_VERSION}" / "node_modules" / "playwright-core"
shell = playtest.ROOT / "browsers" / "chromium_headless_shell-42" / f"chrome-headless-shell-mac-{arch}" / "chrome-headless-shell"


def stand_in_node(tmp):
    write(tmp / "n" / "bin" / "node", "#!/bin/zsh -f\necho stand-in node $@\n").chmod(0o755)
    playtest._put_in_place(tmp / "n", playtest._node_dir())


def stand_in_core(tmp):
    named = [{"name": "chromium-headless-shell", "revision": "42", "browserVersion": "1.2.3.4"}]
    write(tmp / "c" / "node_modules" / "playwright-core" / "package.json", "{}")
    write(tmp / "c" / "node_modules" / "playwright-core" / "browsers.json", json.dumps({"browsers": named}))
    playtest._put_in_place(tmp / "c", playtest._core_dir().parent.parent)


def cut_off_browser(tmp):
    write(tmp / shell.name)
    raise OSError("the network went away")


def stand_in_browser(tmp):
    write(tmp / "b" / shell.parent.name / shell.name)
    write(tmp / "b" / "INSTALLATION_COMPLETE")
    playtest._put_in_place(tmp / "b", playtest._browser_dir())


said = []
playtest._install_node, playtest._install_core, playtest._install_browser = stand_in_node, stand_in_core, cut_off_browser
why = refused(playtest.install, said.append)
check("an install that's cut off says where", why and "Chrome's headless shell" in why and "the network went away" in why, why)
check("...and doesn't count", playtest.ready()[0] is False and playtest.app_roots() == [] and not list(playtest.ROOT.glob(".new*")),
      files(playtest.ROOT))
write(playtest.ROOT / ".new-killed" / "browsers" / "half", "a")   # what an install leaves when it's killed outright
with open(playtest.ROOT / ".lock") as going:
    fcntl.flock(going, fcntl.LOCK_EX)
    check("one install runs at a time", "another install" in str(refused(playtest.install, said.append)))
playtest._install_browser, said[:] = stand_in_browser, []
got = playtest.install(said.append)
check("running it again carries on from there, and tidies up", sum("already installed" in s for s in said) == 2
      and playtest.ready() == (True, None) and not list(playtest.ROOT.glob(".new*")), said)
check("...and reports the versions", got == {"node": playtest.NODE_VERSION, "playwright_core": playtest.CORE_VERSION, "browser": "1.2.3.4"}, got)
(shell.parent.parent / "INSTALLATION_COMPLETE").unlink()
check("a browser whose own installer didn't finish isn't one", playtest.ready()[0] is False)
playtest.install(said.append)
check("...and is replaced", playtest.ready()[0] and (shell.parent.parent / "INSTALLATION_COMPLETE").is_file())

# --- the sandbox
check("installing it changes nothing for a run without it", sandbox.profile(rd) == plain)
for harness in ((), (served,)):
    browser = sandbox.profile(rd, harness, browser=True)
    undone = browser[:-len(playtest.SANDBOX_RULES)]
    for root in playtest.app_roots():
        undone = undone.replace(f'\n  (path-ancestors "{root}")', "").replace(f'\n  (subpath "{root}")', "")
    check("with the browser, take its folders and rules away and the profile is the plain one" + (", with a harness too" if harness else ""),
          browser.endswith(playtest.SANDBOX_RULES) and undone == sandbox.profile(rd, harness), undone)
check("...its three folders can be read and mapped", len(playtest.app_roots()) == 3
      and all(browser.count(f'(subpath "{root}")') == 2 for root in playtest.app_roots()), browser)
check("...and it has three rules", [line.split()[0] for line in playtest.SANDBOX_RULES.splitlines() if line.startswith("(")]
      == ["(allow"] * 3, playtest.SANDBOX_RULES)

# --- staging
rd = new_run("a run with spaces")
commands = playtest.stage(rd)
kit = rd / "tools" / "playtest"
check("the kit is in the run, and nothing of it in the workspace", (kit / "cli.js").is_file() and (kit / "README.md").is_file()
      and files(rd / "workspace") == [])
check("...with the site's own rules for rooms", (kit / "rooms-core.mjs").read_bytes() == (ROOT / "site-worker" / "rooms-core.js").read_bytes())
settings = json.loads((kit / "settings.json").read_text())
check("...and the run's folder and ports, and the browser", settings == {
    "run": str(rd), "ports": PORTS, "core": str(core), "browser": str(shell)}, settings)
playtest.stage(rd, ports=PORTS[:1])
check("staging it again replaces it, here with other ports", json.loads((kit / "settings.json").read_text())["ports"] == PORTS[:1])
check("the environment has the ports it was staged with", playtest.env(rd) == {
    "NODE_PATH": f"{rd}/tools:{core.parent}", "PLAYTEST_PORTS": str(PORTS[0])}, playtest.env(rd))
check("...or the ones it's given", playtest.env(rd, PORTS)["PLAYTEST_PORTS"] == ",".join(map(str, PORTS)))
sandbox.prepare_home(rd)
env = sandbox.sandbox_env(rd)
check("its commands are on the run's PATH without Blender too", blender.app() is None and str(commands) in env["PATH"].split(":")
      and str(commands) in (rd / "home" / ".zprofile").read_text(), env["PATH"])
write(commands / "blender", "#!/bin/zsh -f\necho a blender\n").chmod(0o755)
playtest.stage(rd)
p = subprocess.run(["/bin/zsh", "-lc", "blender; node one 'two three'; playtest look"], env=env, capture_output=True, text=True)
check("node, playtest and Blender's command work side by side", p.stdout.splitlines() == [
    "a blender", "stand-in node one two three", f"stand-in node {kit}/cli.js look"], p.stdout + p.stderr)

# --- what the models are told
note = playtest.note()
check("the note is one short paragraph", "\n" not in note and len(note) < 1400, len(note))
for what, words in (("the command", "playtest look"), ("the guide", "playtest help"), ("scripts", 'require("playtest")'),
                    ("where pictures go", "$TMPDIR/shots"), ("how to see one", "view them with your image tool"),
                    ("no GPU", "without a GPU"), ("the drawing numbers", "drawing numbers"),
                    ("two at once", "At most two browsers"), ("tidying up", "playtest stop")):
    check(f"...that covers {what}", words in note)
check("...and names no harness's own tool", not any(w in note for w in ("view_image", "Read", "Codex", "Claude")))
check("...and names the players' file when there is one", "rooms.js" in playtest.note("rooms.js") and "rooms.js" not in note)
guide = (playtest.KIT / "README.md").read_text().splitlines()
check("the guide is short, and says how to see a picture", len(guide) <= 80 and "image tool" in " ".join(guide), len(guide))

# ---------- the kit, with the installed Node ----------

playtest.ROOT = INSTALLED
have_browser = playtest.ready()[0]
have_node = bool(playtest.node() and playtest.core())


class Started:
    """A command line going in the run's sandbox, in a login shell as the harness starts one. says() waits for its next
    line, and gives None if none comes."""

    def __init__(self, rd, command):
        self.p = subprocess.Popen(sandbox.wrap(rd, ["/bin/zsh", "-lc", command]), cwd=str(rd / "workspace"), text=True,
                                  env=dict(sandbox.sandbox_env(rd), **playtest.env(rd)), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        self.lines = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            self.lines.put(line.rstrip("\n"))
        self.lines.put(None)

    def says(self, seconds=30):
        try:
            return self.lines.get(timeout=seconds)
        except queue.Empty:
            return None

    def rest(self, seconds=90):
        """Everything else it says, once it has ended, and its exit code."""
        try:
            code = self.p.wait(seconds)
        except subprocess.TimeoutExpired:
            os.killpg(self.p.pid, signal.SIGKILL)
            code = "it had to be stopped"
        return "\n".join(iter(lambda: self.says(5), None)), code


def in_run(rd, command, seconds=90):
    return Started(rd, command).rest(seconds)


def script(rd, name, text):
    write(rd / "tmp" / name, text)
    return f'node "$TMPDIR/{name}"'


def answer(rd, name, text):
    """What a script says last, as JSON."""
    out, code = in_run(rd, script(rd, name, text))
    try:
        return json.loads(out.splitlines()[-1])
    except (ValueError, IndexError):
        return {"failed": code, "output": out}


def processes(rd):
    """What's still going for this run: its server, its scripts and its browsers."""
    out = subprocess.run(["ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    return [line.strip() for line in out.splitlines() if f"{rd}/" in line]


def gone(rd, what="", seconds=10):
    for _ in range(seconds * 10):
        if not any(what in line for line in processes(rd)):
            return True
        time.sleep(0.1)
    return False


HOLD = r"""
const { takeTurn } = require("playtest/kit.js");
const [what, waitMs] = process.argv.slice(2);
const names = (turns) => turns.map((t) => t.what).join(" and ");
takeTurn("test", 2, { what, waitMs: Number(waitMs), waiting: (t) => console.log("waits for " + names(t)), late: (t) => "too late for " + names(t) }).then((giveBack) => {
  console.log("has a turn");
  process.on("SIGTERM", () => { giveBack(); console.log("gave it back"); process.exit(0); });
  setInterval(() => {}, 1000);
}, (e) => console.log(e.message));
"""

KEYS = r"""
const { parse } = require("playtest/keys.js");
const tries = ["KeyW 2s, Space, ArrowRight 0.5s, click 640 360", "w+shift 500ms", "wait 1.5, 2s", "drag 1 2 3 4 1s; scroll -200",
  "type Hello there", "click, click 1s, rightclick 5 6, turn 300 -20 1s, move 7 8", "press Enter\nhold a 1s", "",
  "KeyWW", "KeyW fast", "click 5", "wait", "KeyA 61s", "KeyA 50s, KeyB 50s", "constructor"];
console.log(JSON.stringify(tries.map((t) => { try { return parse(t); } catch (e) { return e.message.split(";")[0]; } })));
"""

ROOMS = r"""
const at = "ws://localhost:PORT/";
const until = async (test) => { for (let i = 0; i < 200 && !test(); i++) await new Promise((done) => setTimeout(done, 50)); };
async function player(address, name) {
  const ws = new WebSocket(at + address + (address.includes("?") ? "&" : "?") + "v=1&name=" + name);
  const p = { ws, got: [], closed: null, of: (t) => p.got.filter((m) => m.t === t), send: (m) => ws.send(JSON.stringify(m)) };
  ws.onmessage = (e) => p.got.push(JSON.parse(e.data));
  ws.onclose = (e) => (p.closed = e.code);
  await until(() => p.closed || p.of("welcome").length);
  return p;
}
(async () => {
  const out = {};
  const ann = await player("build/_rooms/two?key=ann-ann-ann", "Ann");
  const bob = await player("build/levels/_rooms/two", "Bob");
  const id = ann.of("welcome")[0].you;
  ann.send({ t: "state", s: { x: 1 } });
  bob.send({ t: "msg", m: "hello" });
  bob.send({ t: "world", w: { score: 3 } });
  bob.send({ t: "msg", m: "x".repeat(100000) });
  ann.send({ t: "ping", c: 7 });
  await until(() => ann.of("pong").length && ann.of("world").length && bob.of("state").length && bob.of("error").length);
  out.two = [ann.of("welcome")[0].players.length, ann.of("join")[0].p.name, bob.of("welcome")[0].host === id, bob.of("state")[0].s.x,
    ann.of("msg").map((m) => m.m), ann.of("world")[0].w, ann.of("pong")[0].c, bob.closed, /too big/.test(bob.of("error")[0].why)];
  const again = await player("build/_rooms/two?key=ann-ann-ann", "Ann");
  await until(() => ann.closed);
  out.again = [again.of("welcome")[0].you === id, ann.closed, bob.of("leave").length, again.of("welcome")[0].world.score];
  bob.ws.close();
  await until(() => again.of("leave").length);
  out.left = again.of("leave").length;
  out.other = (await player("build/_rooms/other", "Cy")).of("welcome")[0].players.length;
  const many = [];
  for (let i = 1; i <= 9; i++) many.push(await player("build/_rooms/nine", "P" + i));
  await until(() => many[8].closed && many[0].of("join").length === 7);
  out.nine = [many[7].of("welcome")[0].players.length, many[8].got, many[8].closed, many[0].of("join").length];
  many[0].send({ t: "msg", m: "all" });
  await until(() => many.slice(1, 8).every((p) => p.of("msg").length));
  out.heard = many.map((p) => p.of("msg").length);
  out.refused = [];
  for (const bad of ["build/_rooms/Two", "build/_rooms/a%20b", "build/_rooms/"]) out.refused.push((await player(bad, "Eve")).got.length);
  console.log(JSON.stringify(out));
  process.exit(0);
})();
"""

if not have_node:
    skipped.append("the kit")
else:
    if not have_browser:   # Node is enough for this part, so a stand-in will do for the browser
        playtest.browser, playtest.ready = (lambda: shell), (lambda: (True, None))
    rd = new_run("kit")
    playtest.stage(rd)
    sandbox.write_profile(rd, browser=True)
    sandbox.prepare_home(rd)

    # --- turns, each asked for in a sandbox of its own: a helper's may be
    hold = "exec " + script(rd, "hold.cjs", HOLD)
    first, second = Started(rd, f"{hold} one 60000"), None
    said = [first.says()]
    second = Started(rd, f"{hold} two 60000")
    check("two can have a turn at once", said + [second.says()] == ["has a turn"] * 2, said)
    out, _ = in_run(rd, f"{hold} late 300")
    check("a third waits and is told for what, and not for ever", out.splitlines() == ["waits for one and two", "too late for one and two"], out)
    third = Started(rd, f"{hold} three 60000")
    said = [third.says()]
    first.p.kill()   # outright, so it can't tidy up
    check("...and has its turn once a killed one's place is free", said + [third.says()] == ["waits for one and two", "has a turn"], said)
    check("...while the other keeps its own", second.p.poll() is None and second.lines.empty())
    for held in (second, third):
        held.p.terminate()
    check("they give them back", [second.says(), third.says()] == ["gave it back"] * 2 and second.rest()[1] == third.rest()[1] == 0)
    check("...and nothing is left behind", files(rd / "tmp" / "playtest" / "test") == [], files(rd / "tmp" / "playtest" / "test"))

    # --- the line of keys
    got = answer(rd, "keys.cjs", KEYS)

    def held(codes, seconds=0):
        return {"do": "keys", "codes": codes, "seconds": seconds}

    def mouse(do, *at, seconds=0):
        return {"do": do, "at": list(at), "seconds": seconds}

    want = [[held(["KeyW"], 2), held(["Space"]), held(["ArrowRight"], 0.5), mouse("click", 640, 360)],
            [held(["ShiftLeft", "KeyW"], 0.5)],
            [{"do": "wait", "seconds": 1.5}, {"do": "wait", "seconds": 2}],
            [mouse("drag", 1, 2, 3, 4, seconds=1), mouse("scroll", -200)],
            [{"do": "type", "text": "Hello there"}],
            [mouse("click"), mouse("click", seconds=1), mouse("rightclick", 5, 6), mouse("turn", 300, -20, seconds=1), mouse("move", 7, 8)],
            [held(["Enter"]), held(["KeyA"], 1)],
            []]
    check("a line of keys is read", isinstance(got, list) and got[:len(want)] == want, got)
    wrong = ["no key called KeyWW", "how long to hold it", "2 numbers", "how long to wait", "longer than 60 seconds",
             "all of it lasts 100 seconds", "no key called constructor"]
    check("...and a mistake in one is explained", isinstance(got, list) and len(got) == len(want) + len(wrong)
          and all(isinstance(g, str) and w in g for g, w in zip(got[len(want):], wrong)), got)

    # --- the server
    table = re.search(r"const TYPES = (\{.*?\n\});", (ROOT / "site-worker" / "worker.js").read_text(), re.S).group(1)
    got = answer(rd, "types.cjs", 'const { TYPES, contentType } = require("playtest/server.js");\n'
                                  f'require("node:assert").deepStrictEqual(TYPES, {table});\n'
                                  'console.log(JSON.stringify(["a/B.HTML", "x.glb", "x.unknown", "x", "x.constructor"].map(contentType)));\n')
    check("the content types are the live site's, one for one",
          got == ["text/html; charset=utf-8", "model/gltf-binary"] + ["application/octet-stream"] * 3, got)
    write(rd / "workspace" / "index.html", "<!doctype html><title>Home</title>")
    write(rd / "workspace" / "js" / "main.js", "export default 1;\n")
    write(rd / "tmp" / "try" / "page.html", "a test page")
    (rd / "workspace" / "link.js").symlink_to("js/main.js")
    (rd / "workspace" / "out").symlink_to(rd / "home")
    out, code = in_run(rd, "playtest serve")
    at = re.match(r"http://localhost:(\d+)/build/\n", out)
    port = int(at.group(1)) if at else 0
    check("playtest serve says where, and ends", code == 0 and port in PORTS, out)
    check("...and there's one server for the whole run", in_run(rd, "playtest serve js")[0].startswith(f"http://localhost:{port}/build/js/\n"))

    def get(path, method="GET", headers=None):
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        c.request(method, path, headers=headers or {})
        r = c.getresponse()
        got = r.status, r.read().decode(), {k.lower(): v for k, v in r.getheaders()}
        c.close()
        return got

    status, body, headers = get("/build/")
    check("it has the workspace, and nothing is cached", status == 200 and "Home" in body and headers["cache-control"] == "no-store"
          and headers["content-type"] == "text/html; charset=utf-8" and headers["x-content-type-options"] == "nosniff", (status, headers))
    check("a file has its exact name", get("/build/js/main.js?v=2")[0] == 200 and get("/build/js/Main.js")[0] == 404
          and "the file is called js/main.js" in get("/build/js/Main.js")[1], get("/build/js/Main.js"))
    check("a link isn't there, as on the site", [get(p)[0] for p in ("/build/link.js", "/build/out/.zprofile")] == [404, 404])
    check("...nor is anything outside", [get(p)[0] for p in (
        "/build/../sandbox.sb", "/build/%2e%2e/sandbox.sb", "/build/..%2fsandbox.sb", "/build//etc/passwd", "/build/%00", "/build/%zz")] == [404] * 6)
    status, body, headers = get("/js/main.js", headers={"Sec-Fetch-Dest": "script"})
    check("a page's file at the top of the site isn't there, and it says why", status == 404 and "leave the / out" in body
          and headers["content-type"].startswith("text/javascript"), (status, body))
    status, _, headers = get("/")
    check("someone who opens the top is sent on to the build", status == 302 and headers["location"] == "/build/", (status, headers))
    check("$TMPDIR's test pages are at /tmp/", get("/tmp/try/page.html")[1] == "a test page")
    check("it only serves files", [get(p, "POST")[0] for p in ("/build/", "/_playtest/stop?guess")] == [405, 405]
          and get("/build/_rooms/open")[0] == 426)

    # --- rooms
    got = answer(rd, "rooms.cjs", ROOMS.replace("PORT", str(port)))
    check("two players share a room", got.get("two") == [1, "Bob", True, 1, ["hello"], {"score": 3}, 7, None, True], got)
    check("...one who comes back is the same player", got.get("again") == [True, 4004, 0, 3], got)
    check("...and hears when the other leaves", got.get("left") == 1, got)
    check("another code is another room", got.get("other") == 1, got)
    check("a room holds eight, and a ninth is told it's full", got.get("nine") == [8, [{"t": "full"}], 4001, 7], got)
    check("...a message reaches the other seven", got.get("heard") == [0] + [1] * 7 + [0], got)
    check("a code the site wouldn't take is refused", got.get("refused") == [0, 0, 0], got)
    out, code = in_run(rd, "playtest stop; playtest stop; playtest nonsense")
    check("playtest stop stops it", out.splitlines()[:2] == ["The server has stopped.", "No server is running."] and code == 2, out)
    check("...and nothing is left running", gone(rd), processes(rd))

# ---------- the browser, in the real sandbox ----------

PAGE = """<!doctype html><meta charset="utf-8"><title>Test</title><canvas width="300" height="150"></canvas>
<script>
const gl = document.querySelector("canvas").getContext("webgl");
const room = new URL("_rooms/" + new URLSearchParams(location.search).get("room"), document.baseURI).href;
window.met = 0;
new WebSocket(room.replace("http", "ws")).onmessage = (e) => {
  const m = JSON.parse(e.data);
  if (m.t === "join") console.log("met", m.p.name, ++window.met);
};
requestAnimationFrame(function draw() { gl.clearColor(0, 1, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT); requestAnimationFrame(draw); });
</script>
"""
FAULTS = """<!doctype html><meta charset="utf-8"><title>Faults</title><script src="Missing.js"></script><script>
console.error("an error", 5); fetch("https://example.com/x").catch(() => {}); new WebSocket("ws://" + location.host + "/_rooms/top");
document.querySelector("canvas").getContext("webgl");
</script>
"""
LATE = r"""
const { open } = require("playtest");
(async () => {
  const game = await open({ players: 2, size: "320x180", limit: 60 });
  const hidden = () => Promise.all(game.pages.map((p) => p.evaluate(() => document.hidden)));
  const third = await game.join();
  await game.pages[0].waitForFunction(() => window.met === 2);
  await game.film({ seconds: 0.3, frames: 3 }, third);
  console.log(JSON.stringify([third, game.pages.length, await hidden(), game.problems()]));
  await game.close();
})().catch((e) => { console.log(JSON.stringify(e.message)); process.exit(1); });
"""
FORGETFUL = r"""
const { open } = require("playtest");
(async () => {
  const game = await open({ size: "320x180", limit: 60 });
  const [page] = game.pages;
  await page.evaluate(() => { setTimeout(() => console.log("at last"), 4500); });
  await new Promise((done) => { const heard = (m) => { if (m.text() === "at last") { page.off("console", heard); done(); } }; page.on("console", heard); });
  console.log("heard it");
})();
"""

if not have_browser:
    skipped.append("the browser")
else:
    rd = new_run("browser")
    playtest.stage(rd)
    sandbox.write_profile(rd, browser=True)
    ok, detail = playtest.selftest(rd)
    check(f"the kit's self-test passes in the sandbox ({detail})", ok, detail)
    check("...and leaves nothing running, and no pictures", gone(rd) and files(rd / "tmp" / "shots") == [], processes(rd))
    ok, checks = sandbox.selftest(rd)
    check("the isolation self-test still passes with the browser added", ok, [c for c in checks if c["result"] != "pass"])

    write(rd / "workspace" / "index.html", PAGE)
    write(rd / "workspace" / "faults.html", FAULTS)
    t0 = time.time()
    out, code = in_run(rd, 'playtest look --players 2 --size 320x180 --wait 0.5 --keys "KeyW 0.2s" --film 0.5 --log')
    took = time.time() - t0
    check(f"playtest look photographs and films two players ({took:.1f} s)", code == 0 and "no problems" in out and "met Player" in out
          and files(rd / "tmp" / "shots") == ["look-1-film-p1.jpg", "look-1-film-p2.jpg", "look-1-p1.png", "look-1-p2.png"], out)
    at = [i for i, line in enumerate(out.splitlines()) if "view these pictures with your image tool" in line]
    check("...and says beside their paths how to see them, once", len(at) == 1
          and out.splitlines()[at[0] + 1].startswith("player 1: ") and out.splitlines()[at[0] + 1].endswith("look-1-p1.png"), out)
    check("...and leaves nothing in the workspace", files(rd / "workspace") == ["faults.html", "index.html"], files(rd / "workspace"))
    out, code = in_run(rd, "playtest look faults.html --size 320x180 --wait 0.3")
    check("a page's faults are listed, and the exit code is 1", code == 1 and "5 problems:" in out and "console error: an error 5" in out
          and "failed request: Missing.js: 404" in out and "other site: it asked for https://example.com/x" in out
          and "wrong address: it opened the room /_rooms/top" in out and "page error: TypeError" in out and "[faults.html:3:" in out, out)
    out, code = in_run(rd, "playtest look nowhere.html")
    check("a page that isn't there is said to be missing", code == 2 and "no page called nowhere.html" in out, out)
    got = answer(rd, "late.cjs", LATE)
    check("a script can bring in a late player, and no page is ever hidden", got == [2, 3, [False] * 3, []], got)
    out, code = in_run(rd, script(rd, "forgetful.cjs", FORGETFUL))
    check("a script may wait for a page as long as it likes, and one that ends without close() still ends", out.splitlines() == [
        "heard it", "playtest: the script has ended without close(), so its browser is closed now."] and code == 0, out)

    look = Started(rd, "playtest look --size 320x180 --wait 60")
    look.says()   # its address, once the page is open
    going = processes(rd)
    browsers = [line for line in going if "playwright_chromiumdev_profile" in line]
    for pid in [int(line.split()[0]) for line in going if "cli.js look" in line]:
        os.kill(pid, signal.SIGKILL)
    check("a look that's killed takes its browser with it", browsers and gone(rd, "playwright_chromiumdev_profile"), going)
    check("stop() ends what a run left running", playtest.stop(rd) >= 1 and gone(rd), processes(rd))

why = f"{INSTALLED} doesn't have a complete install (./mw playtest install, or set MWP_PLAYTEST_ROOT)"
print(f"\n{passed} passed, {failed} failed" + (f". SKIPPED: {' and '.join(skipped)}, because {why}" if skipped else ""))
sys.exit(1 if failed else 0)
