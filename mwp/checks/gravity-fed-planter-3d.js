// Gravity-Fed Planter in 3D: an upright cylindrical bottle, 7 cm inside diameter, starting with 250 mL, drains
// through a round hole in its base (diameter set by the player) at Q = 0.61 × hole area × √(2gh), g = 981 cm/s²,
// h = the water's height. The water splits equally between the two pots; the tubing's resistance is ignored.
// That has an exact answer: √h falls in a straight line until the bottle is empty.
const AREA = Math.PI * 3.5 ** 2, START = 250, H0 = START / AREA;

function reference(holeMm, secs) {
  const a = Math.PI * (holeMm / 20) ** 2, k = (0.61 * a * Math.sqrt(2 * 981)) / AREA;
  const root = Math.sqrt(H0) - (k * secs) / 2;
  const bottle = root <= 0 ? 0 : AREA * root * root;
  return {bottle, pot: (START - bottle) / 2};
}
const show = (r) => (r ? `pots ${fmt(r.potA, 1)} and ${fmt(r.potB, 1)} mL, bottle ${fmt(r.bottle, 1)} mL` : String(r));
const runs = [];

async function run(holeMm, steps) {
  setInput("hole", holeMm);
  await sleep(200);
  await MW.reset();
  let r;
  for (const s of steps) r = await withTimeout(MW.simulate(s), 20000, `simulate(${s})`);
  if (r) runs.push(r);
  return r;
}

const STARTING = "At its starting setting, each pot gets 90–110 mL in 10 minutes";
const SPLIT = "Ten minutes in three steps gives the same water as in one go";
const KEPT = "No water is made or lost: bottle and pots always add up to 250 mL";
const HOLES = [[1.2, 600], [0.8, 300], [2.5, 600]].map(([hole, secs]) => {
  const w = reference(hole, secs);
  return {hole, secs, w, exp: `pots ${fmt(w.pot, 1)} mL each, bottle ${fmt(w.bottle, 1)} mL`,
          name: `A ${hole} mm hole for ${secs / 60} minutes` + (w.bottle === 0 ? " (the bottle runs dry)" : "")};
});
if (!start([[STARTING, "90–110 mL each"], ...HOLES.map((h) => [h.name, h.exp]), [SPLIT, "the same"], [KEPT, "250 mL"]])) {
  return done();
}
if (typeof MW.reset !== "function" || typeof MW.simulate !== "function") {
  firstError = "window.modelWars needs reset() and simulate(seconds)";
  return done();
}

const begin = readNumber("hole");
await attempt(async () => {
  const r = await run(begin, [600]);
  add(STARTING, r && r.potA >= 90 && r.potA <= 110 && r.potB >= 90 && r.potB <= 110, "90–110 mL each",
      `${fmt(begin)} mm hole: ${show(r)}`);
});

for (const {hole, secs, w, exp, name} of HOLES) {
  await attempt(async () => {
    const r = await run(hole, [secs]);
    add(name, r && near(r.potA, w.pot, 0.01, 0.5) && near(r.potB, w.pot, 0.01, 0.5) && near(r.bottle, w.bottle, 0.01, 0.5),
        exp, show(r));
  });
}

await attempt(async () => {
  const one = await run(1.2, [600]), three = await run(1.2, [200, 200, 200]);
  add(SPLIT, one && three && near(three.potA, one.potA, 0.01, 0.5) && near(three.bottle, one.bottle, 0.01, 0.5),
      show(one), show(three));
});

const lost = runs.map((r) => Math.abs(r.bottle + r.potA + r.potB - START));
if (runs.length) add(KEPT, Math.max(...lost) <= 0.5, "250 mL", `off by up to ${fmt(Math.max(...lost), 2)} mL`);

return done();
