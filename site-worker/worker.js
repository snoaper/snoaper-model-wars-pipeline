// model-wars-runs: the site end of the Snoaper Model Wars Pipeline's automatic upload. On snoaper.uk:
//
// - snoaper.uk/api/model-wars/runs/...    the upload API (docs/UPLOAD.md in the pipeline): files, build, record, listing
// - snoaper.uk/model-wars/catalog.json    the site's catalog, with published pipeline runs added to their rounds
// - model-wars-runs.snoaper.workers.dev   each run's build, on its own site so it can't touch snoaper.uk's logins
//
// People can play a build together: an address beside it that ends in /_rooms/<code> is a room, a Durable Object whose
// class is in room.js. Without the ROOMS binding there are no rooms, and the rest works as it always has.
//
// On your own site, set SITE_ORIGIN (and the rest of wrangler.toml) to your own domain and Cloudflare account.
//
// Standalone (STANDALONE = "1", what the pipeline's Settings steps set up): no website of your own is needed. The
// Worker's workers.dev address serves everything: the upload API, the catalog (the rounds from ROUNDS_FROM, with
// only your own results), a results page at /, and each build at /<run>/.
//
// The site's own code and files are never changed. If anything goes wrong with the catalog, visitors get the site's
// original catalog. This file has no template literals, so it can be deployed through the Cloudflare API as is.

const API = "/api/model-wars/runs";
const CATALOG = "/model-wars/catalog.json";
let SITE = "https://snoaper.uk";   // the site's address: SITE_ORIGIN in wrangler.toml, snoaper.uk if unset
const SECTIONS = { games: "Game", images: "Image", audio: "Audio", video: "Video", engineering: "Project", design: "Design",
  "digital-twin": "Digital twin" };
let SITE_ORIGINS = ["https://snoaper.uk", "https://www.snoaper.uk"];

let PLAY = "";   // standalone: builds play on the Worker's own address

function useSite(env, url) {
  if (env && env.STANDALONE === "1" && url) {
    SITE = url.origin;
    SITE_ORIGINS = [];   // links stay whole: builds and pages share this one address
    PLAY = url.origin;
    return;
  }
  if (!env || !env.SITE_ORIGIN) return;
  const u = new URL(env.SITE_ORIGIN);
  const bare = u.host.replace(/^www\./, "");
  SITE = u.origin;
  SITE_ORIGINS = ["https://" + bare, "https://www." + bare];
}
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

class HttpError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    useSite(env, url);
    if (env.STANDALONE === "1") return standalone(request, env, url);
    if (url.hostname.endsWith(".workers.dev")) {
      return guard(function () { return play(request, env, url); });
    }
    if (url.pathname === CATALOG) {
      // If this Worker fails in any way, the request goes on to the site as if the Worker weren't there.
      ctx.passThroughOnException();
      return catalog(request, env);
    }
    if (url.pathname === API || url.pathname.indexOf(API + "/") === 0) {
      return guard(function () { return api(request, env, url); });
    }
    return fetch(request);
  },
};

function standalone(request, env, url) {
  if (url.pathname === API || url.pathname.indexOf(API + "/") === 0) {
    return guard(function () { return api(request, env, url); });
  }
  if (url.pathname === CATALOG) return guard(function () { return catalog(request, env); });
  if (url.pathname === "/" || url.pathname === "/model-wars" || url.pathname === "/model-wars/") {
    if (request.method !== "GET" && request.method !== "HEAD") return json(405, { error: "method not allowed" });
    return page(RESULTS_PAGE, "text/html; charset=utf-8");
  }
  if (url.pathname === "/model-wars/page.js") return page(RESULTS_SCRIPT, "text/javascript; charset=utf-8");
  return guard(function () { return play(request, env, url); });
}

function page(body, type) {
  return new Response(body, { headers: {
    "content-type": type, "cache-control": "no-cache", "x-content-type-options": "nosniff",
    "content-security-policy": "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; " +
      "script-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
  } });
}

// Where the rounds come from: the site's own catalog, or in standalone mode the catalog named by ROUNDS_FROM
// (snoaper.uk's by default), whose own results are dropped so the page shows only this Worker's.
function baseCatalogUrl(env) {
  if (env.STANDALONE === "1") return env.ROUNDS_FROM || "https://snoaper.uk/model-wars/catalog.json";
  return env.PAGES_ORIGIN + CATALOG;
}

