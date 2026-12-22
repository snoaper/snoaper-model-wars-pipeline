"use strict";
// Playing with the keyboard and mouse from one line of text, such as "KeyW 2s, Space, ArrowRight 0.5s, click 640 360".
const { ask, sleep, within } = require("./kit");

const CODES = new Set([
  ..."ABCDEFGHIJKLMNOPQRSTUVWXYZ".split("").map((c) => "Key" + c),
  ..."0123456789".split("").flatMap((c) => ["Digit" + c, "Numpad" + c]),
  ...Array.from({ length: 12 }, (_, i) => "F" + (i + 1)),
  "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "Space", "Enter", "Escape", "Tab", "Backspace", "Delete", "Insert",
  "Home", "End", "PageUp", "PageDown", "CapsLock", "ShiftLeft", "ShiftRight", "ControlLeft", "ControlRight", "AltLeft",
  "AltRight", "MetaLeft", "MetaRight", "Minus", "Equal", "BracketLeft", "BracketRight", "Backslash", "Semicolon", "Quote",
  "Comma", "Period", "Slash", "Backquote", "NumpadEnter", "NumpadAdd", "NumpadSubtract", "NumpadMultiply", "NumpadDivide",
  "NumpadDecimal",
]);
const BY_LOWER = new Map([...CODES].map((c) => [c.toLowerCase(), c]));
const ALSO = {
  up: "ArrowUp", down: "ArrowDown", left: "ArrowLeft", right: "ArrowRight", esc: "Escape", return: "Enter", spacebar: "Space",
  shift: "ShiftLeft", ctrl: "ControlLeft", control: "ControlLeft", alt: "AltLeft", option: "AltLeft", meta: "MetaLeft",
  cmd: "MetaLeft", del: "Delete", "-": "Minus", "=": "Equal", "[": "BracketLeft", "]": "BracketRight", "\\": "Backslash",
  "'": "Quote", ".": "Period", "/": "Slash", "`": "Backquote",
};
const MOUSE = { click: 2, rightclick: 2, move: 2, turn: 2, drag: 4, scroll: 1 };   // how many numbers each takes
const HELD_WITH_OTHERS = /^(Shift|Control|Alt|Meta)/;   // pressed first, whatever order they're written in
const LONGEST_S = 60;     // any one thing
const ALL_S = 90;         // all of them, so they fit inside a look
const HELP = 'write things to do with commas between them, such as "KeyW 2s, Space, KeyW+ShiftLeft 1s, wait 0.5s, '
  + 'click 640 360, turn 300 0 1s, drag 600 300 700 300, scroll 200, type Ada"';

function code(name) {
  const low = name.toLowerCase();
  if (/^[a-z]$/.test(low)) return "Key" + low.toUpperCase();
  if (/^[0-9]$/.test(low)) return "Digit" + low;
  return BY_LOWER.get(low) || (Object.hasOwn(ALSO, low) ? ALSO[low] : null);
}

// "2s", "0.5s", "500ms" or "2" in seconds; null for anything else.
function seconds(text) {
  const m = /^(\d+(?:\.\d+)?|\.\d+)(s|ms)?$/i.exec(text || "");
  return m ? parseFloat(m[1]) / ((m[2] || "").toLowerCase() === "ms" ? 1000 : 1) : null;
}

