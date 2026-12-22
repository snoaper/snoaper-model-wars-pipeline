"use strict";
// What the kit's files share: where this run keeps things, whose turn it is, and small helpers.
const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

// Written beside this file when the kit is put into a run (stage() in mwp/playtest.py).
const settings = JSON.parse(fs.readFileSync(path.join(__dirname, "settings.json"), "utf8"));
const WORKSPACE = path.join(settings.run, "workspace");
const STATE = path.join(settings.run, "tmp", "playtest");   // the server and the turns: shared by every agent in the run
const PORTS = (process.env.PLAYTEST_PORTS || settings.ports.join(",")).split(",").map(Number).filter(Boolean);
const TMP = path.join(settings.run, "tmp");                 // what the server has at /tmp/
let own = TMP;
try {
  own = fs.realpathSync(process.env.TMPDIR || TMP);         // the same, unless the harness gave its agents folders of their own
} catch {}
const SHOTS = path.join(own, "shots");

const sleep = (ms) => new Promise((done) => setTimeout(done, ms));

// The promise's result, or an error saying why once ms have passed. Nothing in the kit waits without a limit.
function within(promise, ms, why) {
  let timer;
  const late = new Promise((_, no) => {
    timer = setTimeout(() => no(new Error(why)), ms);
  });
  return Promise.race([promise, late]).finally(() => clearTimeout(timer));
}

// Asks a page something. Playwright's own evaluate() counts as the player clicking, and then a page could start its sound
// or lock the pointer when on a player's Mac it couldn't yet.
const sessions = new WeakMap();

async function ask(page, expression, ms, why) {
  const answer = async () => {
    if (!sessions.has(page)) sessions.set(page, page.context().newCDPSession(page));
    const session = await sessions.get(page);
    const { result, exceptionDetails: wrong } = await session.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
    if (wrong) throw new Error((wrong.exception && wrong.exception.description) || wrong.text);
    return result.value;
  };
  return within(answer(), ms, why);
}

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8"));
  } catch {
    return null;
  }
}

function remove(file) {
  try {
    fs.unlinkSync(file);
  } catch {}
}

// ---------- turns ----------
// Several agents share a run, so some things are done by only so many at once. Everyone who wants a turn makes a file and
// keeps it locked, and the oldest files have the turns. macOS lets go of a lock when its process ends, however it ends,
// so a killed process never blocks the others. (Asking whether a process number is still in use wouldn't do: one sandbox
// can't ask about a process in another, and numbers are used again.)

const { O_CREAT, O_EXCL, O_NONBLOCK, O_RDONLY, O_RDWR } = fs.constants;
const SHLOCK = 0x10;    // macOS's O_SHLOCK and O_EXLOCK, which Node has no names for: open a file and lock it in one step
const EXLOCK = 0x20;
const NEW_MS = 2000;    // a file this new may not have its lock yet

function locked(file) {
  try {
    fs.closeSync(fs.openSync(file, O_RDONLY | O_NONBLOCK | SHLOCK));
    return false;
  } catch (e) {
    return e.code === "EAGAIN";
  }
}

function turns(kind) {
  const dir = path.join(STATE, kind);
  let names = [];
  try {
    names = fs.readdirSync(dir);
  } catch {}
  const held = [];
  for (const name of names) {
    const file = path.join(dir, name);
    const st = fs.statSync(file, { bigint: true, throwIfNoEntry: false });
    if (!st) continue;
    const ms = Date.now() - Number(st.birthtimeMs);
    if (ms > NEW_MS && !locked(file)) {
      remove(file);
      continue;
    }
    held.push({ file, pid: parseInt(name, 10), at: st.birthtimeNs, ino: st.ino, seconds: Math.round(ms / 1000),
      what: (readJson(file) || {}).what || "something" });
  }
  return held.sort((a, b) => (a.at === b.at ? (a.ino < b.ino ? -1 : 1) : a.at < b.at ? -1 : 1));
}

function newTurn(dir, what) {
  for (let tries = 1; ; tries++) {
    const file = path.join(dir, process.pid + "-" + crypto.randomBytes(4).toString("hex"));
    try {
      const fd = fs.openSync(file, O_CREAT | O_EXCL | O_RDWR | O_NONBLOCK | EXLOCK, 0o600);
      fs.writeSync(fd, JSON.stringify({ what }));
      return { file, fd };
    } catch (e) {
      if (e.code !== "EAGAIN" || tries > 9) throw e;   // somebody looked at it before it had its lock, so make another
    }
  }
}

// Waits for one of the `most` turns of this kind and returns the function that gives it back. waiting(turns ahead) is
// called once if there's a wait. Fails after waitMs.
async function takeTurn(kind, most, { waitMs, what = "", waiting = () => {}, late }) {
  const dir = path.join(STATE, kind);
  fs.mkdirSync(dir, { recursive: true });
  const { file, fd } = newTurn(dir, what);
  let given = false;
  const giveBack = () => {
    if (given) return;
    given = true;
    process.off("exit", giveBack);
    remove(file);
    fs.closeSync(fd);
  };
  process.on("exit", giveBack);
  const until = Date.now() + waitMs;
  let sure = false;
  let told = false;
  for (;;) {
    const all = turns(kind);
    const place = all.findIndex((t) => t.file === file);
    if (place < 0) {
      giveBack();
      throw new Error("the run's playtest folder was cleared while this was waiting for its turn; try again");
    }
    if (place < most) {
      if (sure) return giveBack;
      sure = true;   // look twice: a file made at the same moment may not have been listed yet
      await sleep(30);
      continue;
    }
    sure = false;
    if (!told) waiting(all.slice(0, place));
    told = true;
    if (Date.now() > until) {
      giveBack();
      throw new Error(late(all.slice(0, place)));
    }
    await sleep(200);
  }
}

module.exports = { PORTS, SHOTS, STATE, TMP, WORKSPACE, ask, readJson, remove, settings, sleep, takeTurn, turns, within };