export function roundsOnly(data) {
  for (const round of data.rounds || []) {
    if (round && Array.isArray(round.results)) round.results = [];
  }
  return data;
}

async function guard(handler) {
  try {
    return await handler();
  } catch (e) {
    if (e instanceof HttpError) return json(e.status, { error: e.message });
    return json(500, { error: "the Worker failed: " + String((e && e.message) || e) });
  }
}

// ---------- the catalog ----------

async function catalog(request, env) {
  const alone = env.STANDALONE === "1";
  if (request.method !== "GET" && request.method !== "HEAD") {
    return alone ? json(405, { error: "method not allowed" }) : fetch(request);
  }
  const original = await fetch(baseCatalogUrl(env), { headers: { "user-agent": "model-wars-runs" } });
  if (!original.ok) {
    return alone ? json(502, { error: "couldn't read the rounds (" + original.status + ")" }) : fetch(request);
  }
  let text = await original.text();
  if (alone) text = JSON.stringify(roundsOnly(JSON.parse(text)));
  let body = text;
  let note = "static";
  try {
    const data = JSON.parse(text);
    const removed = alone ? 0 : removeSiteResults(data);
    const rows = (await env.DB.prepare(
      "SELECT round_id, listing_json, published_at FROM runs WHERE published_at IS NOT NULL AND unpublished_at IS NULL " +
      "ORDER BY published_at, run_id").all()).results || [];
    if (rows.length || removed) {
      const listings = rows.map(listingOf);
      const merged = merge(data, listings);
      validateCatalog(merged.catalog);
      body = JSON.stringify(merged.catalog);
      note = "merged " + merged.added + (removed ? ", removed " + removed : "");
    }
  } catch (e) {
    body = text;
    note = "static (merge failed: " + String((e && e.message) || e).slice(0, 120) + ")";
  }
  return new Response(request.method === "HEAD" ? null : body, {
    status: 200,
    headers: {
      "content-type": "application/json",
      "cache-control": "no-store",
      "x-model-wars-runs": note.replace(/[^\x20-\x7e]/g, "?"),
    },
  });
}

// Site results taken off the page at the owner's request, by round. The site's own catalog still lists them and its
// files are still there, so they stay off only while this Worker serves the catalog; the lasting fix is removing
// them from the site's source.
//   - the first Qwen4 35B-A3B "Orbit" (High): compromised, removed 19 December 2026
export const REMOVED_SITE_RESULTS = { "one-prompt-youtube-games": ["qwen4-35b-a3b-high"] };

export function removeSiteResults(data) {
  let removed = 0;
  for (const round of data.rounds || []) {
    const ids = round && REMOVED_SITE_RESULTS[round.id];
    if (!ids || !Array.isArray(round.results)) continue;
    const before = round.results.length;
    round.results = round.results.filter(function (x) { return !(x && ids.indexOf(x.id) >= 0); });
    removed += before - round.results.length;
  }
  return removed;
}

// Adds each published listing to its round, after the site's own results. A listing whose round has gone, or
// whose id the site now uses, is left out.
// A stored listing as the catalog shows it. Cards listed before 19 December 2026 have no completedAt: they get the
// time they were listed, which for those runs was the same day they ran.
export function listingOf(row) {
  const result = JSON.parse(row.listing_json);
  if (!result.completedAt && row.published_at) result.completedAt = row.published_at;
  return { round: row.round_id, result: result };
}

export function merge(data, listings) {
  let added = 0;
  for (const listing of listings) {
    const round = (data.rounds || []).find(function (r) { return r && r.id === listing.round; });
    if (!round || !Array.isArray(round.results)) continue;
    if (round.results.some(function (x) { return x && x.id === listing.result.id; })) continue;
    round.results.push(listing.result);
    added += 1;
  }
  return { catalog: data, added: added };
}

// ---------- the site's own rules for a catalog (a copy of readCatalog in /model-wars/catalog.js) ----------

function readText(value, label) {
  if (typeof value !== "string" || !value.trim()) throw new Error(label + " is required.");
  return value.trim();
}

export function validId(value) {
  return typeof value === "string" && /^[a-z0-9-]{1,140}$/.test(value);
}

// When a result was made: a date (2026-12-17) or an ISO time (2026-12-19T11:41:12Z). Optional.
const DATE_PATTERN = /^(\d{4})-(\d{2})-(\d{2})(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})?)?$/;

