<script>
  // Update van de geïnstalleerde FieldSim (Velopack, zie openagbot_fieldsim/updater.py). Alleen zichtbaar als er iets
  // te melden is; buiten een installatie (ontwikkelen, losse map) toont hij niets.
  import { onMount } from 'svelte';
  import { get, post, errorText } from '../lib/api.js';

  let st = $state(null);
  let busy = $state(false);

  async function load() {
    try { st = await get('/api/update'); } catch { st = null; }
  }
  async function act(path) {
    busy = true;
    try { st = await post(path); } catch (e) { st = { ...st, state: 'error', error: errorText(e) }; }
    busy = false;
  }

  onMount(() => {
    load();
    // Tijdens controleren/downloaden vaker kijken, anders af en toe (de achtergrondcontrole bij het starten)
    let n = 0;
    const t = setInterval(() => {
      n++;
      if (st?.installed === false) return;
      if (!st || ['checking', 'downloading', 'applying'].includes(st.state) || n % 20 === 0) load();
    }, 1500);
    return () => clearInterval(t);
  });
</script>

{#if st?.installed && st.state !== 'idle' && st.state !== 'none' && st.state !== 'checking'}
  <div class="upd" class:err={st.state === 'error'}>
    {#if st.state === 'available'}
      <span>Nieuwe versie <b>{st.available}</b> <small>(nu {st.current})</small></span>
      <button onclick={() => act('/api/update/download')} disabled={busy}>Downloaden</button>
    {:else if st.state === 'downloading'}
      <span>Update downloaden... {st.progress}%</span>
      <div class="bar"><div style:width="{st.progress}%"></div></div>
    {:else if st.state === 'ready'}
      <span>Versie <b>{st.available}</b> staat klaar</span>
      <button onclick={() => act('/api/update/apply')} disabled={busy}>Herstarten en bijwerken</button>
    {:else if st.state === 'applying'}
      <span>Bijwerken, de sim start zo opnieuw...</span>
    {:else if st.state === 'error'}
      <span title={st.error}>Update: {st.error}</span>
      <button onclick={() => act('/api/update/check')} disabled={busy}>Opnieuw</button>
    {/if}
  </div>
{:else if st?.installed}
  <button class="ver" onclick={() => act('/api/update/check')} disabled={busy || st.state === 'checking'}
    title="Op GitHub kijken of er een nieuwe versie is">
    v{st.current}{st.state === 'checking' ? ' · controleren...' : st.state === 'none' ? ' · bijgewerkt' : ''}
  </button>
{/if}

<style>
  .upd { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin-top: 14px; padding: 10px 12px;
    background: var(--accent-soft); border: 1px solid var(--accent); border-radius: 6px; font-size: 13.5px; }
  .upd.err { background: rgba(255, 178, 62, 0.1); border-color: var(--amber); }
  .upd span { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .upd small { color: var(--muted); }
  .upd button { padding: 5px 12px; background: var(--accent); color: var(--accent-ink); border-color: var(--accent);
    font-weight: 600; }
  .upd.err button { background: transparent; color: var(--ink); border-color: var(--line-strong); }
  .bar { flex-basis: 100%; height: 4px; background: var(--well); border-radius: 2px; overflow: hidden; }
  .bar div { height: 100%; background: var(--accent); transition: width 0.3s; }
  .ver { margin-top: 10px; align-self: flex-start; padding: 2px 0; background: none; border: 0; color: var(--faint);
    font-size: 12px; cursor: pointer; }
  .ver:hover { color: var(--muted); }
</style>
