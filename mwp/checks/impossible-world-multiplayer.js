// open with ?room=check-*
// Impossible World: one page can play both sides. The build is opened by a link with a room code, as a friend would open it,
// and this check joins the same room as a second player. Does the link go straight into play, do the two meet, does the
// second one hear what the first one does, and does the game carry on when they leave?
const ROOM = new URLSearchParams(location.search).get("room");
const IN = "A link with a room code goes straight into that room";
const MEET = "A second player joins, and each has the other";
const TELLS = "The second player is told where the first one is";
const MOVES = "What the first player does reaches the second";
const STAYS = "The game carries on when the second player leaves";
PLAN.push([IN, "in " + ROOM], [MEET, "2 players"], [TELLS, "a state, or a shared world"], [MOVES, "5 changes or more"],
  [STAYS, "still in the room, no errors"]);

const errors = [];
addEventListener("error", (e) => errors.push(String(e.message || "a file didn't load")));
addEventListener("unhandledrejection", (e) => errors.push(String((e.reason && e.reason.message) || e.reason)));
let game = null, friend = null;

async function until(test, ms) {
  for (const end = performance.now() + ms; performance.now() < end; await sleep(100)) if (test()) return true;
  return !!test();
}

// The keys most games walk, steer and jump with, held one after the other, and a press in the middle of the picture.
async function play() {
  const press = (kind, key, code) => (document.activeElement || document.body).dispatchEvent(
    new KeyboardEvent(kind, {key, code, bubbles: true, cancelable: true}));
  const canvas = [...document.querySelectorAll("canvas")].sort((a, b) => b.width * b.height - a.width * a.height)[0];
  if (canvas) {
    const at = {clientX: innerWidth / 2, clientY: innerHeight / 2, bubbles: true, cancelable: true, pointerId: 1, isPrimary: true};
    canvas.dispatchEvent(new PointerEvent("pointerdown", {...at, buttons: 1}));
    await sleep(100);
    canvas.dispatchEvent(new PointerEvent("pointerup", at));
  }
  for (const [key, code] of [["w", "KeyW"], ["ArrowUp", "ArrowUp"], ["d", "KeyD"], ["ArrowRight", "ArrowRight"], [" ", "Space"]]) {
    press("keydown", key, code);
    await sleep(900);
    press("keyup", key, code);
  }
}

await attempt(async () => {
  if (!window.Rooms || typeof Rooms.join !== "function") throw new Error("the page doesn't use the rooms file");
  await until(() => Rooms.current && Rooms.current.online, 40000);
  game = Rooms.current;
  add(IN, game && game.online && game.code === ROOM, "in " + ROOM,
    !game ? "in no room after 40 s" : game.online ? "in " + game.code : "not connected: " + game.why);
  if (!game || !game.online) throw new Error("not in a room");

  friend = await Rooms.join({room: game.code, name: "Check"});
  Rooms.current = game;   // joining makes the friend's the current room, and the page's own code may use that
  const me = game.me.id;
  const met = await until(() => friend.players.has(me) && game.players.has(friend.me.id), 10000);
  add(MEET, met, "2 players", friend.online ? friend.players.size + " and " + game.players.size : "the second couldn't join");
  if (!met) throw new Error("the players never met");

  const heard = new Set();
  friend.on("state", (p) => { if (p.id === me) heard.add(JSON.stringify(p.state)); });
  friend.on("world", (changes, by) => { if (by && by.id === me) heard.add(JSON.stringify(changes)); });
  const told = () => friend.players.get(me)?.state != null || Object.keys(friend.world).length > 0;
  add(TELLS, await until(told, 15000), "a state, or a shared world", told() ? "yes" : "nothing in 15 s");
  heard.clear();
  await play();
  await until(() => heard.size >= 5, 6000);
  add(MOVES, heard.size >= 5, "5 changes or more", heard.size + (heard.size === 1 ? " change" : " changes"));

  friend.leave();
  await until(() => game.players.size === 1, 5000);
  await sleep(1500);
  add(STAYS, game.online && game.players.size === 1 && !errors.length, "still in the room, no errors",
    errors[0] || (game.online ? game.players.size + " in the room" : "not connected"));
});
if (friend) friend.leave();
return done();
