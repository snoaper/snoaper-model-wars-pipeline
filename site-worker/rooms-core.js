// The rules of a multiplayer room: who is in it, what a player may send, and who hears it. There is no Cloudflare,
// Node or browser code in this file, so it runs unchanged in the Worker's Durable Object (room.js), in the local test
// server models build against (copied there as rooms-core.mjs) and in the tests. The players' side is
// starters/rooms.js.
//
// Messages are JSON objects with a type, t.
//
//   From a player   state {s}       their state, replacing the last one
//                   msg {m, to?}    an event for everyone else, or only for the player whose id is in to
//                   world {w}       top-level keys to merge into the shared world; null deletes a key
//                   away {away}     true when their page is hidden, false when it's back
//                   ping {c}        asks for the room's clock
//   To a player     welcome {you, host, players: [{id, name, s}], world, now, max}    first, once they're in
//                   join {p: {id, name, s}}, leave {id}, host {id}, state {id, s}, msg {from, m}, world {from, w}
//                   pong {c, now}, full {}, error {why}    (error: over a limit, so the message was dropped)
//
// - The host is the player who has been there longest. A browser stops a hidden page's drawing, and a phone stops the
//   page altogether, so a host who has gone away or silent would leave the shared things standing still: the role moves
//   on to the longest there of those who are looking, and stays with them. Players are listed in the order they came.
// - s is null until a player has sent a state.
// - A world change goes to everyone, its sender included. All the copies then make the same changes in the same order,
//   so two players changing one key at the same moment still end up agreeing.
// - When the host goes, host is sent before leave, so whoever clears up after them already knows it's their job.
// - An empty room forgets everything.
//
// The room closes a connection with 4001 (full), 4002 (idle or away), 4003 (connected too long) or 4008 (flooding).
//
// Whatever a player sends comes from a stranger. It's measured, parsed and written out again before anyone else gets
// it, and nothing in it can throw, grow the room past the limits below, or reach another room.

export const LIMITS = {
  players: 8,          // in one room
  message: 8192,       // bytes in a message
  state: 4096,         // bytes in a player's state
  world: 65536,        // bytes in the shared world
  perSecond: 40,       // messages from one player
  burst: 80,           // ...and how many of them may come at once
  idleMs: 300000,      // with no message at all. The client's pings count, so only a dead or frozen page is idle
  sessionMs: 7200000,  // for one connection, so a forgotten tab can't keep a room running for days
  name: 24,            // characters in a name
};

export const CODE = /^[a-z0-9][a-z0-9-]{0,31}$/;

// A dropped message still costs its delivery, so a connection that has had this many dropped is closed.
const FLOOD = 5000;
// A host not heard from for this long is passed over: three of the client's pings missed.
const SILENT_MS = 45000;
// How long a hidden page keeps its place while others are looking at theirs, and while nobody is. The second is longer
// so that someone who has gone to send a friend the link is still there, with their world, when the friend comes.
const AWAY_MS = 60000;
const AWAY_ALONE_MS = 600000;

export class RoomCore {
  #send;
  #close;
  #now;
  #players = new Map();   // id -> player, in the order they came
  #host = null;           // the host's id
  #world = new Map();     // key -> { name, text, size }: the key and its value, both as JSON
  #worldSize = 0;
  #max = LIMITS.players;

  constructor({ send, close, now }) {
    this.#send = send;     // (id, text) to one player
    this.#close = close;   // (id, code, reason)
    this.#now = now;       // milliseconds
  }

  get size() {
    return this.#players.size;
  }

  // An id for a page that connects with this key. The key is a secret between that page and the room, and the same key
  // gets the same id: a player whose connection dropped is still, once they're back, the one the others know, and what
  // the world keeps under their id is still theirs. An id in use under another key is never given out. Without a key,
  // the id is new each time.
  idFor(key) {
    const secret = validKey(key) ? key : String(Math.random()) + Math.random();
    for (let n = 0; ; n++) {
      const id = shortHash(secret + n);
      const player = this.#players.get(id);
      if (!player || player.key === secret) return id;
    }
  }

