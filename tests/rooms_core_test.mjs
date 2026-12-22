// Tests the rules of a multiplayer room (site-worker/rooms-core.js), run with macOS's built-in JavaScript engine:
//   /System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc -m tests/rooms_core_test.mjs
// The clock is pretend and every player has a mailbox, so each check says exactly who was sent what.
import { RoomCore, LIMITS, CODE, cleanName } from "../site-worker/rooms-core.js";

let passed = 0, failed = 0;
function check(name, fn) {
  try { const r = fn(); if (r === false) throw new Error("returned false"); passed++; print("ok   " + name); }
  catch (e) { failed++; print("FAIL " + name + ": " + e.message); }
}
function same(got, want, what) {
  const a = JSON.stringify(got), b = JSON.stringify(want);
  if (a !== b) throw new Error((what ? what + ": " : "") + "got " + String(a).slice(0, 300) + ", expected " + String(b).slice(0, 300));
  return true;
}

// A room with pretend connections. broken lists players whose connection throws when it's written to.
function table() {
  const t = { time: 1000000, mail: {}, closed: {}, broken: {} };
  t.core = new RoomCore({
    send: function (id, text) {
      if (t.broken[id]) throw new Error("the socket is gone");
      (t.mail[id] = t.mail[id] || []).push(JSON.parse(text));
    },
    close: function (id, code, reason) { t.closed[id] = [code, reason]; },
    now: function () { return t.time; },
  });
  t.join = function (id, options) { return t.core.join(id, options || { name: id }); };
  t.send = function (id, message) { t.core.receive(id, JSON.stringify(message)); };
  // What a player has been sent since this was last asked.
  t.read = function (id) { const m = t.mail[id] || []; t.mail[id] = []; return m; };
  t.clear = function () { t.mail = {}; };
  return t;
}
function full(n, options) {
  const t = table();
  for (let i = 1; i <= n; i++) t.join("p" + i, options);
  t.clear();
  return t;
}
const kinds = (messages) => messages.map((m) => m.t).join(" ");

check("the limits and the code pattern are the ones the other parts were promised", () =>
  same(LIMITS, { players: 8, message: 8192, state: 4096, world: 65536, perSecond: 40, burst: 80, idleMs: 300000,
    sessionMs: 7200000, name: 24 }) && same(String(CODE), "/^[a-z0-9][a-z0-9-]{0,31}$/"));

// ---------- joining ----------

check("the first player is welcomed as the host of an empty room", () => {
  const t = table();
  return same(t.core.size, 0) && same(t.join("a", { name: "Ada", max: 4 }), true) && same(t.core.size, 1)
    && same(t.read("a"), [{ t: "welcome", you: "a", host: "a", players: [{ id: "a", name: "Ada", s: null }], world: {},
      now: 1000000, max: 4 }]);
});
check("the next one hears about everybody, and everybody else hears about them", () => {
  const t = table();
  t.join("a", { name: "Ada" });
  t.join("b", { name: "Bo" });
  t.clear();
  t.join("c", { name: "Cy" });
  const joined = [{ t: "join", p: { id: "c", name: "Cy", s: null } }];
  const w = t.read("c");
  return same(t.read("a"), joined) && same(t.read("b"), joined) && same(kinds(w), "welcome")
    && same(w[0].players.map((p) => p.id), ["a", "b", "c"]) && same([w[0].you, w[0].host], ["c", "a"]);
});
check("a late joiner gets everyone's latest state and the shared world", () => {
  const t = full(2);
  t.send("p1", { t: "state", s: { x: 1 } });
  t.send("p1", { t: "state", s: { x: 2 } });
  t.send("p2", { t: "world", w: { score: 3, door: { open: true }, gone: 1 } });
  t.send("p1", { t: "world", w: { gone: null } });
  t.clear();
  t.join("late");
  const w = t.read("late")[0];
  return same(w.players.map((p) => p.s), [{ x: 2 }, null, null]) && same(w.world, { score: 3, door: { open: true } });
});
check("names are trimmed, cleaned and cut, and an empty one becomes Player", () => {
  const t = table();
  t.join("a", { name: "  <b>Ada\u0000\u202e</b>\n " });
  return same(t.read("a")[0].players[0].name, "bAda/b")
    && same(["", "   ", "<>", undefined, null, 7, {}].map(cleanName), Array(7).fill("Player"))
    && same(cleanName("x".repeat(60)), "x".repeat(24)) && same(cleanName("a".repeat(23) + " b"), "a".repeat(23));
});
check("a name is cut between characters, never through the middle of one", () =>
  same(Array.from(cleanName("\u{1f680}".repeat(40))).length, 24) && same(cleanName("\u{1f680}".repeat(40)), "\u{1f680}".repeat(24)));

