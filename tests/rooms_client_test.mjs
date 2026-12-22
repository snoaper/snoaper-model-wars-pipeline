// Tests what a game uses to play together (site-worker/starters/rooms.js) against the real rooms (room.js and
// rooms-core.js), in the pretend world of rooms_world.mjs. Run with macOS's built-in JavaScript engine:
//   /System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc -m tests/rooms_client_test.mjs
import { world, pass, open, join, restart, fresh, check, same, done } from "./rooms_world.mjs";
import { LIMITS, CODE, RoomCore, cleanName } from "../site-worker/rooms-core.js";

const URL1 = "https://play.example/run-1/";
const names = (room) => Array.from(room.players.values(), (p) => p.name);
const sentBy = (page, type, from) => page.sentLog.filter((s) => s[0] >= (from || 0) && JSON.parse(s[1]).t === type);
// Some players in one room, all there and with their logs cleared.
function party(...who) {
  const pages = who.map((name) => { const p = open(); join(p, { room: "party", name: name }); return p; });
  pass(500);
  pages.forEach((p) => p.room.log());
  return pages;
}

// ---------- the file itself ----------

const source = read("site-worker/starters/rooms.js");
check("the file can be pasted into a page, or into a script's template string", () =>
  !/<\/script|<!--|`|\$\{/i.test(source) && (source.match(/globalThis\.\w+ = /g) || []).length === 1);
check("it never builds HTML", () => !/innerHTML|outerHTML|insertAdjacent|document\.write|\beval\b|new Function/.test(source));
check("its limits are the server's", () => {
  const mine = new Function("return " + /const LIMITS = (\{[^}]*\})/.exec(source)[1])();
  return same(Object.keys(mine).length, 6) && Object.keys(mine).every((k) => same(mine[k], LIMITS[k], k));
});
check("a name and an id are the same alone as on the server", () => {
  for (const n of [" <Ada>\u202e ", "\u{1f680}".repeat(30), "", "a\nb", "Zoë\u0000"]) {
    if (!same(join(open({ url: "file:///x" }), { name: n }).me.name, cleanName(n))) return false;
  }
  const core = new RoomCore({ send() {}, close() {}, now: () => 0 });
  world.down = true;
  for (let i = 0; i < 20; i++) {
    const page = open();
    const mine = join(page).me.id, key = /key=([0-9a-f]+)/.exec(page.sockets[0].url)[1];
    if (!same([mine, key.length], [core.idFor(key), 24])) return false;
  }
  return true;
});

// ---------- joining ----------

check("two players find each other", () => {
  const a = open(), b = open();
  const ada = join(a, { room: "tea", name: "Ada" });
  same(a.took <= 200, true, "joining takes a few round trips, not " + a.took + " ms");
  const bo = join(b, { room: "tea", name: "Bo" });
  pass(100);
  return same([ada.online, bo.online, ada.why, ada.code], [true, true, null, "tea"]) && same(names(ada), ["Ada", "Bo"])
    && same(names(bo), ["Ada", "Bo"]) && same(ada.log(), ["join Bo"]) && same([ada.isHost, bo.isHost], [true, false])
    && same(bo.host, ada.me.id) && ada.players.get(ada.me.id) === ada.me && bo.players.get(bo.me.id) === bo.me
    && same(ada.players.get(bo.me.id), { id: bo.me.id, name: "Bo", state: null })
    && a.Rooms.current === ada && same(open().Rooms.current, null);
});
check("the code comes from the options, then from ?room=, then it's the public room", () => {
  const code = (url, options) => { const p = open({ url: url }); return join(p, options).code + " " + /_rooms\/([^?]*)/.exec(p.sockets[0].url)[1]; };
  return same(code(URL1 + "?room=abc", { room: "xyz" }), "xyz xyz") && same(code(URL1 + "?a=1&room=ABC&b=2"), "abc abc")
    && same(code(URL1), "open open") && same(code(URL1 + "?room="), "open open") && same(code(URL1, "just-a-code"), "just-a-code just-a-code")
    && same(code(URL1, { room: 42 }), "42 42") && same(code(URL1, { room: "Ada's  Room!" }), "ada-s-room- ada-s-room-");
});
check("whatever is asked for, the code is one a room can have", () => {
  for (const room of ["-x", "a".repeat(99), "ÅÄÖ", "../../etc", "a/b?c#d", " ", "🚀🚀", "A--B", "x-", {}, [], true, NaN]) {
    const code = join(open(), { room: room }).code;
    if (!CODE.test(code)) throw new Error(JSON.stringify(room) + " became " + code);
  }
});
check("the room is beside the page, whatever the page is called", () => {
  const at = (url) => { const p = open({ url: url }); join(p, { room: "r" }); return p.sockets[0].url.split("?")[0]; };
  return same(at(URL1), "wss://play.example/run-1/_rooms/r") && same(at(URL1 + "a/b/game.html?x=1#y"), "wss://play.example/run-1/a/b/_rooms/r")
    && same(at("http://localhost:8000/"), "ws://localhost:8000/_rooms/r");
});
check("the link brings a friend straight here and keeps the rest of the address", () => {
  const a = open({ url: URL1 + "index.html?level=3&room=old&name=x%20y#top" });
  const ada = join(a, { room: "tea" });
  same(ada.link, URL1 + "index.html?level=3&room=tea&name=x%20y#top");
  const b = open({ url: ada.link });
  return same(join(b, { name: "Bo" }).code, "tea") && same(join(open({ url: URL1 })).link, URL1 + "?room=open");
});
check("when a public room is full the next one is used, and when all nine are, the game starts alone", () => {
  const codes = [];
  for (let i = 0; i < 19; i++) { const p = open(); const r = join(p, { name: "n" + i, max: 2 }); codes.push(r.code); if (i === 18) { same([r.online, r.why, r.isHost, r.players.size], [false, "full", true, 1]); same(p.took < 5000, true, "took " + p.took); } }
  return same(codes.slice(0, 18), [1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9].map((n) => (n === 1 ? "open" : "open-" + n)));
});
check("a full room that was asked for by name is waited for, playing alone until there's a place", () => {
  const [a, b] = [open(), open()];
  join(a, { room: "duel", name: "Ada", max: 2 }); join(b, { room: "duel", name: "Bo" });
  const c = open();
  const cy = join(c, { room: "duel", name: "Cy" });
  same([cy.online, cy.why, cy.code, c.took < 500], [false, "full", "duel", true]);
  pass(60000);
  same(cy.log(), []);
  a.close();
  pass(40000);
  return same([cy.online, cy.why], [true, null]) && same(cy.log(), ["online", "join Bo", "host Bo"]) && same(names(b.room), ["Bo", "Cy"]);
});
check("a page opened from disk plays alone at once, without trying to connect", () => {
  const p = open({ url: "file:///Users/x/index.html?room=abc" });
  const room = join(p, { name: "Ada" });
  pass(60000);
  return same([room.online, room.why, room.isHost, room.host === room.me.id, p.took < 50, p.sockets.length], [false, "no server", true, true, true, 0]);
});
check("so does a page without WebSockets, or without an address", () => {
  const p = open({ noSockets: true });
  const q = open({ url: "blob:https://play.example/1234" });
  return same([join(p).online, p.took < 50, join(q).online, q.took < 50], [false, true, false, true]);
});
check("where there's no server the game starts within two seconds, and the tries stop after about two minutes", () => {
  world.down = true;
  const p = open();
  const room = join(p, { name: "Ada" });
  same([room.online, room.why, p.took < 2000], [false, "no server", true]);
  pass(180000);
  const tries = world.tries;
  pass(3600000);
  return same([world.tries, tries <= 10, tries >= 8], [tries, true, true]) && same(room.log(), []);
});
check("a server that turns up while the game is being played alone is joined then, and the world comes along", () => {
  world.down = true;
  const room = join(open(), { name: "Ada", room: "late" });
  room.share({ score: 3 });
  room.set({ x: 1 });
  room.log();
  pass(3000);
  world.down = false;
  pass(20000);
  same([room.online, room.log()], [true, ["online"]]);
  const bo = join(open(), { name: "Bo", room: "late" });
  return same(bo.world, { score: 3 }) && same(bo.players.get(room.me.id).state, { x: 1 });
});
check("a server that accepts and then says nothing holds the game up for five seconds, no more", () => {
  world.silent = true;
  const p = open();
  const room = join(p);
  same(room.online, false);
  same(p.took >= 4500 && p.took <= 5600, true, "took " + p.took);
  world.silent = false;
  pass(20000);
  return same(room.online, true);
});
check("a page that freezes for ten seconds while it loads still finds the room that answered meanwhile", () => {
  const p = open();
  let room = null;
  p.Rooms.join({ name: "Ada" }).then((r) => { room = r; });
  p.freeze(10000);
  pass(10100);
  return same([room !== null, room && room.online], [true, true]);
});
check("...and one that keeps freezing doesn't give up on a live connection", () => {
  const p = open(), q = open();
  const room = join(p, { room: "slow" }), other = join(q, { room: "slow" });
  room.log(); other.log();
  for (let i = 0; i < 40; i++) { p.freeze(3000); pass(3050); }
  return same([room.online, room.log(), other.log(), p.sockets.length], [true, [], [], 1]);
});
check("join never fails, whatever it's given", () => {
  const strange = [undefined, null, 7, "", "x", true, [], {}, { name: {} }, { name: 5, max: "lots", room: null }, { max: {} }, { room: () => 1 }];
  for (const s of strange) if (!join(open(), s).online) throw new Error("not in for " + JSON.stringify(s));
});

// ---------- my state ----------

check("a state reaches everyone else, and only them", () => {
  const [a, b, c] = party("Ada", "Bo", "Cy");
  a.room.set({ x: 1.5, hat: "red", list: [1, null] });
  pass(100);
  const want = ["state Ada " + JSON.stringify({ x: 1.5, hat: "red", list: [1, null] })];
  return same(b.room.log(), want) && same(c.room.log(), want) && same(a.room.log(), []) && same(a.room.me.state.hat, "red")
    && same(b.room.players.get(a.room.me.id).state.x, 1.5);
});
check("set on every frame sends at most 20 a second, and the last one always arrives", () => {
  const [a, b] = party("Ada", "Bo");
  const from = world.time;
  for (let i = 1; i <= 600; i++) { a.room.set({ i: i }); pass(1000 / 60); }
  const n = sentBy(a, "state", from).length;
  same(n >= 170 && n <= 201, true, n + " in 10 seconds");
  pass(200);
  return same(b.room.players.get(a.room.me.id).state, { i: 600 });
});
check("a state that hasn't changed isn't sent again", () => {
  const [a] = party("Ada", "Bo");
  const from = world.time;
  for (let i = 0; i < 300; i++) { a.room.set({ x: 1, y: [2] }); pass(16); }
  return same(sentBy(a, "state", from).length, 1);
});
check("alone in a room, it's sent once every two seconds, and whoever comes gets the newest at once", () => {
  const a = open();
  const ada = join(a, { room: "quiet", name: "Ada" });
  const from = world.time;
  for (let i = 1; i <= 1230; i++) { ada.set({ i: i }); ada.share({ i: i }); pass(1000 / 60); }
  same(sentBy(a, "state", from).length <= 11 && sentBy(a, "world", from).length <= 11, true, "in 20 seconds");
  const bo = join(open(), { room: "quiet", name: "Bo" });
  pass(100);
  return same([bo.players.get(ada.me.id).state, bo.world], [{ i: 1230 }, { i: 1230 }]);
});
check("my state is a copy: changing the object afterwards changes nothing until it's set again", () => {
  const [a, b] = party("Ada", "Bo");
  const s = { x: 1 };
  a.room.set(s); s.x = 2; pass(100);
  same([a.room.me.state.x, b.room.players.get(a.room.me.id).state.x], [1, 1]);
  a.room.set(s); pass(100);
  return same(b.room.players.get(a.room.me.id).state.x, 2);
});
check("a state that's too big, or isn't data, is refused with a reason and the old one stays", () => {
  const [a, b] = party("Ada", "Bo");
  a.room.set({ x: 1 });
  const loop = {}; loop.loop = loop;
  a.room.set({ x: "y".repeat(5000) });
  pass(6000);
  a.room.set(loop);
  pass(6000);
  a.room.set({ n: 10n });
  pass(100);
  return same(a.room.me.state, { x: 1 }) && same(b.room.log(), ["state Ada {\"x\":1}"]) && same(a.console.length, 3)
    && /this state is 5008 bytes and the limit is 4096/.test(a.console[0]) && /plain data/.test(a.console[1]);
});

// ---------- messages ----------

check("a message reaches everyone else, or just the one it's for, by id or as the player", () => {
  const [a, b, c] = party("Ada", "Bo", "Cy");
  a.room.send({ boom: 1 });
  a.room.send("psst", b.room.me.id);
  a.room.send("hey", a.room.players.get(c.room.me.id));
  a.room.send("nobody", "p0");
  pass(100);
  return same(b.room.log(), ["message Ada {\"boom\":1}", "message Ada \"psst\""]) && same(c.room.log(), ["message Ada {\"boom\":1}", "message Ada \"hey\""])
    && same(a.room.log(), []);
});
check("asking the host works for everyone, the host too, online or alone", () => {
  const [a, b] = party("Ada", "Bo");
  for (const p of [a, b]) p.room.send({ take: "gem" }, p.room.host);
  pass(100);
  same(a.room.log().sort(), ["message Ada {\"take\":\"gem\"}", "message Bo {\"take\":\"gem\"}"]);
  const solo = join(open({ url: "file:///x" }), { name: "Solo" });
  let during = null;
  solo.on("message", () => { during = "handled"; });
  solo.send({ take: "gem" }, solo.host);
  same(during, null, "it comes after send has returned, as it does from a server");
  pass(1);
  return same(solo.log(), ["message Solo {\"take\":\"gem\"}"]);
});
check("a message to everyone while alone goes nowhere, and costs nothing", () => {
  const a = open();
  const ada = join(a, { room: "quiet" });
  const from = world.time;
  for (let i = 0; i < 100; i++) ada.send(i);
  pass(1000);
  return same([ada.log(), sentBy(a, "msg", from).length], [[], 0]);
});
check("too many messages are held back here, with a reason, and my state still flows", () => {
  const [a, b] = party("Ada", "Bo");
  const from = world.time;
  for (let i = 1; i <= 600; i++) { a.room.send({ i: i }); a.room.set({ i: i }); a.room.share({ i: i }); pass(1000 / 60); }
  pass(300);
  const log = b.room.log();
  const got = log.filter((l) => l.startsWith("message")).length, states = log.filter((l) => l.startsWith("state")).length;
  same(got >= 200 && got <= 245, true, got + " messages in 10 seconds");
  same(states >= 45, true, states + " states in 10 seconds");
  same([b.room.world.i, b.room.players.get(a.room.me.id).state.i], [600, 600]);
  same(a.sentLog.filter((s) => s[0] >= from).length <= 440, true, "all in all");
  return a.console.length > 0 && a.console.length <= 3 && a.console.every((l) => /more than 20 messages a second/.test(l));
});
check("nothing a game does with set, share and send gets it dropped by the room", () => {
  const [a, b] = party("Ada", "Bo");
  for (let i = 1; i <= 3000; i++) { a.room.set({ i: i }); a.room.share({ ["k" + (i % 7)]: i }); if (i % 2) a.room.send(i); pass(5 + (i % 23)); }
  pass(500);
  return same(a.console.filter((l) => /dropped/.test(l)), []) && same(a.room.world, b.room.world);
});
check("what's shared before a message is there when the message comes", () => {
  const [a, b] = party("Ada", "Bo");
  const seen = [];
  b.room.on("message", () => seen.push(b.room.world.score));
  for (let i = 1; i <= 20; i++) { a.room.share({ score: -i }); a.room.share({ score: i }); a.room.send("goal"); pass(100); }
  return same(seen, Array.from({ length: 20 }, (_, i) => i + 1));
});
check("a message that's too big, or to something that isn't a player, is refused with a reason", () => {
  const [a, b] = party("Ada", "Bo");
  a.room.send("x".repeat(8175)); pass(6000);
  a.room.send("x".repeat(8174)); pass(6000);
  a.room.send(1, 10n); pass(6000);
  a.room.send(1, () => 1); pass(6000);
  return same(b.room.log().length, 1) && same(a.console.length, 3) && /is 8193 bytes and the limit is 8192/.test(a.console[0]);
});

// ---------- the shared world ----------

check("sharing merges key by key, null deletes, and everybody hears it, me too", () => {
  const [a, b] = party("Ada", "Bo");
  a.room.share({ score: 1, door: { open: true } });
  same(a.room.world, { score: 1, door: { open: true } }, "here at once");
  pass(100);
  b.room.share({ door: null, by: "Bo", never: undefined });
  pass(100);
  const want = ["world Ada {\"score\":1,\"door\":{\"open\":true}}", "world Bo {\"door\":null,\"by\":\"Bo\"}"];
  return same(a.room.log(), want) && same(b.room.log(), want) && same(a.room.world, { score: 1, by: "Bo" }) && same(b.room.world, { score: 1, by: "Bo" });
});
check("someone who comes later has the whole world from the start", () => {
  const [a] = party("Ada", "Bo");
  a.room.share({ level: [1, 2, 3], startAt: 5 });
  pass(100);
  return same(join(open(), { room: "party" }).world, { level: [1, 2, 3], startAt: 5 });
});
check("sharing what's already so says and sends nothing", () => {
  const [a, b] = party("Ada", "Bo");
  a.room.share({ phase: "play" }); pass(100);
  const from = world.time;
  a.room.log(); b.room.log();
  for (let i = 0; i < 100; i++) { a.room.share({ phase: "play", nothing: null }); pass(16); }
  return same([a.room.log(), b.room.log(), sentBy(a, "world", from).length], [[], [], 0]);
});
check("the host's own copy never steps back while it shares on every frame", () => {
  const [a, b] = party("Ada", "Bo");
  a.lag = b.lag = 150; a.jitter = b.jitter = 60;
  let last = 0, back = 0, seen = 0, seenBack = 0;
  b.room.on("world", (w) => { if (w.n <= seen) seenBack++; seen = w.n; });
  for (let i = 1; i <= 900; i++) { a.room.share({ n: i }); if (a.room.world.n < last) back++; last = a.room.world.n; pass(1000 / 60); if (a.room.world.n < last) back++; }
  pass(1000);
  return same([back, seenBack, b.room.world.n], [0, 0, 900]);
});
check("two players who change one key at the same moment end up agreeing, whoever wins", () => {
  for (let seed = 1; seed <= 30; seed++) {
    const pages = party("Ada", "Bo", "Cy");
    pages.forEach((p, i) => { p.lag = 10 + 40 * ((seed + i) % 3); p.jitter = 50; });
    for (let i = 0; i < 40; i++) { pages[i % 3].room.share({ flag: i, ["k" + (i % 5)]: i % 4 ? i : null }); pass((i * seed * 7) % 60); }
    pass(1500);
    const sorted = (w) => JSON.stringify(Object.entries(w).sort());
    if (new Set(pages.map((p) => sorted(p.room.world))).size !== 1) throw new Error("seed " + seed + ": " + pages.map((p) => sorted(p.room.world)).join(" | "));
    pages.forEach((p) => p.close());
    pass(100);
  }
});
check("a claim two players make at once goes to the same one everywhere", () => {
  const [a, b, c] = party("Ada", "Bo", "Cy");
  a.room.share({ owner: "Ada" }); b.room.share({ owner: "Bo" });
  pass(300);
  return same(new Set([a, b, c].map((p) => p.room.world.owner)).size, 1);
});
check("changes close together go as one, 20 times a second at most", () => {
  const [a] = party("Ada", "Bo");
  const from = world.time;
  for (let i = 0; i < 600; i++) { a.room.share({ ["k" + (i % 10)]: i }); pass(1000 / 60); }
  const n = sentBy(a, "world", from).length;
  return same(n >= 150 && n <= 201, true, n + " in 10 seconds");
});
check("more than one message can hold is sent as several", () => {
  const [a, b] = party("Ada", "Bo");
  const big = {};
  for (let i = 0; i < 30; i++) big["part" + i] = "x".repeat(2000);
  a.room.share(big);
  pass(300);
  return same(b.room.world, big) && sentBy(a, "world").every((s) => s[1].length <= 8192) && same(a.console, []);
});
check("a value of exactly what a message can hold goes through; one byte more is refused here", () => {
  const [a, b] = party("Ada", "Bo");
  a.room.share({ k: "x".repeat(8192 - 20 - 4 - 2) });      // {"t":"world","w":{}} and "k": and the quotes
  pass(200);
  same([b.room.world.k.length, sentBy(a, "world")[0][1].length], [8166, 8192]);
  a.room.share({ k2: "x".repeat(8192 - 20 - 5 - 2 + 1) });
  return same("k2" in a.room.world, false) && same(a.console.length, 1) && /Split it over several keys/.test(a.console[0]);
});
check("a world that would pass 64 KB is refused with a reason, alone just as online", () => {
  const solo = open({ url: "file:///x" });
  join(solo);
  const [a, b] = party("Ada", "Bo");
  for (const p of [solo, a]) {
    for (let i = 0; i < 9; i++) { p.room.share({ ["k" + i]: "x".repeat(8000) }); pass(100); }
    same(Object.keys(p.room.world).length, 8);
    same(p.console.length, 1);
    p.room.share({ k0: null, small: 1 });
    same(p.room.world.small, 1);
  }
  pass(200);
  return same(Object.keys(b.room.world).sort(), Object.keys(a.room.world).sort());
});
check("a change that gets lost on the way is sent again until the room has it", () => {
  const [a, b] = party("Ada", "Bo");
  let lose = 2;
  world.dropNext = (text) => JSON.parse(text).t === "world" && lose-- > 0;
  a.room.share({ phase: "over" });
  pass(9000);
  return same([b.room.world, b.room.log()], [{ phase: "over" }, ["world Ada {\"phase\":\"over\"}"]]);
});
check("what's in the world is a copy, the same here as for the others", () => {
  const [a, b] = party("Ada", "Bo");
  class Vec { constructor() { this.x = 1; this.f = () => 1; } len() { return 1; } }
  const v = new Vec();
  a.room.share({ v: v }); v.x = 5; pass(100);
  return same([a.room.world.v, b.room.world.v, typeof a.room.world.v.len], [{ x: 1 }, { x: 1 }, "undefined"]);
});
check("share and set are safe from __proto__, and from things that aren't objects", () => {
  const [a, b] = party("Ada", "Bo");
  a.room.share(JSON.parse("{\"__proto__\":{\"bad\":1},\"ok\":{\"__proto__\":{\"bad\":1},\"x\":1}}"));
  a.room.set(JSON.parse("{\"__proto__\":{\"bad\":1},\"x\":1}"));
  for (const x of [null, undefined, 1, "x", [1], true]) a.room.share(x);
  pass(200);
  const s = b.room.players.get(a.room.me.id).state;
  return same([b.room.world, s, ({}).bad, b.room.world.bad, s.bad, a.room.world.bad], [{ ok: { x: 1 } }, { x: 1 }, undefined, undefined, undefined, undefined]);
});

// ---------- when the connection drops ----------

check("a player whose connection drops for a moment is back as the same player, and catches up", () => {
  const [a, b, c] = party("Ada", "Bo", "Cy");
  b.room.set({ hat: 1 }); pass(100);
  const id = b.room.me.id;
  [a, b, c].forEach((p) => p.room.log());
  world.down = true;
  b.drop();
  pass(50);
  same([b.room.online, b.room.why, b.room.log(), names(b.room)], [false, "lost", ["offline lost"], ["Ada", "Bo", "Cy"]]);
  a.room.set({ x: 9 }); a.room.share({ score: 7 });
  c.close();
  pass(1500);
  world.down = false;
  pass(3000);
  same([b.room.online, b.room.why, b.room.me.id], [true, null, id]);
  same(b.room.log(), ["online", "state Ada {\"x\":9}", "leave Cy", "world null {\"score\":7}"]);
  same(a.room.log(), ["leave Bo", "world Ada {\"score\":7}", "leave Cy", "join Bo", "state Bo {\"hat\":1}"]);
  return same(a.room.players.get(id), { id: id, name: "Bo", state: { hat: 1 } }) && a.room.players.get(id).id === id;
});
check("a cut cable nobody noticed: the page finds out itself, and the others never see it go", () => {
  const [a, b] = party("Ada", "Bo");
  a.room.share({ score: 1 }); a.room.set({ x: 1 }); pass(100);
  a.room.log(); b.room.log();
  a.unplug();
  pass(30000);
  same(a.room.log(), ["offline lost", "online"]);
  same([a.room.online, a.room.isHost, a.sockets.length], [true, true, 2]);
  a.room.share({ score: 2 }); pass(100);
  same(b.room.log(), ["state Ada {\"x\":1}", "world Ada {\"score\":2}"]);
  // Much later the server's network gives the old connection up too. By then it's nobody's.
  const old = a.sockets[0].link;
  same(old.shut, true, "the room closed it when they came back");
  for (const type of ["message", "error", "close"]) for (const fn of old.heard[type]) fn({ type: type, code: 1006, data: "{\"t\":\"msg\",\"m\":1}" });
  pass(100);
  return same(b.room.log(), []) && same(names(b.room), ["Ada", "Bo"]);
});
check("when the room itself restarts, the first one back puts the world back and nobody misses anything", () => {
  const pages = party("Ada", "Bo", "Cy");
  const [a, b, c] = pages;
  a.room.share({ score: 5, level: { seed: 42 } }); pages.forEach((p, i) => p.room.set({ i: i })); pass(200);
  const ids = pages.map((p) => p.room.me.id);
  pages.forEach((p) => p.room.log());
  restart();
  pass(5000);
  for (const p of pages) {
    same([p.room.online, p.room.world, names(p.room).sort()], [true, { score: 5, level: { seed: 42 } }, ["Ada", "Bo", "Cy"]]);
    same(Array.from(p.room.players.values(), (q) => [q.id, q.state.i]).sort(), ids.map((id, i) => [id, i]).sort());
  }
  const d = join(open(), { room: "party" });
  return same(d.world, { score: 5, level: { seed: 42 } }) && same(new Set(pages.map((p) => p.room.host)).size, 1);
});
check("a drop that lasts leaves me playing alone, and the room's world counts when I'm back", () => {
  const [a, b] = party("Ada", "Bo");
  a.room.share({ score: 1, mine: 1 }); pass(100);
  [a, b].forEach((p) => p.room.log());
  world.down = true;
  b.drop();
  pass(8000);
  same([b.room.log(), b.room.isHost, names(b.room)], [["offline lost", "host Bo", "leave Ada"], true, ["Bo"]]);
  b.room.share({ score: 100, extra: 1 });
  same(b.room.world.score, 100);
  a.room.share({ score: 2, mine: null });
  b.room.log();
  world.down = false;
  pass(35000);
  return same(b.room.log(), ["online", "join Ada", "host Ada", "world null {\"score\":2,\"mine\":null,\"extra\":null}"]) && same(b.room.world, { score: 2 })
    && same(a.room.world, { score: 2 });
});
check("what I shared during a short drop still counts, if I ran things and still do", () => {
  const [a, b] = party("Ada", "Bo");
  a.room.share({ score: 1 }); pass(100);
  a.unplug();
  pass(1000);
  a.room.share({ score: 2 });            // into a dead connection
  pass(24000);
  a.room.share({ score: 3 });
  pass(8000);
  return same([a.room.isHost, a.room.world, b.room.world], [true, { score: 3 }, { score: 3 }]);
});
check("...but not if somebody else has taken over", () => {
  const [a, b] = party("Ada", "Bo");
  a.room.share({ score: 1 }); pass(100);
  world.down = true;
  a.drop();
  pass(300);
  a.room.share({ score: 50 });
  same([a.room.isHost, b.room.isHost], [true, true]);
  b.room.share({ score: 2 });
  pass(1000);
  world.down = false;
  pass(4000);
  return same([a.room.isHost, b.room.isHost, a.room.world, b.room.world], [false, true, { score: 2 }, { score: 2 }]);
});
check("a player who doesn't run things keeps what they shared during a short drop", () => {
  const [a, b] = party("Ada", "Bo");
  world.down = true;
  b.drop();
  pass(300);
  b.room.share({ boScore: 4 });
  world.down = false;
  pass(4000);
  return same([a.room.world, b.room.world], [{ boScore: 4 }, { boScore: 4 }]);
});
check("trying again waits longer each time, and a returning server isn't met by everyone at once", () => {
  const pages = party("Ada", "Bo", "Cy", "Di");
  world.down = true;
  pages.forEach((p) => p.drop());
  const from = world.tries;
  pass(300000);
  const each = (world.tries - from) / 4;
  same(each >= 10 && each <= 20, true, each + " tries each in 5 minutes");
  const last = pages.map((p) => p.sockets.length);
  world.down = false;
  pass(45000);
  return pages.every((p) => p.room.online) && same(pages.map((p) => p.sockets.length), last.map((n) => n + 1));
});
check("a connection that keeps failing just after it opens isn't hammered", () => {
  const [a] = party("Ada");
  const from = world.tries;
  for (let i = 0; i < 300; i++) { pass(1000); a.drop(); }
  return same(world.tries - from <= 25, true, world.tries - from + " tries in 5 minutes");
});
check("after two hours the connection ends, and comes back when somebody touches something", () => {
  const [a, b] = party("Ada", "Bo");
  for (let i = 0; i < 122; i++) { pass(60000); if (i === 60) { b.drop(); pass(5000); } }
  same([a.room.online, a.room.why, b.room.online], [false, "lost", true]);
  pass(600000);
  same(a.room.online, false, "nobody's there");
  a.window.fire("keydown");
  drainMicrotasks();
  pass(300);
  return same(a.room.online, true) && same(b.window.count(), a.window.count());
});
check("moving on from a public room that filled up meanwhile leaves its world behind", () => {
  const pages = ["Ada", "Bo", "Cy"].map((name) => { const p = open(); join(p, { name: name, max: 3 }); return p; });
  const [a, b, c] = pages;
  a.room.share({ score: 1 }); pass(100);
  const other = open();
  join(other, { name: "Di", max: 3 }); other.room.share({ score: 9 }); pass(3000);
  same([a.room.code, other.room.code], ["open", "open-2"]);
  world.down = true; c.drop(); pass(300); world.down = false;
  const quick = open();
  join(quick, { name: "Eve" });
  c.room.log();
  pass(5000);
  return same(quick.room.code, "open") && same([c.room.code, c.room.online, c.room.world, names(c.room)], ["open-2", true, { score: 9 }, ["Di", "Cy"]])
    && same(c.room.link, URL1 + "?room=open-2") && same(names(a.room), ["Ada", "Bo", "Eve"]);
});

// ---------- hidden pages, closed pages, phones ----------

check("closing the page takes the player out at once", () => {
  const [a, b] = party("Ada", "Bo");
  a.close();
  pass(100);
  return same(b.room.log(), ["host Bo", "leave Ada"]) && same(b.room.isHost, true);
});
check("a page the browser kept and brings back joins again as the same player", () => {
  const [a, b] = party("Ada", "Bo");
  const id = a.room.me.id;
  a.close();
  pass(20000);
  a.frozenUntil = 0;
  a.window.fire("pageshow");
  pass(500);
  return same([a.room.online, a.room.me.id, names(b.room)], [true, id, ["Bo", "Ada"]]);
});
check("a hidden host hands over at once and stays in the room", () => {
  const [a, b] = party("Ada", "Bo");
  a.hide();
  pass(100);
  same([a.room.log(), b.room.log()], [["host Bo"], ["host Bo"]]);
  a.show();
  pass(100);
  return same([a.room.online, b.room.log(), names(b.room), a.sockets.length], [true, [], ["Ada", "Bo"], 1]);
});
check("a page that stays hidden is out within a minute and a half, doesn't come back by itself, and is back when looked at", () => {
  const [a, b] = party("Ada", "Bo");
  const id = a.room.me.id;
  a.room.set({ x: 3 }); pass(100);
  a.hide();
  pass(91000);
  same([a.room.online, names(b.room)], [false, ["Bo"]]);
  pass(600000);
  same([a.room.online, a.sockets.length], [false, 1]);
  b.room.log();
  a.show();
  pass(200);
  return same([a.room.online, a.room.me.id, b.room.log()], [true, id, ["join Ada", "state Ada {\"x\":3}"]]);
});
check("a phone that freezes the page in a pocket is out within six minutes, and back when it's picked up", () => {
  const [a, b] = party("Ada", "Bo");
  b.hide();
  b.freeze();
  pass(100);
  a.room.log();
  pass(100000);
  same(a.room.log(), ["leave Bo"]);
  b.show();
  pass(6000);
  return same([b.room.online, names(a.room)], [true, ["Ada", "Bo"]]);
});
check("a laptop that's shut without a word stops being host within 75 seconds, and is out within six minutes", () => {
  const [a, b] = party("Ada", "Bo");
  a.freeze();
  pass(75000);
  same(b.room.log(), ["host Bo"]);
  pass(260000);
  return same(b.room.log(), ["leave Ada"]);
});
check("someone who leaves the page to send a friend the link is still there, world and all, when the friend comes", () => {
  const [a] = party("Ada");
  a.room.share({ tower: 12 }); pass(2500);
  a.hide();
  pass(200000);
  const b = open({ url: a.room.link });
  const bo = join(b, { name: "Bo" });
  same([names(bo), bo.isHost, bo.world], [["Ada", "Bo"], true, { tower: 12 }]);
  a.show();
  pass(200);
  return same([a.room.online, names(a.room), a.room.isHost], [true, ["Ada", "Bo"], false]);
});
check("a page opened in a tab nobody has looked at yet doesn't become the host", () => {
  const a = open({ hidden: true });
  join(a, { room: "party", name: "Ada" });
  pass(500);
  const b = open();
  return same(join(b, { room: "party", name: "Bo" }).isHost, true);
});
check("a room keeps its clock running only while somebody is in it, since that's what is paid for", () => {
  const [a, b] = party("Ada", "Bo");
  const room = world.rooms.get("/run-1/_rooms/party");
  const state = () => [room.core.size, room.sockets.size, room.timer === null];
  same(state(), [2, 2, false]);
  a.close(); b.close(); pass(100);
  same(state(), [0, 0, true], "both closed their pages");
  const c = open(), d = open();
  join(c, { room: "party" }); join(d, { room: "party" });
  c.freeze(); d.unplug(); d.freeze();
  pass(400000);
  return same(state(), [0, 0, true], "both vanished without a word");
});

// ---------- the clock ----------

check("every player's room.now() agrees within a few milliseconds, however wrong their own clocks are", () => {
  const settings = [{ lag: 5, skew: 0 }, { lag: 40, jitter: 200, skew: 3600000 }, { lag: 120, jitter: 300, skew: -86400000 }, { lag: 80, skew: 1234 }];
  const rooms = settings.map((s) => join(open(s), { room: "clock" }));
  pass(2500);
  let worst = 0;
  for (let i = 0; i < 100; i++) {
    pass(1000);
    const t = rooms.map((r) => r.now());
    worst = Math.max(worst, Math.max(...t) - Math.min(...t));
    if (Math.abs(t[0] - Date.now()) > 10) throw new Error("off by " + (t[0] - Date.now()));
  }
  return same(worst <= 25, true, worst + " ms apart");
});
check("the clock never steps back, and once the first ping has set it, it doesn't jump either", () => {
  let worst = 0;
  for (let seed = 1; seed <= 20; seed++) {
    fresh(seed);
    const room = join(open({ lag: 60, jitter: 200, skew: -5000 }), { room: "clock" });
    let last = room.now(), t = world.time;
    for (let i = 0; i < 3000; i++) {
      pass(i < 2000 ? 1 : 100);
      const n = room.now(), by = n - last;
      if (by < 0) throw new Error("back by " + -by);
      if (i > 500) worst = Math.max(worst, by - (world.time - t));
      last = n; t = world.time;
    }
  }
  return same(worst < 40, true, "it jumped " + worst + " ms");
});
check("the clock is right again after a laptop's sleep, during which the page's own stood still", () => {
  const a = open(), b = open();
  join(a, { room: "clock" }); join(b, { room: "clock" });
  pass(20000);
  a.freeze(200000); pass(200000); a.stopped += 200000;
  a.show();
  pass(1000);
  const off = Math.abs(a.room.now() - b.room.now());
  return same(off < 10, true, "off by " + off);
});
check("alone, the clock is the page's own, whole milliseconds, and keeps going", () => {
  const room = join(open({ url: "file:///x" }));
  const t = room.now();
  pass(1000);
  return same([room.now() - t, Number.isInteger(t), Math.abs(t - Date.now()) < 2000], [1000, true, true]);
});

// ---------- nothing breaks the game ----------

check("an error in one handler is logged once and stops nothing", () => {
  const [a, b] = party("Ada", "Bo");
  let after = 0;
  b.room.on("state", (p) => { p.state.missing.x = 1; });
  b.room.on("state", () => { after++; });
  for (let i = 0; i < 40; i++) { a.room.set({ i: i }); pass(60); }
  return same(after, 40) && same(b.console.length, 1) && /The game's "state" handler failed: TypeError/.test(b.console[0]);
});
check("on returns a way to stop, and can be used inside a handler", () => {
  const [a, b] = party("Ada", "Bo");
  let once = 0, late = 0;
  const off = b.room.on("message", () => { once++; off(); b.room.on("message", () => { late++; }); });
  for (let i = 0; i < 3; i++) { a.room.send(i); pass(100); }
  same([once, late], [1, 2]);
  let added = 0;
  b.room.on("state", () => b.room.on("state", () => { added++; }));
  a.room.set(1); pass(100);
  same(added, 0, "one that's added while an event is being told starts with the next");
  a.room.set(2); pass(100);
  return same(added, 1);
});
check("a misspelt event, or something that isn't a function, is pointed out", () => {
  const [a] = party("Ada");
  for (const [e, f] of [["msg", () => 1], ["constructor", () => 1], ["__proto__", () => 1], ["state"], [null, null], [Symbol("x"), () => 1]]) {
    const off = a.room.on(e, f);
    off(); off();
    pass(6000);
  }
  return same(a.console.length, 6) && /needs one of join, leave, state, message, world, host, online, offline.*It got "msg"/.test(a.console[0]);
});
check("a handler that throws something odd doesn't get out either", () => {
  const [a, b] = party("Ada", "Bo");
  for (const thrown of [null, undefined, 0, "text", {}, Symbol("x")]) b.room.on("message", () => { throw thrown; });
  b.window.fire("keydown");
  a.room.send(1);
  pass(100);
  return same(b.room.log(), ["message Ada 1"]);
});
check("leaving is final: the others see it, and everything still works alone", () => {
  const [a, b] = party("Ada", "Bo");
  a.room.leave();
  a.room.leave();
  pass(100);
  same([a.room.online, a.room.why, a.room.isHost, a.Rooms.current], [false, "left", true, null]);
  same(a.room.log(), ["offline left", "leave Bo"]);
  same(b.room.log(), ["host Bo", "leave Ada"]);
  a.room.share({ x: 1 }); a.room.set({ y: 1 }); a.room.send("x"); a.room.send("me", a.room.me.id);
  for (const t of ["online", "pageshow", "keydown", "pagehide"]) a.window.fire(t);
  a.hide(); a.show();
  pass(60000);
  return same([a.sockets.length, a.room.world, a.room.online, a.window.count(), a.document.count()], [1, { x: 1 }, false, 0, 0]);
});
check("a page can leave one room and join another", () => {
  const p = open();
  const first = join(p, { room: "one", name: "Ada" });
  first.leave();
  const second = join(p, { room: "two", name: "Ada" });
  return same([second.online, second.code, p.Rooms.current === second], [true, "two", true]);
});
check("the game can leave from inside any handler", () => {
  for (const event of ["join", "leave", "state", "message", "world", "host", "offline", "online"]) {
    const [a, b] = party("Ada", "Bo");
    b.room.on(event, () => b.room.leave());
    a.room.set({ x: 1 }); a.room.send(1); a.room.share({ x: event }); pass(100);
    const c = open(); join(c, { room: "party", name: "Cy" });
    b.drop(); pass(3000);
    a.close(); c.close(); pass(3000);
    same(b.console, [], event);
    b.close();
    pass(200);
  }
});
check("...even while it's being moved on from a public room that filled up", () => {
  const pages = ["Ada", "Bo"].map((name) => { const p = open(); join(p, { name: name, max: 2 }); return p; });
  const b = pages[1];
  b.room.on("leave", () => b.room.leave());
  world.down = true; b.drop(); pass(300); world.down = false;
  join(open(), { name: "Quick" });
  pass(10000);
  const tries = b.sockets.length;
  pass(60000);
  return same([b.room.why, b.room.online, b.sockets.length, b.sockets.every((s) => s.readyState === 3)], ["left", false, tries, true])
    && same(Array.from(world.rooms.keys()), ["/run-1/_rooms/open"]);
});
check("nonsense from a server doesn't get into the game", () => {
  const [a] = party("Ada", "Bo");
  const s = a.sockets[0];
  for (const data of ["", "null", "1", "[]", "{}", "{", "{\"t\":\"state\"}", "{\"t\":\"leave\",\"id\":\"" + a.room.me.id + "\"}",
    "{\"t\":\"host\",\"id\":\"nobody\"}", "{\"t\":\"pong\"}", "{\"t\":\"later\"}", "{\"t\":\"welcome\"}", "{\"t\":\"welcome\",\"players\":3,\"world\":{}}",
    "{\"t\":\"join\"}", "{\"t\":\"world\"}", "{\"t\":\"world\",\"w\":null}", new ArrayBuffer(4), undefined]) s.arrive({ type: "message", data: data });
  pass(500);
  return same([names(a.room), a.room.online, a.room.isHost, a.room.log(), a.console.length], [["Ada", "Bo"], true, true, [], 1]);
});

done();
