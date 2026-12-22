// Plays the samples in site-worker/starters/ROOMS.md, taken from the guide exactly as printed, in the pretend world of
// rooms_world.mjs. A model builds its game from them, so they have to work. Run with macOS's built-in JavaScript engine:
//   /System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc -m tests/rooms_guide_test.mjs
import { world, pass, open, join, check, same, done } from "./rooms_world.mjs";
import { LIMITS } from "../site-worker/rooms-core.js";

const guide = read("site-worker/starters/ROOMS.md");
const blocks = Array.from(guide.matchAll(/```(\w+)\n([\s\S]*?)```/g), (m) => ({ kind: m[1], code: m[2] }));
const sample = (words) => {
  const found = blocks.filter((b) => b.kind === "js" && b.code.includes(words));
  if (found.length !== 1) throw new Error(found.length + " samples with " + words);
  return found[0].code;
};
// Puts a sample in a page that's in a room, and gives back what it declares.
const use = (page, words, names, extra) =>
  page.run(sample(words) + "\nreturn { " + names + " };", Object.assign({ room: page.room }, extra));
function party(count, options) {
  return Array.from({ length: count }, (_, i) => { const p = open(options); join(p, { room: "guide", name: "P" + i }); return p; });
}
// Lets time pass a frame at a time, doing something in each.
function frames(ms, each) {
  for (const end = world.time + ms; world.time < end;) { pass(1000 / 60); each(1 / 60); }
}

