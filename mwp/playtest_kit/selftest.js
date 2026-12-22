"use strict";
// `playtest selftest`: proves the whole kit works in this run before the model needs it, with a small page of its own
// (check/index.html), the run's server, and two players in one room. mwp/playtest.py runs it (selftest()).
const fs = require("node:fs");
const path = require("node:path");
const { settings } = require("./kit");
const { open } = require("./index");
const server = require("./server");

async function run(say) {
  let failed = 0;
  const check = (name, ok, detail = "") => {
    if (!ok) failed += 1;
    say((ok ? "ok   " : "FAIL ") + name + (ok || !detail ? "" : ": " + detail));
  };
  const until = (page, test) => page.waitForFunction(test, null, { timeout: 8000 }).then(() => true, () => false);
  const game = await open({ served: "_playtest/index.html", players: 2, size: "320x180", limit: 45, what: "the self-test" });
  let picture = null;
  try {
    const [one, two] = game.pages;
    const gl = await one.evaluate(() => window.check.renderer);
    check("WebGL draws without a GPU", Boolean(gl), "the page got no WebGL context");
    check("two players meet in one room", (await until(one, () => window.check.players === 2)) && (await until(two, () => window.check.players === 2)),
      JSON.stringify(await one.evaluate(() => window.check)));
    await game.keys("KeyW 0.2s", 0);
    check("a key press reaches the page", (await one.evaluate(() => window.check.keys.join(" "))) === "down KeyW up KeyW",
      await one.evaluate(() => window.check.keys.join(" ")));
    check("a message goes from one player to the other", await until(two, () => window.check.messages.includes("KeyW")),
      JSON.stringify(await two.evaluate(() => window.check)));
    const drawn = [await game.drawing(0), await game.drawing(1)];
    const fps = [await game.fps(0), await game.fps(1)];
    const hidden = [await one.evaluate(() => window.check.hidden), await two.evaluate(() => window.check.hidden)];
    check("both pages keep drawing, the drawing is counted, and neither page is hidden", drawn.every((d) => d.calls === 1 && d.triangles === 1)
      && fps.every((f) => f > 0) && !hidden.includes(true), JSON.stringify({ drawn, fps, hidden }));
    picture = await game.shot("selftest", 1);
    const { PNG } = require(path.join(settings.core, "lib", "utilsBundle.js"));
    const png = PNG.sync.read(fs.readFileSync(picture));
    const at = (png.width * Math.floor(png.height / 2) + Math.floor(png.width / 2)) * 4;
    const [r, g, b] = png.data.subarray(at, at + 3);   // the page turns from blue to green when the message comes
    check("a picture shows what the page drew", png.width === 320 && g > 200 && r < 60 && b < 60, [png.width, png.height, r, g, b].join(" "));
    check("the pages had no problems", !game.problems().length, JSON.stringify(game.problems()));
  } finally {
    await game.close();
    if (picture) fs.rmSync(picture, { force: true });   // the model starts with no pictures but its own
    await server.stop();
  }
  return failed ? 1 : 0;
}

module.exports = { run };
