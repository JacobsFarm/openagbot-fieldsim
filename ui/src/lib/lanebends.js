// Rijpad met bredere bochten: de stukken van de lijn waar de bochtbreedte geldt (rond elke knik en aan de
// einden). Zelfde regel als bend_pieces in openagbot_fieldsim/missions/lanes.py; punten in meters.
const MIN_TURN = (2 * Math.PI) / 180;
const REACH = 4;

export function bendPieces(pts, width, bendWidth) {
  if (!bendWidth || bendWidth <= width || !pts || pts.length < 2) return [];
  const reach = Math.max(REACH, bendWidth);
  const cum = [0];
  for (let i = 1; i < pts.length; i++) cum.push(cum[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
  const total = cum[cum.length - 1];
  if (total <= 0) return [];
  const at = [0];
  for (let i = 1; i < pts.length - 1; i++) {
    const ux = pts[i][0] - pts[i - 1][0], uy = pts[i][1] - pts[i - 1][1];
    const vx = pts[i + 1][0] - pts[i][0], vy = pts[i + 1][1] - pts[i][1];
    if (Math.abs(Math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)) >= MIN_TURN) at.push(cum[i]);
  }
  at.push(total);
  const spans = [];
  for (const s of at) {
    const a = Math.max(0, s - reach), b = Math.min(total, s + reach);
    if (spans.length && a <= spans[spans.length - 1][1]) spans[spans.length - 1][1] = Math.max(spans[spans.length - 1][1], b);
    else spans.push([a, b]);
  }
  const point = (s) => {
    let i = 1;
    while (i < cum.length - 1 && cum[i] < s) i++;
    const k = (s - cum[i - 1]) / Math.max(1e-9, cum[i] - cum[i - 1]);
    return [pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * k, pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * k];
  };
  return spans.filter(([a, b]) => b - a > 1e-6).map(([a, b]) => {
    const out = [point(a)];
    for (let i = 1; i < pts.length - 1; i++) if (cum[i] > a && cum[i] < b) out.push(pts[i]);
    out.push(point(b));
    return out;
  });
}

// ---------------------------------------------------------------------------------------------------- stukken
// Een stuk van een rijpad (dam, hek, brug, oversteek, ...) ligt OP de lijn: begin en eind worden op de lijn
// geprojecteerd, net als in Passage.section_passages (openagbot_fieldsim/world/model.py).
export const SECTION_COLOR = { dam: '#b9e34a', duiker: '#b9e34a', brug: '#b9e34a', hek: '#e3c84a', oversteek: '#ff9f26', weg: '#ff9f26',
  oprit: '#c9a36a', streng: '#b58cff' };

export function projectOnLine(pts, p) {
  let best = { s: 0, d: Infinity, q: pts[0] }, acc = 0;
  for (let i = 1; i < pts.length; i++) {
    const a = pts[i - 1], b = pts[i], dx = b[0] - a[0], dy = b[1] - a[1], ll = dx * dx + dy * dy;
    const t = ll < 1e-12 ? 0 : Math.max(0, Math.min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ll));
    const q = [a[0] + t * dx, a[1] + t * dy], d = Math.hypot(q[0] - p[0], q[1] - p[1]);
    if (d < best.d) best = { s: acc + t * Math.sqrt(ll), d, q };
    acc += Math.sqrt(ll);
  }
  return best;
}

export function lineSub(pts, s0, s1) {
  const at = (s) => {
    let acc = 0;
    for (let i = 1; i < pts.length; i++) {
      const seg = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
      if (seg > 0 && s <= acc + seg) {
        const t = Math.max(0, (s - acc) / seg);
        return [pts[i - 1][0] + t * (pts[i][0] - pts[i - 1][0]), pts[i - 1][1] + t * (pts[i][1] - pts[i - 1][1])];
      }
      acc += seg;
    }
    return pts[pts.length - 1];
  };
  const out = [at(s0)];
  let acc = 0;
  for (let i = 1; i < pts.length; i++) {
    acc += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
    if (acc > s0 + 1e-6 && acc < s1 - 1e-6) out.push(pts[i]);
  }
  out.push(at(s1));
  return out;
}

// Punten van een stuk op de lijn (sc.from/sc.to in meters), of [] als het niet op de lijn past
export function sectionLine(pts, sc) {
  if (!pts || pts.length < 2 || !sc?.from || !sc?.to) return [];
  let a = projectOnLine(pts, sc.from).s, b = projectOnLine(pts, sc.to).s;
  if (b < a) [a, b] = [b, a];
  return b - a < 0.2 ? [] : lineSub(pts, a, b);
}
