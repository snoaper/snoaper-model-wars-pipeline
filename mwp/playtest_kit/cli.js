"use strict";
// The `playtest` command (stage() in mwp/playtest.py puts it on the run's PATH). Every command ends by itself.
const fs = require("node:fs");
const path = require("node:path");
const { parseArgs } = require("node:util");

const say = (line) => console.log(line);
const PLAYER_KEYS = Array.from({ length: 8 }, (_, i) => "keys" + (i + 1));   // --keys1 "..." is only for player 1
const LOOK = {
  players: { type: "string", default: "1" }, size: { type: "string", default: "1280x720" }, wait: { type: "string", default: "2" },
  keys: { type: "string", default: "" }, film: { type: "string" }, room: { type: "string" }, file: { type: "boolean" },
  log: { type: "boolean" }, ...Object.fromEntries(PLAYER_KEYS.map((k) => [k, { type: "string", default: "" }])),
};

function numberIn(name, text, low, high) {
  const n = Number(text);
  if (!String(text).trim() || !(n >= low && n <= high)) throw new Error("--" + name + " must be a number from " + low + " to " + high + ', not "' + text + '"');
  return n;
}

const COMMANDS = {
  help() {
    say(fs.readFileSync(path.join(__dirname, "README.md"), "utf8").trim());
  },

  async serve(args) {
    const { positionals } = parseArgs({ args, allowPositionals: true });
    const { address } = require("./server");
    const at = await address(positionals[0]);
    say(at + "\nIt serves the whole workspace, with rooms, to everyone in this run. It stops after 10 minutes without use, or with: playtest stop");
  },

  async look(args) {
    const { values: v, positionals } = parseArgs({ args, options: LOOK, allowPositionals: true });
    if (positionals.length > 1) throw new Error("one page at a time, not " + positionals.join(" and ") + " (put quotes around a line of keys)");
    return require("./look").look(positionals[0], {
      players: numberIn("players", v.players, 1, 8), size: v.size, wait: numberIn("wait", v.wait, 0, 60), keys: v.keys,
      each: PLAYER_KEYS.map((k) => v[k]), film: v.film === undefined ? 0 : numberIn("film", v.film, 0.5, 60),
      room: v.room || null, file: v.file || false, log: v.log || false,
    }, say);
  },

  async stop() {
    say(await require("./server").stop());
  },

  selftest: () => require("./selftest").run(say),
};

async function main() {
  const [name = "help", ...args] = process.argv.slice(2);
  const command = ["-h", "--help"].includes(name) || args.includes("--help") ? "help" : name;
  if (!Object.hasOwn(COMMANDS, command)) throw new Error("there's no command called " + name + ". There's help, serve, look and stop.");
  return COMMANDS[command](args);
}

// Leaving at once, once what was said is out: nothing still open may keep the command from ending.
const leave = (code) => process.stdout.write("", () => process.exit(code));
main().then((code) => leave(code || 0), (e) => {
  console.error("playtest: " + ((e && e.message) || e));
  leave(2);
});
