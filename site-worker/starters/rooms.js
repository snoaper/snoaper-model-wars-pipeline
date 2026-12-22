// Rooms: play together. One plain script with one global and no dependencies. Load it before your own script, or paste
// it into the page. ROOMS.md beside it has every method, the limits, and patterns that work.
//
//   const room = await Rooms.join({ name: "Ada" });          // always resolves; alone, if there's no server
//   room.set({ x: 1, z: 4, turn: 0.5 });                     // my state, as often as you like
//   for (const p of room.players.values()) draw(p.state);    // everyone's, mine too; null until they've set one
//
// Nothing in here throws into the game. Mistakes, and errors in the game's own handlers, go to the console.
// The other end is site-worker/rooms-core.js in the Model Wars Pipeline.
globalThis.Rooms = (function () {
  "use strict";

  const LIMITS = { message: 8192, state: 4096, world: 65536, perSecond: 40, burst: 80, name: 24 };   // the server's
  const EVENTS = ["join", "leave", "state", "message", "world", "host", "online", "offline"];
  // The public rooms, in the order they're tried when one is full.
  const OPEN = ["open", "open-2", "open-3", "open-4", "open-5", "open-6", "open-7", "open-8", "open-9"];

  const SEND_MS = 50;       // between two sends of my state, or of shared changes: at most 20 a second
  const ALONE_MS = 2000;    // ...while nobody else is here to see them
  const EVENTS_PER_SECOND = 20, EVENTS_BURST = 40;   // what room.send may use of the server's allowance
  // These count time the page is awake for (see beat).
  const BEAT_MS = 250;
  const JOIN_MS = 5000;     // how long join() waits before the game starts alone
  const TRY_MS = 8000;      // how long one attempt to connect may take
  const PING_MS = 15000;    // between pings
  const SILENT_MS = 10000;  // a ping unanswered for this long means the connection is dead
  const GRACE_MS = 6000;    // how long the others stay after a drop, so that a short one is hardly seen
  const RESEND_MS = 3000;   // how long a shared change can go unconfirmed before it's sent again
  const AROUND_WORLD = 19;  // the bytes of a world message besides its keys, less the comma its last key doesn't have

  const Rooms = { current: null, join: join };
  return Rooms;

  function join(options) {
    return new Promise(function (resolve) { create(options, resolve); });
  }

  function create(options, ready) {
    const wanted = options && typeof options === "object" ? options : { room: options };   // Rooms.join("CODE") will do
    const key = secret();         // tells the server this is the same page when its connection drops and returns
    const me = { id: idFor(key), name: cleanName(wanted.name), state: null };
    const players = new Map([[me.id, me]]);
    const world = {};
    const texts = new Map();      // shared key -> { text, size }: its value as JSON, to see changes and count bytes
    const changed = new Set();    // shared keys I've changed but not sent yet
    const sent = new Map();       // shared keys I've sent but not had back from the room -> { count, at }
    const handlers = {};
    for (const event of EVENTS) handlers[event] = [];

    let code = toCode(wanted.room) || toCode(new URLSearchParams(location.search).get("room")) || "open";
    let host = me.id;
    let online = false;
    let why = "no server";        // why I'm playing alone, or null
    let alone = true;             // the game is on its own: nobody else in players, and I'm the host
    let met = false;              // I've been online at least once
    let resting = false;          // not trying to connect until there's a sign that somebody is there
    let left = false;

    let socket = null;
    let failures = 0;
    const fullRooms = new Set();
    let awake = 0, beatAt = performance.now();
    let triedAt = 0, retryAt = 0, onlineAt = 0, lostAt = 0;
    let pingAt = 0, askedAt = null, patience = SILENT_MS, quickPings = 0;

    let stateText = "null", stateSent = "null";
    const allowance = bucket(LIMITS.perSecond - 4, LIMITS.burst - 10);   // the server's, a little stricter
    const events = bucket(EVENTS_PER_SECOND, EVENTS_BURST);
    const stateOut = paced(function () { return stateText !== stateSent; }, sendState);
    const worldOut = paced(function () { return changed.size > 0; }, sendWorld);

    let offset = Date.now() - performance.now(), samples = [], lastNow = 0;
    const said = new Map();

    const room = {
      me: me,
      players: players,
      world: world,
      get online() { return online; },
      get why() { return why; },
      get code() { return code; },
      get link() { return linkTo(code); },
      get host() { return host; },
      get isHost() { return host === me.id; },
      set: set,
      send: send,
      share: share,
      now: now,
      on: on,
      leave: leave,
    };

    const listeners = [
      [document, "visibilitychange", function () { if (document.hidden) hide(); else wake(); }],
      [globalThis, "pageshow", wake],
      [globalThis, "pagehide", function () { resting = true; cut("away"); }],     // closed here, it leaves no ghost
      [globalThis, "online", function () { if (online) ping(4000); else retryAt = 0; }],
      [globalThis, "pointerdown", stir],
      [globalThis, "keydown", stir],
    ];
    for (const l of listeners) l[0].addEventListener(l[1], l[2], { capture: true, passive: true });
    const beating = setInterval(beat, BEAT_MS);
    connect();

    // ---------- what the game calls ----------

    function set(state) {
      const text = textOf(state);
      if (text === undefined) return complain("set", "room.set needs plain data (numbers, text, lists, objects).");
      if (over(text, LIMITS.state)) {
        return complain("set", "room.set: this state is " + bytes(text) + " bytes and the limit is " + LIMITS.state +
          ", so it wasn't sent. Send only what the others need to draw you.");
      }
      if (text === stateText) return;
      stateText = text;
      me.state = JSON.parse(text);
      stateOut.soon();
    }

    function send(message, to) {
      const text = textOf(message);
      if (text === undefined) return complain("send", "room.send needs plain data (numbers, text, lists, objects).");
      const id = to && typeof to === "object" ? to.id : to;     // a player will do as well as their id
      const everyone = id === undefined || id === null;
      if (!everyone && typeof id !== "string") {
        return complain("send", "room.send: the second argument is a player, or a player's id.");
      }
      const packet = "{\"t\":\"msg\",\"m\":" + text + (everyone ? "" : ",\"to\":" + JSON.stringify(id)) + "}";
      if (over(packet, LIMITS.message)) {
        return complain("send", "room.send: this message is " + bytes(packet) + " bytes and the limit is " +
          LIMITS.message + ", so it wasn't sent.");
      }
      // To myself, so that asking the host works for the host too, and for someone playing alone.
      if (id === me.id) return void Promise.resolve().then(function () { fire("message", JSON.parse(text), me); });
      if (!online || players.size < 2 || (!everyone && !players.has(id))) return;
      if (!events.take()) {
        return complain("rate", "room.send: more than " + EVENTS_PER_SECOND + " messages a second, so some weren't " +
          "sent. Use room.set for what changes all the time.");
      }
      // What was shared before this message arrives before it.
      if (changed.size && allowance.left() > 15) sendWorld();
      post(packet);
    }

    function share(changes) {
      if (!changes || typeof changes !== "object" || Array.isArray(changes)) {
        return complain("share", "room.share needs the keys to change, for example room.share({ score: 3 }).");
      }
      const done = {};
      let any = false;
      for (const name of Object.keys(changes)) {
        if (name === "__proto__") continue;
        const text = textOf(changes[name]);
        if (text === undefined) {
          complain("share " + name, "room.share needs plain data (numbers, text, lists, objects), and \"" + name +
            "\" isn't.");
          continue;
        }
        const size = sizeOf(name, text);
        if (AROUND_WORLD + size > LIMITS.message) {
          complain("share " + name, "room.share: \"" + name + "\" is " + size + " bytes and a message can hold " +
            LIMITS.message + ", so it wasn't shared. Split it over several keys.");
          continue;
        }
        if (text !== "null" && worldSize() + size - (texts.has(name) ? texts.get(name).size : 0) + 1 > LIMITS.world) {
          complain("share " + name, "room.share: the shared world would pass " + LIMITS.world + " bytes, so \"" + name +
            "\" wasn't shared. Delete keys that are done with by sharing null.");
          continue;
        }
        if (!put(name, text, done)) continue;
        changed.add(name);
        any = true;
      }
      if (!any) return;
      worldOut.soon();
      fire("world", done, me);
    }

    function on(event, fn) {
      if (!EVENTS.includes(event) || typeof fn !== "function") {
        complain("on", "room.on needs one of " + EVENTS.join(", ") + ", and a function. It got " + textOf(event) + ".");
        return function () {};
      }
      handlers[event] = handlers[event].concat(fn);
      return function () { handlers[event] = handlers[event].filter(function (f) { return f !== fn; }); };
    }

    function leave() {
      if (left) return;
      left = true;
      clearInterval(beating);
      for (const l of listeners) l[0].removeEventListener(l[1], l[2], { capture: true });
      if (Rooms.current === room) Rooms.current = null;
      cut("left");
      playAlone();
    }

    // The room's clock: this page's own, moved to where the quickest of the last few pings says the server's is.
    // A small correction may hold it still for a moment; only a big one turns it back.
    function now() {
      const t = performance.now() + offset;
      if (t > lastNow || lastNow - t > 1000) lastNow = t;
      return Math.round(lastNow);
    }

    // ---------- connecting ----------

    function connect() {
      if (left) return;          // from inside one of the events on the way here
      let url = null;
      try {
        url = address();
      } catch (e) {
        // A page with no address of its own, such as one made from a blob, has no server beside it either.
      }
      if (!url || typeof WebSocket === "undefined") {
        retryAt = Infinity;
        return settle();
      }
      let ws;
      try {
        ws = new WebSocket(url);
      } catch (e) {
        return dropped();
      }
      socket = ws;
      triedAt = awake;
      ws.onmessage = function (e) {
        if (socket !== ws) return;
        try {
          receive(e.data);
        } catch (error) {
          complain("server", "The room sent something this page doesn't understand:", error);
        }
      };
      ws.onclose = function (e) { if (socket === ws) dropped(e.code); };
    }

    // The room is beside the page, wherever that is. A page opened from disk has none.
    function address() {
      const url = new URL("_rooms/" + code, document.baseURI);
      if (url.protocol !== "https:" && url.protocol !== "http:") return null;
      return url.href.replace(/^http/, "ws") + "?name=" + encodeURIComponent(me.name) +
        (wanted.max === undefined ? "" : "&max=" + encodeURIComponent(String(wanted.max))) + "&v=1&key=" + key;
    }

    // Stops using the connection, if there is one. Its own closing isn't heard after this.
    function cut(reason) {
      const ws = socket, was = online;
      socket = null;
      online = false;
      why = reason;
      stateOut.stop();
      worldOut.stop();
      if (ws) {
        try {
          ws.close(1000);
        } catch (e) {
          // It was already closed.
        }
      }
      if (!was) return;
      lostAt = awake;
      fire("offline", reason);
    }

    // The connection went, or never came.
    function dropped(closeCode) {
      if (closeCode === 4001) return full();
      cut(met ? "lost" : "no server");
      if (closeCode === 4003) resting = true;    // connected for hours, so come back when somebody touches something
      tryLater(closeCode === 4008 ? 6 : 0);
    }

    // The public rooms overflow into each other. A room that was asked for by name is waited for.
    function full() {
      cut("full");
      if (OPEN.includes(code)) {
        fullRooms.add(code);
        const next = OPEN.find(function (c) { return !fullRooms.has(c); });
        if (next) {
          code = next;
          playAlone();       // whoever was in the last room isn't in this one
          return connect();
        }
        fullRooms.clear();
        code = OPEN[0];
      }
      tryLater(4);
    }

    // The wait doubles each time, up to 30 seconds, give or take a third so that a server coming back doesn't meet
    // everyone at once. The game doesn't wait for more than a second try, and where there has never been a server the
    // tries stop after two minutes.
    function tryLater(atLeast) {
      failures = Math.max(failures, atLeast) + 1;
      retryAt = awake + Math.min(30000, 250 * Math.pow(2, failures)) * (0.7 + 0.6 * Math.random());
      if (failures >= 10 && why === "no server") retryAt = Infinity;
      if (failures >= 2) settle();
    }

    function settle() {
      if (!ready) return;
      const resolve = ready;
      ready = null;
      Rooms.current = room;
      resolve(room);
    }

    // Everything that waits for time to pass is looked after here, four times a second, and only time the page was
    // awake for counts. After a laptop's sleep, or seconds in which a loading game froze the page, what came in
    // meanwhile is still waiting to be read, and nothing should be given up on before it has been.
    function beat() {
      const t = performance.now();
      awake += Math.min(Math.max(t - beatAt, 0), 1000);
      beatAt = t;
      if (online) {
        if (askedAt !== null && awake - askedAt >= patience) return dropped();
        if (awake >= pingAt) ping(SILENT_MS);
        if (awake - onlineAt >= 10000) failures = 0;
        for (const [name, s] of sent) {
          if (awake - s.at < RESEND_MS) continue;
          sent.delete(name);
          changed.add(name);
        }
        worldOut.soon();
        return;
      }
      if (socket) {
        if (awake - triedAt >= TRY_MS) dropped();
      } else if (awake >= retryAt && !resting && !(met && document.hidden)) {
        connect();
      }
      if (!alone && awake - lostAt >= GRACE_MS) playAlone();
      if (awake >= JOIN_MS) settle();
    }

    // The connection isn't coming straight back: the others go, and what they shared is mine to run.
    function playAlone() {
      if (alone) return;
      alone = true;
      const gone = Array.from(players.values()).filter(function (p) { return p !== me; });
      const promoted = host !== me.id;
      players.clear();
      players.set(me.id, me);
      host = me.id;
      changed.clear();
      sent.clear();
      if (promoted) fire("host", me);
      for (const p of gone) fire("leave", p);
    }

    // Nobody is looking at this page. Its drawing has stopped, so the server gives the host's work to someone who is
    // there, and after a while closes the connection.
    function hide() {
      if (online) post("{\"t\":\"away\",\"away\":true}");
    }

    function wake() {
      resting = false;
      if (!online) {
        if (!socket) connect();
        return;
      }
      post("{\"t\":\"away\",\"away\":false}");
      ping(4000);           // it may have died while the page slept
    }

    function stir() {
      if (resting) wake();
    }

    // ---------- what comes in ----------

    function receive(data) {
      let m;
      try {
        m = JSON.parse(data);
      } catch (e) {
        return;
      }
      if (!m || typeof m !== "object") return;
      askedAt = null;       // anything at all shows the connection is alive
      if (m.t === "welcome") return m.world && Array.isArray(m.players) ? welcomed(m) : undefined;
      if (m.t === "full") return full();
      if (!online) return;
      const p = players.get(m.id);
      if (m.t === "state") {
        if (!p || p === me) return;
        p.state = m.s;
        fire("state", p);
      } else if (m.t === "msg") {
        fire("message", m.m, players.get(m.from) || { id: m.from, name: "Player", state: null });
      } else if (m.t === "world") {
        merge(m);
      } else if (m.t === "join") {
        const q = { id: m.p.id, name: m.p.name, state: m.p.s };
        players.set(q.id, q);
        stateOut.now();     // what I held back while nobody was here to see it
        worldOut.now();
        fire("join", q);
      } else if (m.t === "leave") {
        if (!p || p === me) return;
        players.delete(p.id);
        fire("leave", p);
      } else if (m.t === "host") {
        if (!p || host === p.id) return;
        host = p.id;
        fire("host", p);
      } else if (m.t === "pong") {
        setClock(m);
      } else if (m.t === "error") {
        complain("server", "The room dropped a message. " + m.why);
      }
    }

    // In a room. The first time that's all there is to it. After a drop, my players and world are brought up to date
    // with the room's, and the game hears what changed once everything is in place.
    function welcomed(m) {
      const news = [];
      const before = new Map(players);
      const wasHost = host === me.id, oldHost = host;
      before.delete(me.id);
      players.clear();
      me.id = m.you;
      for (const q of m.players) {
        let p = q.id === me.id ? me : before.get(q.id);
        if (p === me) {
          me.name = q.name;
        } else if (!p) {
          p = { id: q.id, name: q.name, state: q.s };
          news.push(["join", p]);
        } else {
          if (JSON.stringify(p.state) !== JSON.stringify(q.s)) news.push(["state", p]);
          p.state = q.s;
        }
        players.set(p.id, p);
      }
      for (const p of before.values()) if (!players.has(p.id)) news.push(["leave", p]);
      host = m.host;
      if (wasHost ? host !== me.id : host !== oldHost) news.push(["host", players.get(host)]);

      // Which of my own changes still count? If the room is empty but for me, it has forgotten everything (or never
      // knew), so I put it all back. After a short drop, what I shared meanwhile does. But not if I ran things as the
      // host and somebody else does now, or if I've been playing on my own: then the room's world has moved on.
      const mine = new Set();
      const forgotten = Object.keys(m.world).length === 0 && host === me.id;
      if (forgotten) for (const name of texts.keys()) mine.add(name);
      else if (!alone && (host === me.id || !wasHost)) for (const name of [...changed, ...sent.keys()]) mine.add(name);
      changed.clear();
      sent.clear();
      const done = {};
      let any = false;
      for (const name of new Set([...Object.keys(m.world), ...texts.keys()])) {
        if (mine.has(name) || name === "__proto__") continue;
        if (put(name, Object.hasOwn(m.world, name) ? JSON.stringify(m.world[name]) : "null", done)) any = true;
      }
      for (const name of mine) changed.add(name);
      if (any) news.push(["world", done, null]);

      online = true;
      why = null;
      alone = false;
      resting = false;
      onlineAt = awake;
      fullRooms.clear();
      if (!samples.length || Math.abs(m.now - performance.now() - offset) > 1000) {
        samples = [];
        offset = m.now - performance.now();
      }
      allowance.fill();
      quickPings = 4;
      ping(SILENT_MS);
      if (document.hidden) hide();
      stateSent = "null";
      stateOut.now();
      worldOut.now();
      met = true;
      if (!ready) news.unshift(["online"]);
      for (const n of news) if (!left) fire(n[0], n[1], n[2]);
      settle();
    }

    // Shared changes come back to whoever made them, in the order the room took them. Until mine are back, what others
    // did to the same keys was done before them, so mine stand.
    function merge(m) {
      const done = {};
      let any = false;
      for (const name of Object.keys(m.w)) {
        if (name === "__proto__") continue;
        const s = m.from === me.id && sent.get(name);
        if (s && --s.count < 1) sent.delete(name);
        if (changed.has(name) || sent.has(name)) continue;
        if (put(name, JSON.stringify(m.w[name]), done)) any = true;
      }
      if (any) fire("world", done, players.get(m.from) || null);
    }

    // Changes my copy of one shared key. False if that's what it was.
    function put(name, text, done) {
      const old = texts.get(name);
      if (text === (old ? old.text : "null")) return false;
      if (text === "null") {
        texts.delete(name);
        delete world[name];
        done[name] = null;
      } else {
        texts.set(name, { text: text, size: sizeOf(name, text) });
        world[name] = done[name] = JSON.parse(text);     // a copy, so it's the same thing here as everywhere else
      }
      return true;
    }

    function worldSize() {
      let n = 0;
      for (const t of texts.values()) n += t.size;
      return n;
    }

    function setClock(m) {
      if (typeof m.c !== "number") return;
      const t = performance.now();
      const sample = { trip: t - m.c, offset: m.now + (t - m.c) / 2 - t };
      // Two pings that can't both be right mean one of the clocks was changed, or stopped while a laptop slept.
      samples = samples.filter(function (s) {
        return Math.abs(s.offset - sample.offset) <= (s.trip + sample.trip) / 2 + 20;
      });
      samples = samples.slice(-7).concat(sample);
      offset = samples.reduce(function (a, b) { return b.trip <= a.trip ? b : a; }).offset;
    }

    // ---------- what goes out ----------

    function post(text) {
      allowance.take();
      try {
        socket.send(text);
      } catch (e) {
        // It's closing, and dropped() is next.
      }
    }

    function ping(limit) {
      askedAt = awake;
      patience = limit;
      pingAt = awake + (quickPings > 0 ? 0 : PING_MS);    // a few quick ones first, to set the clock
      quickPings -= 1;
      post("{\"t\":\"ping\",\"c\":" + performance.now() + "}");
    }

    function sendState() {
      stateSent = stateText;
      post("{\"t\":\"state\",\"s\":" + stateText + "}");
    }

    function sendWorld() {
      let parts = [], size = AROUND_WORLD;
      const flush = function () {
        if (parts.length) post("{\"t\":\"world\",\"w\":{" + parts.join(",") + "}}");
        parts = [];
        size = AROUND_WORLD;
      };
      for (const name of changed) {
        const text = texts.has(name) ? texts.get(name).text : "null";
        const n = sizeOf(name, text);
        if (size + n > LIMITS.message) flush();
        parts.push(JSON.stringify(name) + ":" + text);
        size += n;
        const s = sent.get(name);
        sent.set(name, { count: s ? s.count + 1 : 1, at: awake });
      }
      changed.clear();
      flush();
    }

    // Sends at once if the last time was long enough ago, and otherwise when it will be. What's sent is what's true at
    // that moment, so changes close together go as one. Slower when nobody else is here, or the allowance runs low.
    function paced(waiting, sendIt) {
      let timer = 0, last = -Infinity;
      function go() {
        timer = 0;
        if (!online || !waiting()) return;
        const left = allowance.left();
        const gap = players.size < 2 ? ALONE_MS : left > 35 ? SEND_MS : left > 15 ? SEND_MS * 2 : SEND_MS * 4;
        const wait = last + gap - performance.now();
        if (wait > 0) {
          timer = setTimeout(go, wait);
          return;
        }
        last = performance.now();
        sendIt();
      }
      function stop() {
        clearTimeout(timer);
        timer = 0;
      }
      return {
        soon: function () { if (!timer) go(); },
        now: function () { stop(); last = -Infinity; go(); },
        stop: stop,
      };
    }

    // ---------- telling the game ----------

    function fire(event, a, b) {
      for (const fn of handlers[event]) {
        try {
          fn(a, b);
        } catch (e) {
          complain(event + (e && e.message), "The game's \"" + event + "\" handler failed:", e);
        }
      }
    }

    // Once every five seconds for each kind of thing, so a mistake made on every frame doesn't bury the rest.
    function complain(kind, text, error) {
      const t = performance.now();
      if (said.has(kind) && t - said.get(kind) < 5000) return;
      if (said.size > 50) said.clear();
      said.set(kind, t);
      if (error === undefined) console.error("[rooms] " + text);
      else console.error("[rooms] " + text, error);
    }
  }

  // ---------- small helpers ----------

  // Whatever was given as a room's code, made into one: "Ada's room" is ada-s-room.
  function toCode(value) {
    if (value === undefined || value === null) return "";
    const text = String(value).toLowerCase();
    if (/^[a-z0-9][a-z0-9-]{0,31}$/.test(text)) return text;
    return text.replace(/[^a-z0-9]+/g, "-").replace(/^-/, "").slice(0, 32);
  }

  // This page's address with the room in it, and everything else that was there.
  function linkTo(code) {
    try {
      const url = new URL(location.href);
      url.searchParams.set("room", code);
      return url.href;
    } catch (e) {
      return String(location.href);
    }
  }

  // The same as the server's, so that a name looks the same when playing alone.
  function cleanName(name) {
    const text = (typeof name === "string" ? name : "")
      .replace(/[<>\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069\ufeff]/g, "").trim();
    return Array.from(text).slice(0, LIMITS.name).join("").trim() || "Player";
  }

  function secret() {
    const b = new Uint8Array(12);
    crypto.getRandomValues(b);
    return Array.from(b, function (n) { return (n + 256).toString(16).slice(1); }).join("");
  }

  // The id the server gives a page with this key, so I have the same one when I start alone.
  function idFor(key) {
    const text = key + "0";
    let h = 0x811c9dc5;
    for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 0x01000193);
    return "p" + (h >>> 0).toString(36);
  }

  // A value as JSON, or undefined if it can't be. Nothing at all counts as null.
  function textOf(value) {
    try {
      return JSON.stringify(value === undefined ? null : value);
    } catch (e) {
      return undefined;
    }
  }

  // A text's length in UTF-8, which is what the limits count.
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

  // What a shared key takes of the world's limit: "name":value and a comma.
  function sizeOf(name, text) {
    return bytes(JSON.stringify(name)) + bytes(text) + 2;
  }

  // A token bucket: what may be sent now, filling at so many a second up to a most.
  function bucket(perSecond, most) {
    let tokens = most, at = performance.now();
    function left() {
      const t = performance.now();
      tokens = Math.min(most, tokens + Math.max(0, t - at) * perSecond / 1000);
      at = t;
      return tokens;
    }
    return {
      left: left,
      take: function () {
        const ok = left() >= 1;
        if (ok) tokens -= 1;
        return ok;
      },
      fill: function () { tokens = most; },
    };
  }
})();
