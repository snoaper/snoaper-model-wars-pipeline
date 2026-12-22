"use strict";
// require("playtest").open(): a browser with a page for each player. `playtest look` uses it, and so can any script that
// plays the build by itself. README.md is the guide.
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { SHOTS, WORKSPACE, ask, settings, sleep, takeTurn, within } = require("./kit");
const { Problems, follow } = require("./problems");
const keys = require("./keys");
const pointerLock = require("./pointerlock");
const server = require("./server");
const watch = require("./watch");

const BROWSERS = 2;              // open at once in a run: its agents share one Mac
const WAIT_MS = 3 * 60 * 1000;   // for one of those two
const LOAD_MS = 30 * 1000;       // for a page to load
const ANSWER_MS = 20 * 1000;     // for a page to do anything else that's asked of it
const LIMIT_S = 5 * 60;          // a browser is closed after this, unless its script asks for longer
const LIMIT_MOST_S = 15 * 60;
const PLAYERS = 8;               // as many as a room holds
const SHEET = 1536;              // a film's width in pixels: about as much as a model sees of one picture
const CAPTION = 20;              // the strip under each of its pictures, for the time: on the picture it would hide a score
const ROOM = /^[a-z0-9][a-z0-9-]{0,31}$/;
const ARGS = [
  "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist",   // WebGL, drawn on the CPU
  "--mute-audio",
  "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE localhost , EXCLUDE 127.0.0.1",   // there are no other sites here
];
const STUCK = "the page isn't answering: its script may be stuck in a loop";
const IN_PAGE = "(() => { const kit = {}; Object.defineProperty(window, '__playtest', { value: kit }); ("
  + pointerLock + ")(kit); (" + watch + ")(kit); })();";   // before any of the page's own code

// ---------- what to open ----------

function sizeOf(size) {
  const m = /^(\d+)\s*[x×,]\s*(\d+)$/i.exec(size && typeof size === "object" ? size.width + "x" + size.height : String(size));
  const [width, height] = m ? [+m[1], +m[2]] : [0, 0];
  if (Math.min(width, height) < 100 || Math.max(width, height) > 4096) {
    throw new Error('the size must be like "1280x720", from 100 to 4096 pixels each way');
  }
  return { width, height };
}

// The page to open when none is named: the one the finished build opens with (entry_page in mwp/package.py).
function firstPage() {
  const pages = fs.readdirSync(WORKSPACE).filter((n) => /\.html?$/i.test(n)).sort();
  const index = pages.find((n) => n.toLowerCase() === "index.html");
  if (index || pages.length === 1) return index || pages[0];
  throw new Error(pages.length ? "there's no index.html, so say which page: " + pages.join(", ") : "there's no page in the workspace yet");
}

function isFile(file) {
  try {
    return fs.statSync(file).isFile();
  } catch {
    return false;
  }
}