// ---------- full rooms and max ----------

check("the ninth player is told the room is full and closed with 4001, and nobody else notices", () => {
  const t = full(8);
  return same(t.join("p9"), false) && same(t.read("p9"), [{ t: "full" }]) && same(t.closed, { p9: [4001, "full"] })
    && same(t.core.size, 8) && same(t.read("p1"), []) && same(t.read("p8"), []);
});
check("the first player's max is the room's; what later ones ask for changes nothing", () => {
  const t = table();
  t.join("a", { name: "a", max: 2 });
  return same(t.join("b", { name: "b", max: 8 }), true) && same(t.read("b")[0].max, 2) && same(t.join("c", { max: 8 }), false);
});
check("max is a whole number from 2 to 8, and 8 when it isn't said", () => {
  const asked = [[2, 2], ["4", 4], [8, 8], [1, 2], [0, 2], [-5, 2], [99, 8], ["5.9", 5], ["lots", 8], ["", 8], [null, 8],
    [undefined, 8], [NaN, 8], [Infinity, 8]];
  return asked.every(function (pair) {
    const t = table();
    t.join("a", { name: "a", max: pair[0] });
    return same(t.read("a")[0].max, pair[1], "max " + pair[0]);
  });
});
check("a place that comes free can be taken", () => {
  const t = full(2, { max: 2 });
  t.core.leave("p1");
  return same(t.join("new"), true) && same(t.core.size, 2);
});
check("an empty room forgets its world and its max", () => {
  const t = full(2, { max: 2 });
  t.send("p1", { t: "world", w: { score: 9 } });
  t.core.leave("p1");
  t.core.leave("p2");
  t.join("new", { name: "new" });
  const w = t.read("new")[0];
  return same([w.world, w.max, w.host, w.players.length], [{}, 8, "new", 1]);
});

// ---------- leaving, and the host ----------

check("the host is whoever has been there longest, and it moves on when they go", () => {
  const t = full(3);
  t.core.leave("p1");
  const first = [{ t: "host", id: "p2" }, { t: "leave", id: "p1" }];
  if (!same(t.read("p2"), first) || !same(t.read("p3"), first)) return false;
  t.join("p1");
  if (!same(t.read("p1")[0].host, "p2", "someone who returns goes to the back")) return false;
  t.clear();
  t.core.leave("p2");
  return same(t.read("p3"), [{ t: "host", id: "p3" }, { t: "leave", id: "p2" }]);
});
check("someone other than the host leaving doesn't change the host", () => {
  const t = full(3);
  t.core.leave("p2");
  return same(t.read("p1"), [{ t: "leave", id: "p2" }]) && same(t.read("p3"), [{ t: "leave", id: "p2" }]) && same(t.read("p2"), []);
});
check("leaving twice, or without ever joining, does nothing", () => {
  const t = full(2);
  t.core.leave("p2");
  t.clear();
  t.core.leave("p2");
  t.core.leave("nobody");
  t.core.leave(undefined);
  return same(t.read("p1"), []) && same(t.core.size, 1);
});
check("a message from someone who has left goes nowhere", () => {
  const t = full(2);
  t.core.leave("p2");
  t.clear();
  t.send("p2", { t: "msg", m: "boo" });
  t.send("nobody", { t: "world", w: { a: 1 } });
  t.join("late");
  return same(kinds(t.read("p1")), "join") && same(t.read("late")[0].world, {});
});

// ---------- a host who isn't looking ----------

