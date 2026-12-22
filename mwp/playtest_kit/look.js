"use strict";
// `playtest look`: opens the build, plays it, photographs it, and says what went wrong and how much it draws.
const fs = require("node:fs");
const path = require("node:path");
const { STATE, ask, sleep } = require("./kit");
const { open } = require("./index");
const keys = require("./keys");

const LIMIT_S = 120;   // for the whole look, once it has its turn

const number = (n) => Math.round(n).toLocaleString("en-GB");
const some = (n, what) => number(n) + " " + what + (Math.round(n) === 1 ? "" : "s");

// The look's number, for its pictures' names. Making the folder claims it: two looks can't get the same one.
function nextNumber() {
  fs.mkdirSync(path.join(STATE, "looks"), { recursive: true });
  for (let n = 1; ; n++) {
    try {
      fs.mkdirSync(path.join(STATE, "looks", String(n)));
      return n;
    } catch (e) {
      if (e.code !== "EEXIST") throw e;
    }
  }
}

function problemLines(list) {
  if (!list.length) return ["no problems: no errors in the console or the page, and no failed requests"];
  return [(list.length === 1 ? "1 problem:" : list.length + " problems:"), ...list.map((p) => "- " + (p.player ? "player " + p.player + ", " : "")
    + p.kind + (p.count > 1 ? " (" + number(p.count) + " times)" : "") + ": " + p.text + (p.where ? "  [" + p.where + "]" : ""))];
}

function drawingLine(fps, d) {
  const all = d.sinceLoading;
  const here = all.frames ? fps + " frames a second here, without a GPU" : "no animation";
  if (d.calls) {
    return some(d.calls, "draw call") + " and " + some(d.triangles, "triangle") + " a frame (at most " + number(d.mostCalls) + " and "
      + number(d.mostTriangles) + ")" + (d.canvas ? ", canvas " + d.canvas : "") + "; " + here;
  }
  if (all.uncounted) return "drawn by " + all.uncounted + ", which isn't counted; " + here;
  return (all.calls ? "nothing with WebGL in the last seconds (" + some(all.calls, "draw call") + " and " + some(all.triangles, "triangle")
    + " since loading)" : "nothing with WebGL") + "; " + here;
}

// options: players, size, wait, keys (for everyone), each (keys for one player: [text, ...]), film, room, file, log.
// Returns the exit code: 1 when the page had problems.
async function look(page, options, say) {
  const players = options.players;
  const everyone = keys.parse(options.keys);
  const each = Array.from({ length: players }, (_, i) => [...everyone, ...keys.parse(options.each[i])]);
  const lines = Array.from({ length: players }, () => []);   // what there is to say about each player
  let pictures = 0;
  const extra = [];
  let game = null;
  const tell = () => {
    // Said beside the paths: a model ran `open` on one, which shows nothing here, and then described a picture it hadn't
    // seen (22 December 2026).
    if (pictures) {
      say("view " + (pictures > 1 ? "these pictures" : "this picture")
        + " with your image tool (the shell's open command can't show anything here):");
    }
    lines.flat().forEach(say);
    if (options.log && game) {
      if (game.log.length > 60) say("the console's last 60 messages:");
      game.log.slice(-60).forEach((m) => say("console, player " + m.player + ", " + m.type + ": " + m.text));
    }
    const problems = [...(game ? game.problems() : []), ...extra];
    problemLines(problems).forEach(say);
    return problems.length ? 1 : 0;
  };
  game = await open({
    page, players, size: options.size, room: options.room, file: options.file, limit: LIMIT_S, what: "look " + (page || "index.html"),
    onLimit() {
      say("stopped: the look had taken " + LIMIT_S / 60 + " minutes. What it had found:");
      tell();
    },
  });
  try {
    say(game.urls[0]);
    const name = "look-" + nextNumber();
    const began = Date.now();
    const failed = (i, what) => (e) => {
      extra.push({ player: i + 1, kind: what, text: e.message, where: "", count: 1 });
    };
    await Promise.all(game.pages.map(async (p, i) => {
      const stuck = () => ask(p, "true", 8000, "the page isn't answering, so there's no picture: its script may be stuck in a loop")
        .then(() => false, (e) => failed(i, "stuck")(e) || true);
      if (await stuck()) return;
      await sleep(options.wait * 1000);
      let filming = null;
      if (options.film) {
        await new Promise((started) => {   // its first moment comes before the first key
          filming = game.film({ seconds: options.film, name: name + "-film", started }, i).then(
            (file) => {
              pictures += 1;
              lines[i].push("film of player " + (i + 1) + ": " + file + " (12 moments over " + options.film + " s, in rows)");
            }, failed(i, "film")).finally(started);
        });
      }
      await Promise.all([filming, keys.play(p, each[i]).catch(failed(i, "keys"))]);
      if (await stuck()) return;
      const seconds = Math.min(10, (Date.now() - began) / 1000);
      const drawn = await Promise.all([game.fps(i, seconds), game.drawing(i, seconds)]).catch(failed(i, "stuck"));
      await game.shot(name, i).then((file) => {
        pictures += 1;
        lines[i].unshift("player " + (i + 1) + ": " + file);
      }, failed(i, "picture"));
      if (drawn) lines[i].push("drawing of player " + (i + 1) + ": " + drawingLine(...drawn));
    }));
    return tell();
  } finally {
    await game.close();
  }
}

module.exports = { look };