export function readDate(value, label) {
  if (value === null || value === undefined || (typeof value === "string" && !value.trim())) return null;
  const match = typeof value === "string" && DATE_PATTERN.exec(value.trim());
  const day = match && new Date(Date.UTC(+match[1], +match[2] - 1, +match[3]));
  if (!match || day.getUTCMonth() !== +match[2] - 1 || day.getUTCDate() !== +match[3] || isNaN(Date.parse(value.trim()))) {
    throw new Error((label || "Completed date") + " must be a date such as 2026-12-17.");
  }
  return value.trim();
}

function readMetric(value, label) {
  if (value === null || value === undefined) return null;
  if (!Number.isSafeInteger(value) || value < 0) {
    throw new Error(label + " must be a non-negative whole number within range.");
  }
  return value;
}

export function resultLink(value) {
  const link = value.trim();
  if (!link || /[\u0000-\u0020\u007f\\]/.test(link)) throw new Error("Enter a Snoaper path or an HTTPS link.");
  if (link.indexOf("/") === 0 && link.indexOf("//") !== 0) return link;
  let u;
  try {
    u = new URL(link);
  } catch (e) {
    throw new Error("Enter a Snoaper path or an HTTPS link.");
  }
  if (u.protocol !== "https:" || u.username || u.password) throw new Error("Enter a Snoaper path or an HTTPS link.");
  return SITE_ORIGINS.indexOf(u.origin) >= 0 && u.pathname.indexOf("//") !== 0
    ? u.pathname + u.search + u.hash
    : u.href;
}

function nonEmpty(value) {
  return typeof value === "string" && value.trim() !== "";
}

// A build's round checks (mwp/checks.py): how many passed, then each check's name, pass or fail, what was expected
// and what the build gave. The counts must agree with the items.
export function readChecks(value) {
  if (value === undefined || value === null) return null;
  if (typeof value !== "object" || !Array.isArray(value.items) || value.items.length > 20) {
    throw new Error("Checks must list up to 20 items.");
  }
  const clip = (v, n) => String(v ?? "").slice(0, n);
  const items = value.items.map((i) => {
    if (!i || typeof i !== "object" || typeof i.pass !== "boolean") throw new Error("Each check needs a pass or fail.");
    return { name: clip(i.name, 160), pass: i.pass, expected: clip(i.expected, 80), got: clip(i.got, 80) };
  });
  const passed = items.filter((i) => i.pass).length;
  if (value.passed !== passed || value.total !== items.length) throw new Error("The check counts don't match the checks.");
  const out = { passed, total: items.length, items };
  if (typeof value.version === "string" && /^[0-9a-f]{6,64}$/.test(value.version)) out.version = value.version;
  return out;
}

export function cleanResult(result) {
  if (!result || typeof result !== "object") throw new Error("A result must be an object.");
  const seconds = readMetric(result.seconds, "Elapsed seconds");
  const low = readMetric(result.secondsLowerBound, "Elapsed lower bound");
  const high = readMetric(result.secondsUpperBound, "Elapsed upper bound");
  const hasBounds = low !== null || high !== null;
  if (hasBounds && (seconds !== null || low === null || high === null || low > high)) {
    throw new Error("Enter an exact elapsed time or both bounds of the observed time window.");
  }
  const out = {};
  if (result.id) out.id = result.id;
  out.model = readText(result.model, "Model");
  out.title = readText(result.title, "Result title");
  out.kind = readText(result.kind, "Result type");
  out.url = resultLink(readText(result.url, "Result link"));
  if (nonEmpty(result.harness)) out.harness = result.harness.trim();
  if (nonEmpty(result.buildMachine)) out.buildMachine = result.buildMachine.trim();
  if (nonEmpty(result.effort)) out.effort = result.effort.trim();
  if (nonEmpty(result.thumbnail)) out.thumbnail = resultLink(result.thumbnail);
  const completedAt = readDate(result.completedAt);
  if (completedAt) out.completedAt = completedAt;
  const checks = readChecks(result.checks);
  if (checks) out.checks = checks;
  out.seconds = seconds;
  if (hasBounds) {
    out.secondsLowerBound = low;
    out.secondsUpperBound = high;
  }
  out.tokens = readMetric(result.tokens, "Tokens");
  out.costMicros = readMetric(result.costMicros, "API cost");
  if (result.estimatedCost === true) out.estimatedCost = true;
  if (nonEmpty(result.notes)) out.notes = result.notes.trim();
  return out;
}

