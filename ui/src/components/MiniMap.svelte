<script>
  // Minikaart: bovenaanzicht in de kleuren van de 3D-wereld, banen genummerd, robot als pijl.
  // Met een missie zoomt hij in op dat veld; anders de hele wereld. Noorden boven.
  import { onMount } from 'svelte';
  import { bendPieces, SECTION_COLOR } from '../lib/lanebends.js';
  import { headOf, MARK, missedPieces, missionEnds, segCss } from '../lib/marks.js';
  import { color, css } from '../theme.js';

  let { scene = null, robot = null, others = [], mission = null, trail = [], doneSwaths = [], current = null, starts = [], progress = null, width = 300,
    height = 186 } = $props();
  let canvas;
  let scale = $state(0);                 // beeldpunten per meter (voor de schaalbalk)

  function view() {
    let pts;
    if (mission) {
      const f = scene?.fields.find((x) => x.id === mission.field_id);
      pts = f ? f.poly : (mission.swaths ?? mission.segments.map((sg) => sg.pts)).flat();
    } else {
      pts = scene?.area ?? [];
    }
    if (!pts.length) return null;
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
    const s = Math.min((width - 28) / (x1 - x0 || 1), (height - 28) / (y1 - y0 || 1));
    const ox = (width - (x1 - x0) * s) / 2, oy = (height - (y1 - y0) * s) / 2;
    return { tx: (x) => ox + (x - x0) * s, ty: (y) => height - oy - (y - y0) * s, s };
  }

  function draw() {
    if (!canvas || !scene) return;
    const ctx = canvas.getContext('2d');
    const dpr = window.devicePixelRatio || 1;
    canvas.width = width * dpr; canvas.height = height * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = css(color.grass.map((v) => v * 0.55));
    ctx.fillRect(0, 0, width, height);
    const v = view();
    if (!v) return;
    scale = v.s;
    const poly = (p, fill, stroke, lw = 1) => {
      ctx.beginPath();
      p.forEach(([x, y], i) => (i ? ctx.lineTo(v.tx(x), v.ty(y)) : ctx.moveTo(v.tx(x), v.ty(y))));
      ctx.closePath();
      if (fill) { ctx.fillStyle = fill; ctx.fill(); }
      if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw; ctx.stroke(); }
    };
    const soft = (c) => css(c.map((x) => x * 0.8));
    const hard = ['track', 'paved', 'road', 'yard'];
    for (const s of scene.surfaces) if (!hard.includes(s.kind) && s.kind !== 'water') poly(s.poly, soft(color[s.kind] || color.grass));
    for (const f of scene.fields) poly(f.poly, soft(color.field), css(color.boundary, 0.55), 0.8);
    for (const s of scene.surfaces) if (hard.includes(s.kind)) poly(s.poly, soft(color[s.kind]));
    for (const s of scene.surfaces) if (s.kind === 'water') poly(s.poly, css(color.water), css(color.water), 1.2);
    for (const d of scene.ditches) {
      ctx.beginPath();
      d.line.forEach(([x, y], i) => (i ? ctx.lineTo(v.tx(x), v.ty(y)) : ctx.moveTo(v.tx(x), v.ty(y))));
      ctx.strokeStyle = css(color.water); ctx.lineWidth = Math.max(1.6, d.width * v.s); ctx.stroke();
    }
    if (!mission) for (const b of scene.buildings) poly(b.poly, '#d9dcdc', 'rgba(0,0,0,0.5)', 0.6);
    for (const z of scene.no_go ?? []) poly(z.poly, 'rgba(255,70,60,0.35)', '#ff4a3d', 1);
    for (const z of scene.zones ?? []) if (z.klass === 'niet_bewerken') poly(z.poly, 'rgba(181,140,255,0.45)', '#b58cff', 0.8);
    for (const ring of scene.ditch_zone?.rings ?? []) poly(ring, null, 'rgba(255,122,40,0.8)', 0.7);
    for (const z of scene.zones ?? []) if (z.klass === 'verboden') poly(z.poly, 'rgba(255,70,60,0.3)', '#ff4a3d', 1);
    for (const n of scene.nests ?? []) if (n.active) {
      ctx.beginPath(); ctx.arc(v.tx(n.x), v.ty(n.y), Math.max(2.5, n.radius * v.s), 0, Math.PI * 2);
      ctx.fillStyle = 'rgba(255,178,62,0.45)'; ctx.fill(); ctx.strokeStyle = '#ffb23e'; ctx.lineWidth = 1; ctx.stroke();
    }
    const net = scene.lane_net ?? null;                         // alle rijpadzones als één vorm
    for (const piece of net ?? []) {
      ctx.beginPath();
      for (const ring of [piece.outer, ...piece.holes]) {
        ring.forEach(([x, y], i) => (i ? ctx.lineTo(v.tx(x), v.ty(y)) : ctx.moveTo(v.tx(x), v.ty(y))));
        ctx.closePath();
      }
      ctx.fillStyle = 'rgba(64,230,217,0.35)'; ctx.fill('evenodd');
    }
    for (const p of scene.passages ?? []) {
      ctx.beginPath();
      p.line.forEach(([x, y], i) => (i ? ctx.lineTo(v.tx(x), v.ty(y)) : ctx.moveTo(v.tx(x), v.ty(y))));
      // rijpad (vaste rijlijn): de zone in blauwgroen met de lijn erin; een doorgang in het groen
      const lane = p.kind === 'rijpad';
      ctx.strokeStyle = lane ? '#40e6d9' : '#b9e34a'; ctx.lineWidth = Math.max(2, p.width * v.s);
      if (!lane || !net) { ctx.globalAlpha = lane ? 0.35 : 0.7; ctx.stroke(); ctx.globalAlpha = 1; }
      if (lane) {
        ctx.lineWidth = 1; ctx.stroke();
        if (!net) for (const piece of bendPieces(p.line, p.width, p.bend_width)) {        // bredere zone in de bochten
          ctx.beginPath();
          piece.forEach(([x, y], i) => (i ? ctx.lineTo(v.tx(x), v.ty(y)) : ctx.moveTo(v.tx(x), v.ty(y))));
          ctx.lineCap = 'round'; ctx.lineWidth = Math.max(2, p.bend_width * v.s); ctx.globalAlpha = 0.35; ctx.stroke();
          ctx.globalAlpha = 1; ctx.lineCap = 'butt';
        }
        for (const q of p.sections ?? []) {                    // stukken: dam, hek, oversteek op het rijpad
          ctx.beginPath();
          q.line.forEach(([x, y], i) => (i ? ctx.lineTo(v.tx(x), v.ty(y)) : ctx.moveTo(v.tx(x), v.ty(y))));
          ctx.strokeStyle = SECTION_COLOR[q.kind] ?? '#b58cff'; ctx.lineWidth = Math.max(2.5, q.width * v.s); ctx.stroke();
        }
      }
    }
    if (mission?.kind === 'veldmissie') {
      const add = (pts) => pts.forEach(([x, y], i) => (i ? ctx.lineTo(v.tx(x), v.ty(y)) : ctx.moveTo(v.tx(x), v.ty(y))));
      const now = progress?.seg ?? -1;
      for (const poly of mission.allowed) poly[0] && (() => {
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        poly[0].forEach(([x, y], i) => (i ? ctx.lineTo(v.tx(x), v.ty(y)) : ctx.moveTo(v.tx(x), v.ty(y))));
        ctx.closePath(); ctx.strokeStyle = 'rgba(255,240,180,0.8)'; ctx.lineWidth = 1; ctx.stroke();
        ctx.setLineDash([]);
      })();
      if (now >= 0) {                        // klaar: groene strook op werkbreedte
        ctx.beginPath();
        mission.segments.forEach((sg, i) => {
          if (i <= now && sg.implement === 'omlaag') add(i < now ? sg.pts : headOf(sg.pts, progress.at));
        });
        ctx.strokeStyle = css(color.treated, 0.55); ctx.lineWidth = Math.max(1.2, (mission.settings?.work_width_m ?? 1) * v.s); ctx.stroke();
      }
      for (const p of missedPieces(mission)) {
        ctx.beginPath();
        for (const ring of p.rings) { add(ring); ctx.closePath(); }
        ctx.fillStyle = MARK.missed.css; ctx.fill('evenodd');
      }
      mission.segments.forEach((sg, i) => {
        ctx.beginPath(); add(sg.pts);
        ctx.strokeStyle = i === now ? MARK.now.css : segCss(sg);
        ctx.globalAlpha = i < now ? 0.25 : sg.type === 'baan' && i !== now ? 0.75 : 1;
        ctx.lineWidth = !sg.ok || i === now ? 2.2 : sg.type === 'transport' || sg.type === 'doorgang' ? 1.4
          : sg.type === 'baan' || sg.type === 'rondje' ? 0.9 : 0.7;
        ctx.stroke(); ctx.globalAlpha = 1;
      });
      const e = missionEnds(mission);
      for (const [p, c] of e ? [...(e.same ? [] : [[e.end, MARK.end.css]]), [e.start, MARK.start.css]] : []) {
        ctx.beginPath(); ctx.arc(v.tx(p[0]), v.ty(p[1]), 3.6, 0, Math.PI * 2);
        ctx.fillStyle = c; ctx.fill(); ctx.strokeStyle = '#0b1114'; ctx.lineWidth = 1.2; ctx.stroke();
      }
    } else if (mission) {
      const w = Math.max(1, mission.entry.werkbreedte_m * v.s * 0.8);
      mission.swaths.forEach(([a, b], k) => {
        const done = doneSwaths.includes(k);
        ctx.beginPath(); ctx.moveTo(v.tx(a[0]), v.ty(a[1])); ctx.lineTo(v.tx(b[0]), v.ty(b[1]));
        ctx.strokeStyle = done ? css(color.treated, 0.85) : k === current ? '#ffb23e' : 'rgba(255,255,255,0.5)';
        ctx.lineWidth = done ? w : k === current ? 1.6 : 0.8; ctx.stroke();
        if (k % Math.max(1, Math.ceil(mission.swaths.length / 12)) === 0 || k === current) {
          ctx.fillStyle = k === current ? '#ffb23e' : 'rgba(255,255,255,0.75)';
          ctx.font = `${k === current ? '600 ' : ''}10px "Barlow", "Segoe UI", Arial`;
          ctx.textAlign = 'right';
          ctx.fillText(String(k + 1), v.tx(a[0]) - 3, v.ty(a[1]) + 3);
        }
      });
    }
    for (const p of starts) if (!mission || p.field === mission.field_id) {      // startpunten van de velden
      ctx.beginPath(); ctx.arc(v.tx(p.x), v.ty(p.y), 3, 0, Math.PI * 2);
      ctx.fillStyle = p.id === mission?.start_point?.id ? '#ffb23e' : '#4fb3ff'; ctx.fill();
      ctx.strokeStyle = '#0b1114'; ctx.lineWidth = 1; ctx.stroke();
    }
    if (trail.length > 1) {
      ctx.beginPath();
      trail.forEach(([x, y], i) => (i ? ctx.lineTo(v.tx(x), v.ty(y)) : ctx.moveTo(v.tx(x), v.ty(y))));
      ctx.strokeStyle = 'rgba(255,255,255,0.9)'; ctx.lineWidth = 1.1; ctx.stroke();
    }
    for (const o of others) {                // echte robots van de vloot, in hun eigen kleur
      ctx.save(); ctx.translate(v.tx(o.x), v.ty(o.y)); ctx.rotate((o.heading * Math.PI) / 180);
      ctx.beginPath(); ctx.moveTo(0, -9); ctx.lineTo(6, 6); ctx.lineTo(0, 3); ctx.lineTo(-6, 6); ctx.closePath();
      ctx.fillStyle = o.color; ctx.fill(); ctx.strokeStyle = '#10180a'; ctx.lineWidth = 1.2; ctx.stroke();
      ctx.restore();
    }
    if (robot) {
      const x = v.tx(robot.x), y = v.ty(robot.y), h = (robot.heading * Math.PI) / 180;
      ctx.save(); ctx.translate(x, y); ctx.rotate(h);
      ctx.beginPath(); ctx.moveTo(0, -9); ctx.lineTo(6, 6); ctx.lineTo(0, 3); ctx.lineTo(-6, 6); ctx.closePath();
      ctx.fillStyle = '#b9e34a'; ctx.fill(); ctx.strokeStyle = '#10180a'; ctx.lineWidth = 1.2; ctx.stroke();
      ctx.restore();
    }
  }

  // Schaalbalk: een rond getal dat ongeveer 60 px lang is
  const bar = $derived.by(() => {
    if (!scale) return null;
    const want = 60 / scale;
    const m = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].reduce((a, b) => (Math.abs(b - want) < Math.abs(a - want) ? b : a));
    return { m, px: m * scale };
  });

  onMount(draw);
  $effect(() => { scene; robot; others; mission; starts; trail.length; doneSwaths.length; current; progress; draw(); });
</script>

<div class="map" style="width:{width}px;height:{height}px">
  <canvas bind:this={canvas} style="width:{width}px;height:{height}px"></canvas>
  <div class="north">N</div>
  {#if bar}<div class="scale"><span style="width:{bar.px}px"></span>{bar.m} m</div>{/if}
</div>

<style>
  .map { position: relative; border-radius: 5px; overflow: hidden; border: 1px solid var(--line-strong); }
  canvas { display: block; }
  .north { position: absolute; top: 6px; right: 7px; width: 20px; height: 20px; border-radius: 50%; display: grid;
    place-items: center; font-family: var(--display); font-size: 12px; font-weight: 700; color: var(--accent);
    background: rgba(8, 12, 14, 0.7); }
  .scale { position: absolute; left: 7px; bottom: 5px; display: flex; align-items: center; gap: 6px; font-size: 10.5px;
    color: #fff; text-shadow: 0 1px 2px #000; }
  .scale span { height: 4px; border: 1px solid #fff; border-top: 0; }
</style>