check("a host whose page is hidden hands over at once, and doesn't take the role back", () => {
  const t = full(3);
  t.send("p1", { t: "away", away: true });
  const moved = [{ t: "host", id: "p2" }];
  if (!same(t.read("p1"), moved) || !same(t.read("p2"), moved) || !same(t.read("p3"), moved)) return false;
  t.send("p1", { t: "away", away: false });
  t.send("p3", { t: "away", away: true });
  return same(t.read("p2"), [], "nothing changes when they're back, or when someone else hides") && same(t.core.size, 3);
});
check("a hidden page still gets everything", () => {
  const t = full(2);
  t.send("p1", { t: "away", away: true });
  t.clear();
  t.send("p2", { t: "state", s: 1 });
  t.send("p2", { t: "msg", m: 2, to: "p1" });
  t.send("p2", { t: "world", w: { a: 3 } });
  return same(kinds(t.read("p1")), "state msg world");
});
check("a host on their own stays the host while hidden, and whoever comes next takes over, world and all", () => {
  const t = full(1);
  t.send("p1", { t: "world", w: { tower: 7 } });
  t.send("p1", { t: "away", away: true });
  if (!same(kinds(t.read("p1")), "world")) return false;
  t.join("friend");
  const w = t.read("friend");
  return same(kinds(w), "welcome") && same([w[0].host, w[0].world], ["friend", { tower: 7 }])
    && same(t.read("p1"), [{ t: "join", p: { id: "friend", name: "friend", s: null } }, { t: "host", id: "friend" }]);
});
check("when everybody is hidden the role stays put, and the first one back gets it", () => {
  const t = full(3);
  for (const id of ["p2", "p3", "p1"]) t.send(id, { t: "away", away: true });
  if (!same(t.read("p2"), [])) return false;
  t.send("p3", { t: "away", away: false });
  return same(t.read("p1"), [{ t: "host", id: "p3" }]);
});
check("a host who goes silent for 45 seconds is passed over at the next tick", () => {
  const t = full(2);
  t.time += 44000;
  t.send("p2", { t: "ping", c: 1 });
  t.clear();
  t.core.tick();
  if (!same(t.read("p2"), [])) return false;
  t.time += 1000;
  t.core.tick();
  if (!same(t.read("p2"), [{ t: "host", id: "p2" }]) || !same(t.core.size, 2)) return false;
  t.send("p1", { t: "ping", c: 1 });
  t.core.tick();
  return same(kinds(t.read("p1")), "host pong", "back, but not the host");
});
check("pings are enough to stay the host", () => {
  const t = full(2);
  for (let i = 0; i < 40; i++) { t.time += 15000; for (const id of ["p1", "p2"]) t.send(id, { t: "ping", c: i }); t.core.tick(); }
  return same(kinds(t.read("p2")).indexOf("host"), -1);
});
check("a hidden page gives up its place after a minute when others are looking, and after ten when nobody is", () => {
  const hide = (n, ms) => {
    const t = full(2);
    for (let i = 1; i <= n; i++) t.send("p" + i, { t: "away", away: true });
    for (let at = 0; at < ms; at += 10000) {
      t.time += 10000;
      for (const id of ["p1", "p2"]) t.send(id, { t: "ping", c: 1 });
      if (at % 60000 === 0) t.send("p1", { t: "away", away: true });   // saying it again doesn't start it again
      t.core.tick();
    }
    return [t.core.size, t.closed];
  };
  return same(hide(1, 50000), [2, {}]) && same(hide(1, 60000), [1, { p1: [4002, "away"] }])
    && same(hide(2, 590000), [2, {}]) && same(hide(2, 600000), [0, { p1: [4002, "away"], p2: [4002, "away"] }]);
});
check("only the word true means away", () => {
  const t = full(2);
  for (const away of [undefined, null, 0, 1, "true", {}, []]) t.send("p1", { t: "away", away: away });
  return same(t.read("p2"), []);
});

// ---------- the same page coming back ----------

check("a key gives the same id every time, in any room, and different keys different ids", () => {
  const a = table().core.idFor("the first page's key"), b = table().core.idFor("the first page's key");
  const other = table().core.idFor("another page's key");
  return same(a, b) && a !== other && /^p[0-9a-z]{1,7}$/.test(a) && /^p[0-9a-z]{1,7}$/.test(other);
});
check("without a key every id is new", () => {
  const core = table().core, seen = {};
  for (const key of [undefined, null, "", "short", "x".repeat(65), 7, {}]) seen[core.idFor(key)] = true;
  return same(Object.keys(seen).length, 7);
});
check("an id in use is only given again to the page with its key", () => {
  const t = table();
  const id = t.core.idFor("a key nobody knows");
  t.core.join(id, { name: "Ada", key: "a key nobody knows" });
  if (!same(t.core.idFor("a key nobody knows"), id)) return false;
  t.core.leave(id);
  t.core.join(id, { name: "Eve", key: "somebody else's key" });
  return t.core.idFor("a key nobody knows") !== id;
});
check("a page back before its old connection was missed carries on as the same player", () => {
  const t = table();
  const key = "ada's page, 1234";
  t.core.join("ada", { name: "Ada", max: 2, key: key });
  t.join("bo");
  t.send("ada", { t: "state", s: { x: 5 } });
  t.send("ada", { t: "world", w: { score: 1 } });
  t.clear();
  const back = t.core.join("ada", { name: "Ada", max: 2, key: key });
  const w = t.read("ada");
  return same(back, true, "in, though the room is full") && same(t.read("bo"), [], "the others see nothing")
    && same(kinds(w), "welcome") && same([w[0].host, w[0].world, w[0].players[0].s], ["ada", { score: 1 }, { x: 5 }])
    && same(t.core.size, 2) && same(t.closed, {});
});
check("...even when they were the only one there, so the world is kept", () => {
  const t = table();
  t.core.join("ada", { name: "Ada", max: 3, key: "ada's page, 1234" });
  t.send("ada", { t: "world", w: { score: 1 } });
  t.clear();
  t.core.join("ada", { name: "Ada", max: 5, key: "ada's page, 1234" });
  const w = t.read("ada")[0];
  return same([w.world, w.max], [{ score: 1 }, 3]);
});
check("a hidden page that connects again is there again", () => {
  const t = table();
  t.core.join("ada", { name: "Ada", key: "ada's page, 1234" });
  t.send("ada", { t: "away", away: true });
  t.core.join("ada", { name: "Ada", key: "ada's page, 1234" });
  t.join("bo");
  return same(t.read("bo")[0].host, "ada");
});

