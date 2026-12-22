# Rooms: playing together

`rooms.js` puts everyone who opens your game in one room, up to 8 at a time. Load it with a plain script tag before your
own code (or paste it into the page), and don't change it. Where there's no server, as on a page opened from disk, the
same code runs with one player, who is the host. A whole game:
```html
<!doctype html>
<meta charset="utf-8">
<canvas width="600" height="400"></canvas>
<script src="rooms.js"></script>
<script>
Rooms.join({ name: "Red Fox" }).then((room) => {
  const canvas = document.querySelector("canvas"), pen = canvas.getContext("2d");
  canvas.onpointermove = (e) => room.set({ x: e.offsetX, y: e.offsetY });    // as often as you like
  requestAnimationFrame(function frame() {
    pen.clearRect(0, 0, 600, 400);
    for (const p of room.players.values()) {
      if (p.state) pen.fillText("■ " + p.name, p.state.x, p.state.y);        // null until they've set one
    }
    requestAnimationFrame(frame);
  });
});
</script>
```

## All of it
```js
const room = await Rooms.join({ room, name, max });   // all optional. Never fails: within 5 s it's in, or playing alone
room.me                      // { id, name, state }: me. My id stays the same when my connection drops and returns
room.players                 // a Map of id -> { id, name, state }, me included
room.set(state)              // replaces my state: where I am, what I'm doing. The latest wins
room.send(message, to)       // something that happens once, for everyone else, or for one player (or their id)
room.world                   // what everyone shares, late joiners too. Read it, but change it only with share
room.share({ key: value })   // changes those keys of the world for everyone, here at once. null deletes a key
room.host, room.isHost       // the id of the player who runs what's shared, and whether that's me. There's always one
room.now()                   // a clock in ms that everyone in the room agrees on, from a moment after joining
room.online, room.why        // false when alone, and why: "no server", "full", "lost", "away" or "left"
room.code, room.link         // the room's code, and the address that brings a friend straight here
room.leave()                 // before joining another room. Closing the page does it by itself
const stop = room.on(event, fn);   // stop() ends it. These are the events, and what fn gets:
// "join" (player)   "leave" (player)   "state" (player)   "host" (player)   "message" (message, player)
// "world" (what changed, who changed it: maybe me, or null after a drop)   "online" ()   "offline" (why)
```
Without `room`, the code is the page's `?room=`, or else the public room. **A link with `?room=CODE` must take a player
straight into that room**, with no menu first. For a private room make up a code (lower-case letters, digits and dashes,
up to 32) and show `room.link` with a button that copies it. If `room.why` is "full", say so.

Limits: 8 players (`max` can be 2 to 8), a state of 4 KB, a message of 8 KB, a world of 64 KB. `set` and `share` go out
20 times a second at most, always with the latest; a `send` over 20 a second is lost. Only plain data travels. Round
your numbers, so that standing still sends nothing. The console says what was refused, and why.

## What works

**Moving smoothly.** News comes 20 times a second at best, so draw the others 100 ms late, between the two places around
that moment, and yourself where you are. This does players, and anything else that moves:
```js
const tracks = new Map();
function saw(id, place) {                                              // news of something: { x, z, turn, ... }
  const track = tracks.get(id) || [], last = track[track.length - 1];
  const t = Math.max(room.now(), last ? last.t + 45 : 0);              // two that come at once are drawn in turn
  if (last && t - last.t > 150) track.push({ ...last, t: t - 50 });    // it stood still until just now
  tracks.set(id, track.concat({ ...place, t }).slice(-9));
}
function at(id) {                                                      // where to draw it in this frame
  const track = tracks.get(id), t = room.now() - 100;
  if (!track) return null;
  const b = track.find((s) => s.t > t) || track[track.length - 1], a = track[track.indexOf(b) - 1] || b;
  const k = Math.max(0, Math.min(1, (t - a.t) / (b.t - a.t || 1))), turn = b.turn - a.turn;
  return { ...b, x: a.x + (b.x - a.x) * k, z: a.z + (b.z - a.z) * k,
    turn: a.turn + Math.atan2(Math.sin(turn), Math.cos(turn)) * k };   // the short way round
}
for (const p of room.players.values()) if (p.state) saw(p.id, p.state);
for (const event of ["join", "state"]) room.on(event, (p) => { if (p.state) saw(p.id, p.state); });
```
**What nobody owns** (a ball, enemies, the score) is run by the host and drawn by everyone else from `room.world`. When
the host leaves or looks away, another player is host and carries on, so share all that takes: speeds too.
```js
let ball;
const adopt = () => { ball = { x: 0, z: 0, vx: 4, vz: 3, turn: 0, ...room.world.ball }; };
adopt();
room.on("host", adopt);
room.on("world", (changed, who) => { if (changed.ball && who !== room.me) saw("ball", changed.ball); });
function stepBall(seconds) {                                           // every frame, on everyone's page
  if (!room.isHost) return at("ball") || ball;
  ball.x += ball.vx * seconds, ball.z += ball.vz * seconds;
  if (Math.abs(ball.x) > 10) ball.vx = -Math.sign(ball.x) * Math.abs(ball.vx);
  if (Math.abs(ball.z) > 10) ball.vz = -Math.sign(ball.z) * Math.abs(ball.vz);
  room.share({ ball });
  return ball;
}
```
**Starting together.** The host shares a moment, and everyone counts down to it. What follows from the time alone is the
same for all, late joiners too, with nothing sent. Don't keep it in a `setTimeout`: the host may leave.
```js
function clock() {                                                     // seconds; below 0 it's the countdown
  if (room.isHost && !room.world.startAt) room.share({ startAt: room.now() + 4000 });
  return room.world.startAt ? (room.now() - room.world.startAt) / 1000 : -4;
}
const platformX = () => 5 * Math.sin(Math.max(0, clock()));
```
**Only one can have it.** Ask the host, who gives it to whoever asked first; the host asks too, and so does somebody
alone. With a key for each item no answer overwrites another, and a player's score is how many are theirs.
```js
const asked = {};
function touch(i) {                                                    // I'm on gem number i
  if (room.world["gem" + i] || room.now() - (asked[i] || 0) < 500) return;
  asked[i] = room.now();
  room.send({ take: i }, room.host);
}
room.on("message", (m, p) => {
  if (room.isHost && m && gems[m.take] && !room.world["gem" + m.take]) room.share({ ["gem" + m.take]: p.id });
});
```

- **Effects** (a shot, a wave) are messages: `room.send({ boom: [x, z] })`. Play it on your own page too, since you don't
  get your own. Late joiners never hear of it, so what they must know belongs in the world.
- **People come and go.** Each frame, make a figure for everyone in `room.players` who has none, and remove the others.
  Choose its colour by the player's id, not their place in the list, which shifts when somebody leaves. A player who
  drops out is back with the same id, so don't delete their score on "leave".
- **Most people arrive alone**, and the world must be worth playing for one. Fill the empty places with characters
  played by the computer, run by the host like the ball, and take one away for each player who joins.
- **Names and messages come from strangers.** Show them with `textContent` or on a canvas, never as HTML, and check
  messages before using them. Don't build a free-text chat. Give players gestures or signals instead, sent as a number
  that each page looks up in its own list: `["Hello!", "Over here", "Thanks", "Help!"]`.

**Trying it.** `playtest look --players 2` opens your game for two players in one room; add `--keys` and `--film` to see
them play. For tests of your own, `playtest serve` gives the address: pages with the same `?room=` share a room. Let a
third player come late, close the host's page while the others play, and play it alone.
