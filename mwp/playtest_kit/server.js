"use strict";
// The run's web server. There's one for the whole run: whoever needs it first starts it, and every agent shares it.
//
// It answers the way the site where the finished build is played answers, so what works here works there:
// - the build is in a folder (/build/ here, the run's own folder on the site), so an address that starts with / misses it;
// - names must match exactly, capitals too, and links to other files (symlinks) aren't there;
// - the content types and headers are the site's (site-worker/worker.js), except that nothing is cached.
// Test pages that shouldn't be published can stay in $TMPDIR, which is at /tmp/. In any of these folders, an address ending
// in _rooms/<code> is a room, run by the site's own rules: rooms-core.mjs is a copy of site-worker/rooms-core.js.
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const net = require("node:net");
const path = require("node:path");
const { spawn } = require("node:child_process");
const { pathToFileURL } = require("node:url");
const { PORTS, STATE, TMP, WORKSPACE, readJson, remove, settings, sleep, takeTurn, turns } = require("./kit");

const HERE = path.join(STATE, "server.json");   // where the running server is
const LOG = path.join(STATE, "server.log");
const IDLE_MS = 10 * 60 * 1000;
const PLACES = { build: WORKSPACE, tmp: TMP, _playtest: path.join(__dirname, "check") };
const ROOM_ADDRESS = /^\/(?:build|tmp|_playtest)\/(?:.*\/)?_rooms\/([^/]+)$/;
const TYPES = {
  html: "text/html; charset=utf-8", htm: "text/html; charset=utf-8", js: "text/javascript; charset=utf-8",
  mjs: "text/javascript; charset=utf-8", css: "text/css; charset=utf-8", json: "application/json",
  txt: "text/plain; charset=utf-8", md: "text/plain; charset=utf-8", svg: "image/svg+xml", png: "image/png",
  jpg: "image/jpeg", jpeg: "image/jpeg", gif: "image/gif", webp: "image/webp", ico: "image/x-icon",
  wav: "audio/wav", mp3: "audio/mpeg", ogg: "audio/ogg", m4a: "audio/mp4", mp4: "video/mp4", webm: "video/webm",
  wasm: "application/wasm", glb: "model/gltf-binary", gltf: "model/gltf+json", woff: "font/woff",
  woff2: "font/woff2", ttf: "font/ttf", otf: "font/otf", csv: "text/csv; charset=utf-8", xml: "application/xml",
  zip: "application/zip", jsonl: "application/x-ndjson", log: "text/plain; charset=utf-8",
  sb: "text/plain; charset=utf-8",
};

function contentType(name) {
  const m = /\.([A-Za-z0-9]+)$/.exec(name);
  return (m && Object.hasOwn(TYPES, m[1].toLowerCase()) && TYPES[m[1].toLowerCase()]) || "application/octet-stream";
}

// The file an address names: { file }, or { why } when the site would have nothing there.
function locate(pathname) {
  let parts;
  try {
    parts = pathname.split("/").slice(1).map(decodeURIComponent);
  } catch {
    return { why: "the address isn't valid" };
  }
  const root = PLACES[parts.shift()];
  if (parts[parts.length - 1] === "") parts[parts.length - 1] = "index.html";
  if (!parts.length || parts.some((p) => p === "" || p === "." || p === ".." || /[\\/\u0000-\u001f\u007f]/.test(p))) {
    return { why: "the address isn't valid" };
  }
  const file = path.join(root, ...parts);
  let real;
  try {
    real = fs.realpathSync.native(file);
  } catch {
    return { why: "there's no such file" };
  }
  if (real !== file) {
    return { why: real.toLowerCase() === file.toLowerCase()
      ? "the file is called " + path.relative(root, real) + ", and on the site the name must match exactly, capitals too"
      : "it's a link to another file, and links aren't published" };
  }
  if (!fs.statSync(file).isFile()) return { why: "it's a folder, whose address must end in /" };
  return { file };
}

// ---------- serving ----------