// ---------- messages ----------

check("a state goes to everyone else, whole", () => {
  const t = full(3);
  t.send("p1", { t: "state", s: { x: 1.5, y: [1, "é", null], on: true } });
  const want = [{ t: "state", id: "p1", s: { x: 1.5, y: [1, "é", null], on: true } }];
  return same(t.read("p2"), want) && same(t.read("p3"), want) && same(t.read("p1"), []);
});
check("a state can be any JSON value", () => {
  const t = full(2);
  for (const s of [0, "", false, null, [], "here"]) t.send("p1", { t: "state", s: s });
  return same(t.read("p2").map((m) => m.s), [0, "", false, null, [], "here"]);
});
check("an event goes to everyone else, or only to the player it's for", () => {
  const t = full(3);
  t.send("p1", { t: "msg", m: { boom: 1 } });
  t.send("p1", { t: "msg", m: "psst", to: "p3" });
  t.send("p1", { t: "msg", m: "all", to: null });
  return same(t.read("p2"), [{ t: "msg", from: "p1", m: { boom: 1 } }, { t: "msg", from: "p1", m: "all" }])
    && same(t.read("p3").map((m) => m.m), [{ boom: 1 }, "psst", "all"]) && same(t.read("p1"), []);
});
check("an event for someone who isn't there goes to nobody", () => {
  const t = full(2);
  for (const to of ["p9", "", 0, 1, true, {}, [], ["p2"], "constructor", "__proto__"]) t.send("p1", { t: "msg", m: 1, to: to });
  return same(t.read("p2"), []) && same(t.read("p1"), []);
});
check("a player can send an event to themselves, so asking the host works for the host too", () => {
  const t = full(2);
  t.send("p1", { t: "msg", m: "me", to: "p1" });
  return same(t.read("p1"), [{ t: "msg", from: "p1", m: "me" }]) && same(t.read("p2"), []);
});
check("a ping gets the room's clock and its own mark back", () => {
  const t = full(2);
  t.time = 1000123;
  t.send("p1", { t: "ping", c: 42.5 });
  t.send("p1", { t: "ping" });
  t.send("p1", { t: "ping", c: "x".repeat(5000) });
  return same(t.read("p1"), [{ t: "pong", c: 42.5, now: 1000123 }, { t: "pong", c: null, now: 1000123 },
    { t: "pong", c: null, now: 1000123 }]) && same(t.read("p2"), []);
});

// ---------- the shared world ----------

