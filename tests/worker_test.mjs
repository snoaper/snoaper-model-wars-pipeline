// Unit tests for site-worker/worker.js's pure logic, run with macOS's built-in JavaScript engine:
//   /System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc -m tests/worker_test.mjs
if (typeof URL === "undefined") {
  // jsc has no URL class; this stand-in parses the simple https links the tests use.
  globalThis.URL = function (s) {
    const m = /^([a-z]+:)\/\/(?:([^/@:]*)(?::([^/@]*))?@)?([^/:?#]+)(:\d+)?(\/[^?#]*)?(\?[^#]*)?(#.*)?$/.exec(s);
    if (!m) throw new TypeError("Invalid URL");
    this.protocol = m[1]; this.username = m[2] || ""; this.password = m[3] || "";
    this.hostname = m[4]; this.pathname = m[6] || "/"; this.search = m[7] || ""; this.hash = m[8] || "";
    this.origin = m[1] + "//" + m[4] + (m[5] || "");
    this.href = this.origin + this.pathname + this.search + this.hash;
  };
}
import worker, { merge, validateCatalog, cleanResult, resultLink, validId, segments, validRunId, validBuildPath,
         normalisePrompt, taskOf, BOUNDARY_START, contentType, hex, roundsOnly, listingOf, readChecks } from "../site-worker/worker.js";

let passed = 0, failed = 0;
function check(name, fn) {
  try { const r = fn(); if (r === false) throw new Error("returned false"); passed++; print("ok   " + name); }
  catch (e) { failed++; print("FAIL " + name + ": " + e.message); }
}
function throws(fn, why) { try { fn(); } catch (e) { return true; } throw new Error("expected an error: " + why); }

const site = JSON.parse(read("tests/site-catalog-sample.json"));
const fresh = () => JSON.parse(JSON.stringify(site));
const play = "https://model-wars-runs.snoaper.workers.dev/20261219-120000-ollama-qwen4-35b-a3b-high/";
const card = { id: "mwp-20261219-120000-ollama-qwen4-35b-a3b-high", model: "Qwen4 35B-A3B (NVFP4)", effort: "High",
  title: "Gravity Flip", kind: "Game", url: play, seconds: 188, tokens: 540228, costMicros: 11300, estimatedCost: true,
  notes: "Automated Model Wars Pipeline run.", buildMachine: "MAC-01", harness: "Codex" };

check("the live catalog passes the site's rules", () => validateCatalog(fresh()));
check("a card is added to its round", () => {
  const m = merge(fresh(), [{ round: "one-prompt-youtube-games", result: cleanResult(card) }]);
  validateCatalog(m.catalog);
  const r = m.catalog.rounds.find(x => x.id === "one-prompt-youtube-games");
  return m.added === 1 && r.results[r.results.length - 1].id === card.id;
});
check("the site's own results stay first and unchanged", () => {
  const m = merge(fresh(), [{ round: "one-prompt-youtube-games", result: card }]);
  const before = site.rounds.find(x => x.id === "one-prompt-youtube-games").results;
  const after = m.catalog.rounds.find(x => x.id === "one-prompt-youtube-games").results;
  return JSON.stringify(after.slice(0, before.length)) === JSON.stringify(before);
});
check("a card for a missing round is left out", () => merge(fresh(), [{ round: "no-such-round", result: card }]).added === 0);
check("a card whose id the round already uses is left out", () =>
  merge(fresh(), [{ round: "one-prompt-youtube-games", result: { ...card, id: "gpt-6-2-sol" } }]).added === 0);
check("an external https link is kept as is", () => resultLink(play) === play);
check("a snoaper.uk link becomes a path", () => resultLink("https://snoaper.uk/model-wars/x/") === "/model-wars/x/");
check("an http link is refused", () => throws(() => resultLink("http://example.com/"), "http"));
check("a result without a title is refused", () => throws(() => cleanResult({ ...card, title: " " }), "title"));
check("a negative token count is refused", () => throws(() => cleanResult({ ...card, tokens: -1 }), "tokens"));
check("a fractional cost is refused", () => throws(() => cleanResult({ ...card, costMicros: 1.5 }), "cost"));
check("a catalog with a bad card is refused", () => {
  const m = merge(fresh(), [{ round: "one-prompt-youtube-games", result: { ...card, url: "javascript:alert(1)" } }]);
  return throws(() => validateCatalog(m.catalog), "bad url");
});
check("ids", () => validId("mwp-abc-123") && !validId("Mwp") && !validId("a.b") && !validId(""));
check("run ids", () => validRunId("20261218-233137-qwen3.6-35b-a3b-4bit-high") && !validRunId("../x") && !validRunId("a..b") && !validRunId(""));
check("build paths", () => validBuildPath(["index.html"]) && validBuildPath(["assets", "game.js"]) &&
  !validBuildPath([".."]) && !validBuildPath(["a\\b"]) && !validBuildPath([]));
check("path segments are decoded", () => JSON.stringify(segments("/a%20b/c/")) === JSON.stringify(["a b", "c"]));
check("bad percent-encoding is refused", () => throws(() => segments("/%E0%A4%A"), "decode"));
check("prompts compare without CRLF or edge whitespace", () => normalisePrompt("  a\r\nb \n") === "a\nb");
check("content types", () => contentType("x/INDEX.HTML").indexOf("text/html") === 0 && contentType("a.glb") === "model/gltf-binary" && contentType("noext") === "application/octet-stream");
check("hex", () => hex(new Uint8Array([0, 15, 16, 255]).buffer) === "000f10ff");

// The task, as the pipeline's listing.task_of: the prompt without the boundary paragraph.
const yt = site.rounds.find(function (r) { return r.id === "one-prompt-youtube-games"; }).prompt;
const ytTask = "Make a short game that can go viral for YouTube games. You have one prompt to make the entire game.";
check("a round's task drops the boundary paragraph", () => taskOf(yt) === ytTask);
check("a prompt that's only the task is unchanged", () => taskOf(ytTask) === ytTask && taskOf("a\r\n\nb ") === "a\n\nb");
check("the paragraph is dropped wherever it sits", () => taskOf("x\n\n" + BOUNDARY_START + " Work only here.\n\ny") === "x\n\ny");
check("every round with the paragraph keeps a task", () => site.rounds.every(function (r) {
  const t = taskOf(r.prompt);
  return t.length > 20 && t.indexOf(BOUNDARY_START) < 0;
}));

// Standalone mode (your own Cloudflare, no website): the rounds come from snoaper.uk's catalog, without its results.
check("standalone keeps every round but none of the site's results", () => {
  const d = roundsOnly(fresh());
  return d.rounds.length === site.rounds.length && d.rounds.every(function (r) { return !r.results || r.results.length === 0; });
});
check("standalone rounds still pass the site's rules", () => validateCatalog(roundsOnly(fresh())));
check("a card can be added to a standalone round", () => {
  const m = merge(roundsOnly(fresh()), [{ round: "one-prompt-youtube-games", result: cleanResult(card) }]);
  validateCatalog(m.catalog);
  return m.added === 1;
});
const src = read("site-worker/worker.js");
check("the results page builds its cards without innerHTML", () => src.indexOf("innerHTML") < 0);
check("the entry file exports the handler and the rooms' class, and nothing else", () => {
  const entry = read("site-worker/index.js");
  return /^export default worker;$/m.test(entry) && /^export \{ Room \} from "\.\/room\.js";$/m.test(entry)
    && (entry.match(/export /g) || []).length === 2;
});

// When each result was made (added 19 December 2026), for its age on the page
check("a card keeps when it was made, as a time or a date", () =>
  cleanResult({ ...card, completedAt: "2026-12-19T12:04:31.250Z" }).completedAt === "2026-12-19T12:04:31.250Z"
  && cleanResult({ ...card, completedAt: " 2026-12-17 " }).completedAt === "2026-12-17"
  && !("completedAt" in cleanResult(card)) && !("completedAt" in cleanResult({ ...card, completedAt: "" })));
const CHECKS = { passed: 1, total: 2, items: [
  { name: "2 kg, 60°, 500 N for 0.04 s, no air", pass: true, expected: "8.83 m", got: "8.83 m" },
  { name: "With air", pass: false, expected: "38.57 m", got: "40.78 m" }], version: "abc123def456" };
check("a card keeps its round checks exactly as sent", () =>
  JSON.stringify(cleanResult({ ...card, checks: CHECKS }).checks) === JSON.stringify(CHECKS)
  && !("checks" in cleanResult(card)) && readChecks(null) === null);
check("check counts that don't match the checks are refused", () => throws(() => cleanResult({ ...card, checks: { ...CHECKS, passed: 2 } }))
  && throws(() => readChecks({ passed: 0, total: 1, items: [{ name: "x", pass: "yes" }] }))
  && throws(() => readChecks({ passed: 0, total: 0, items: "none" })));
check("a card with a date that isn't one is refused", () =>
  ["17/12/2026", "2026-02-30", "soon", 20261217].every((d) => throws(() => cleanResult({ ...card, completedAt: d }), d)));
check("an older card without a date gets the time it was listed; a dated card keeps its own", () => {
  const old = listingOf({ round_id: "r", listing_json: JSON.stringify(card), published_at: "2026-12-19T13:00:00.000Z" });
  const dated = listingOf({ round_id: "r", listing_json: JSON.stringify({ ...card, completedAt: "2026-12-18T09:00:00.000Z" }),
                            published_at: "2026-12-19T13:00:00.000Z" });
  return old.result.completedAt === "2026-12-19T13:00:00.000Z" && dated.result.completedAt === "2026-12-18T09:00:00.000Z"
    && old.round === "r";
});
check("a merged catalog with dated cards passes the site's rules", () => {
  const m = merge(fresh(), [{ round: "one-prompt-youtube-games", result: cleanResult({ ...card, completedAt: "2026-12-19" }) }]);
  return validateCatalog(m.catalog) && m.added === 1;
});

// Rooms (added 22 December 2026): which addresses reach one, with stand-ins for Cloudflare's storage and requests
const headers = (given) => {
  const all = {};
  for (const k of Object.keys(given || {})) all[k.toLowerCase()] = given[k];
  return { get: (name) => (name.toLowerCase() in all ? all[name.toLowerCase()] : null) };
};
globalThis.Response = function (body, init) {
  this.body = body;
  this.status = (init && init.status) || 200;
  this.headers = headers(init && init.headers);
};
const RUN = "20261222-101500-codex-gpt-6-2-high";
const SOCKET = { Upgrade: "websocket", Connection: "Upgrade" };
const LIVE = "https://model-wars-runs.example.workers.dev", OWN = "https://games.example.com";
// One request to the whole Worker. What reached storage or a room is kept in asked.
let asked;
function ask(address, options) {
  const o = Object.assign({ method: "GET", headers: SOCKET, env: {} }, options);
  asked = { rooms: [], runs: [], files: [] };
  const env = Object.assign({
    DB: { prepare: (sql) => ({ bind: (run) => ({ first: async () => {
      asked.runs.push(run);
      return /FROM runs WHERE run_id = \?1/.test(sql) && run === RUN ? { run_id: run } : null;
    } }) }) },
    BUCKET: { get: async (key) => { asked.files.push(key); return key === "runs/" + RUN + "/build/index.html" ? { body: "<h1>", httpEtag: "e" } : null; } },
    ROOMS: { idFromName: (name) => ({ name: name }), get: (id) => ({ fetch: async (request) => {
      asked.rooms.push(id.name);
      asked.request = request;
      return { status: 101 };
    } }) },
  }, o.env);
  const request = { url: address, method: o.method, headers: headers(o.headers) };
  let got = null;
  worker.fetch(request, env, { passThroughOnException() {} }).then((r) => { got = r; }, (e) => { got = e; });
  drainMicrotasks();
  asked.same = asked.request === request;
  return got;
}
const room = (address, options) => { const r = ask(address, options); return r.status + " " + (asked.rooms.join() || "-"); };
const equal = (got, want) => { if (got !== want) throw new Error("got " + got + ", expected " + want); return true; };
const ALONE = { STANDALONE: "1" };

check("a room is beside the build's page, and belongs to the run whatever folder that's in", () =>
  equal(room(LIVE + "/" + RUN + "/_rooms/open?name=Ada&max=4&v=1"), "101 " + RUN + ":open") && asked.same
  && equal(room(LIVE + "/" + RUN + "/dist/web/_rooms/ada-1"), "101 " + RUN + ":ada-1")
  && equal(room(LIVE + "/" + RUN + "/_rooms/x/_rooms/y"), "101 " + RUN + ":y"));
check("...on your own results site too", () =>
  equal(room(OWN + "/" + RUN + "/_rooms/open", { env: ALONE }), "101 " + RUN + ":open"));
check("a room is only for a run that exists", () =>
  equal(room(LIVE + "/20261222-000000-nobody/_rooms/open"), "404 -") && equal(asked.runs.join(), "20261222-000000-nobody")
  && equal(room(LIVE + "/a..b/_rooms/open"), "404 -") && equal(room(LIVE + "/_rooms/open"), "404 -")
  && equal(room(OWN + "/model-wars/_rooms/open", { env: ALONE }), "404 -"));
check("anything but a WebSocket is told what the address is for", () => {
  for (const o of [{ headers: {} }, { headers: { Upgrade: "h2c" } }, { method: "POST" }, { method: "HEAD", headers: {} }]) {
    equal(room(LIVE + "/" + RUN + "/_rooms/open", o), "426 -");
  }
  return /^text\/plain/.test(ask(LIVE + "/" + RUN + "/_rooms/open", { headers: {} }).headers.get("content-type"))
    && equal(room(LIVE + "/" + RUN + "/_rooms/open", { headers: { UPGRADE: "WebSocket" } }), "101 " + RUN + ":open");
});
check("another site's pages can't use the rooms", () => {
  const from = (origin) => room(LIVE + "/" + RUN + "/_rooms/open", { headers: { ...SOCKET, Origin: origin } });
  for (const o of ["https://evil.example", "http://model-wars-runs.example.workers.dev", LIVE + ".evil.example", LIVE + ":8443", "https://snoaper.uk", "file://"]) {
    equal(from(o) + " " + asked.runs.length, "403 - 0");
  }
  return equal(from(LIVE), "101 " + RUN + ":open") && equal(from("null"), "101 " + RUN + ":open");
});
check("a Worker deployed without rooms says so in words, and still serves builds", () => {
  const r = ask(LIVE + "/" + RUN + "/_rooms/open", { env: { ROOMS: undefined } });
  equal(r.status + " " + r.headers.get("content-type") + " " + asked.runs.length, "503 text/plain; charset=utf-8 0");
  return equal(typeof r.body === "string" && r.body.indexOf("without rooms") > 0, true)
    && equal(ask(LIVE + "/" + RUN + "/", { headers: {}, env: { ROOMS: undefined } }).body, "<h1>");
});
check("an address that isn't quite a room's is looked up as a file of the build, as before", () => {
  for (const p of ["/_rooms/Open", "/_rooms/a.b", "/_rooms/-a", "/_rooms/" + "a".repeat(33), "/_rooms/a%20b", "/_rooms/open/", "/_rooms/", "/_rooms/a/b", "/x_rooms/a", "/rooms/a"]) {
    equal(room(LIVE + "/" + RUN + p) + " " + (asked.files.length === 1), "404 - true");
  }
  return equal(ask(LIVE + "/" + RUN + "/_rooms/a.b", { method: "POST" }).status, 405)
    && equal(ask(LIVE + "/" + RUN + "/", { method: "POST" }).status, 405)
    && equal(ask(LIVE + "/" + RUN + "/").body, "<h1>") && equal(ask(LIVE + "/%E0%A4%A/_rooms/open").status, 400);
});
check("the main site's own addresses never reach a room", () => {
  globalThis.fetch = async (request) => ({ status: 200, passed: request.url });
  const at = "https://snoaper.uk/" + RUN + "/_rooms/open";
  return equal(ask(at).passed, at) && equal(asked.rooms.length + asked.runs.length, 0);
});
check("the code's pattern is the one the rooms use", () => {
  const code = /export const CODE = \/\^(.*)\$\/;/.exec(read("site-worker/rooms-core.js"))[1];
  return src.indexOf("_rooms\\/(" + code + ")$/;") > 0;
});
check("the Worker's one file still stands alone, so it can be deployed through the API", () =>
  !/^\s*import /m.test(src) && src.indexOf("cloudflare:workers") < 0 && src.indexOf("`") < 0);

print("\n" + passed + " passed, " + failed + " failed");
if (failed) throw new Error("tests failed");
