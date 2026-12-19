// Shared by every round's checks (mwp/checks.py puts this first). Runs inside the build's page, as the body of an
// async function: the round's own script follows. It starts with `if (!start([...every check: [name, expected]])) return
// done();` and ends with `return done();`. Every round reports the same checks whatever the build does: one it never
// reached (the page broke first) counts as failed, with the first error as what the page gave.
const MW = window.modelWars;
const items = [];
const PLAN = [];
let firstError = null;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const num = (v) => typeof v === "number" && isFinite(v);
const fmt = (v, d = 2) => (num(v) ? Number(v.toFixed(d)).toLocaleString("en-GB", {maximumFractionDigits: d}) : String(v));

function add(name, pass, expected, got) {
  items.push({name: String(name), pass: !!pass, expected: String(expected).slice(0, 80), got: String(got).slice(0, 80)});
}

// Within rel (a fraction, 0.01 = 1%) of want, or within abs of it, whichever allows more.
function near(got, want, rel, abs = 0) {
  return num(got) && Math.abs(got - want) <= Math.max(abs, Math.abs(want) * rel);
}

function el(id) {
  const e = document.getElementById(id);
  if (!e) throw new Error(`the page has no element with id "${id}"`);
  return e;
}

// Set a control the way a person would, so the page's own listeners run.
function setInput(id, value) {
  const e = el(id);
  if (e.type === "checkbox") e.checked = !!value; else e.value = String(value);
  e.dispatchEvent(new Event("input", {bubbles: true}));
  e.dispatchEvent(new Event("change", {bubbles: true}));
}

// The first number in an element's text (or its value), e.g. "3,531.19 m" -> 3531.19.
function readNumber(id) {
  const e = document.getElementById(id);
  if (!e) return NaN;
  const m = String(e.value !== undefined && e.tagName === "INPUT" ? e.value : e.textContent || "").replace(/,/g, "")
    .match(/-?\d+(\.\d+)?(e[-+]?\d+)?/i);
  return m ? parseFloat(m[0]) : NaN;
}

function withTimeout(p, ms, what) {
  return Promise.race([Promise.resolve(p), new Promise((_, no) => setTimeout(() => no(new Error(`${what} took over ${ms / 1000} s`)), ms))]);
}

// Run part of the checks; an error inside it fails the checks it didn't reach, with the error as what the page gave.
async function attempt(fn) {
  try { await fn(); } catch (e) { firstError = firstError || String((e && e.message) || e); }
}

function start(list) {
  PLAN.push(...list);
  if (!MW || typeof MW !== "object") {
    firstError = "the page has no window.modelWars";
    return false;
  }
  return true;
}

function done() {
  const byName = new Map(items.map((i) => [i.name, i]));
  const out = PLAN.map(([name, expected]) => byName.get(name)
    || {name, pass: false, expected: String(expected).slice(0, 80), got: ("error: " + (firstError || "not checked")).slice(0, 80)});
  for (const i of items) if (!PLAN.some(([name]) => name === i.name)) out.push(i);
  return JSON.stringify({items: out, passed: out.filter((i) => i.pass).length, total: out.length});
}