check("world changes merge key by key, null deletes, and everyone hears, the sender too", () => {
  const t = full(2);
  t.send("p1", { t: "world", w: { a: 1, b: { c: 2 } } });
  t.send("p2", { t: "world", w: { b: { d: 3 }, a: null, never: null, e: false } });
  const want = [{ t: "world", from: "p1", w: { a: 1, b: { c: 2 } } },
    { t: "world", from: "p2", w: { b: { d: 3 }, a: null, never: null, e: false } }];
  if (!same(t.read("p1"), want) || !same(t.read("p2"), want)) return false;
  t.join("late");
  return same(t.read("late")[0].world, { b: { d: 3 }, e: false });
});
check("two players changing the same key at once end up with the same world", () => {
  const t = full(2);
  const copies = { p1: {}, p2: {} };
  t.send("p1", { t: "world", w: { flag: "red" } });
  t.send("p2", { t: "world", w: { flag: "blue" } });
  for (const id of ["p1", "p2"]) for (const m of t.read(id)) Object.assign(copies[id], m.w);
  return same(copies.p1, { flag: "blue" }) && same(copies.p2, copies.p1);
});
check("a world that isn't an object is ignored", () => {
  const t = full(2);
  for (const w of [null, 1, "x", true, [1, 2], undefined, {}]) t.send("p1", { t: "world", w: w });
  return same(t.read("p1"), []) && same(t.read("p2"), []);
});
check("keys that already mean something to JavaScript are kept as ordinary data", () => {
  const t = full(1);
  t.send("p1", { t: "world", w: { constructor: 1, toString: 2, hasOwnProperty: 3, "": 4 } });
  t.join("late");
  const w = t.read("late")[0].world;
  return same(Object.keys(w).sort(), ["", "constructor", "hasOwnProperty", "toString"]);
});

// ---------- limits ----------

const inside = (limit, wrap) => "x".repeat(limit - wrap);   // fills the limit exactly, with wrap bytes around it
check("a message of 8192 bytes passes and one more is dropped, with an error to its sender only", () => {
  const t = full(2);
  const most = JSON.stringify({ t: "msg", m: inside(8192, 18) });
  if (!same(most.length, 8192)) return false;
  t.core.receive("p1", most);
  if (!same(t.read("p2").length, 1)) return false;
  t.send("p1", { t: "msg", m: inside(8192, 18) + "x" });
  return same(t.read("p2"), []) && same(t.read("p1"), [{ t: "error", why: "message too big: the limit is 8192 bytes" }]);
});
check("sizes are counted in bytes, not characters", () => {
  const t = full(2);
  t.send("p1", { t: "msg", m: "é".repeat(4087) });         // 2 bytes each, and 18 around them: exactly 8192
  t.send("p1", { t: "msg", m: "漢".repeat(2724) });        // 3 bytes each: 8190
  t.send("p1", { t: "msg", m: "\u{1f680}".repeat(2043) });   // 4 bytes each: 8190
  if (!same(t.read("p2").length, 3)) return false;
  t.send("p1", { t: "msg", m: "é".repeat(4088) });
  t.send("p1", { t: "msg", m: "漢".repeat(2725) });
  t.send("p1", { t: "msg", m: "\u{1f680}".repeat(2044) });
  return same(t.read("p2").length, 0);
});
check("a state of 4096 bytes passes; a bigger one is dropped and the old one kept", () => {
  const t = full(2);
  t.send("p1", { t: "state", s: inside(4096, 2) });
  if (!same(t.read("p2").length, 1)) return false;
  t.send("p1", { t: "state", s: inside(4096, 2) + "x" });
  if (!same(t.read("p2"), []) || !same(t.read("p1"), [{ t: "error", why: "state too big: the limit is 4096 bytes" }])) return false;
  t.join("late");
  return same(t.read("late")[0].players[0].s.length, 4094);
});
check("the world stops at 65536 bytes; a change that would pass it is refused whole", () => {
  const t = full(2);
  for (let i = 0; i < 8; i++) { t.send("p1", { t: "world", w: { ["k" + i]: "x".repeat(8000) } }); t.time += 1000; }
  t.clear();
  t.send("p1", { t: "world", w: { small: 1, big: "x".repeat(1700) } });
  if (!same(t.read("p1"), [{ t: "error", why: "the shared world is full: the limit is 65536 bytes" }]) || !same(t.read("p2"), [])) return false;
  t.join("late");
  const w = t.read("late")[0].world;
  return same(Object.keys(w).length, 8) && same("small" in w, false) && JSON.stringify(w).length <= 65536;
});
check("the world can be filled to exactly its limit, and freed again", () => {
  const t = full(1);
  const add = (key, n) => { t.time += 1000; t.send("p1", { t: "world", w: { [key]: "x".repeat(n) } }); };
  for (let i = 0; i < 8; i++) add("k" + i, 8000);
  t.join("probe");
  const used = JSON.stringify(t.read("probe")[0].world).length;
  t.core.leave("probe");
  t.clear();
  add("last", 65536 - used - 10);          // ,"last":"" is 10 bytes
  if (!same(kinds(t.read("p1")), "world")) return false;
  add("l", 1);
  if (!same(kinds(t.read("p1")), "error")) return false;
  t.send("p1", { t: "world", w: { k0: null, l: "fits now" } });
  if (!same(kinds(t.read("p1")), "world")) return false;
  t.join("late");
  return same(t.read("late")[0].world.l, "fits now");
});
check("changing a key counts its new size, not both", () => {
  const t = full(1);
  for (let i = 0; i < 200; i++) { t.time += 1000; t.send("p1", { t: "world", w: { same: "x".repeat(8000) + i } }); }
  return same(kinds(t.read("p1")).indexOf("error"), -1);
});
check("a burst of 80 messages passes, the rest is dropped, and there's one error a second", () => {
  const t = full(2);
  for (let i = 0; i < 300; i++) t.send("p1", { t: "msg", m: i });
  if (!same(t.read("p2").length, 80)) return false;
  if (!same(t.read("p1"), [{ t: "error", why: "too many messages: the limit is 40 a second" }])) return false;
  t.time += 999;
  for (let i = 0; i < 100; i++) t.send("p1", { t: "msg", m: i });
  if (!same([t.read("p2").length, t.read("p1").length], [39, 0])) return false;
  t.time += 1;
  for (let i = 0; i < 100; i++) t.send("p1", { t: "msg", m: i });
  return same([t.read("p2").length, t.read("p1").length], [1, 1]);
});
check("40 messages a second can go on for ever, and 60 a second gets 40 through", () => {
  const t = full(2);
  for (let i = 0; i < 4000; i++) { t.time += 25; t.send("p1", { t: "msg", m: i }); }
  if (!same([t.read("p2").length, t.read("p1").length], [4000, 0])) return false;
  for (let i = 0; i < 3600; i++) { t.time += 1000 / 60; t.send("p1", { t: "msg", m: i }); }
  const got = t.read("p2").length;
  return got >= 2400 && got <= 2480;
});
check("one player's flood doesn't use up another's allowance", () => {
  const t = full(3);
  for (let i = 0; i < 500; i++) t.send("p1", { t: "msg", m: i });
  t.clear();
  t.send("p2", { t: "msg", m: "hello" });
  return same(t.read("p3"), [{ t: "msg", from: "p2", m: "hello" }]);
});
check("things that aren't messages use up the allowance too", () => {
  const t = full(2);
  for (let i = 0; i < 40; i++) { t.core.receive("p1", new Uint8Array(4)); t.core.receive("p1", "nonsense"); }
  t.send("p1", { t: "msg", m: "late" });
  return same(t.read("p2"), []) && same(kinds(t.read("p1")), "error");
});
check("a connection that floods without end is closed with 4008", () => {
  const t = full(2);
  for (let i = 0; i < 5079; i++) t.send("p1", { t: "msg", m: i });
  if (!same([t.closed, t.core.size], [{}, 2])) return false;
  t.send("p1", { t: "msg", m: "one more" });
  return same([t.closed, t.core.size], [{ p1: [4008, "flooding"] }, 1]) && same(kinds(t.read("p2").slice(-2)), "host leave");
});
check("a clock that steps back doesn't take away or give messages", () => {
  const t = full(2);
  t.time -= 3600000;
  for (let i = 0; i < 100; i++) t.send("p1", { t: "msg", m: i });
  return same(t.read("p2").length, 80);
});

