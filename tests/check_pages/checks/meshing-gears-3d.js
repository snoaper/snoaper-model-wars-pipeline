// Meshing Gears in 3D: module 2 mm, so each gear's pitch diameter is 2 mm × its teeth and the centres sit
// (z1 + z2) mm apart. The driven gear turns at driver rpm × z1 ÷ z2, the other way. The checks set the page's own
// controls, then time the drawn gears over 2 simulated seconds with window.modelWars.step() and .state().
const CASES = [[12, 36, 90], [20, 40, 60], [17, 23, 45]];
const rpmOf = (a0, a1, secs) => ((a1 - a0) / (2 * Math.PI) / secs) * 60;

const named = ([z1, z2, rpm]) => {
  const want = (-rpm * z1) / z2, centre = z1 + z2, label = `${z1}-tooth driver at ${rpm} rpm turning a ${z2}-tooth gear`;
  return {want, centre, label,
          shape: [`${label}: gears drawn with ${z1} and ${z2} teeth, ${centre} mm apart`, `${z1} and ${z2} teeth, ${centre} mm`],
          speed: [`${label}: driver at ${rpm} rpm, driven gear at ${fmt(Math.abs(want))} rpm the other way`,
                  `${fmt(rpm)} and ${fmt(want)} rpm`]};
};
if (!start(CASES.flatMap((c) => [named(c).shape, named(c).speed]))) return done();

for (const [z1, z2, rpm] of CASES) {
  const {want, centre, shape, speed} = named([z1, z2, rpm]);
  await attempt(async () => {
    if (typeof MW.state !== "function" || typeof MW.step !== "function") {
      throw new Error("window.modelWars needs state() and step()");
    }
    setInput("driver-teeth", z1); setInput("driven-teeth", z2); setInput("driver-rpm", rpm);
    await sleep(400);
    const s0 = await MW.state();
    await withTimeout(MW.step(2), 20000, "step(2)");
    const s1 = await MW.state();
    const shaped = s0 && s0.driver && s0.driven && s0.driver.teeth === z1 && s0.driven.teeth === z2;
    add(shape[0], shaped && near(s0.centreDistance, centre, 0.01), shape[1],
        s0 && s0.driver && s0.driven ? `${s0.driver.teeth} and ${s0.driven.teeth} teeth, ${fmt(s0.centreDistance)} mm` : "no state");
    const d = rpmOf(s0.driver.angle, s1.driver.angle, 2), g = rpmOf(s0.driven.angle, s1.driven.angle, 2);
    add(speed[0], near(Math.abs(d), rpm, 0.01) && near(g, want * Math.sign(d || 1), 0.01), speed[1], `${fmt(Math.abs(d))} and ${fmt(g * Math.sign(d || 1))} rpm`);
  });
}

return done();
