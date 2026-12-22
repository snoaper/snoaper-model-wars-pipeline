// A pretend world for testing rooms: pages running the real starters/rooms.js, the real Durable Object (room.js), and a
// network between them that can be slow, cut, refused or silent. There's one clock, and it only moves when a test says
// so, which makes minutes pass at once and every run the same. Used by rooms_client_test.mjs and rooms_guide_test.mjs.
import { Room } from "../site-worker/room.js";

const EPOCH = 1766400000000;   // what the pretend clock says at 0
const realRandom = Math.random;

// ---------- the clock, and everything waiting for it ----------

export const world = { time: 0, tasks: [], order: 0, rooms: new Map(), links: [], down: false, silent: false, tries: 0, dropNext: null };

function later(owner, delay, run, net) {
  const task = { at: world.time + Math.max(0, delay), order: world.order++, owner: owner, run: run, net: !!net };
  world.tasks.push(task);
  return task;
}

function cancel(task) {
  const i = world.tasks.indexOf(task);
  if (i >= 0) world.tasks.splice(i, 1);
}

// Lets time pass, running what falls due in order. A frozen page's tasks wait until it thaws, and then its timers run
// before what came over the network: the order that catches code giving up on an answer that's already there.
function before(a, aDue, b, bDue) {
  if (aDue !== bDue) return aDue < bDue;
  if (aDue > a.at && bDue > b.at && a.net !== b.net) return b.net;
  return a.at !== b.at ? a.at < b.at : a.order < b.order;
}
export function pass(ms) {
  const end = world.time + ms;
  drainMicrotasks();
  for (;;) {
    let next = null, due = Infinity;
    for (const t of world.tasks) {
      const at = Math.max(t.at, t.owner ? t.owner.frozenUntil : 0);
      if (at > end || (next && !before(t, at, next, due))) continue;
      next = t;
      due = at;
    }
    if (!next) break;
    cancel(next);
    world.time = Math.max(world.time, due);
    next.run();
    drainMicrotasks();
  }
  world.time = end;
}

function timers(owner) {
  return {
    setTimeout: function (fn, ms) { return later(owner, Math.max(1, Math.trunc(ms || 0)), fn); },     // as browsers do
    setInterval: function (fn, ms) {
      const handle = { task: null };
      const again = function () { handle.task = later(owner, ms, function () { again(); fn(); }); };
      again();
      return handle;
    },
    clear: function (h) { if (h) cancel(h.task || h); },
  };
}

// ---------- what macOS's engine doesn't have ----------