// ---------- input that isn't a message ----------

check("anything malformed is ignored without a word", () => {
  const t = full(2);
  const bad = ["", " ", "null", "1", "\"state\"", "[]", "{}", "{", "{\"t\":}", "{\"t\":\"state\"}", "{\"t\":\"msg\"}",
    "{\"t\":\"world\"}", "{\"t\":\"nope\",\"s\":1}", "{\"t\":[\"state\"],\"s\":1}", "{\"t\":{\"x\":1}}", "{\"T\":\"state\",\"s\":1}",
    "[{\"t\":\"state\",\"s\":1}]", "\u0000", "undefined", "{\"t\":\"welcome\",\"you\":\"p2\"}", "{\"t\":\"host\",\"id\":\"p1\"}"];
  for (const text of bad) t.core.receive("p1", text);
  return same(t.read("p1"), []) && same(t.read("p2"), []) && same(t.core.size, 2);
});
check("anything that isn't text is ignored", () => {
  const t = full(2);
  for (const data of [undefined, null, 0, 1, true, {}, [], new ArrayBuffer(8), new Uint8Array(3), { t: "msg", m: 1 }]) t.core.receive("p1", data);
  return same(t.read("p1"), []) && same(t.read("p2"), []);
});
check("something nested as deep as a message allows can't break the room", () => {
  const t = full(2);
  const deep = "[".repeat(4000) + "]".repeat(4000);
  t.core.receive("p1", "{\"t\":\"msg\",\"m\":" + deep + "}");
  t.core.receive("p1", "{\"t\":\"state\",\"s\":" + "[".repeat(2000) + "]".repeat(2000) + "}");
  t.core.receive("p1", "{\"t\":\"world\",\"w\":{\"deep\":" + deep + "}}");
  t.clear();
  t.send("p1", { t: "msg", m: "still here" });
  return same(t.read("p2"), [{ t: "msg", from: "p1", m: "still here" }]);
});
check("__proto__ keys are taken out at every depth, and change nothing", () => {
  const t = full(2);
  t.core.receive("p1", "{\"t\":\"state\",\"s\":{\"__proto__\":{\"bad\":1},\"x\":1,\"in\":[{\"__proto__\":{\"bad\":1},\"y\":2}]}}");
  t.core.receive("p1", "{\"t\":\"world\",\"w\":{\"__proto__\":{\"bad\":1},\"ok\":{\"\\u005f_proto__\":{\"bad\":1},\"z\":3}}}");
  t.core.receive("p1", "{\"t\":\"msg\",\"m\":{\"a\":{\"__proto__\":null}}}");
  t.core.receive("p1", "{\"t\":\"world\",\"w\":{\"__proto__\":1}}");
  t.core.receive("p1", "{\"__proto__\":{\"t\":\"msg\",\"m\":1}}");
  const m = t.read("p2");
  t.join("late");
  const w = t.read("late")[0];
  return same(m.map((x) => x.s || x.w || x.m), [{ x: 1, in: [{ y: 2 }] }, { ok: { z: 3 } }, { a: {} }])
    && same([w.players[0].s, w.world], [{ x: 1, in: [{ y: 2 }] }, { ok: { z: 3 } }])
    && ({}).bad === undefined && !Object.keys(w.world).includes("__proto__");
});
check("\"__proto__\" as a word, not a key, is left alone", () => {
  const t = full(2);
  t.send("p1", { t: "msg", m: ["__proto__", { say: "__proto__", quote: "\"__proto__\":1" }] });
  return same(t.read("p2")[0].m, ["__proto__", { say: "__proto__", quote: "\"__proto__\":1" }]);
});