const me = { pid: process.pid, id: crypto.randomUUID(), port: null };
let lastUse = Date.now();
const mine = () => (readJson(HERE) || {}).id === me.id;
const end = () => {
  if (mine()) remove(HERE);
  process.exit(0);
};

function reply(req, res, status, headers, body) {
  res.writeHead(status, {
    "cache-control": "no-store", "access-control-allow-origin": "*", "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer", "content-length": Buffer.byteLength(body), ...headers,
  });
  res.end(req.method === "HEAD" ? undefined : body);
}

// A refusal, with its reason. A script or a style that isn't there keeps its own type, or the browser would complain about
// the type instead.
const ASKED_AS = { script: TYPES.js, style: TYPES.css };

function say(req, res, status, why, headers = {}) {
  const type = ASKED_AS[req.headers["sec-fetch-dest"]] || TYPES.txt;
  reply(req, res, status, { "content-type": type, "x-playtest": encodeURIComponent(why), ...headers }, why + "\n");
}

async function answer(req, res) {
  lastUse = Date.now();
  const pathname = req.url.split(/[?#]/)[0];
  if (pathname === "/_playtest/status") return reply(req, res, 200, { "content-type": "application/json" }, JSON.stringify(me));
  if (req.url === "/_playtest/stop?" + me.id && req.method === "POST") {   // asked, not signalled: see kit.js on sandboxes
    res.on("finish", end);
    return reply(req, res, 200, { "content-type": "application/json" }, "{}");
  }
  if (req.method !== "GET" && req.method !== "HEAD") return say(req, res, 405, "only GET and HEAD work here, as on the site");
  if (ROOM_ADDRESS.test(pathname)) return say(req, res, 426, "this is a room: the game connects to it with a WebSocket", { upgrade: "websocket" });
  if (!/^\/(build|tmp|_playtest)\//.test(pathname)) {
    // A page opened by hand is sent on to the build. A build's own files aren't: on the site they'd be missing.
    const dest = req.headers["sec-fetch-dest"];
    if (!dest || dest === "document" || dest === "iframe") {
      const on = pathname === "/build" || pathname === "/tmp" ? pathname + "/" : "/build" + req.url;
      return say(req, res, 302, "the build is in a folder, as it will be on the site: " + on, { location: on });
    }
    return say(req, res, 404, "its address starts with /, which is the top of the site and not the build's folder: leave the / out");
  }
  const at = locate(pathname);
  if (at.why) return say(req, res, 404, at.why);
  let body;
  try {
    body = await fs.promises.readFile(at.file);   // whole, so a file that's being rewritten can't change length on the way
  } catch {
    return say(req, res, 404, "there's no such file");
  }
  reply(req, res, 200, { "content-type": contentType(at.file) }, body);
}

// ---------- rooms ----------
// The same as site-worker/room.js, which does this for the live site, with Node's sockets in place of Cloudflare's.

const rooms = new Map();

function newRoom(RoomCore, name) {
  const sockets = new Map();   // player's id -> our end of their connection
  const core = new RoomCore({
    send(id, text) {
      const ws = sockets.get(id);
      if (!ws || ws.readyState !== 1) return;
      if (ws.bufferedAmount > 8 * 1024 * 1024) ws.terminate();   // a page that has stopped reading
      else ws.send(text);
    },
    close(id, code, reason) {
      const ws = sockets.get(id);
      sockets.delete(id);
      if (!sockets.size) rooms.delete(name);
      if (ws) ws.close(code, reason);
    },
    now: () => Date.now(),
  });
  return { core, sockets };
}

function join(RoomCore, ws, name, query) {
  if (!rooms.has(name)) rooms.set(name, newRoom(RoomCore, name));
  const { core, sockets } = rooms.get(name);
  const who = { name: query.get("name"), max: query.get("max"), key: query.get("key") };
  const id = core.idFor(who.key);
  const old = sockets.get(id);   // the same page back, before its old connection was missed
  ws.on("message", (data, isBinary) => {
    lastUse = Date.now();
    if (sockets.get(id) === ws) core.receive(id, isBinary ? null : data.toString());
  });
  ws.on("error", () => {});   // a broken message; the socket then closes
  ws.on("close", () => {
    if (sockets.get(id) !== ws) return;   // the room closed it, or this page has connected again since
    sockets.delete(id);
    core.leave(id);
    if (!sockets.size) rooms.delete(name);
  });
  sockets.set(id, ws);
  if (old) old.close(4004, "connected again");
  core.join(id, who);
}

// The WebSocket side is the ws library that playwright-core carries: it's far better proven than one written for this.
async function serveRooms(servers) {
  const { RoomCore, CODE } = await import(pathToFileURL(path.join(__dirname, "rooms-core.mjs")).href);
  const { wsServer } = require(path.join(settings.core, "lib", "utilsBundle.js"));
  // A message over the room's own limit (8 KB) gets the room's own answer, as on the site. This one only protects the server.
  const wss = new wsServer({ noServer: true, maxPayload: 1024 * 1024, perMessageDeflate: false });
  const upgrade = (req, socket, head) => {
    lastUse = Date.now();
    socket.on("error", () => {});
    const [pathname, query = ""] = req.url.split("?");
    const m = ROOM_ADDRESS.exec(pathname);
    if (!m || !CODE.test(m[1])) return socket.end("HTTP/1.1 404 Not Found\r\nconnection: close\r\ncontent-length: 0\r\n\r\n");
    // A page opened without a room code meets only the players of its own look (index.js gives them this cookie), not
    // whoever else in the run is in the public room.
    const look = /(?:^|;\s*)playtest=([a-z0-9]+)/.exec(req.headers.cookie || "");
    wss.handleUpgrade(req, socket, head, (ws) => join(RoomCore, ws, (look ? look[1] : "") + ":" + m[1], new URLSearchParams(query)));
  };
  for (const s of servers) s.on("upgrade", upgrade);
  setInterval(() => {
    for (const room of rooms.values()) room.core.tick();
  }, 30000).unref();
}

// ---------- the server's own process ----------

// Whether anything answers on this port, on either kind of local address. Binding alone wouldn't tell: macOS lets one
// program take 127.0.0.1 while another already has the same port on every address.
async function taken(port) {
  const tries = ["127.0.0.1", "::1"].map((host) => new Promise((done) => {
    const s = net.connect({ port, host });
    const end = (yes) => {
      s.destroy();
      done(yes);
    };
    s.setTimeout(500, () => end(false));
    s.on("connect", () => end(true));
    s.on("error", () => end(false));
  }));
  return (await Promise.all(tries)).includes(true);
}

function listen(server, port, host) {
  return new Promise((done, no) => {
    server.once("error", no);
    server.listen({ port, host }, () => {
      server.off("error", no);
      done();
    });
  });
}

async function main() {
  const handler = (req, res) => answer(req, res).catch(() => res.destroy());
  const v4 = http.createServer(handler);
  const v6 = http.createServer(handler);   // "localhost" can mean either address, so both are this server
  await serveRooms([v4, v6]);
  for (const port of PORTS) {
    if (await taken(port)) continue;
    try {
      await listen(v4, port, "127.0.0.1");
    } catch {
      continue;
    }
    await listen(v6, port, "::1").catch(() => {});
    me.port = port;
    break;
  }
  if (!me.port) {
    console.log("every port this run may use is taken (" + PORTS.join(", ") + "): stop one of your own servers");
    process.exit(3);
  }
  fs.writeFileSync(HERE + "." + me.pid, JSON.stringify(me));
  fs.renameSync(HERE + "." + me.pid, HERE);
  for (const s of ["SIGTERM", "SIGINT", "SIGHUP"]) process.on(s, end);
  setInterval(() => {
    if (!fs.existsSync(STATE)) process.exit(0);   // the run is over and its folder deleted
    const quiet = Date.now() - lastUse;
    if (!mine() && quiet > 15000) process.exit(0);   // another server has taken over
    if (quiet > IDLE_MS && !turns("browsers").length) end();
  }, 3000);
}

// ---------- finding it, starting it, stopping it ----------

// A file's or folder's part of the address, after the port. Null when the server doesn't have it.
function placeOf(file) {
  for (const [name, root] of [["build", WORKSPACE], ["tmp", TMP]]) {
    const inside = path.relative(root, file).split(path.sep);
    if (inside[0] !== "..") return [name, ...inside.filter(Boolean)].map(encodeURIComponent).join("/");
  }
  return null;
}

// The address of a folder (the workspace if none is named), from the server that's running or a new one.
async function address(folder = WORKSPACE) {
  const isFolder = (f) => fs.existsSync(f) && fs.statSync(f).isDirectory();
  const at = [path.resolve(folder), path.join(WORKSPACE, folder)].find(isFolder);
  if (!at) throw new Error("there's no folder called " + folder);
  if (!placeOf(at)) throw new Error(folder + " is outside the workspace and $TMPDIR, so the run's server can't have it");
  return (await ensure()).url + placeOf(at) + "/";
}

// Asks a server something and gives its answer: {} when it isn't one of ours or isn't there, null when it's too slow.
function ask(port, address, method = "GET") {
  return new Promise((done) => {
    const req = http.request({ host: "127.0.0.1", port, path: address, method, timeout: 2000 }, (res) => {
      let text = "";
      res.on("data", (d) => (text += d));
      res.on("end", () => {
        try {
          done(JSON.parse(text));
        } catch {
          done({});
        }
      });
    });
    req.on("timeout", () => req.destroy(new Error("slow")));
    req.on("error", (e) => done(e.message === "slow" ? null : {}));
    req.end();
  });
}

async function running() {
  for (let tries = 0; tries < 5; tries++) {   // a very busy Mac can take a while to answer
    const at = readJson(HERE);
    if (!at) return null;
    const got = await ask(at.port, "/_playtest/status");
    if (got) return got.id === at.id ? { ...at, url: "http://localhost:" + at.port + "/" } : null;
  }
  return null;
}

async function ensure() {
  const there = await running();
  if (there) return there;
  const done = await takeTurn("starting", 1, { waitMs: 30000, what: "starting the server",
    late: () => "the run's server didn't start within 30 seconds" });
  try {
    return (await running()) || (await start());
  } finally {
    done();
  }
}

async function start() {
  const log = fs.openSync(LOG, "a");
  const from = fs.fstatSync(log).size;
  const env = { ...process.env };
  delete env.NODE_OPTIONS;   // meant for the script that needed the server
  // Its own session and its own log: a server that held on to this command's output would keep the command from ending.
  const child = spawn(process.execPath, [__filename], { cwd: settings.run, env, detached: true, stdio: ["ignore", log, log] });
  fs.closeSync(log);
  let ended = false;
  child.on("error", () => (ended = true));
  child.on("exit", () => (ended = true));
  for (let waited = 0; waited < 20000 && !ended; waited += 50) {
    const at = readJson(HERE);
    if (at && at.pid === child.pid) {
      const up = await running();
      if (up) {
        child.unref();
        return up;
      }
    }
    await sleep(50);
  }
  try {
    child.kill("SIGKILL");
  } catch {}
  throw new Error("the run's server didn't start: " + (fs.readFileSync(LOG, "utf8").slice(from).trim() || "no reason given"));
}

async function stop() {
  const at = await running();
  if (!at) return "No server is running.";
  const open = turns("browsers").filter((t) => t.pid !== process.pid);
  if (open.length) {
    return "Left running: " + open.map((t) => t.what).join(" and ") + " still " + (open.length === 1 ? "has" : "have")
      + " a browser open. It stops by itself after 10 minutes without use.";
  }
  await ask(at.port, "/_playtest/stop?" + at.id, "POST");
  for (let i = 0; i < 20; i++) {
    if (!(await running())) return "The server has stopped.";
    await sleep(100);
  }
  return "The server hasn't stopped yet. It stops by itself after 10 minutes without use.";
}

module.exports = { TYPES, address, contentType, ensure, locate, placeOf, running, stop };
if (require.main === module) {
  main().catch((e) => {
    console.log(String((e && e.stack) || e));
    process.exit(1);
  });
}
