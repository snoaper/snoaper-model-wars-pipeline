// Ball Launcher Physics: launch speed = force × push time ÷ mass, from ground level, g = 9.81 m/s². With air
// resistance, drag = ½ρCdAv² (ρ = 1.225 kg/m³, Cd = 0.47, A = the ball's cross-section), which has no simple formula,
// so the reference flies the ball with small RK4 steps. Each result must be within 1%.
const G = 9.81, RHO = 1.225, CD = 0.47;

function reference(c) {
  const v0 = (c.force * c.pushTime) / c.mass, th = (c.angle * Math.PI) / 180;
  if (!c.air) {
    return {distance: (v0 * v0 * Math.sin(2 * th)) / G, flightTime: (2 * v0 * Math.sin(th)) / G,
            maxHeight: (v0 * Math.sin(th)) ** 2 / (2 * G)};
  }
  const k = (0.5 * RHO * CD * Math.PI * (c.diameter / 2) ** 2) / c.mass;
  const acc = (vx, vy) => { const v = Math.hypot(vx, vy); return [-k * v * vx, -G - k * v * vy]; };
  const dt = Math.max(1e-5, (2 * v0 * Math.sin(th)) / G / 40000);
  let x = 0, y = 0, vx = v0 * Math.cos(th), vy = v0 * Math.sin(th), t = 0, top = 0;
  for (let i = 0; i < 4e6; i++) {
    const [a1x, a1y] = acc(vx, vy);
    const [a2x, a2y] = acc(vx + (a1x * dt) / 2, vy + (a1y * dt) / 2);
    const [a3x, a3y] = acc(vx + (a2x * dt) / 2, vy + (a2y * dt) / 2);
    const [a4x, a4y] = acc(vx + a3x * dt, vy + a3y * dt);
    const nx = x + (dt / 6) * (vx + 2 * (vx + (a1x * dt) / 2) + 2 * (vx + (a2x * dt) / 2) + (vx + a3x * dt));
    const ny = y + (dt / 6) * (vy + 2 * (vy + (a1y * dt) / 2) + 2 * (vy + (a2y * dt) / 2) + (vy + a3y * dt));
    const nvx = vx + (dt / 6) * (a1x + 2 * a2x + 2 * a3x + a4x), nvy = vy + (dt / 6) * (a1y + 2 * a2y + 2 * a3y + a4y);
    if (ny < 0 && t > 0) {
      const f = y / (y - ny);                      // where between the two steps it touched the floor
      return {distance: x + f * (nx - x), flightTime: t + f * dt, maxHeight: top};
    }
    x = nx; y = ny; vx = nvx; vy = nvy; t += dt; top = Math.max(top, y);
  }
  throw new Error("the reference flight didn't land");
}

const CASES = [
  {name: "10 kg, 30°, 200,000 N for 0.01 s, no air (the prompt's example)",
   c: {mass: 10, angle: 30, force: 200000, pushTime: 0.01, diameter: 0.2, air: false}},
  {name: "2 kg, 60°, 500 N for 0.04 s, no air", c: {mass: 2, angle: 60, force: 500, pushTime: 0.04, diameter: 0.1, air: false}},
  {name: "0.145 kg, 74 mm ball, 35°, 290 N for 0.02 s, with air",
   c: {mass: 0.145, angle: 35, force: 290, pushTime: 0.02, diameter: 0.074, air: true}},
  {name: "5 kg, 0.2 m ball, 45°, 10,000 N for 0.01 s, with air",
   c: {mass: 5, angle: 45, force: 10000, pushTime: 0.01, diameter: 0.2, air: true}},
];

const expect = (w) => `${fmt(w.distance)} m, ${fmt(w.flightTime)} s, ${fmt(w.maxHeight)} m high`;
const ui = CASES[1].c, uiWant = reference(ui).distance;
const UI = "The page's own controls and Launch button show the same landing distance";
if (!start([...CASES.map(({name, c}) => [name, expect(reference(c))]), [UI, `${fmt(uiWant)} m`]])) return done();

for (const {name, c} of CASES) {
  const want = reference(c), exp = expect(want);
  await attempt(async () => {
    if (typeof MW.launch !== "function") throw new Error("window.modelWars.launch isn't a function");
    const r = await withTimeout(MW.launch({...c}), 30000, "launch()");
    const ok = r && near(r.distance, want.distance, 0.01, 0.02) && near(r.flightTime, want.flightTime, 0.01, 0.02)
      && near(r.maxHeight, want.maxHeight, 0.01, 0.02);
    add(name, ok, exp, r ? `${fmt(r.distance)} m, ${fmt(r.flightTime)} s, ${fmt(r.maxHeight)} m high` : String(r));
  });
}

// The page itself: set the controls, press Launch, and read the landing distance it shows once the ball is down.
await attempt(async () => {
  setInput("mass", ui.mass); setInput("angle", ui.angle); setInput("force", ui.force);
  setInput("push-time", ui.pushTime); setInput("diameter", ui.diameter); setInput("air", ui.air);
  el("distance").textContent = "";
  el("launch").click();
  let last = NaN, steady = 0;
  for (let i = 0; i < 60 && steady < 4; i++) {        // up to 15 s, until the number stops changing for 1 s
    await sleep(250);
    const v = readNumber("distance");
    steady = num(v) && v === last ? steady + 1 : 0;
    last = v;
  }
  add(UI, near(last, uiWant, 0.01, 0.02),
      `${fmt(uiWant)} m`, num(last) ? `${fmt(last)} m` : "no number shown");
});

return done();