// ---------- time limits ----------

check("five minutes without a message ends a connection, and any message at all prevents it", () => {
  const t = full(3);
  t.time += 299999;
  t.core.tick();
  if (!same(t.core.size, 3)) return false;
  t.send("p2", { t: "ping", c: 1 });
  t.core.receive("p3", "nonsense");
  t.clear();
  t.time += 1;
  t.core.tick();
  return same(t.closed, { p1: [4002, "idle"] }) && same(t.core.size, 2)
    && same(t.read("p2"), [{ t: "host", id: "p2" }, { t: "leave", id: "p1" }]);
});
check("two hours ends a connection however busy it is", () => {
  const t = full(2);
  t.time += 3600000;
  t.join("later");
  for (let i = 0; i < 119; i++) { t.time += 30000; for (const id of ["p1", "p2", "later"]) t.send(id, { t: "ping", c: i }); t.core.tick(); }
  if (!same([t.closed, t.core.size], [{}, 3])) return false;
  t.time += 30000;
  for (const id of ["p1", "p2", "later"]) t.send(id, { t: "ping", c: 0 });
  t.core.tick();
  return same(t.closed, { p1: [4003, "connected too long"], p2: [4003, "connected too long"] }) && same(t.core.size, 1);
});
check("everyone going idle at once empties the room", () => {
  const t = full(8);
  t.send("p1", { t: "world", w: { a: 1 } });
  t.time += 300000;
  t.core.tick();
  t.core.tick();
  if (!same([t.core.size, Object.keys(t.closed).length], [0, 8])) return false;
  t.clear();
  t.join("new");
  return same(t.read("new")[0].world, {});
});

// ---------- broken connections ----------

