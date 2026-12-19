// Single-Sheet Paper Bridge: the sheet's 210 mm width is folded into the cross-section (paper 0.1 mm thick) and
// its 297 mm length spans the 200 mm gap. Simple beam theory: a centre load P on a 200 mm simple span bends it with
// M = P × 200 ÷ 4; paper fails when M × c ÷ I reaches 30 MPa. I and c come from the folded section the page
// reports, worked out here as thin strips, and the page's own figure must match within 2%.
const T = 0.1, SPAN = 200, STRESS = 30, WIDTH = 210;

function beam(section) {
  const pts = section.map(([x, y]) => [Number(x), Number(y)]);
  if (pts.length < 2 || pts.some(([x, y]) => !num(x) || !num(y))) throw new Error("the section needs two or more [x, y] points");
  let length = 0, area = 0, ay = 0;
  const segs = [];
  for (let i = 1; i < pts.length; i++) {
    const [x1, y1] = pts[i - 1], [x2, y2] = pts[i], L = Math.hypot(x2 - x1, y2 - y1);
    segs.push({L, ym: (y1 + y2) / 2, dy: y2 - y1});
    length += L; area += T * L; ay += T * L * ((y1 + y2) / 2);
  }
  const ybar = ay / area;
  let I = 0;
  for (const s of segs) I += T * s.L * (s.ym - ybar) ** 2 + (T * s.L * s.dy ** 2) / 12 + (s.L * T ** 3 * (1 - (s.dy / (s.L || 1)) ** 2)) / 12;
  const c = Math.max(...pts.map(([, y]) => Math.abs(y - ybar))) + T / 2;
  const newtons = (4 * STRESS * I) / (c * SPAN);
  return {length, I, c, grams: (newtons / 9.81) * 1000};
}

const WIDE = "The folded section uses no more than the sheet's 210 mm width";
const MATCH = "Its largest load matches the beam calculation (within 2%)";
const HOLDS = "It holds at least 100 g at the centre";
const SHOWN = "The page shows the same largest load";
if (!start([[WIDE, "at most 210 mm"], [MATCH, "the calculated load"], [HOLDS, "100 g or more"], [SHOWN, "the same load"]])) {
  return done();
}
let d, b;
await attempt(async () => {
  if (typeof MW.design !== "function") throw new Error("window.modelWars.design isn't a function");
  d = await withTimeout(MW.design(), 20000, "design()");
  if (!d || !Array.isArray(d.section)) throw new Error("design() didn't return {section, maxLoadGrams}");
  b = beam(d.section);
});

if (b) {
  add(WIDE, b.length <= WIDTH + 0.5, "at most 210 mm", `${fmt(b.length, 1)} mm`);
  add(MATCH, near(d.maxLoadGrams, b.grams, 0.02),
      `${fmt(b.grams, 0)} g`, num(d.maxLoadGrams) ? `${fmt(d.maxLoadGrams, 0)} g` : String(d.maxLoadGrams));
  add(HOLDS, b.grams >= 100 && b.length <= WIDTH + 0.5, "100 g or more", `${fmt(b.grams, 0)} g`);
  const shown = readNumber("max-load");
  add(SHOWN, near(shown, d.maxLoadGrams, 0.02, 1), `${fmt(d.maxLoadGrams, 0)} g`,
      num(shown) ? `${fmt(shown, 0)} g` : "no number shown");
}

return done();
