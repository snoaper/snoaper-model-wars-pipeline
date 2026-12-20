"""Checks Celebrate uploads: with the header's tick box on, a fanfare plays when a run newly turns Listed or Stored
in History; runs already there when the page opened, other states, a History that couldn't be read and the box
being off play nothing; several at once play once. Runs the page's own code in JavaScriptCore with a stand-in for
the Mac's audio.  Run: python3 tests/celebrate_test.py"""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc"
html = (ROOT / "mwp" / "web" / "index.html").read_text()
js = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S))
fn = lambda name: re.search(rf"function {name}\([^)]*\) \{{.*?\n\}}\n", js, re.S).group(0)
code = "let cheerCtx = null, cheerSeen = null;\n" + "".join(fn(n) for n in ("cheerOn", "cheerAudio", "celebrate", "checkUploads"))

script = code + r"""
const store = {}; var localStorage = {getItem: (k) => (k in store ? store[k] : null), setItem: (k, v) => { store[k] = String(v); }};
let nodes = 0, started = 0, resumed = 0;
const param = () => ({value: 0, setValueAtTime() {}, exponentialRampToValueAtTime() {}});
class FakeAudio { constructor() { this.state = "suspended"; this.currentTime = 10; this.destination = {}; }
  resume() { resumed++; this.state = "running"; return Promise.resolve(); }
  createGain() { nodes++; return {gain: param(), connect() {}}; }
  createOscillator() { nodes++; return {type: "", frequency: param(), connect() {}, start() { started++; }, stop() {}}; } }
var window = {AudioContext: FakeAudio};
let played = 0; const realCelebrate = celebrate;
celebrate = () => { played++; return realCelebrate(); };
const row = (id, chip) => ({run_id: id, chip});
let S;
const out = [];
const step = (name, hist, extra) => { S = Object.assign({history: hist}, extra || {}); const before = played; const n = checkUploads(); out.push([name, n, played - before]); };

step("opening the page: what's there already plays nothing", [row("a", "Listed"), row("b", "Stored"), row("c", "Failed")]);
step("box off: a new upload plays nothing", [row("d", "Listed"), row("a", "Listed")]);
localStorage.setItem("mw-cheer", "1");
step("box on: nothing new, nothing plays", [row("d", "Listed"), row("a", "Listed")]);
step("box on: a run turns Listed, the fanfare plays", [row("e", "Listed"), row("d", "Listed")]);
step("a run turning Stored counts too", [row("f", "Stored"), row("e", "Listed")]);
step("a failed or held run doesn't", [row("g", "Failed"), row("h", "Held"), row("i", "Void")]);
step("a run that was Failed and is redone as Listed plays", [row("g", "Listed")]);
step("several at once play once", [row("j", "Listed"), row("k", "Listed"), row("l", "Stored")]);
step("a History that couldn't be read plays nothing", [], {errors: {history: "AttributeError"}});
step("...nor does it make old runs look new afterwards", [row("j", "Listed"), row("k", "Listed"), row("a", "Listed")]);
step("a test run (chip Test) doesn't", [row("m", "Test")]);
print(JSON.stringify(out));
print(JSON.stringify({nodes, started, resumed, ctx: cheerCtx && cheerCtx.state}));
"""
with tempfile.TemporaryDirectory() as d:
    f = Path(d) / "cheer.js"
    f.write_text(script)
    r = subprocess.run([JSC, str(f)], capture_output=True, text=True, timeout=60)
passed = failed = 0


def check(name, ok, detail=""):
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print(("ok   " if ok else "FAIL ") + name + ("" if ok or not detail else f": {detail}"))


lines = [l for l in r.stdout.splitlines() if l.startswith(("[", "{"))]
check("the page's code runs", r.returncode == 0 and len(lines) == 2, (r.stderr or r.stdout)[:400])
if len(lines) == 2:
    steps, audio = json.loads(lines[0]), json.loads(lines[1])
    want = [0, 0, 0, 1, 1, 0, 1, 1, 0, 0, 0]   # fanfares per step
    for (name, _, got), w in zip(steps, want):
        check(name, got == w, got)
    check("the fanfare is made of notes (no sound file)", audio["started"] >= 10 and audio["nodes"] > audio["started"], audio)
    check("sound that a browser started paused is woken", audio["resumed"] >= 1 and audio["ctx"] == "running", audio)

check("the tick box is in the header, and remembered on this Mac", 'id="cheer-box"' in html and 'localStorage.setItem("mw-cheer"' in html)
check("the app lets the fanfare play without a click first",
      "mediaTypesRequiringUserActionForPlayback = []" in (ROOT / "app" / "ModelWarsPipeline.swift").read_text())
print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