check("a player whose connection fails doesn't stop the others getting theirs", () => {
  const t = full(4);
  t.broken.p2 = true;
  t.send("p1", { t: "state", s: 1 });
  t.send("p1", { t: "msg", m: 2 });
  t.send("p1", { t: "world", w: { a: 3 } });
  t.join("p5");
  t.core.leave("p1");
  const want = "state msg world join host leave";
  return same(kinds(t.read("p3")), want) && same(kinds(t.read("p4")), want) && same(t.core.size, 4);
});
check("a newcomer whose connection fails at once leaves no trace", () => {
  const t = table();
  t.core = new RoomCore({
    send: function (id, text) { if (id === "bad") { t.core.leave("bad"); throw new Error("gone"); } (t.mail[id] = t.mail[id] || []).push(JSON.parse(text)); },
    close: function () {}, now: function () { return t.time; },
  });
  t.core.join("a", {});
  t.clear();
  const joined = t.core.join("bad", {});
  return same([joined, t.core.size], [false, 1]) && same(kinds(t.read("a")).indexOf("join"), -1);
});
check("a close that throws doesn't matter, for a full room or an idle player", () => {
  const t = table();
  t.core = new RoomCore({ send: function () {}, close: function () { throw new Error("already closed"); }, now: function () { return t.time; } });
  t.core.join("a", { max: 2 });
  t.core.join("b", {});
  if (!same(t.core.join("c", {}), false)) return false;
  t.time += 300000;
  t.core.tick();
  return same(t.core.size, 0);
});
check("a close that reports back at once, as some servers do, counts once", () => {
  const t = table();
  t.core = new RoomCore({
    send: function (id, text) { (t.mail[id] = t.mail[id] || []).push(JSON.parse(text)); },
    close: function (id) { t.core.leave(id); }, now: function () { return t.time; },
  });
  t.core.join("a", {});
  t.core.join("b", {});
  t.time += 299000;
  t.send("b", { t: "ping", c: 1 });
  t.clear();
  t.time += 1000;
  t.core.tick();
  return same(t.read("b"), [{ t: "host", id: "b" }, { t: "leave", id: "a" }]);
});

// ---------- a room under random fire ----------

check("20,000 random messages: everyone agrees on the world, who is here and who the host is, and nothing throws", () => {
  const t = table();
  let seed = 7;
  const rnd = (n) => { seed = (Math.imul(seed, 1103515245) + 12345) >>> 0; return (seed >>> 8) % n; };
  const worlds = {}, hosts = {}, here = {}, seen = { host: 0, leave: 0, join: 0 };
  const apply = (id) => {
    for (const m of t.read(id)) {
      if (m.t in seen) seen[m.t] += 1;
      if (m.t === "welcome") { worlds[id] = m.world; hosts[id] = m.host; here[id] = m.players.map((p) => p.id); }
      if (m.t === "host") {
        if (!here[id].includes(m.id)) throw new Error("a host nobody was told about");
        hosts[id] = m.id;
      }
      if (m.t === "join") here[id].push(m.p.id);
      if (m.t === "leave") here[id] = here[id].filter((p) => p !== m.id);
      if (m.t === "world") for (const k of Object.keys(m.w)) { if (m.w[k] === null) delete worlds[id][k]; else worlds[id][k] = m.w[k]; }
    }
  };
  const values = [null, 1, "x", { a: [1] }, "y".repeat(3000), "é".repeat(900), false];
  for (let i = 0; i < 20000; i++) {
    t.time += rnd(60);
    const id = "p" + rnd(10);
    const what = rnd(20);
    if (what === 0) t.join(id);
    else if (what === 1) t.core.leave(id);
    else if (what === 2) t.core.tick();
    else if (what === 17) t.send(id, { t: "away", away: rnd(2) === 0 });
    else if (what < 5) t.core.receive(id, "{\"t\":\"world\",\"w\":{\"k" + rnd(40) + "\":" + "[".repeat(rnd(4)) + "}}");
    else if (what < 16) t.send(id, { t: "world", w: { ["k" + rnd(40)]: values[rnd(7)], ["k" + rnd(40)]: values[rnd(7)] } });
    else t.send(id, { t: ["state", "msg", "ping", "nope"][rnd(4)], s: values[rnd(7)], m: values[rnd(7)], to: rnd(2) ? "p" + rnd(10) : undefined });
    for (let p = 0; p < 10; p++) apply("p" + p);
  }
  for (let p = 0; p < 10 && t.core.size >= 8; p++) t.core.leave("p" + p);
  t.core.join("probe", {});
  for (let p = 0; p < 10; p++) apply("p" + p);
  const w = t.read("probe")[0];
  const others = w.players.map((p) => p.id).filter((id) => id !== "probe");
  const sorted = (o) => JSON.stringify(Object.keys(o).sort().map((k) => [k, o[k]]));
  return others.length > 1 && seen.host > 50 && seen.leave > 50 && others.every((id) => same(sorted(worlds[id]), sorted(w.world), id)
    && same(hosts[id], w.host, id) && same(here[id], w.players.map((p) => p.id), id));
});

print("\n" + passed + " passed, " + failed + " failed");
if (failed) throw new Error("tests failed");