export function validateCatalog(data) {
  if (!data || !Array.isArray(data.rounds)) throw new Error("The catalog must contain a list of rounds.");
  const ids = {};
  for (const round of data.rounds) {
    const id = readText(round && round.id, "Round ID");
    if (!validId(id) || ids[id]) throw new Error("Each round needs a unique ID.");
    ids[id] = true;
    const section = round.section === undefined ? "games" : round.section;
    if (typeof section !== "string" || !Object.prototype.hasOwnProperty.call(SECTIONS, section)) {
      throw new Error("Choose a valid Model Wars section.");
    }
    if (!Array.isArray(round.results)) throw new Error("Each round needs a results list.");
    const resultIds = {};
    for (const result of round.results) {
      const rid = result && result.id;
      if (rid !== undefined && (!validId(rid) || resultIds["#" + rid])) {
        throw new Error("Result IDs must be unique within the round.");
      }
      resultIds["#" + rid] = true;
      cleanResult(result);
    }
    readText(round.title, "Round title");
    readText(round.prompt, "Prompt");
  }
  return true;
}

// ---------- the upload API ----------

async function api(request, env, url) {
  const auth = await authorised(request, env);
  if (auth === "off") throw new HttpError(503, "uploads aren't set up yet: the Worker has no token hash");
  if (auth !== "yes") throw new HttpError(401, "unauthorised");

  const parts = segments(url.pathname.slice(API.length));
  const method = request.method;
  if (parts.length === 0) {
    if (method !== "GET") throw new HttpError(405, "method not allowed");
    const rows = (await env.DB.prepare(
      "SELECT run_id, round_id, result_id, stored_at, published_at, unpublished_at FROM runs " +
      "ORDER BY stored_at DESC LIMIT 500").all()).results || [];
    return json(200, { runs: rows });
  }

  const run = parts[0];
  if (!validRunId(run)) throw new HttpError(400, "not a valid run id");
  const base = "runs/" + run + "/";

  if (parts.length === 1) {
    if (method === "PUT") return putRecord(request, env, run, base);
    if (method === "GET") return getObject(env, base + "run.json", "application/json");
    throw new HttpError(405, "method not allowed");
  }
  if (parts[1] === "files" && parts.length === 3) {
    if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$/.test(parts[2])) throw new HttpError(400, "not a valid file name");
    if (method === "PUT") return putObject(request, env, base + "files/" + parts[2], parts[2]);
    if (method === "GET") return getObject(env, base + "files/" + parts[2]);
    throw new HttpError(405, "method not allowed");
  }
  if (parts[1] === "build" && parts.length >= 3) {
    const path = parts.slice(2).join("/");
    if (!validBuildPath(parts.slice(2))) throw new HttpError(400, "not a valid build path");
    if (method === "PUT") return putObject(request, env, base + "build/" + path, path);
    if (method === "GET") return getObject(env, base + "build/" + path);
    throw new HttpError(405, "method not allowed");
  }
  if (parts[1] === "listing" && parts.length === 2) {
    if (method === "PUT") return putListing(request, env, run, url.searchParams.get("dry_run") === "1");
    if (method === "GET") return getListing(env, run);
    if (method === "DELETE") return unpublish(env, run);
    throw new HttpError(405, "method not allowed");
  }
  throw new HttpError(404, "not found");
}

async function authorised(request, env) {
  const want = String(env.UPLOAD_TOKEN_SHA256 || "").trim().toLowerCase();
  if (!/^[0-9a-f]{64}$/.test(want)) return "off";
  const m = /^Bearer (\S+)$/.exec(request.headers.get("authorization") || "");
  if (!m) return "no";
  const got = await sha256Hex(new TextEncoder().encode(m[1]));
  let diff = 0;
  for (let i = 0; i < 64; i++) diff |= got.charCodeAt(i) ^ want.charCodeAt(i);
  return diff === 0 ? "yes" : "no";
}

// Stores a file. R2 checks the body against the sha256 the pipeline sent, and refuses it if they differ.
async function putObject(request, env, key, name) {
  const want = wantedSha(request);
  const type = request.headers.get("content-type") || contentType(name);
  // Stream the body straight into R2 when its length is known; otherwise read it first.
  const body = request.headers.get("content-length") ? request.body : await request.arrayBuffer();
  let obj;
  try {
    obj = await env.BUCKET.put(key, body === null ? "" : body, { sha256: want, httpMetadata: { contentType: type } });
  } catch (e) {
    throw new HttpError(400, "not stored: the body doesn't match x-content-sha256 (" + String(e.message || e) + ")");
  }
  return json(200, { name: name, sha256: hex(obj.checksums.sha256), bytes: obj.size });
}