  // Lets a player in and tells everyone. False when the room is full: they've been told, and closed.
  // An id that's already here is the same page back before its old connection was missed. It carries on as the same
  // player, host or not, and the others see nothing.
  join(id, { name, max, key } = {}) {
    const now = this.#now();
    let player = this.#players.get(id);
    const back = player !== undefined;
    if (!back) {
      if (this.#players.size === 0) this.#max = roomFor(max);
      if (this.#players.size >= this.#max) {
        this.#tell(id, "{\"t\":\"full\"}");
        this.#shut(id, 4001, "full");
        return false;
      }
      player = { id: id, state: "null" };
      this.#players.set(id, player);
    }
    player.name = cleanName(name);
    player.key = validKey(key) ? key : null;
    player.since = now;             // when this connection began
    player.heard = now;             // when it last sent anything
    player.away = null;             // when their page was hidden, if it is
    player.tokens = LIMITS.burst;   // messages it may send now
    player.filled = now;            // when tokens was worked out
    player.dropped = 0;
    player.told = new Map();        // why a message was dropped -> when they were last told
    const handedOver = this.#settleHost(now);
    this.#tell(id, "{\"t\":\"welcome\",\"you\":" + JSON.stringify(id) + ",\"host\":" + JSON.stringify(this.#host) +
      ",\"players\":[" + Array.from(this.#players.values(), described).join(",") + "],\"world\":{" +
      Array.from(this.#world.values(), function (e) { return e.name + ":" + e.text; }).join(",") +
      "},\"now\":" + JSON.stringify(now) + ",\"max\":" + this.#max + "}");
    // Sending can end with the player gone again, and then nobody should hear that they came.
    if (this.#players.get(id) !== player) return false;
    if (!back) this.#tellAll("{\"t\":\"join\",\"p\":" + described(player) + "}", id);
    if (handedOver) this.#tellHost(id);
    return true;
  }

  // One message from a player. Text is all that counts; anything else is ignored, but still uses up their allowance.
  receive(id, text) {
    const player = this.#players.get(id);
    if (!player) return;
    const now = this.#now();
    player.heard = now;
    if (!allowed(player, now)) {
      player.dropped += 1;
      if (player.dropped >= FLOOD) this.#drop(player, 4008, "flooding");
      else this.#refuse(player, now, "too many messages: the limit is " + LIMITS.perSecond + " a second");
      return;
    }
    if (typeof text !== "string") return;
    if (over(text, LIMITS.message)) {
      this.#refuse(player, now, "message too big: the limit is " + LIMITS.message + " bytes");
      return;
    }
    try {
      this.#read(player, JSON.parse(text), now);
    } catch (e) {
      // Not JSON, or nested too deeply to write out again. Either way it isn't a message.
    }
  }

  // Their connection has closed. Safe to call again, or for someone who was never in.
  leave(id) {
    if (!this.#players.delete(id)) return;
    if (this.#players.size === 0) {
      this.#host = null;
      this.#world.clear();
      this.#worldSize = 0;
      return;
    }
    if (this.#settleHost(this.#now())) this.#tellHost();
    this.#tellAll("{\"t\":\"leave\",\"id\":" + JSON.stringify(id) + "}");
  }

  // Call this about every 30 seconds. It closes connections that have gone quiet, been hidden or been open too long,
  // and the player is out at once: a dead connection may never report that it closed.
  tick() {
    const now = this.#now();
    const players = Array.from(this.#players.values());
    const awayMs = players.some(function (p) { return p.away === null; }) ? AWAY_MS : AWAY_ALONE_MS;
    for (const player of players) {
      if (now - player.heard >= LIMITS.idleMs) this.#drop(player, 4002, "idle");
      else if (player.away !== null && now - player.away >= awayMs) this.#drop(player, 4002, "away");
      else if (now - player.since >= LIMITS.sessionMs) this.#drop(player, 4003, "connected too long");
    }
    if (this.#players.size && this.#settleHost(now)) this.#tellHost();
  }

  #read(player, data, now) {
    if (!data || typeof data !== "object") return;
    if (data.t === "state" && data.s !== undefined) {
      const state = safeText(data.s);
      if (over(state, LIMITS.state)) {
        this.#refuse(player, now, "state too big: the limit is " + LIMITS.state + " bytes");
        return;
      }
      player.state = state;
      this.#tellAll("{\"t\":\"state\",\"id\":" + JSON.stringify(player.id) + ",\"s\":" + state + "}", player.id);
    } else if (data.t === "msg" && data.m !== undefined) {
      const text = "{\"t\":\"msg\",\"from\":" + JSON.stringify(player.id) + ",\"m\":" + safeText(data.m) + "}";
      if (data.to === undefined || data.to === null) this.#tellAll(text, player.id);
      else if (this.#players.has(data.to)) this.#tell(data.to, text);
    } else if (data.t === "world") {
      this.#merge(player, data.w, now);
    } else if (data.t === "away") {
      if (data.away !== true) player.away = null;
      else if (player.away === null) player.away = now;
      if (this.#settleHost(now)) this.#tellHost();
    } else if (data.t === "ping") {
      this.#tell(player.id, JSON.stringify({ t: "pong", c: typeof data.c === "number" ? data.c : null, now: now }));
    }
  }

  // Merges changed keys into the shared world: all of them, or none if the result would be too big.
  #merge(player, w, now) {
    if (!w || typeof w !== "object" || Array.isArray(w)) return;
    const changes = [];
    let size = this.#worldSize;
    for (const key of Object.keys(w)) {
      if (key === "__proto__") continue;
      const name = JSON.stringify(key);
      const text = safeText(w[key]);
      const entry = text === "null" ? null : { name: name, text: text, size: bytes(name) + bytes(text) + 2 };
      const old = this.#world.get(key);
      size += (entry ? entry.size : 0) - (old ? old.size : 0);
      changes.push({ key: key, entry: entry, json: name + ":" + text });
    }
    if (!changes.length) return;
    if (size + 1 > LIMITS.world) {
      this.#refuse(player, now, "the shared world is full: the limit is " + LIMITS.world + " bytes");
      return;
    }
    for (const change of changes) {
      if (change.entry) this.#world.set(change.key, change.entry);
      else this.#world.delete(change.key);
    }
    this.#worldSize = size;
    this.#tellAll("{\"t\":\"world\",\"from\":" + JSON.stringify(player.id) + ",\"w\":{" +
      changes.map(function (c) { return c.json; }).join(",") + "}}");
  }

  // Works out who the host is, and says whether that changed. The host keeps the role while they're here. Otherwise it
  // goes to whoever has been here longest of those who are; if nobody is, it stays where it was, or goes to the first.
  #settleHost(now) {
    const players = Array.from(this.#players.values());
    const here = function (p) { return p.away === null && now - p.heard < SILENT_MS; };
    const host = this.#players.get(this.#host);
    if (host && here(host)) return false;
    const next = players.find(here) || host || players[0];
    if (next === host) return false;
    this.#host = next.id;
    return true;
  }

  #tellHost(except) {
    this.#tellAll("{\"t\":\"host\",\"id\":" + JSON.stringify(this.#host) + "}", except);
  }

  // One player's connection failing is that player's problem: the rest still get theirs.
  #tell(id, text) {
    try {
      this.#send(id, text);
    } catch (e) {
      // Their connection is on its way out, and leave() follows when it closes.
    }
  }

  #tellAll(text, except) {
    for (const id of Array.from(this.#players.keys())) {
      if (id !== except) this.#tell(id, text);
    }
  }

  // Tells a player why a message of theirs was dropped, at most once a second for each reason.
  #refuse(player, now, why) {
    const last = player.told.get(why);
    if (last !== undefined && now - last < 1000) return;
    player.told.set(why, now);
    this.#tell(player.id, JSON.stringify({ t: "error", why: why }));
  }

  #shut(id, code, reason) {
    try {
      this.#close(id, code, reason);
    } catch (e) {
      // Already closed.
    }
  }

  #drop(player, code, reason) {
    this.#shut(player.id, code, reason);
    this.leave(player.id);
  }
}

// A name as the others see it: one line, no angle brackets, and none of the characters that control text instead of
// being text (including the ones that turn it back to front).
export function cleanName(name) {
  const text = (typeof name === "string" ? name : "")
    .replace(/[<>\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]/g, "").trim();
  return Array.from(text).slice(0, LIMITS.name).join("").trim() || "Player";
}

// How many players a room takes: a whole number from 2 to LIMITS.players, and the most it can be when nobody says.
function roomFor(max) {
  const n = max === undefined || max === null || max === "" ? NaN : Math.floor(Number(max));
  return isNaN(n) ? LIMITS.players : Math.min(Math.max(n, 2), LIMITS.players);
}

function validKey(key) {
  return typeof key === "string" && key.length >= 8 && key.length <= 64;
}

// A player as everyone is told about them.
function described(player) {
  return "{\"id\":" + JSON.stringify(player.id) + ",\"name\":" + JSON.stringify(player.name) +
    ",\"s\":" + player.state + "}";
}

// A token bucket: it holds up to LIMITS.burst messages and fills at LIMITS.perSecond.
function allowed(player, now) {
  player.tokens = Math.min(LIMITS.burst, player.tokens + Math.max(0, now - player.filled) * LIMITS.perSecond / 1000);
  player.filled = now;
  if (player.tokens < 1) return false;
  player.tokens -= 1;
  return true;
}

// A value written out again as JSON, without any key called __proto__ at any depth. Those are harmless here, but a game
// that copies them into an object of its own would change what that object inherits.
function safeText(value) {
  const text = JSON.stringify(value);
  if (text.indexOf("\"__proto__\"") < 0) return text;
  return JSON.stringify(JSON.parse(text, function (key, v) { return key === "__proto__" ? undefined : v; }));
}

// A text's length in UTF-8, the form it travels in. (Plain JavaScript has no TextEncoder.)
function bytes(text) {
  let n = text.length;
  for (let i = 0; i < text.length; i++) {
    const c = text.charCodeAt(i);
    if (c > 0x7f) n += c > 0x7ff && (c < 0xd800 || c > 0xdfff) ? 2 : 1;
  }
  return n;
}

function over(text, limit) {
  return text.length > limit || (text.length * 3 > limit && bytes(text) > limit);
}

// FNV-1a. It starts with a letter, so an id used as a key in an object is never mistaken for an index.
function shortHash(text) {
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 0x01000193);
  return "p" + (h >>> 0).toString(36);
}
