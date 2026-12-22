<script>
  // Voortgang van de missie die de robot nu rijdt (status van de missievolger), met de stopknop erbij.
  import { SEG } from '../lib/marks.js';
  import Icon from './Icon.svelte';
  let { missie, onStop = null } = $props();

  const left = $derived.by(() => {
    const m = Math.round(missie.resterend_min ?? 0);
    return m >= 60 ? `${Math.floor(m / 60)} u ${m % 60} min` : m >= 1 ? `${m} min` : 'minder dan 1 min';
  });
  const pct = $derived(Math.max(0, Math.min(100, missie.procent ?? 0)));
</script>

<div class="prog">
  <div class="top">
    <span class="what" title={missie.segment_label}><i style="background:{SEG[missie.segment_type]?.css ?? '#fff'}"></i>{missie.segment_label ?? missie.bericht}</span>
    <button class="danger" onclick={onStop} title="Missie en robot stoppen (spatie)"><Icon name="stop" size={13} />Stop</button>
  </div>
  <div class="bar" role="progressbar" aria-valuenow={pct} aria-valuemin="0" aria-valuemax="100" aria-label="Voortgang van de missie">
    <span style="width:{pct}%"></span></div>
  <div class="nums num"><b>{pct.toFixed(pct < 10 ? 1 : 0)}%</b><span>nog {left}</span>
    <span class="dev" title="Afstand tot de lijn">{Math.abs((missie.afwijking_m ?? 0) * 100).toFixed(0)} cm naast de lijn</span></div>
</div>

<style>
  .prog { width: 300px; padding: 2px 2px 9px; }
  .top { display: flex; align-items: center; gap: 8px; }
  .what { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; font-weight: 600; }
  .what i { display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-right: 7px; }
  .top button { display: inline-flex; align-items: center; gap: 4px; min-height: 26px; padding: 2px 9px; font-size: 12.5px; }
  .bar { height: 7px; margin: 7px 0 5px; border-radius: 4px; background: var(--track); overflow: hidden; }
  .bar span { display: block; height: 100%; background: var(--accent); border-radius: 4px; transition: width 0.5s linear; }
  .nums { display: flex; gap: 12px; font-size: 12px; color: var(--muted); }
  .nums b { color: var(--ink); font-weight: 600; }
  .dev { margin-left: auto; }
</style>
