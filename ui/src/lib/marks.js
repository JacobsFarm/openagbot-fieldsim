// Markeringen van een missie: één bron voor de kleuren, de legenda, de pijltjes en de voortgang. De 3D-wereld, de
// plattegrond, de minikaart en de legenda lezen allemaal hieruit, zodat een kleur overal hetzelfde betekent.

export const SEG = {
  rondje: { label: 'rondje kopakker', css: '#4d9eff' },
  baan: { label: 'baan', css: '#ffffff' },
  bocht: { label: 'bocht', css: '#ff9f26' },
  keren: { label: 'bocht', css: '#ff9f26' },
  achteruit: { label: 'achteruit', css: '#ff5fa8' },
  overgang: { label: 'verplaatsen', css: '#c873ff' },
  transport: { label: 'transport', css: '#40e6d9' },
  doorgang: { label: 'doorgang, rijpad', css: '#8fd14a' },
};
export const MARK = {
  now: { label: 'nu bezig', css: '#d4ff4f' },
  done: { label: 'klaar', css: '#b9e34a' },
  missed: { label: 'blijft liggen', css: '#ffe14a' },
  bad: { label: 'onveilig', css: '#ff3b2f' },
  start: { label: 'begin', css: '#b9e34a' },
  end: { label: 'einde', css: '#f2f6f7' },
};

export const segCss = (sg) => (sg.ok ? SEG[sg.type]?.css ?? '#ffffff' : MARK.bad.css);
export const rgb01 = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);

// Kleine restjes (< 0,3 m2) zijn afronding van de planner, geen plek om naar te kijken
export const ringArea = (r) => Math.abs(r.reduce((a, [x, y], i) => {
  const [u, v] = r[(i + 1) % r.length];
  return a + x * v - u * y;
}, 0)) / 2;
export const missedPieces = (mission) => (mission?.missed ?? [])
  .map((rings) => ({ rings, m2: ringArea(rings[0]) - rings.slice(1).reduce((a, r) => a + ringArea(r), 0) }))
  .filter((p) => p.m2 >= 0.3);

// Begin en einde van de missie; `same` = ze vallen (bijna) samen, dan is één teken genoeg
export function missionEnds(mission) {
  const segs = mission?.segments ?? [];
  if (!segs.length) return null;
  const start = segs[0].pts[0], end = segs[segs.length - 1].pts.at(-1);
  return { start, end, same: Math.hypot(start[0] - end[0], start[1] - end[1]) < 3 };
}

// Alleen wat er in deze missie voorkomt, in vaste volgorde
export function legend(mission, driving = false) {
  if (mission?.kind !== 'veldmissie') return [];
  const types = new Set(mission.segments.filter((s) => s.ok).map((s) => (s.type === 'keren' ? 'bocht' : s.type)));
  const out = ['rondje', 'baan', 'bocht', 'achteruit', 'overgang', 'transport', 'doorgang'].filter((t) => types.has(t))
    .map((t) => ({ key: t, shape: t === 'achteruit' ? 'dash' : 'line', ...SEG[t] }));
  if (mission.segments.some((s) => !s.ok)) out.push({ key: 'bad', shape: 'thick', ...MARK.bad });
  if (missedPieces(mission).length) out.push({ key: 'missed', shape: 'hatch', ...MARK.missed });
  if (driving) out.push({ key: 'now', shape: 'thick', ...MARK.now }, { key: 'done', shape: 'area', ...MARK.done });
  return out;
}

// Rijrichting: om de `every` meter een pijltje (midden in elk stuk); korte stukken krijgen er geen
export function arrowsAlong(pts, every = 40, min = 12) {
  let total = 0;
  for (let i = 1; i < pts.length; i++) total += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
  if (total < min) return [];
  const n = Math.max(1, Math.round(total / every)), out = [];
  let acc = 0, k = 0;
  for (let i = 1; i < pts.length && k < n; i++) {
    const [ax, ay] = pts[i - 1], [bx, by] = pts[i], l = Math.hypot(bx - ax, by - ay);
    while (l > 0 && k < n && ((k + 0.5) * total) / n <= acc + l) {
      const t = ((k + 0.5) * total / n - acc) / l;
      out.push({ x: ax + (bx - ax) * t, y: ay + (by - ay) * t, dx: (bx - ax) / l, dy: (by - ay) / l });
      k++;
    }
    acc += l;
  }
  return out;
}

const pathLength = (pts) => {
  let l = 0;
  for (let i = 1; i < pts.length; i++) l += Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
  return l;
};
const totals = new WeakMap();
export function missionLength(mission) {
  if (!totals.has(mission)) totals.set(mission, mission.segments.map((s) => pathLength(s.pts)));
  return totals.get(mission);
}

// Waar de robot in de missie is: { seg, at } = segment en meters in dat segment. `status` komt van de missievolger van de
// robot (/api/missie/live). null als de robot niet deze missie rijdt (andere lengte of ander aantal segmenten).
export function missionProgress(mission, status) {
  if (mission?.kind !== 'veldmissie' || !mission.segments.length || !status?.actief || !status.totaal_m) return null;
  const len = missionLength(mission), total = len.reduce((a, b) => a + b, 0);
  if (status.segmenten !== len.length || Math.abs(status.totaal_m - total) > Math.max(2, total * 0.01)) return null;
  const seg = Math.min(status.segment ?? 0, len.length - 1);
  const before = len.slice(0, seg).reduce((a, b) => a + b, 0);
  return { seg, at: Math.max(0, Math.min(len[seg], (status.s_m / status.totaal_m) * total - before)) };
}

// Deel van een lijn tot `at` meter
export function headOf(pts, at) {
  const out = [pts[0]];
  let acc = 0;
  for (let i = 1; i < pts.length; i++) {
    const l = Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]);
    if (acc + l >= at) {
      const t = l ? (at - acc) / l : 0;
      out.push([pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * t, pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * t]);
      return out;
    }
    out.push(pts[i]);
    acc += l;
  }
  return out;
}
