"use strict";
// What goes wrong in a page: console errors, page errors, failed requests, and requests to anywhere but its own server.
const { pathToFileURL } = require("node:url");
const { WORKSPACE } = require("./kit");

const MOST = 60;   // different ones; each is counted, however often it happens

class Problems {
  constructor() {
    this.seen = new Map();
    this.more = 0;
    this.off = false;   // once the browser is closing, what breaks is the closing
  }

  add(player, kind, text, where = "") {
    if (this.off) return;
    const key = [player, kind, text, where].join("\n");
    const had = this.seen.get(key);
    if (had) had.count += 1;
    else if (this.seen.size < MOST) this.seen.set(key, { player, kind, text: text.slice(0, 700), where, count: 1 });
    else this.more += 1;
  }

  list() {
    const all = [...this.seen.values()].map((p) => ({ ...p }));
    if (this.more) all.push({ player: null, kind: "more", text: this.more + " more, not listed", where: "", count: 1 });
    return all;
  }
}

// Notes a page's problems as they happen, and its other console messages in log. Returns a function that gives the files
// the page is still waiting for.
function follow(page, player, address, problems, log) {
  const base = new URL(address);
  const workspace = pathToFileURL(WORKSPACE).href + "/";
  const waitingFor = new Set();
  const short = (url) => {
    const plain = url.split(/[?#]/)[0];
    if (plain.startsWith(workspace)) return plain.slice(workspace.length);
    return base.origin !== "null" && plain.startsWith(base.origin + "/") ? plain.slice(base.origin.length + 1).replace(/^build\//, "") : plain;
  };
  // The page's own part of an error's stack, such as "steer main.js:41:17 < frame main.js:88:3".
  const places = (stack) => {
    const found = [];
    for (const m of String(stack || "").matchAll(/^\s*at (?:(?:async )?([^\s(]+) \()?((?:https?|file):[^\s)]+):(\d+):(\d+)\)?/gm)) {
      found.push((m[1] ? m[1] + " " : "") + short(m[2]) + ":" + m[3] + ":" + m[4]);
    }
    return found.slice(0, 3).join(" < ");
  };
  const line = (at) => (at.url ? short(at.url) + ":" + (at.lineNumber + 1) : "");
  // Anywhere but the server the page came from: the finished build has only its own files and its rooms.
  const elsewhere = (url) => /^(https?|wss?):/.test(url) && URL.canParse(url) && new URL(url).host !== base.host;
  const askedElsewhere = (url) => problems.add(player, "other site", "it asked for " + url.slice(0, 300)
    + ": a build can't use other sites or servers");
  const folder = (/^\/(?:build|tmp|_playtest)\//.exec(base.pathname) || [""])[0];   // the run's server has the page in one of these

  page.on("console", (m) => {
    const text = m.text();
    if (m.type() === "error" || m.type() === "assert") {
      if (text.startsWith("Failed to load resource")) return;   // the request itself is noted below, with the reason
      const socket = /^WebSocket connection to '([^']+)' failed/.exec(text);
      if (socket && elsewhere(socket[1])) return;   // so is this
      problems.add(player, "console error", text.split("\n    at ")[0], places(text) || line(m.location()));
    } else if (m.type() === "warning" && /\bINVALID_(ENUM|VALUE|OPERATION|FRAMEBUFFER)/.test(text)) {
      problems.add(player, "WebGL error", text.replace(/^\[\.WebGL-0x[0-9a-f]+\]\s*/, ""), line(m.location()));
    } else if (!/GPU stall due to ReadPixels/.test(text)) {   // that's this browser, not the page
      log.push({ player, type: m.type(), text: text.slice(0, 400) });
      if (log.length > 200) log.shift();
    }
  });
  page.on("pageerror", (e) => {
    const named = e && e.name && e.message && !e.message.startsWith(e.name) ? e.name + ": " + e.message : (e && e.message) || String(e);
    problems.add(player, "page error", named, places(e && e.stack));
  });
  page.on("crash", () => problems.add(player, "crash", "the page crashed"));
  page.on("websocket", (ws) => {
    const room = URL.canParse(ws.url()) ? new URL(ws.url()).pathname : "";
    if (elsewhere(ws.url())) askedElsewhere(ws.url());
    else if (folder && !room.startsWith(folder)) {   // it works here, but on the site it wouldn't
      problems.add(player, "wrong address", "it opened the room " + room + ", at the top of the site, and there a build's rooms are beside "
        + 'its page: new URL("_rooms/" + code, document.baseURI)');
    }
  });
  page.on("request", (r) => {
    waitingFor.add(r);
    if (elsewhere(r.url())) askedElsewhere(r.url());
  });
  page.on("requestfinished", (r) => waitingFor.delete(r));
  page.on("requestfailed", (r) => {
    waitingFor.delete(r);
    const why = (r.failure() || {}).errorText || "it failed";
    if (!elsewhere(r.url()) && why !== "net::ERR_ABORTED") problems.add(player, "failed request", short(r.url()) + ": " + why);
  });
  page.on("response", (r) => {
    if (r.status() < 400 || elsewhere(r.url())) return;
    const why = decodeURIComponent(r.headers()["x-playtest"] || "");   // from server.js
    problems.add(player, "failed request", short(r.url()) + ": " + r.status() + (why ? ", " + why : ""));
  });
  return () => [...waitingFor].map((r) => short(r.url())).slice(0, 5);
}

module.exports = { Problems, follow };