check("the guide is short, and says nothing about a method or an event that isn't there", () => {
  same(guide.split("\n").length <= 130, true, guide.split("\n").length + " lines");
  const room = join(open());
  const named = new Set(Array.from(guide.matchAll(/\broom\.([a-zA-Z]+)/g), (m) => m[1]));
  for (const name of named) if (!(name in room)) throw new Error("room." + name);
  const missing = Object.keys(room).filter((k) => k !== "log" && !named.has(k));
  same(missing, [], "not in the guide");
  const events = /These are the events[^\n]*\n([\s\S]*?)```/.exec(guide)[1];
  return same(Array.from(events.matchAll(/"(\w+)" \(/g), (m) => m[1]).sort(), ["host", "join", "leave", "message", "offline", "online", "state", "world"]);
});
check("its limits are the real ones", () => {
  const said = /Limits: (\d+) players \(`max` can be 2 to (\d+)\), a state of (\d+) KB, a message of (\d+) KB, a world of (\d+) KB/.exec(guide.replace(/\n/g, " "));
  return same(said.slice(1).map(Number), [LIMITS.players, LIMITS.players, LIMITS.state / 1024, LIMITS.message / 1024, LIMITS.world / 1024]);
});
check("the first example is a whole game: two players see each other where they point", () => {
  const html = blocks.find((b) => b.kind === "html").code;
  const code = /<script src="rooms\.js"><\/script>\n<script>\n([\s\S]*)<\/script>/.exec(html)[1];
  const pages = [0, 1].map(() => {
    const p = open(), drawn = p.drawn = [];
    const canvas = p.canvas = { getContext: () => ({ clearRect: () => drawn.splice(0), fillText: (...a) => drawn.push(a) }) };
    p.document.querySelector = (s) => (s === "canvas" ? canvas : null);
    p.run(code, { requestAnimationFrame: (fn) => p.timers.setTimeout(() => fn(p.performance.now()), 16) });
    pass(200);
    return p;
  });
  pages[0].canvas.onpointermove({ offsetX: 10, offsetY: 20 });
  pages[1].canvas.onpointermove({ offsetX: 30, offsetY: 40 });
  pass(300);
  for (const p of pages) same(p.drawn, [["■ Red Fox", 10, 20], ["■ Red Fox", 30, 40]]);
});

const tracks = (page) => use(page, "function saw(id, place)", "saw, at, tracks");

check("others move smoothly over an uneven network, 100 ms and the way here behind", () => {
  const [a, b] = party(2, { lag: 40, jitter: 40 });
  const seen = tracks(b), speed = 6;
  const steps = [];
  let last = null, began = world.time, worstLate = 0;
  frames(6000, () => {
    const t = (world.time - began) / 1000;
    a.room.set({ x: Math.round(speed * t * 100) / 100, z: 0, turn: 0 });
    const now = seen.at(a.room.me.id);
    if (now && last && t > 1) { steps.push(now.x - last.x); worstLate = Math.max(worstLate, t * speed - now.x); }
    last = now;
  });
  const even = speed / 60, sorted = steps.slice().sort((x, y) => x - y);
  same(sorted[0] >= 0, true, "never back: " + sorted[0]);
  same(sorted[sorted.length - 1] < even * 2.6, true, "the biggest step " + sorted[sorted.length - 1] / even + " times an even one");
  same(sorted[Math.floor(sorted.length * 0.9)] < even * 1.5, true, "nine in ten steps " + sorted[Math.floor(sorted.length * 0.9)] / even);
  return same(worstLate / speed < 0.29, true, "behind by " + worstLate / speed + " s");
});
check("somebody who starts again after standing still doesn't drift there from long ago", () => {
  const [a, b] = party(2);
  const seen = tracks(b), id = a.room.me.id;
  a.room.set({ x: 0, z: 0, turn: 0 });
  pass(5000);
  same(seen.at(id).x, 0);
  let first = null;
  const began = world.time;
  frames(1000, () => {
    a.room.set({ x: 1 + (world.time - began) / 1000, z: 0, turn: 0 });
    if (first === null && seen.at(id).x > 0.01) first = world.time - began;
  });
  return same(first > 80 && first < 220, true, "set off after " + first + " ms");
});
check("turning goes the short way round, and what isn't a place comes along unchanged", () => {
  const [a, b] = party(2);
  const seen = tracks(b), id = a.room.me.id, turns = [];
  a.room.set({ x: 0, z: 0, turn: 3, act: "run" }); pass(100);
  a.room.set({ x: 0, z: 0, turn: -3, act: "jump" });
  frames(400, () => turns.push(seen.at(id).turn));
  same(turns.every((t) => t >= 3 && t <= 3.2832), true, "from 3 to -3 by way of pi: " + Math.min(...turns) + " to " + Math.max(...turns));
  return same([Math.cos(seen.at(id).turn).toFixed(6), seen.at(id).act], [Math.cos(-3).toFixed(6), "jump"]);
});
check("somebody who comes late sees the others where they are at once, and nothing for who hasn't said", () => {
  const [a, quiet] = party(2);
  a.room.set({ x: 7, z: 8, turn: 1 }); pass(3000);
  const [late] = [open()]; join(late, { room: "guide" });
  const seen = tracks(late);
  const here = seen.at(a.room.me.id);
  return same([here.x, here.z, here.turn, seen.at(quiet.room.me.id)], [7, 8, 1, null]);
});

const ball = (page) => { const seen = tracks(page); return Object.assign(use(page, "function stepBall", "stepBall", { saw: seen.saw, at: seen.at }), seen); };

check("a ball the host runs is in one place for everyone, and goes on from there when the host closes the page", () => {
  const pages = party(3), games = pages.map(ball);
  let places = [];
  const play = (ms, who, each) => frames(ms, (s) => { places = who.map((i) => games[i].stepBall(s)); if (each) each(places); });
  let apart = 0;
  play(5000, [0, 1, 2], (p) => { if (world.time > 1000) apart = Math.max(apart, Math.hypot(p[0].x - p[1].x, p[0].z - p[1].z)); });
  same(apart < 1.2, true, "apart by " + apart);            // 5 a second, about 170 ms behind
  const before = Object.assign({}, places[0]);
  pages[0].close();
  let jump = 0, last = places.slice(1), moved = 0;
  play(3000, [1, 2], (p) => {
    p.forEach((q, i) => { const d = Math.hypot(q.x - last[i].x, q.z - last[i].z); jump = Math.max(jump, d); moved += d; });
    last = p.map((q) => ({ x: q.x, z: q.z }));
  });
  same([pages[1].room.isHost, moved > 20], [true, true]);
  same(jump < 1.5, true, "it jumped by " + jump);
  same(Math.abs(Math.hypot(places[0].vx, places[0].vz) - Math.hypot(before.vx, before.vz)) < 1e-9, true, "its speed");
  return same(pages.flatMap((p) => p.console), []);
});
check("...and when the host looks away, without two hosts moving it at once", () => {
  const pages = party(2), games = pages.map(ball);
  frames(1000, (s) => games.forEach((g) => g.stepBall(s)));
  pages[0].hide();
  frames(1000, (s) => games[1].stepBall(s));
  pages[0].show();
  let far = 0;
  frames(3000, (s) => { const [p, q] = games.map((g) => g.stepBall(s)); if (world.time > 3500) far = Math.max(far, Math.hypot(p.x - q.x, p.z - q.z)); });
  same([pages[0].room.isHost, pages[1].room.isHost], [false, true]);
  return same(far < 1.2, true, "apart by " + far);
});
check("everyone counts down to the same moment, and a late joiner is in step with them", () => {
  const pages = party(2, { lag: 60, jitter: 50 }), clocks = pages.map((p) => use(p, "function clock()", "clock, platformX"));
  same(clocks[1].clock(), -4);
  frames(1500, () => clocks.forEach((c) => c.clock()));
  const late = open({ lag: 90, skew: 7200000 }); join(late, { room: "guide" }); pages.push(late);
  clocks.push(use(late, "function clock()", "clock, platformX"));
  let worst = 0, went = null;
  frames(8000, () => {
    const t = clocks.map((c) => c.clock());
    if (world.time > 3000) worst = Math.max(worst, Math.max(...t) - Math.min(...t));
    if (went === null && t[0] >= 0) went = world.time;
  });
  same(worst < 0.03, true, "apart by " + worst + " s");
  same(went > 3900 && went < 4700, true, "it began at " + went);
  pages[0].close(); pass(100);
  const x = [1, 2].map((i) => clocks[i].platformX());
  return same(Math.abs(x[0] - x[1]) < 0.15 && clocks[1].clock() > 5, true, "still running after the host left: " + x);
});
check("one gem goes to one player, whoever touched it first, host or not", () => {
  const pages = party(4, { lag: 30, jitter: 60 }), gems = [1, 1, 1, 1, 1, 1, 1, 1];
  const hands = pages.map((p) => use(p, "function touch(i)", "touch", { gems }));
  for (let i = 0; i < gems.length; i++) {
    const from = world.time;
    frames(500, () => hands.forEach((h, who) => { if (who === i % 4 || world.time > from + 200) h.touch(i); }));
  }
  pass(500);
  const owners = pages.map((p) => gems.map((_, i) => p.room.world["gem" + i]));
  same(new Set(owners.map((o) => JSON.stringify(o))).size, 1, "everyone agrees");
  same(owners[0], gems.map((_, i) => pages[i % 4].room.me.id));
  pages[1].room.send({ take: 0 }, pages[1].room.host); pages[1].room.send({ take: 99 }, pages[1].room.host); pages[1].room.send(null, pages[1].room.host);
  pass(300);
  same(Object.keys(pages[0].room.world).length, gems.length, "nonsense takes nothing");
  return same(pages.flatMap((p) => p.console), []);
});
check("...and alone, or when the host goes just as it's asked", () => {
  const solo = open({ url: "file:///x" }); join(solo);
  const mine = use(solo, "function touch(i)", "touch", { gems: [1] });
  mine.touch(0); pass(20);
  same(solo.room.world.gem0, solo.room.me.id);
  const pages = party(2), hands = pages.map((p) => use(p, "function touch(i)", "touch", { gems: [1] }));
  pages[0].close();
  frames(1500, () => hands[1].touch(0));
  return same(pages[1].room.world.gem0, pages[1].room.me.id);
});
check("none of the samples puts anybody's words on the page as HTML", () => !/innerHTML|insertAdjacentHTML|document\.write/.test(guide));

done();