async function putRecord(request, env, run, base) {
  const want = wantedSha(request);
  const raw = await request.arrayBuffer();
  if (raw.byteLength > 5000000) throw new HttpError(413, "run.json is too large");
  const got = await sha256Hex(raw);
  if (got !== want) throw new HttpError(400, "sha256 mismatch: run.json hashes to " + got);
  let record;
  try {
    record = JSON.parse(new TextDecoder().decode(raw));
  } catch (e) {
    throw new HttpError(400, "run.json isn't valid JSON");
  }
  if (!record || typeof record !== "object" || (record.run_id !== undefined && record.run_id !== run)) {
    throw new HttpError(400, "run.json is for a different run");
  }
  await env.BUCKET.put(base + "run.json", raw, { sha256: want, httpMetadata: { contentType: "application/json" } });
  // What a listing is matched on: the run's task (runs since 19 December), else the whole prompt it was sent.
  const p = record.prompt || {};
  const promptSha = /^[0-9a-f]{64}$/.test(p.task_sha256 || "") ? p.task_sha256
    : (typeof p.sha256 === "string" ? p.sha256 : null);
  const now = new Date().toISOString();
  await env.DB.prepare(
    "INSERT INTO runs (run_id, record_sha256, prompt_sha256, stored_at) VALUES (?1, ?2, ?3, ?4) " +
    "ON CONFLICT(run_id) DO UPDATE SET record_sha256 = ?2, prompt_sha256 = ?3, stored_at = ?4"
  ).bind(run, got, promptSha, now).run();
  const playUrl = playBase(env) + "/" + encodeURIComponent(run) + "/";
  const entry = record.build && typeof record.build.entry_file === "string" ? record.build.entry_file : "";
  return json(200, {
    run_id: run,
    stored_at: now,
    url: SITE + "/model-wars/",
    play_url: playUrl,
    preview_url: entry && entry !== "index.html" ? playUrl + entry.split("/").map(encodeURIComponent).join("/") : playUrl,
  });
}

async function putListing(request, env, run, dryRun) {
  const row = await env.DB.prepare("SELECT * FROM runs WHERE run_id = ?1").bind(run).first();
  if (!row) throw new HttpError(404, "upload the run's record before its listing");
  let listing;
  try {
    listing = JSON.parse(await request.text());
  } catch (e) {
    throw new HttpError(400, "the listing isn't valid JSON");
  }
  if (!listing || !validId(listing.round)) throw new HttpError(400, "the listing needs a valid round id");
  const result = listing.result || {};
  if (!validId(result.id)) throw new HttpError(400, "the result needs an id of lowercase letters, digits and dashes");
  const playUrl = playBase(env) + "/" + encodeURIComponent(run) + "/";
  if (typeof result.url !== "string" || result.url.indexOf(playUrl) !== 0) {
    throw new HttpError(400, "the result's link must point at this run's build: " + playUrl);
  }

  const original = await fetch(baseCatalogUrl(env), { headers: { "user-agent": "model-wars-runs" } });
  if (!original.ok) throw new HttpError(502, "couldn't read the site's catalog (" + original.status + ")");
  const site = await original.json();
  if (env.STANDALONE === "1") roundsOnly(site);
  const round = (site.rounds || []).find(function (r) { return r && r.id === listing.round; });
  if (!round) throw new HttpError(409, "the site has no round " + listing.round);
  const enc = new TextEncoder();
  const taskSha = await sha256Hex(enc.encode(taskOf(round.prompt)));
  const wholeSha = await sha256Hex(enc.encode(normalisePrompt(round.prompt)));
  if (row.prompt_sha256 !== taskSha && row.prompt_sha256 !== wholeSha) {
    throw new HttpError(409, "this run's task isn't exactly the round's task, so it can't be listed under it");
  }
  if ((round.results || []).some(function (x) { return x && x.id === result.id; })) {
    throw new HttpError(409, "the round already has a result with id " + result.id);
  }
  let clean;
  try {
    clean = cleanResult(result);
    const others = (await env.DB.prepare(
      "SELECT round_id, listing_json FROM runs WHERE published_at IS NOT NULL AND unpublished_at IS NULL AND run_id != ?1"
    ).bind(run).all()).results || [];
    const listings = others.map(function (r) { return { round: r.round_id, result: JSON.parse(r.listing_json) }; });
    listings.push({ round: listing.round, result: clean });
    validateCatalog(merge(site, listings).catalog);
  } catch (e) {
    throw new HttpError(422, "the site would refuse this listing: " + String(e.message || e));
  }
  if (dryRun) return json(200, { run_id: run, round: listing.round, result: clean, dry_run: true });
  const now = new Date().toISOString();
  await env.DB.prepare(
    "UPDATE runs SET round_id = ?2, result_id = ?3, listing_json = ?4, published_at = ?5, unpublished_at = NULL " +
    "WHERE run_id = ?1"
  ).bind(run, listing.round, clean.id, JSON.stringify(clean), now).run();
  return json(200, { run_id: run, round: listing.round, result_id: clean.id, published_at: now, catalog: SITE + CATALOG });
}