// The steps in a line of text. Throws an error that says what's wrong and how to write it.
function parse(text) {
  const steps = [];
  const wrong = (part, why) => new Error('"' + part + '": ' + why + "; " + HELP);
  for (const part of String(text || "").split(/[,;\n]/).map((s) => s.trim()).filter(Boolean)) {
    const words = part.split(/\s+/);
    let first = words[0].toLowerCase();
    if (first === "type") {
      if (words.length < 2) throw wrong(part, "it needs the text to type");
      steps.push({ do: "type", text: part.slice(4).trim() });
      continue;
    }
    if (first === "wait" || (words.length === 1 && /s$/i.test(first) && seconds(first) !== null)) {
      const s = seconds(first === "wait" ? words[1] : first);
      if (s === null || words.length > 2) throw wrong(part, "it needs how long to wait, such as wait 1.5s");
      steps.push({ do: "wait", seconds: s });
      continue;
    }
    if (Object.hasOwn(MOUSE, first)) {
      const here = /click$/.test(first) && (words.length === 1 || (words.length === 2 && /s$/i.test(words[1])));   // where the mouse is
      const need = here ? 0 : MOUSE[first];
      const numbers = words.slice(1, 1 + need).map(Number);
      const held = words.length > 1 + need ? seconds(words[1 + need]) : 0;
      if (numbers.length < need || numbers.some((n) => !Number.isFinite(n)) || held === null || words.length > 2 + need) {
        throw wrong(part, first + " needs " + (need === 1 ? "a number" : need + " numbers") + ", in pixels from the top left");
      }
      steps.push({ do: first, at: numbers, seconds: held });
      continue;
    }
    if (["press", "hold", "tap", "key"].includes(first) && words.length > 1) words.shift();
    const codes = words[0].split("+").map(code);
    const held = words.length > 1 ? seconds(words[1]) : 0;
    if (codes.includes(null)) throw wrong(part, "there's no key called " + words[0].split("+")[codes.indexOf(null)]);
    if (held === null || words.length > 2) throw wrong(part, "after a key comes how long to hold it, such as KeyW 2s");
    codes.sort((a, b) => HELD_WITH_OTHERS.test(b) - HELD_WITH_OTHERS.test(a));
    steps.push({ do: "keys", codes, seconds: held });
  }
  if (steps.some((s) => (s.seconds || 0) > LONGEST_S)) throw new Error("nothing can last longer than " + LONGEST_S + " seconds");
  if (length(steps) > ALL_S) throw new Error("all of it lasts " + Math.round(length(steps)) + " seconds; the most is " + ALL_S);
  return steps;
}

function length(steps) {
  return steps.reduce((sum, s) => sum + (s.seconds || 0.15) + (s.text ? s.text.length * 0.04 : 0), 0);
}

// A tap lasts until the page has drawn two more frames (at least 80 ms), or a game that reads the keys once a frame
// could miss it when frames are slow, as they are here.
async function tapTime(page) {
  const frames = ask(page, "new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))", 1500, "slow");
  await Promise.all([sleep(80), frames.catch(() => {})]);
}

const placed = new WeakSet();   // pages whose mouse has been somewhere

async function play(page, steps) {
  const { keyboard, mouse } = page;
  const { width, height } = page.viewportSize();
  const go = async (x, y, options) => {
    placed.add(page);
    await mouse.move(x, y, options);
  };
  const inside = ([x, y]) => {
    if (x < 0 || y < 0 || x >= width || y >= height) throw new Error(x + " " + y + " is outside the page, which is " + width + "x" + height);
  };
  for (const s of steps) {
    const hold = () => (s.seconds ? sleep(s.seconds * 1000) : tapTime(page));
    const run = async () => {
      if (s.do === "wait") await sleep(s.seconds * 1000);
      else if (s.do === "type") await keyboard.type(s.text, { delay: 40 });
      else if (s.do === "keys") {
        for (const c of s.codes) await keyboard.down(c);
        await hold();
        for (const c of [...s.codes].reverse()) await keyboard.up(c);
        await sleep(40);   // so that the same key twice is two presses
      } else if (s.do === "scroll") await mouse.wheel(0, s.at[0]);
      else if (s.do === "turn") {
        const ms = (s.seconds || 0.3) * 1000;
        if (!(await ask(page, "__playtest.turn(" + s.at[0] + "," + s.at[1] + "," + ms + ")", ms + 14000, "the page stopped answering"))) {
          throw new Error("turn is for when the page has locked the pointer, and it hasn't. Click the game first; or, if it steers another way, use move or drag");
        }
      } else if (s.do === "drag") {
        const [x1, y1, x2, y2] = s.at;
        const moves = Math.max(8, Math.round((s.seconds || 0.4) * 30));
        inside(s.at);
        await go(x1, y1);
        await mouse.down();
        for (let i = 1; i <= moves; i++) {
          await mouse.move(x1 + ((x2 - x1) * i) / moves, y1 + ((y2 - y1) * i) / moves);
          await sleep(((s.seconds || 0.4) * 1000) / moves);
        }
        await mouse.up();
      } else {
        const locked = await ask(page, "Boolean(document.pointerLockElement)", 14000, "the page stopped answering");
        if (s.at.length && !locked) inside(s.at);
        if (s.at.length && !(locked && s.do !== "move")) await go(s.at[0], s.at[1], { steps: 4 });   // a locked mouse clicks where it is
        else if (!placed.has(page)) await go(width / 2, height / 2);
        if (s.do === "move") return;
        const button = s.do === "rightclick" ? "right" : "left";
        await mouse.down({ button });
        await hold();
        await mouse.up({ button });
      }
    };
    await within(run(), ((s.seconds || 0) + 15) * 1000, "the page stopped answering while it was being played");
  }
}

module.exports = { length, parse, play };
