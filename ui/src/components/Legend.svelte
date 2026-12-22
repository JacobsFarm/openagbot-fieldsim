<script>
  // Legenda van de missie op de kaart: alleen wat er in deze missie voorkomt (lib/marks.js).
  import Icon from './Icon.svelte';
  let { items = [], onClose = null } = $props();
</script>

<div class="legend">
  {#each items as m (m.key)}
    <span class="it"><i class={m.shape} style="--c:{m.css}"></i>{m.label}</span>
  {/each}
  <button onclick={onClose} title="Legenda verbergen (L)" aria-label="Legenda verbergen"><Icon name="close" size={13} /></button>
</div>

<style>
  .legend { display: flex; flex-wrap: wrap; gap: 4px 14px; align-items: center; font-size: 12.5px; }
  .it { display: inline-flex; align-items: center; gap: 7px; white-space: nowrap; }
  i { width: 20px; height: 2px; background: var(--c); border-radius: 1px; }
  i.thick { height: 4px; border-radius: 2px; }
  i.dash { background: repeating-linear-gradient(90deg, var(--c) 0 5px, transparent 5px 8px); }
  i.area { height: 11px; background: var(--c); opacity: 0.4; }
  i.hatch { height: 11px; border: 1px solid var(--c); background: repeating-linear-gradient(135deg, var(--c) 0 1.5px, transparent 1.5px 5px); }
  button { min-height: 22px; padding: 2px 4px; background: transparent; border-color: transparent; color: var(--muted); }
  button:hover { color: var(--ink); }
</style>