async function getListing(env, run) {
  const row = await env.DB.prepare("SELECT * FROM runs WHERE run_id = ?1").bind(run).first();
  if (!row || !row.listing_json) throw new HttpError(404, "this run has no listing");
  return json(200, { run_id: run, round: row.round_id, result: JSON.parse(row.listing_json),
    published_at: row.published_at, unpublished_at: row.unpublished_at });
}

async function unpublish(env, run) {
  const now = new Date().toISOString();
  const r = await env.DB.prepare("UPDATE runs SET unpublished_at = ?2 WHERE run_id = ?1 AND listing_json IS NOT NULL")
    .bind(run, now).run();
  if (!r.meta || !r.meta.changes) throw new HttpError(404, "this run has no listing");
  return json(200, { run_id: run, unpublished_at: now });
}

async function getObject(env, key, type) {
  const obj = await env.BUCKET.get(key);
  if (!obj) throw new HttpError(404, "not found");
  return new Response(obj.body, { headers: {
    "content-type": type || (obj.httpMetadata && obj.httpMetadata.contentType) || "application/octet-stream",
    "x-content-sha256": obj.checksums && obj.checksums.sha256 ? hex(obj.checksums.sha256) : "",
    "cache-control": "no-store",
  } });
}

// ---------- the builds, on workers.dev ----------

async function play(request, env, url) {
  const room = ROOM_ADDRESS.exec(url.pathname);
  if (room && validRunId(room[1])) return enterRoom(request, env, url, room[1], room[2]);
  if (request.method !== "GET" && request.method !== "HEAD") throw new HttpError(405, "method not allowed");
  const raw = url.pathname.split("/").slice(1);
  if (!raw[0]) {
    return new Response("Builds made by the Model Wars Pipeline. See " + SITE + "/model-wars/\n",
      { headers: { "content-type": "text/plain; charset=utf-8" } });
  }
  const parts = segments(url.pathname);
  const run = parts[0];
  if (!validRunId(run)) throw new HttpError(404, "not found");
  if (raw.length === 1) return Response.redirect(url.origin + "/" + encodeURIComponent(run) + "/", 301);
  let rest = parts.slice(1);
  if (rest.length === 0 || url.pathname.slice(-1) === "/") rest = rest.concat(["index.html"]);
  if (!validBuildPath(rest)) throw new HttpError(404, "not found");
  const path = rest.join("/");
  const obj = await env.BUCKET.get("runs/" + run + "/build/" + path);
  if (!obj) {
    return new Response("Not found\n", { status: 404, headers: { "content-type": "text/plain; charset=utf-8" } });
  }
  return new Response(request.method === "HEAD" ? null : obj.body, { headers: {
    "content-type": contentType(path),
    "cache-control": "public, max-age=300",
    "etag": obj.httpEtag,
    "access-control-allow-origin": "*",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
  } });
}

// ---------- rooms, where people play a build together ----------

// /<run id>/<any folders>/_rooms/<code>. starters/rooms.js connects beside the page it's on, wherever in the build that
// is, and the room belongs to the run. The code's pattern is rooms-core.js's, copied because this file stands alone.
const ROOM_ADDRESS = /^\/([^/]+)\/(?:.*\/)?_rooms\/([a-z0-9][a-z0-9-]{0,31})$/;