class Params {
  constructor(text) {
    this.pairs = String(text || "").replace(/^\?/, "").split("&").filter(Boolean).map(function (p) {
      const i = p.indexOf("=");
      const word = function (s) { return decodeURIComponent(s.replace(/\+/g, " ")); };
      return i < 0 ? [word(p), ""] : [word(p.slice(0, i)), word(p.slice(i + 1))];
    });
  }
  get(name) { const p = this.pairs.find(function (q) { return q[0] === name; }); return p ? p[1] : null; }
  set(name, value) {
    const p = this.pairs.find(function (q) { return q[0] === name; });
    if (p) p[1] = String(value); else this.pairs.push([name, String(value)]);
  }
  toString() { return this.pairs.map(function (p) { return p.map(encodeURIComponent).join("="); }).join("&"); }
}
class Address {
  constructor(text, base) {
    const parse = function (s) { return /^([a-z]+:)\/\/([^/?#]*)([^?#]*)(\?[^#]*)?(#.*)?$/.exec(s); };
    let m = parse(text);
    if (!m) {
      const b = base && parse(base);
      if (!b) throw new TypeError("Invalid URL");
      m = parse(b[1] + "//" + b[2] + (b[3] || "/").replace(/[^/]*$/, "") + text);
    }
    this.protocol = m[1]; this.host = m[2]; this.pathname = m[3] || "/"; this.hash = m[5] || "";
    this.searchParams = new Params(m[4]);
  }
  get search() { const q = this.searchParams.toString(); return q && "?" + q; }
  get href() { return this.protocol + "//" + this.host + this.pathname + this.search + this.hash; }
}

// ---------- the server ----------

const server = timers(null);
globalThis.setInterval = server.setInterval;
globalThis.clearInterval = server.clear;
globalThis.URL = Address;
globalThis.Response = function (body, init) { this.status = init.status; this.webSocket = init.webSocket; };
Date.now = function () { return EPOCH + Math.round(world.time); };

// The two ends of a connection. Messages keep their order in each direction, whatever the delays do.
globalThis.WebSocketPair = function () {
  const link = { page: null, waiting: [], heard: {}, shut: false, lost: false, upAt: 0, downAt: 0 };
  world.links.push(link);
  link.toPage = function (event) {
    if (!link.page) { link.waiting.push(event); return; }
    if (link.lost) return;
    link.downAt = Math.max(link.downAt, world.time + link.page.owner.delay());
    later(link.page.owner, link.downAt - world.time, function () { if (!link.lost) link.page.arrive(event); }, true);
  };
  link.toServer = function (event) {
    if (link.lost) return;
    link.upAt = Math.max(link.upAt, world.time + link.page.owner.delay());
    later(null, link.upAt - world.time, function () {
      if (link.lost || (link.shut && event.type === "message")) return;
      if (event.type === "message" && world.dropNext && world.dropNext(event.data)) return;
      if (event.type === "close") link.shut = true;
      for (const fn of link.heard[event.type] || []) fn(event);
    }, true);
  };
  this[0] = link;
  this[1] = {
    accept: function () {},
    addEventListener: function (type, fn) { (link.heard[type] = link.heard[type] || []).push(fn); },
    send: function (text) {
      if (link.shut) throw new TypeError("Can't call WebSocket send() after close().");
      link.toPage({ type: "message", data: text });
    },
    close: function (code, reason) {
      if (link.shut) return;
      link.shut = true;
      link.toPage({ type: "close", code: code, reason: reason });
    },
  };
};

// The room at an address, as the Worker finds it: one object for each name.
function roomAt(url) {
  const u = new Address(url);
  if (!world.rooms.has(u.pathname)) world.rooms.set(u.pathname, new Room());
  return world.rooms.get(u.pathname);
}

// Cloudflare restarts the rooms: every connection drops, and what they remembered is gone.
export function restart() {
  world.rooms.clear();
  for (const link of world.links) {
    if (link.shut || link.lost || !link.page) continue;
    link.shut = true;
    link.toPage({ type: "close", code: 1006, reason: "" });
  }
  world.links = [];
}

// ---------- a page ----------

const source = read("site-worker/starters/rooms.js");
const NAMES = ["globalThis", "document", "location", "WebSocket", "performance", "Date", "setTimeout", "clearTimeout",
  "setInterval", "clearInterval", "crypto", "console", "URL", "URLSearchParams"];

// options: url, lag (ms one way), jitter (the most that's added; usually it's little, as on a real network), skew (how
// wrong its clock is), hidden, noSockets.
export function open(options) {
  const o = Object.assign({ url: "https://play.example/run-1/", lag: 20, jitter: 0, skew: 0, hidden: false }, options);
  const page = { frozenUntil: 0, console: [], sockets: [], lag: o.lag, jitter: o.jitter, stopped: 0, sentLog: [] };
  const born = world.time;
  page.delay = function () { return page.lag + Math.pow(Math.random(), 4) * page.jitter; };
  const heard = function () {
    const all = [];
    return {
      addEventListener: function (type, fn) { all.push([type, fn]); },
      removeEventListener: function (type, fn) { const i = all.findIndex(function (h) { return h[0] === type && h[1] === fn; }); if (i >= 0) all.splice(i, 1); },
      fire: function (type) { for (const h of all.slice()) if (h[0] === type) h[1]({ type: type }); },
      count: function () { return all.length; },
    };
  };
  const u = o.url.startsWith("blob:") ? { search: "" } : new Address(o.url);
  const win = page.window = heard();
  const doc = page.document = Object.assign(heard(), { hidden: o.hidden, baseURI: o.url });
  const t = timers(page);
  const performance = { now: function () { return world.time - born - page.stopped; } };

  // The browser's end of a connection.
  const WebSocket = page.WebSocket = function (url) {
    const socket = this;
    socket.owner = page;
    socket.url = url;
    socket.readyState = 0;
    page.sockets.push(socket);
    world.tries += 1;
    let link = null;
    const end = function (code) {
      if (socket.readyState === 3) return;
      socket.readyState = 3;
      if (socket.onclose) socket.onclose({ code: code });
    };
    socket.arrive = function (event) {
      if (socket.readyState > 1) return;
      if (event.type === "close") {
        if (event.code !== 1006) link.toServer({ type: "close", code: event.code });     // a browser answers a goodbye
        return end(event.code);
      }
      if (socket.onmessage) socket.onmessage({ data: event.data });
    };
    socket.send = function (text) {
      if (socket.readyState === 0) throw new Error("InvalidStateError");
      if (socket.readyState !== 1) return;
      page.sentLog.push([world.time, text]);
      link.toServer({ type: "message", data: text });
    };
    socket.close = function (code) {
      if (code !== undefined && code !== 1000 && !(code >= 3000 && code <= 4999)) throw new Error("InvalidAccessError");
      const was = socket.readyState;
      if (was > 1) return;
      socket.readyState = 2;
      if (link) link.toServer({ type: "close", code: code });
      later(page, page.delay(), function () { end(was === 0 ? 1006 : code); }, true);
    };
    later(null, page.delay() * 2, function () {       // the handshake
      if (world.silent) return;
      if (world.down) { later(page, page.delay(), function () { end(1006); }, true); return; }
      roomAt(url.replace(/^ws/, "http")).fetch({ url: url.replace(/^ws/, "http") }).then(function (res) {
        link = socket.link = res.webSocket;
        later(page, page.delay(), function () {
          if (socket.readyState !== 0) return link.toServer({ type: "close", code: 1006 });
          socket.readyState = 1;
        }, true);
        link.downAt = world.time + page.delay() + 0.01;
        link.page = socket;
        for (const event of link.waiting.splice(0)) link.toPage(event);
      });
    }, true);
  };

  const values = [win, doc, { href: o.url, search: u.search }, o.noSockets ? undefined : WebSocket, performance,
    { now: function () { return Date.now() + o.skew; } }, t.setTimeout, t.clear, t.setInterval, t.clear,
    { getRandomValues: function (a) { for (let i = 0; i < a.length; i++) a[i] = Math.floor(Math.random() * 256); return a; } },
    { error: function (...words) { page.console.push(words.map(String).join(" ")); } }, Address, Params];
  page.run = function (code, more) {
    const extra = more || {};
    return new Function(...NAMES, "Rooms", ...Object.keys(extra), code)(...values, win.Rooms, ...Object.values(extra));
  };
  page.timers = t;
  page.performance = performance;
  page.run(source);
  page.Rooms = win.Rooms;

  // What a person or a browser does to a page.
  page.hide = function () { doc.hidden = true; doc.fire("visibilitychange"); drainMicrotasks(); };
  page.show = function () { page.frozenUntil = 0; doc.hidden = false; doc.fire("visibilitychange"); drainMicrotasks(); };
  page.freeze = function (ms) { page.frozenUntil = ms === undefined ? Infinity : world.time + ms; };
  page.close = function () { win.fire("pagehide"); page.frozenUntil = Infinity; };
  page.unplug = function () { for (const s of page.sockets) if (s.link) s.link.lost = true; };   // the cable, with no goodbye
  page.drop = function () {                                                                      // both ends notice
    for (const s of page.sockets) {
      if (s.readyState !== 1 || s.link.shut) continue;
      const link = s.link;
      later(null, 0, function () { link.shut = true; for (const fn of link.heard.close || []) fn({ type: "close", code: 1006 }); }, true);
      later(page, 0, function () { s.arrive({ type: "close", code: 1006 }); }, true);
    }
  };
  return page;
}

// Joins and lets time pass until the game would start. Every event after that goes in room.log.
export function join(page, options) {
  let room = null, failed = null;
  const before = world.time;
  page.Rooms.join(options).then(function (r) { room = page.room = watch(r); page.took = world.time - before; }, function (e) { failed = e; });
  drainMicrotasks();
  for (let i = 0; i < 2000 && !room && !failed; i++) pass(10);
  if (failed) throw new Error("join was refused: " + failed);
  if (!room) throw new Error("join never resolved");
  return room;
}

function watch(room) {
  const log = [];
  const who = (p) => (p ? p.name : p);
  room.on("join", (p) => log.push("join " + who(p)));
  room.on("leave", (p) => log.push("leave " + who(p)));
  room.on("state", (p) => log.push("state " + who(p) + " " + JSON.stringify(p.state)));
  room.on("message", (m, p) => log.push("message " + who(p) + " " + JSON.stringify(m)));
  room.on("world", (w, p) => log.push("world " + who(p) + " " + JSON.stringify(w)));
  room.on("host", (p) => log.push("host " + who(p)));
  room.on("online", () => log.push("online"));
  room.on("offline", (why) => log.push("offline " + why));
  room.log = function () { return log.splice(0); };
  return room;
}

// A new world, with nothing left over from the last test. The same seed gives the same luck.
export function fresh(seed) {
  Object.assign(world, { time: 0, tasks: [], order: 0, rooms: new Map(), links: [], down: false, silent: false, tries: 0, dropNext: null });
  let s = (seed || 1) >>> 0;
  Math.random = seed === null ? realRandom : function () { s = (Math.imul(s, 1664525) + 1013904223) >>> 0; return s / 4294967296; };
}

// ---------- checking ----------

const count = { passed: 0, failed: 0 };
export function check(name, fn) {
  try {
    fresh(1);
    const r = fn();
    if (r === false) throw new Error("returned false");
    count.passed++;
    print("ok   " + name);
  } catch (e) {
    count.failed++;
    print("FAIL " + name + ": " + e.message + (e.stack ? "\n     " + String(e.stack).split("\n").slice(0, 3).join("\n     ") : ""));
  }
}
export function same(got, want, what) {
  const a = JSON.stringify(got), b = JSON.stringify(want);
  if (a !== b) throw new Error((what ? what + ": " : "") + "got " + String(a).slice(0, 500) + ", expected " + String(b).slice(0, 500));
  return true;
}
export function done() {
  print("\n" + count.passed + " passed, " + count.failed + " failed");
  if (count.failed) throw new Error("tests failed");
}
