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
import { merge, validateCatalog, cleanResult, resultLink, validId, segments, validRunId, validBuildPath,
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
check("the entry file exports only the handler", () => {
  const entry = read("site-worker/index.js");
  return /export default worker;/.test(entry) && (entry.match(/export /g) || []).length === 1;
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

print("\n" + passed + " passed, " + failed + " failed");
if (failed) throw new Error("tests failed");