async function enterRoom(request, env, url, run, code) {
  if (request.method !== "GET" || String(request.headers.get("upgrade")).toLowerCase() !== "websocket") {
    return words(426, "This is a room for playing together. Open the game: it connects here with a WebSocket.");
  }
  // A browser says which site a WebSocket is opened from. Only builds on this address may use the rooms, so nobody
  // else's site can. A build in a sandboxed frame says "null", and a program that isn't a browser may say nothing.
  const origin = request.headers.get("origin");
  if (origin && origin !== "null" && origin !== url.origin) {
    return words(403, "Rooms are only for the games on this address.");
  }
  if (!env.ROOMS) return words(503, "This Worker was deployed without rooms, so the game is played alone.");
  const row = await env.DB.prepare("SELECT run_id FROM runs WHERE run_id = ?1").bind(run).first();
  if (!row) return words(404, "Not found");
  return env.ROOMS.get(env.ROOMS.idFromName(run + ":" + code)).fetch(request);
}

function words(status, text) {
  return new Response(text + "\n", {
    status: status,
    headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" },
  });
}

// ---------- small helpers ----------

export function segments(path) {
  const out = [];
  for (const s of path.split("/")) {
    if (s === "") continue;
    let d;
    try {
      d = decodeURIComponent(s);
    } catch (e) {
      throw new HttpError(400, "the path isn't valid");
    }
    out.push(d);
  }
  return out;
}

export function validRunId(run) {
  return typeof run === "string" && /^[A-Za-z0-9][A-Za-z0-9._-]{0,150}$/.test(run) && run.indexOf("..") < 0;
}

export function validBuildPath(parts) {
  if (!parts.length || parts.join("/").length > 400) return false;
  return parts.every(function (p) {
    return p !== "" && p !== "." && p !== ".." && p.indexOf("/") < 0 && !/[\u0000-\u001f\u007f\\]/.test(p);
  });
}

export function normalisePrompt(text) {
  return String(text || "").replace(/\r\n/g, "\n").trim();
}

// The boundary paragraph the site's round prompts carried until 19 December. It isn't part of the task: the
// pipeline appends it to every run itself. Must match BOUNDARY_START and task_of in the pipeline's listing.py.
export const BOUNDARY_START = "This is an independent Model Wars run.";

export function taskOf(text) {
  return normalisePrompt(text).split("\n\n").filter(function (p) {
    return p.indexOf(BOUNDARY_START) !== 0;
  }).join("\n\n").trim();
}

export function contentType(name) {
  const m = /\.([A-Za-z0-9]+)$/.exec(name);
  return (m && TYPES[m[1].toLowerCase()]) || "application/octet-stream";
}

function wantedSha(request) {
  const want = (request.headers.get("x-content-sha256") || "").trim().toLowerCase();
  if (!/^[0-9a-f]{64}$/.test(want)) throw new HttpError(400, "an x-content-sha256 header with the body's sha256 is required");
  return want;
}

function playBase(env) {
  return String(env.PLAY_ORIGIN || PLAY || "").replace(/\/+$/, "");
}

async function sha256Hex(data) {
  return hex(await crypto.subtle.digest("SHA-256", data));
}

export function hex(buffer) {
  return Array.prototype.map.call(new Uint8Array(buffer), function (b) {
    return (b < 16 ? "0" : "") + b.toString(16);
  }).join("");
}

function json(status, value) {
  return new Response(JSON.stringify(value), {
    status: status,
    headers: { "content-type": "application/json", "cache-control": "no-store" },
  });
}

// ---------- standalone results page ----------

const RESULTS_PAGE = "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n<title>Model Wars results</title>\n<style>\n*{box-sizing:border-box}\nbody{margin:0;font-family:Inter,system-ui,-apple-system,sans-serif;background:#0b0f17;color:#e5e7eb;overflow-wrap:break-word}\nmain{max-width:1400px;margin:0 auto;padding:28px 20px 60px}\nh1{font-size:32px;margin:0 0 6px}\n.lead{color:#9aa4b2;margin:0 0 28px;line-height:1.5}\n.lead a{color:#93c5fd}\n.round{display:grid;grid-template-columns:minmax(220px,320px) 1fr;gap:20px;padding:22px 0;border-top:1px solid #253043}\n@media (max-width:760px){.round{grid-template-columns:1fr}}\n.round h2{font-size:18px;margin:0 0 8px}\n.kind{font-size:12px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;color:#4ade80}\n.prompt{font-size:14px;color:#cbd5e1;line-height:1.5;white-space:pre-wrap;max-height:220px;overflow:auto}\n.cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:14px;align-content:start}\n.card{background:#121826;border:1px solid #253043;border-radius:14px;padding:12px;display:flex;flex-direction:column;gap:8px;min-width:0}\n.card img{width:100%;aspect-ratio:16/9;object-fit:cover;border-radius:8px;background:#1a2232}\n.card h3{font-size:16px;margin:0}\n.meta{font-size:13px;color:#9aa4b2;margin:0;line-height:1.5}\n.play{display:inline-block;text-align:center;padding:10px;border-radius:10px;background:#4ade80;color:#052e16;font-weight:700;text-decoration:none}\n.empty{color:#9aa4b2;font-size:14px}\n</style>\n</head>\n<body>\n<main>\n<h1>Model Wars results</h1>\n<p class=\"lead\">Local AI models given the same prompt, run and measured by the <a href=\"https://github.com/snoaper/snoaper-model-wars-pipeline\">Snoaper Model Wars Pipeline</a>. The rounds are <a href=\"https://snoaper.uk/model-wars/\">snoaper.uk's</a>, so these results can be compared with theirs.</p>\n<div id=\"rounds\"><p class=\"empty\">Loading\u2026</p></div>\n</main>\n<script src=\"/model-wars/page.js\"></script>\n</body>\n</html>\n";