// A page by its file name (from this folder or the top of the workspace) or its address on this Mac, with any ?query.
// Gives { url }, or { served }: the part after http://localhost:<port>/ of a page the run's server has.
function find(page, asFile) {
  if (/^https?:/i.test(page || "")) {
    const url = new URL(page);
    if (!["localhost", "127.0.0.1", "[::1]"].includes(url.hostname)) throw new Error("only pages on this Mac can be opened, not " + page);
    return { url: url.href };
  }
  const [, name, query] = /^([^?#]*)(.*)$/s.exec(page || "");
  const tries = name ? [path.resolve(name), path.join(WORKSPACE, name)] : [path.join(WORKSPACE, firstPage())];
  const file = tries.flatMap((f) => [f, path.join(f, "index.html")]).find(isFile);
  if (!file) throw new Error("there's no page called " + name);
  if (asFile) return { url: pathToFileURL(file).href + query };
  const place = server.placeOf(file);
  if (!place) throw new Error(name + " is outside the workspace and $TMPDIR, so the run's server doesn't have it");
  return { served: place + query };
}

// ---------- opening it ----------

// The pipes and processes that could keep this process going: its own output's, the browser's, and any the script starts.
const PIPES = /^(PipeWrap|ProcessWrap)$/;
const pipes = () => process.getActiveResourcesInfo().filter((r) => PIPES.test(r)).length;
const OUTPUT = [process.stdout, process.stderr] && pipes();   // counted from now on: they're only opened when they're first used

// How many things a script has asked a page, or its context, to tell it about.
const listeners = (o) => o.eventNames().reduce((n, event) => n + o.listenerCount(event), 0)
  + (o._bindings ? o._bindings.size : 0) + (o._routes ? o._routes.length : 0);

/**
 * Opens a page in a browser of its own, once for each player.
 *   page     a file in the workspace or $TMPDIR (index.html if left out), or an address on this Mac
 *   players  how many, each with its own page and storage (1)
 *   size     of each page ("1280x720")
 *   room     the room's code; several players get a new room by default, and false opens the page without one
 *   file     true opens the file itself (file://), as someone who has downloaded the build would
 *   limit    seconds until the browser is closed whatever happens (300, at most 900)
 */
async function open(options = {}) {
  const { page = null, players = 1, room = null, file = false, limit = LIMIT_S } = options;
  const size = sizeOf(options.size || "1280x720");
  if (!Number.isInteger(players) || players < 1 || players > PLAYERS) throw new Error("players must be a whole number from 1 to " + PLAYERS);
  if (room && !ROOM.test(room)) throw new Error('a room\'s code is up to 32 lower-case letters, digits and dashes, not "' + room + '"');
  if (!(limit > 0 && limit <= LIMIT_MOST_S)) throw new Error("the limit must be from 1 to " + LIMIT_MOST_S + " seconds");
  const target = options.served ? { served: options.served } : find(page, file);
  const who = (turns) => turns.slice(0, BROWSERS).map((t) => t.what + ", for " + t.seconds + " s").join("; ");
  const giveBack = await takeTurn("browsers", BROWSERS, {
    waitMs: WAIT_MS,
    what: options.what || path.basename(process.argv[1] || "a script"),
    waiting: (ahead) => console.error("playtest: this run already has " + BROWSERS + " browsers open (" + who(ahead) + "), so this one waits "
      + "its turn, for up to 3 minutes."),
    late: (ahead) => "still no turn after 3 minutes: the run's " + BROWSERS + " browsers are in use (" + who(ahead) + "). Close one and try again.",
  });
  try {
    return await start({ target, players, size, room, limit, giveBack, onLimit: options.onLimit });
  } catch (e) {
    giveBack();
    throw e;
  }
}

async function start({ target, players, size, room, limit, giveBack, onLimit }) {
  const web = target.served ? await server.ensure() : null;
  const code = room || (room !== false && players > 1 ? "play-" + crypto.randomBytes(3).toString("hex") : null);
  const url = new URL(target.url || web.url + target.served);
  if (code) url.searchParams.set("room", code);
  const { chromium } = require(settings.core);
  const before = pipes();
  const browser = await chromium.launch({
    executablePath: settings.browser, headless: true, chromiumSandbox: false, args: ARGS, timeout: 60000,
    handleSIGINT: false, handleSIGTERM: false, handleSIGHUP: false,
  }).catch((e) => {
    throw new Error("the browser didn't start: " + String(e.message).split("\n")[0]);
  });
  const problems = new Problems();
  const log = [];
  const pages = [];
  const urls = [];
  const look = crypto.randomBytes(6).toString("hex");
  const ours = pipes() - before;
  const usual = new WeakMap();   // the listeners each page and context has from the kit and from playwright-core
  let pid = null;

  // ----- closing it, on every way out -----
  // However this process ends, its browser goes too: playwright-core kills it on the way out, and if this process is
  // itself killed outright, the browser sees its control pipe close and leaves.
  const signals = ["SIGINT", "SIGTERM", "SIGHUP"];
  const onSignal = (name) => process.exit(128 + os.constants.signals[name]);
  for (const s of signals) process.on(s, onSignal);
  let closed = null;
  const close = () => (closed = closed || (async () => {
    problems.off = true;
    clearTimeout(limitTimer);
    clearInterval(overTimer);
    await within(browser.close(), 8000, "slow").catch(() => {
      try {
        process.kill(-pid, "SIGKILL");   // it leads its own group of processes
      } catch {}
    });
    for (const s of signals) process.off(s, onSignal);
    giveBack();
  })());
  const limitTimer = setTimeout(() => {
    if (onLimit) onLimit();
    else {
      console.error("playtest: this browser has been open for " + limit + " seconds, so the script is stopped here. Call close() when "
        + "you've finished, or give open() a longer limit (at most " + LIMIT_MOST_S + ").");
    }
    process.exit(1);
  }, limit * 1000);
  limitTimer.unref();
  // A script that ends without close() would sit here until the limit, kept going by nothing but its browser: no timer, no
  // process of its own, no call that's waiting for the browser's answer, and nothing it listens for in a page. (_connection,
  // _bindings and _routes are playwright-core's own; its version is pinned.)
  let idle = 0;
  const overTimer = setInterval(() => {
    const calls = browser._connection && browser._connection._callbacks;
    const listening = browser.contexts().some((c) => [c, ...c.pages()].some((o) => listeners(o) > (usual.get(o) || 0)));
    const over = calls && !calls.size && !listening && pipes() <= OUTPUT + ours && process.getActiveResourcesInfo().every((r) => PIPES.test(r));
    idle = over ? idle + 1 : 0;
    if (idle < 3) return;
    console.error("playtest: the script has ended without close(), so its browser is closed now.");
    close();
  }, 1000);
  overTimer.unref();

  // Opens the page as one more player, after the ones already there. Returns their number.
  const enter = async () => {
    const context = await browser.newContext({ viewport: size });
    if (web) await context.grantPermissions(["clipboard-read", "clipboard-write"]);   // a player's own click allows these
    // A page opened with no room code uses the public room. This keeps that room to the players of this look (server.js).
    if (web && !code) await context.addCookies([{ name: "playtest", value: look, domain: "localhost", path: "/", httpOnly: true }]);
    await context.addInitScript({ content: IN_PAGE });
    const p = await context.newPage();
    p.setDefaultTimeout(ANSWER_MS);
    const i = pages.push(p) - 1;
    urls.push(url.href);
    const waitingFor = follow(p, i + 1, url.href, problems, log);
    for (const o of [context, p]) usual.set(o, listeners(o));
    await p.goto(url.href, { waitUntil: "load", timeout: LOAD_MS }).catch((e) => {
      const files = waitingFor();
      problems.add(i + 1, "not loaded", !/Timeout/.test(e.message) ? String(e.message).split("\n")[0]
        : "the page hadn't finished loading after " + LOAD_MS / 1000 + " seconds: "
          + (files.length ? "still waiting for " + files.join(", ") : "its script may be stuck in a loop"));
    });
    return i;
  };

  const player = (i) => {
    if (!pages[i]) throw new Error("there's no player " + i + ": the first is 0, and there " + (pages.length === 1 ? "is 1" : "are " + pages.length));
    return pages[i];
  };
  const drawn = (i, seconds) => ask(player(i), "__playtest.read(" + Number(seconds) * 1000 + ")", ANSWER_MS, STUCK);
  const picture = (name, i, ending) => {
    fs.mkdirSync(SHOTS, { recursive: true });
    const plain = String(name).replace(/\.(png|jpe?g)$/i, "").replace(/[^\w.-]+/g, "-").slice(0, 80) || "shot";
    return path.join(SHOTS, plain + (pages.length > 1 ? "-p" + (i + 1) : "") + ending);
  };

  const game = {
    pages, urls, room: code, server: web ? web.url + "build/" : null, log, close,

    /** One more player, who comes late, in the same room. Returns their number, for shot(), keys() and the rest. */
    async join() {
      if (pages.length > PLAYERS) throw new Error("that's enough players: a room holds " + PLAYERS + ", and one more has found it full");
      return enter();
    },

    /** A picture of player i's page. Returns its path. */
    async shot(name = "shot", i = 0) {
      const to = picture(name, i, ".png");
      await player(i).screenshot({ path: to, timeout: ANSWER_MS, animations: "allow", caret: "initial" }).catch((e) => {
        throw new Error("no picture: " + (/Timeout/.test(e.message) ? "the page didn't draw one within " + ANSWER_MS / 1000 + " seconds"
          : String(e.message).split("\n")[0]));
      });
      return to;
    },

    /** The next few seconds of player i's page as one sheet of small pictures, so motion can be judged. Returns its path. */
    async film({ seconds = 4, frames = 12, name = "film", started = () => {} } = {}, i = 0) {
      const p = player(i);
      if (!(seconds > 0 && seconds <= 60) || !Number.isInteger(frames) || frames < 2 || frames > 30) {
        throw new Error("a film is up to 60 seconds long, in 2 to 30 frames");
      }
      const columns = Math.min(frames, size.width >= size.height ? 4 : 6);
      const width = Math.min(Math.floor(SHEET / columns), size.width);
      const height = Math.round((width * size.height) / size.width);
      let last = null;
      const onFrame = (f) => {
        last = f.data;
      };
      await within(p.screencast.start({ size: { width, height }, quality: 85, onFrame }), ANSWER_MS, STUCK);
      for (let waited = 0; !last && waited < ANSWER_MS; waited += 20) await sleep(20);   // even a still page gives one frame
      started();
      const moments = [];
      const from = Date.now();
      for (let k = 0; last && k < frames; k++) {
        await sleep(Math.max(0, from + (k * seconds * 1000) / (frames - 1) - Date.now()));
        moments.push({ at: (Date.now() - from) / 1000, jpeg: last });
      }
      await within(p.screencast.stop(), ANSWER_MS, STUCK).catch(() => {});
      if (!moments.length) throw new Error("no film: the page drew nothing within " + ANSWER_MS / 1000 + " seconds");
      return sheet(browser, moments, { columns, width, height, to: picture(name, i, ".jpg") });
    },

    /** Plays the keyboard and mouse as player i: "KeyW 2s, Space, KeyW+ShiftLeft 1s, wait 0.5s, click 640 360". */
    async keys(text, i = 0) {
      await keys.play(player(i), keys.parse(text));
    },

    /** What has gone wrong so far: [{ player, kind, text, where, count }]. Players are numbered from 1 here. */
    problems: () => problems.list(),

    /** Frames a second in player i's page, over the last seconds. */
    fps: async (i = 0, seconds = 2) => (await drawn(i, seconds)).fps,

    /** The drawing in player i's page over the last seconds: { calls, triangles, mostCalls, mostTriangles, canvas, ... }. */
    drawing: async (i = 0, seconds = 2) => (await drawn(i, seconds)).drawing,
  };

  try {
    const session = await browser.newBrowserCDPSession();
    pid = (await session.send("SystemInfo.getProcessInfo")).processInfo.find((p) => p.type === "browser").id;
    await session.detach();
    for (let i = 0; i < players; i++) await enter();   // one after the other, so the first is the room's host
    return game;
  } catch (e) {
    await close();
    throw e;
  }
}

// Several pictures on one sheet, each with its time. The browser puts them together, on a page of its own.
async function sheet(browser, moments, { columns, width, height, to }) {
  const rows = Math.ceil(moments.length / columns);
  const context = await browser.newContext({ viewport: { width: columns * width, height: rows * (height + CAPTION) } });
  try {
    const page = await context.newPage();
    const cells = moments.map((m) => "<div><img src='data:image/jpeg;base64," + m.jpeg.toString("base64") + "'><b>" + m.at.toFixed(1) + " s</b></div>");
    await page.setContent("<style>body{margin:0;display:grid;grid-template-columns:repeat(" + columns + "," + width + "px);background:#111}"
      + "img{display:block;width:100%;height:" + height + "px}"
      + "b{display:block;height:" + CAPTION + "px;padding-left:6px;font:600 13px/" + CAPTION + "px system-ui;color:#fff}</style>" + cells.join(""),
    { timeout: ANSWER_MS });
    await page.screenshot({ path: to, type: "jpeg", quality: 88, timeout: ANSWER_MS });
    return to;
  } finally {
    await within(context.close(), 5000, "slow").catch(() => {});
  }
}

module.exports = { open };
