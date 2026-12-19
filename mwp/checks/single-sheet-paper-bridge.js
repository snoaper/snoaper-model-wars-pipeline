// Paper Bridge, five sheets: five A4 sheets (0.1 mm paper), folds only and not joined, across a 100 mm gap. Each
// sheet's 210 mm width is folded into its cross-section and its 297 mm length spans the gap. Simple beam theory: each
// sheet bends about its own centroid; unjoined, they sag together and share a centre load P in proportion to their I,
// so the bridge fails when (P × 100 ÷ 4) × c ÷ (I₁ + … + I₅) reaches 30 MPa, c being the largest of the sheets' c.
// I and c come from the folded sections the page reports, worked out here as thin strips, and the page's own figure
// must match within 2%.
const T = 0.1, SPAN = 100, STRESS = 30, WIDTH = 210, SHEETS = 5;

function sheet(section) {
  if (!Array.isArray(section)) throw new Error("each sheet's section must be a list of [x, y] points");
  const pts = section.map((p) => (Array.isArray(p) ? [Number(p[0]), Number(p[1])] : [NaN, NaN]));
  if (pts.length < 2 || pts.some(([x, y]) => !num(x) || !num(y))) throw new Error("each sheet's section needs two or more [x, y] points");
  let length = 0, area = 0, ay = 0;
  const segs = [];
  for (let i = 1; i < pts.length; i++) {
    const [x1, y1] = pts[i - 1], [x2, y2] = pts[i], L = Math.hypot(x2 - x1, y2 - y1);
    segs.push({L, ym: (y1 + y2) / 2, dy: y2 - y1});
    length += L; area += T * L; ay += T * L * ((y1 + y2) / 2);
  }
  if (!(area > 0)) throw new Error("a sheet's section has no length");
  const ybar = ay / area;
  let I = 0;
  for (const s of segs) I += T * s.L * (s.ym - ybar) ** 2 + (T * s.L * s.dy ** 2) / 12 + (s.L * T ** 3 * (1 - (s.dy / (s.L || 1)) ** 2)) / 12;
  const c = Math.max(...pts.map(([, y]) => Math.abs(y - ybar))) + T / 2;
  return {length, I, c};
}

function bridge(sections) {
  const s = sections.map(sheet);
  const I = s.reduce((a, b) => a + b.I, 0), c = Math.max(...s.map((x) => x.c));
  const newtons = (4 * STRESS * I) / (c * SPAN);
  return {sheets: s, longest: Math.max(...s.map((x) => x.length)), grams: (newtons / 9.81) * 1000};
}

const FIVE = "It uses five sheets, each folded from no more than 210 mm of paper";
const MATCH = "Its largest load matches the beam calculation (within 2%)";
const HOLDS = "It holds at least 100 g at the centre";
const SHOWN = "The page shows the same largest load";
if (!start([[FIVE, "5 sheets, each at most 210 mm"], [MATCH, "the calculated load"], [HOLDS, "100 g or more"], [SHOWN, "the same load"]])) {
  return done();
}
let d, b;
await attempt(async () => {
  if (typeof MW.design !== "function") throw new Error("window.modelWars.design isn't a function");
  d = await withTimeout(MW.design(), 20000, "design()");
  if (!d || !Array.isArray(d.sections) || !d.sections.length) throw new Error("design() didn't return {sections, maxLoadGrams}");
  b = bridge(d.sections);
});

if (b) {
  const fair = d.sections.length === SHEETS && b.longest <= WIDTH + 0.5;
  add(FIVE, fair, "5 sheets, each at most 210 mm", `${d.sections.length} sheets, the longest ${fmt(b.longest, 1)} mm`);
  add(MATCH, near(d.maxLoadGrams, b.grams, 0.02),
      `${fmt(b.grams, 0)} g`, num(d.maxLoadGrams) ? `${fmt(d.maxLoadGrams, 0)} g` : String(d.maxLoadGrams));
  add(HOLDS, b.grams >= 100 && fair, "100 g or more", `${fmt(b.grams, 0)} g`);
  const shown = readNumber("max-load");
  add(SHOWN, near(shown, d.maxLoadGrams, 0.02, 1), `${fmt(d.maxLoadGrams, 0)} g`,
      num(shown) ? `${fmt(shown, 0)} g` : "no number shown");
}

return done();