const RESULTS_SCRIPT = "\"use strict\";\n(function () {\n  function el(tag, cls, text) {\n    var e = document.createElement(tag);\n    if (cls) e.className = cls;\n    if (text != null) e.textContent = text;\n    return e;\n  }\n  function num(x) { return x == null ? \"\" : Number(x).toLocaleString(); }\n  function dur(s) { if (s == null) return \"\"; var m = Math.floor(s / 60), x = s % 60; return m + \"m \" + (x < 10 ? \"0\" : \"\") + x + \"s\"; }\n  function age(d) { var p = String(d).slice(0, 10).split(\"-\"), n = new Date(); var k = Math.round((Date.UTC(n.getUTCFullYear(), n.getUTCMonth(), n.getUTCDate()) - Date.UTC(+p[0], p[1] - 1, +p[2])) / 864e5); return k <= 0 ? \"made today\" : k === 1 ? \"1 day old\" : k + \" days old\"; }\n  function safe(u) { try { var x = new URL(u, location.href); return x.origin === location.origin ? x.href : \"\"; } catch (e) { return \"\"; } }\n  var box = document.getElementById(\"rounds\");\n  fetch(\"/model-wars/catalog.json\", { cache: \"no-store\" }).then(function (r) { return r.json(); }).then(function (data) {\n    box.textContent = \"\";\n    var rounds = (data.rounds || []).filter(function (r) { return r && (r.results || []).length; });\n    if (!rounds.length) { box.appendChild(el(\"p\", \"empty\", \"No results yet. They appear here once the pipeline uploads its first run.\")); return; }\n    rounds.forEach(function (r) {\n      var row = el(\"section\", \"round\");\n      var left = el(\"div\");\n      left.appendChild(el(\"div\", \"kind\", r.section || \"\"));\n      left.appendChild(el(\"h2\", null, r.title || r.id));\n      left.appendChild(el(\"div\", \"prompt\", r.prompt || \"\"));\n      row.appendChild(left);\n      var cards = el(\"div\", \"cards\");\n      (r.results || []).forEach(function (x) {\n        var c = el(\"article\", \"card\");\n        var shot = safe(x.thumbnail || \"\");\n        if (shot) { var img = el(\"img\"); img.alt = \"\"; img.loading = \"lazy\"; img.addEventListener(\"error\", function () { img.remove(); }); img.src = shot; c.appendChild(img); }\n        c.appendChild(el(\"h3\", null, x.model || \"\"));\n        c.appendChild(el(\"p\", \"meta\", [x.title, [x.harness, x.effort ? \"effort \" + x.effort : \"\"].filter(Boolean).join(\" \u00b7 \")].filter(Boolean).join(\" \u2014 \")));\n        c.appendChild(el(\"p\", \"meta\", [x.buildMachine, x.completedAt ? age(x.completedAt) : \"\", dur(x.seconds), x.tokens != null ? num(x.tokens) + \" tokens\" : \"\"].filter(Boolean).join(\" \u00b7 \")));\n        var href = safe(x.url || \"\");\n        if (href) { var a = el(\"a\", \"play\", \"Play\"); a.href = href; a.target = \"_blank\"; a.rel = \"noopener\"; c.appendChild(a); }\n        cards.appendChild(c);\n      });\n      row.appendChild(cards);\n      box.appendChild(row);\n    });\n  }).catch(function () { box.textContent = \"\"; box.appendChild(el(\"p\", \"empty\", \"Couldn't load the results.\")); });\n})();\n";
