// One multiplayer room, as a Cloudflare Durable Object. worker.js hands every connection for a room to the one object
// with that room's name, so players meet in the same memory wherever they are. The rules are rooms-core.js's; this
// file only ties them to Cloudflare's WebSockets.
//
// The sockets are accepted the standard way, not with the hibernation API (22 December 2026). The room is this object's
// memory: who's here, their states, the shared world. The standard way keeps the object in memory for as long as
// anyone is connected, so nothing has to be stored, and an empty room has nothing to remember anyway.
//
// What that costs: an object is billed for 128 MB for all the time it's kept in memory, 461 GB-s an hour however many
// players are in it. That's 28 hours of rooms a day on the free plan (13,000 GB-s) and 868 hours a month in the paid
// plan's allowance (400,000 GB-s), then about $0.006 an hour. With hibernation only the moments spent handling
// messages would be billed, but the object can be emptied after 10 quiet seconds, so all of the above would have to be
// written down as it changes and read back. While people play it hardly matters: eight players moving use up the free
// plan's messages in about three and a half hours a day, long before its hours.
// The numbers: https://developers.cloudflare.com/durable-objects/platform/pricing/ (read on 22 December 2026).
//
// Cloudflare restarts an object now and then (a deploy does it within five minutes), and the room's memory goes with
// it. The players' own copies survive: rooms.js reconnects, and the first one back puts the world back.
//
// It's a plain class, not one that extends cloudflare:workers' DurableObject. That's only needed to be called by
// method, and without the import the tests can run this file in macOS's own JavaScript engine.
import { RoomCore } from "./rooms-core.js";

const TICK_MS = 30000;

export class Room {
  constructor() {
    const sockets = new Map();   // player's id -> our end of their connection
    this.sockets = sockets;
    this.timer = null;
    this.core = new RoomCore({
      send: function (id, text) { sockets.get(id).send(text); },
      close: function (id, code, reason) {
        const socket = sockets.get(id);
        sockets.delete(id);
        socket.close(code, reason);
      },
      now: function () { return Date.now(); },
    });
  }

  // Every request that gets here is a WebSocket for this room: worker.js has checked.
  async fetch(request) {
    const query = new URL(request.url).searchParams;
    const pair = new WebSocketPair();
    this.enter(pair[1], { name: query.get("name"), max: query.get("max"), key: query.get("key") });
    return new Response(null, { status: 101, webSocket: pair[0] });
  }

  enter(socket, who) {
    const core = this.core;
    const sockets = this.sockets;
    const room = this;
    const id = core.idFor(who.key);
    const old = sockets.get(id);
    const current = function () { return sockets.get(id) === socket; };
    const gone = function () {
      if (!current()) return;    // the room closed it, or this page has connected again since
      sockets.delete(id);
      core.leave(id);
      room.keepTime();
    };
    socket.accept();
    socket.addEventListener("message", function (event) { if (current()) core.receive(id, event.data); });
    socket.addEventListener("close", gone);
    socket.addEventListener("error", gone);
    sockets.set(id, socket);
    if (old) {
      try {
        old.close(4004, "connected again");
      } catch (e) {
        // It had gone already, which is why they're back.
      }
    }
    core.join(id, who);
    this.keepTime();
  }

  // The clock runs only while someone is here. A timer keeps an object in memory, and so on the bill.
  keepTime() {
    const room = this;
    if (this.core.size > 0 && this.timer === null) {
      this.timer = setInterval(function () {
        room.core.tick();
        room.keepTime();
      }, TICK_MS);
    } else if (this.core.size === 0 && this.timer !== null) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }
}
