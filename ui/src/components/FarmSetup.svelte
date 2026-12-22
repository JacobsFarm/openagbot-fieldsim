<script>
  // Nieuwe boerderij: plaats zoeken, percelen aantikken op de luchtfoto, erf en naam kiezen, klaar. De percelen komen
  // uit de openbare registers van Nederland, Vlaanderen en Wallonië (/api/setup, world/sources/parcels.py).
  import L from 'leaflet';
  import 'leaflet/dist/leaflet.css';
  import { onDestroy, onMount } from 'svelte';
  import { errorText, get, post } from '../lib/api.js';
  import Icon from './Icon.svelte';

  let { firstRun = false, onClose, onCreated } = $props();

  const MIN_ZOOM = 14;                     // vanaf hier zijn percelen groot genoeg om aan te tikken
  const VIEW = { NL: [[52.2, 5.4], 8], BE: [[50.75, 4.5], 8] };
  const STYLE = {
    akker: { color: '#ffe9a8', weight: 1.5, opacity: 0.95, fillColor: '#ffcf5a', fillOpacity: 0.13 },
    gras: { color: '#d9ffd0', weight: 1.5, opacity: 0.95, fillColor: '#7ddc3c', fillOpacity: 0.12 },
    gekozen: { color: '#ffffff', weight: 3, opacity: 1, fillColor: '#b9e34a', fillOpacity: 0.62 },
  };
  const remember = (k, v) => { try { localStorage.setItem(k, v); } catch { /* privé */ } };
  const recall = (k) => { try { return localStorage.getItem(k); } catch { return null; } };

  let mapEl;
  let map, renderer, kaart, foto, yardMarker;
  let shapes = new Map();                  // key -> { layer, parcel } van alles wat getekend is
  let loadNr = 0, timer = null, pollTimer = null, closed = false;

  let step = $state(1);                    // 1 zoeken | 2 velden | 3 erf en naam | 4 bouwen
  let country = $state(recall('fieldsim.land') === 'BE' ? 'BE' : 'NL');
  let query = $state('');
  let results = $state(null);
  let searching = $state(false);
  let chosen = $state.raw([]);             // gekozen percelen, in de volgorde van aantikken
  let yard = $state.raw(null);             // [lat, lon]
  let label = $state('');
  let zoom = $state(8);
  let mapOnly = $state(false);
  let loading = $state(false);
  let notice = $state('');
  let error = $state('');
  let maxSpan = $state(6000);
  let build = $state.raw(null);
  let world = $state('');
  let busy = $state(false);
  let askClose = $state(false);

  const hectares = $derived(chosen.reduce((s, p) => s + p.area_ha, 0));
  const span = $derived.by(() => {         // grootste afstand oost-west of noord-zuid, in meters
    const pts = chosen.flatMap((p) => p.polygon);
    if (yard) pts.push(yard);
    if (!pts.length) return 0;
    let [a, b, c, d] = [90, -90, 180, -180];
    for (const [la, lo] of pts) { a = Math.min(a, la); b = Math.max(b, la); c = Math.min(c, lo); d = Math.max(d, lo); }
    return Math.max((b - a) * 111320, (d - c) * 111320 * Math.cos((a * Math.PI) / 180));
  });
  const tooBig = $derived(span > maxSpan);
  const steps = [[1, 'Zoeken'], [2, 'Velden'], [3, 'Erf en naam']];

  // ------------------------------------------------------------------ kaart
  const WaPhoto = L.TileLayer.extend({     // Wallonië heeft geen kant-en-klare tegels: beeld per tegel opvragen
    getTileUrl(c) {
      const size = 40075016.68557849 / 2 ** this._getZoomForUrl(), half = 20037508.342789244;
      const x = c.x * size - half, y = half - c.y * size;
      return 'https://geoservices.wallonie.be/arcgis/rest/services/IMAGERIE/ORTHO_LAST/MapServer/export'
        + `?bbox=${x},${y - size},${x + size},${y}&bboxSR=3857&imageSR=3857&size=256,256&format=png32&transparent=true&f=image`;
    },
  });

  function makeLayers() {
    const nl = L.latLngBounds([50.72, 3.2], [53.7, 7.3]), vl = L.latLngBounds([50.67, 2.5], [51.52, 5.95]);
    const wa = L.latLngBounds([49.45, 2.8], [50.85, 6.45]), be = L.latLngBounds([49.45, 2.5], [51.52, 6.45]);
    kaart = L.layerGroup([
      L.tileLayer('https://cartoweb.wmts.ngi.be/1.0.0/topo/default/3857/{z}/{y}/{x}.png',
        { bounds: be, maxZoom: 19, maxNativeZoom: 17, attribution: 'Kaart: NGI' }),
      L.tileLayer('https://service.pdok.nl/brt/achtergrondkaart/wmts/v2_0/standaard/EPSG:3857/{z}/{x}/{y}.png',
        { bounds: nl, maxZoom: 19, attribution: 'Kaart: Kadaster/PDOK' })]);
    foto = L.layerGroup([
      L.tileLayer('https://service.pdok.nl/hwh/luchtfotorgb/wmts/v1_0/Actueel_orthoHR/EPSG:3857/{z}/{x}/{y}.jpeg',
        { bounds: nl, maxZoom: 19, attribution: 'Luchtfoto: Beeldmateriaal.nl/PDOK' }),
      new WaPhoto('', { bounds: wa, maxZoom: 19, attribution: 'SPW' }),
      L.tileLayer('https://geo.api.vlaanderen.be/OMWRGBMRVL/wmts?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0'
        + '&LAYER=omwrgbmrvl&STYLE=&TILEMATRIXSET=GoogleMapsVL&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}&FORMAT=image/png',
      { bounds: vl, maxZoom: 19, attribution: 'Digitaal Vlaanderen' })]);
  }

  // Uitgezoomd een gewone kaart (plaatsnamen), dichtbij de luchtfoto: daar herken je je eigen velden
  function pickBase() {
    const photo = !mapOnly && map.getZoom() >= 13;
    if (photo) { if (!map.hasLayer(foto)) foto.addTo(map); kaart.remove(); } else { if (!map.hasLayer(kaart)) kaart.addTo(map); foto.remove(); }
  }

  function moved() {
    zoom = map.getZoom();
    pickBase();
    clearTimeout(timer);
    timer = setTimeout(loadParcels, 200);
  }

  async function loadParcels() {
    const nr = ++loadNr;
    if (map.getZoom() < MIN_ZOOM) { loading = false; clearShapes(); return; }
    const b = map.getBounds();
    loading = true;
    try {
      const r = await get(`/api/setup/parcels?lon0=${b.getWest().toFixed(6)}&lat0=${b.getSouth().toFixed(6)}`
        + `&lon1=${b.getEast().toFixed(6)}&lat1=${b.getNorth().toFixed(6)}`);
      if (nr !== loadNr || closed) return;
      if (shapes.size > 4000) clearShapes();
      for (const p of r.parcels) draw(p);
      notice = r.errors.length ? r.errors.join('; ') : r.parcels.length ? '' : 'Hier staan geen landbouwpercelen op de kaart.';
    } catch (e) {
      if (nr === loadNr) notice = `Percelen ophalen lukt nu niet: ${errorText(e)}`;
    }
    if (nr === loadNr) loading = false;
  }

  const isChosen = (key) => chosen.some((p) => p.key === key);
  const ha = (v) => v.toLocaleString('nl-NL', { minimumFractionDigits: 1, maximumFractionDigits: v < 1 ? 2 : 1 });

  function draw(p) {
    if (shapes.has(p.key)) return;
    const layer = L.polygon([p.polygon, ...p.holes], { renderer, ...(isChosen(p.key) ? STYLE.gekozen : STYLE[p.kind]) });
    layer.bindTooltip(() => { const s = document.createElement('span'); s.textContent = `${p.crop || 'perceel'} · ${ha(p.area_ha)} ha`; return s; },
      { sticky: true, className: 'fs-tip' });
    layer.on('click', (e) => { if (step <= 2) { L.DomEvent.stopPropagation(e); toggle(p); } });
    layer.addTo(map);
    shapes.set(p.key, { layer, parcel: p });
  }

  function clearShapes() {                 // wat je koos blijft staan
    for (const [key, s] of shapes) if (!isChosen(key)) { s.layer.remove(); shapes.delete(key); }
  }

  function toggle(p) {
    error = '';
    if (step === 1) step = 2;
    if (isChosen(p.key)) {
      chosen = chosen.filter((c) => c.key !== p.key);
    } else {
      const used = new Set(chosen.map((c) => c.name));
      let n = 1;
      while (used.has(`Veld ${n}`)) n++;
      chosen = [...chosen, { ...p, name: `Veld ${n}` }];
    }
    shapes.get(p.key)?.layer.setStyle(isChosen(p.key) ? STYLE.gekozen : STYLE[p.kind]);
  }

  function rename(key, name) { chosen = chosen.map((p) => (p.key === key ? { ...p, name } : p)); }
  function show(p) { map.fitBounds(L.latLngBounds(p.polygon), { maxZoom: 17, paddingTopLeft: [430, 40], paddingBottomRight: [40, 40] }); }

  function setYard(latlng) {
    yard = [latlng.lat, latlng.lng];
    if (!yardMarker) {
      yardMarker = L.marker(latlng, { draggable: true, title: 'Je erf (versleep om te verplaatsen)',
        icon: L.divIcon({ className: 'fs-yard', iconSize: [38, 38], iconAnchor: [19, 38],
          html: '<svg viewBox="0 0 38 38" width="38" height="38"><path d="M19 37l-7-9H4V14L19 3l15 11v14h-8z" fill="#ffb23e" stroke="#10180a" stroke-width="2" stroke-linejoin="round"/><path d="M14 27V17h10v10" fill="none" stroke="#10180a" stroke-width="2.4"/></svg>' }) })
        .addTo(map).on('dragend', (e) => { const q = e.target.getLatLng(); yard = [q.lat, q.lng]; });
    } else yardMarker.setLatLng(latlng);
  }

  // ------------------------------------------------------------------ stappen
  function setCountry(c) {
    country = c; results = null;
    remember('fieldsim.land', c);
    if (map.getZoom() < 12) map.setView(...VIEW[c]);
  }

  async function search(e) {
    e?.preventDefault();
    if (query.trim().length < 2 || searching) return;
    searching = true; error = '';
    try {
      const q = `q=${encodeURIComponent(query.trim())}&country=${country}`;
      results = (await get(`/api/setup/search?${q}`)).results;
    } catch (err) { results = null; error = errorText(err); }
    searching = false;
  }

  function goTo(r) {
    map.setView([r.lat, r.lon], Math.max(MIN_ZOOM, r.zoom));
    step = 2;
  }

  function toYard() {
    step = 3; error = '';
    if (!yard) map.fitBounds(L.latLngBounds(chosen.flatMap((p) => p.polygon)), { maxZoom: 16, paddingTopLeft: [430, 40], paddingBottomRight: [40, 40] });
  }

  async function create() {
    if (busy) return;
    busy = true; error = '';
    try {
      const r = await post('/api/setup/create', { label, yard, fields: chosen.map((p) => ({ name: p.name, crop: p.crop,
        source: p.source, year: p.year, polygon: p.polygon, holes: p.holes })) });
      world = r.world;
      step = 4;
      build = { running: true, log: [], error: null };
      poll();
    } catch (e) { error = errorText(e); }
    busy = false;
  }

  async function poll() {
    clearTimeout(pollTimer);
    if (closed) return;
    try { build = await get('/api/world/build'); } catch { /* sim even bezig: volgende keer */ }
    if (closed) return;
    if (build.running) pollTimer = setTimeout(poll, 700);
    else if (!build.error) onCreated(world);
  }

  async function retry() {
    build = { running: true, log: [], error: null };
    try { await post('/api/world/build', { name: world }); } catch (e) { build = { running: false, log: [], error: errorText(e) }; return; }
    poll();
  }

  function close() {
    if (chosen.length && !askClose) { askClose = true; return; }
    onClose();
  }

  onMount(() => {
    map = L.map(mapEl, { zoomControl: false, minZoom: 7, maxZoom: 19, maxBounds: [[48.8, 1.0], [54.4, 9.0]] });
    renderer = L.canvas({ padding: 0.3, tolerance: 2 });
    L.control.zoom({ position: 'bottomright', zoomInTitle: 'Dichterbij', zoomOutTitle: 'Verder weg' }).addTo(map);
    L.control.scale({ imperial: false, position: 'bottomright' }).addTo(map);
    map.attributionControl.setPrefix(false);
    makeLayers();
    map.on('moveend', moved);
    map.on('click', (e) => { if (step === 3) setYard(e.latlng); });
    map.setView(...VIEW[country]);
    get('/api/setup').then((s) => (maxSpan = s.max_span_m)).catch(() => {});
  });
  onDestroy(() => { closed = true; clearTimeout(timer); clearTimeout(pollTimer); map?.remove(); });
  $effect(() => { const s = step; if (mapEl) mapEl.style.cursor = s === 3 ? 'crosshair' : ''; });
</script>

<div class="setup">
  <div class="map" bind:this={mapEl}></div>

  <div class="panel side">
    <div class="top">
      <div>
        <div class="eyebrow">{firstRun ? 'Welkom bij FieldSim' : 'Nieuwe boerderij'}</div>
        <div class="title">{step === 1 ? 'Waar ligt je boerderij?' : step === 2 ? 'Tik je velden aan' : step === 3 ? 'Waar is je erf?' : 'Je boerderij wordt gemaakt'}</div>
      </div>
      {#if step < 4}<button class="x" onclick={close} title="Sluiten"><Icon name="close" size={18} /></button>{/if}
    </div>

    {#if askClose && step < 4}
      <div class="box warn">Je hebt al {chosen.length} {chosen.length === 1 ? 'veld' : 'velden'} gekozen. Toch stoppen?
        <div class="row"><button onclick={() => (askClose = false)}>Verder gaan</button><button class="danger" onclick={() => onClose()}>Stoppen</button></div>
      </div>
    {/if}

    {#if step < 4}
      <div class="steps">
        {#each steps as [n, name]}
          <button class:on={step === n} class:done={step > n} disabled={n === 3 && (!chosen.length || tooBig)}
            onclick={() => (n === 3 ? toYard() : (step = n))}><b>{n}</b>{name}</button>
        {/each}
      </div>
    {/if}

    {#if step === 1}
      <div class="seg">
        <button class:active={country === 'NL'} onclick={() => setCountry('NL')}>Nederland</button>
        <button class:active={country === 'BE'} onclick={() => setCountry('BE')}>België</button>
      </div>
      <form class="search" onsubmit={search}>
        <!-- svelte-ignore a11y_autofocus -->
        <input type="text" bind:value={query} autofocus aria-label="Adres, postcode of dorp"
          placeholder={country === 'NL' ? 'Adres, postcode of dorp' : 'Adres of gemeente'} />
        <button class="primary" disabled={query.trim().length < 2 || searching}>{searching ? 'Zoeken...' : 'Zoek'}</button>
      </form>
      {#if results}
        <div class="list">
          {#each results as r}<button class="hit" onclick={() => goTo(r)}><Icon name="points" size={16} /><span>{r.label}</span></button>
          {:else}<div class="muted">Niets gevonden. Probeer alleen de plaatsnaam, of zoom zelf in op de kaart.</div>{/each}
        </div>
      {:else}
        <div class="muted">Je kunt ook zelf op de kaart inzoomen tot je je velden ziet.</div>
      {/if}
    {:else if step === 2}
      <div class="muted">Tik op elk veld dat van jou is. Nog een keer tikken haalt het weer weg.</div>
      {#if chosen.length}
        <div class="total"><b class="num">{chosen.length}</b> {chosen.length === 1 ? 'veld' : 'velden'}<span></span><b class="num">{ha(hectares)}</b> ha</div>
        <div class="list fields">
          {#each chosen as p (p.key)}
            <div class="field">
              <input type="text" value={p.name} maxlength="60" aria-label="Naam van het veld" oninput={(e) => rename(p.key, e.currentTarget.value)} />
              <span class="crop" title={p.crop}>{p.crop || 'perceel'} · {ha(p.area_ha)} ha</span>
              <button class="ico" title="Laat zien op de kaart" onclick={() => show(p)}><Icon name="eye" size={16} /></button>
              <button class="ico" title="Weghalen" onclick={() => toggle(p)}><Icon name="close" size={16} /></button>
            </div>
          {/each}
        </div>
      {/if}
      {#if tooBig}
        <div class="box warn">Je velden liggen {(span / 1000).toFixed(1).replace('.', ',')} km uit elkaar. Eén boerderij kan
          {maxSpan / 1000} km groot zijn. Haal de verre velden weg en maak daar straks een tweede boerderij van.</div>
      {/if}
      <button class="primary big" disabled={!chosen.length || tooBig} onclick={toYard}>Verder</button>
      <div class="tiny muted">Staat een veld er niet bij of klopt de grens niet? Dat kun je later aanpassen bij "Wereld bewerken".</div>
    {:else if step === 3}
      <div class="muted">Tik op de kaart waar de robot start, bijvoorbeeld voor de schuur.</div>
      <div class="box" class:ok={yard}><Icon name={yard ? 'check' : 'home'} size={18} />{yard ? 'Erf gekozen. Versleep het huisje om het te verplaatsen.' : 'Nog geen erf gekozen'}</div>
      <label class="name">Naam van je boerderij
        <input type="text" bind:value={label} maxlength="80" placeholder="Bijvoorbeeld: Hoeve De Linde" /></label>
      {#if tooBig}<div class="box warn">Het erf ligt te ver van je velden: samen mag het {maxSpan / 1000} km groot zijn.</div>{/if}
      <button class="primary big" disabled={!label.trim() || tooBig || busy} onclick={create}>Maak mijn boerderij</button>
      <div class="tiny muted">{#if !yard}Zonder erf begint de robot op of bij je velden.{' '}{/if}Wil je dat de robot zelf van veld naar
        veld rijdt? Teken daarna bij "Wereld bewerken" je erf en de rijpaden.</div>
    {:else}
      {#if build?.error}
        <div class="box warn">Je velden zijn bewaard, maar de wegen, het water en de gebouwen ophalen lukte niet.
          <div class="tiny">{build.error}</div>
          <div class="row"><button class="primary" onclick={retry}>Probeer opnieuw</button><button onclick={() => onCreated(world)}>Open zonder</button></div>
        </div>
      {:else}
        <div class="working"><span class="spin"></span>
          <div>Wegen, water, gebouwen en hoogtes ophalen. Dat duurt een paar seconden tot een paar minuten.
            <div class="tiny muted">{build?.log?.at(-1) ?? 'Beginnen...'}</div></div>
        </div>
      {/if}
    {/if}

    {#if error}<div class="box warn">{error}</div>{/if}
  </div>

  {#if step === 2 || step === 1}
    {#if zoom < MIN_ZOOM && step === 2}<div class="hint">Zoom in om de percelen te zien</div>
    {:else if loading}<div class="hint"><span class="spin"></span>Percelen laden...</div>
    {:else if notice && zoom >= MIN_ZOOM}<div class="hint">{notice}</div>{/if}
  {/if}
  <button class="base" class:active={mapOnly} onclick={() => { mapOnly = !mapOnly; pickBase(); }}><Icon name="layers" size={16} />{mapOnly ? 'Luchtfoto' : 'Kaart'}</button>
</div>

<style>
  .setup { position: absolute; inset: 0; background: #0b1114; animation: fade 0.25s; }
  .map { position: absolute; inset: 0; isolation: isolate; background: #16211c; font-family: var(--font); }
  .side { position: absolute; left: 16px; top: 16px; width: min(400px, calc(100vw - 32px)); max-height: calc(100% - 32px);
    display: flex; flex-direction: column; gap: 12px; padding: 18px; overflow: hidden; background: rgba(12, 18, 22, 0.93); }
  .top { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }
  .eyebrow { color: var(--accent); font-size: 12.5px; font-weight: 600; }
  .title { font-family: var(--display); font-size: 29px; font-weight: 600; line-height: 1.1; }
  .x { padding: 6px; min-height: 0; }
  .steps { display: grid; grid-template-columns: 1fr 1fr 1.35fr; gap: 6px; }
  .steps button { display: flex; align-items: center; gap: 7px; padding: 5px 8px; font-size: 13px; color: var(--muted); }
  .steps b { display: grid; place-items: center; width: 20px; height: 20px; border-radius: 50%; background: var(--track); font-size: 12px; }
  .steps .on { color: var(--ink); border-color: var(--accent); }
  .steps .on b, .steps .done b { background: var(--accent); color: var(--accent-ink); }
  .seg { display: grid; grid-template-columns: 1fr 1fr; gap: 6px; }
  .seg button { min-height: 40px; font-size: 15px; }
  .search { display: flex; gap: 6px; }
  .search input { flex: 1; min-width: 0; min-height: 44px; font-size: 16px; }
  .search button { min-height: 44px; font-size: 15px; }
  .muted { color: var(--muted); }
  .list { display: flex; flex-direction: column; gap: 5px; overflow: auto; min-height: 0; }
  .hit { display: flex; align-items: center; gap: 10px; text-align: left; min-height: 44px; font-size: 14.5px; flex: none; }
  .total { display: flex; align-items: baseline; gap: 6px; font-size: 15px; }
  .total b { font-family: var(--display); font-size: 27px; line-height: 1; }
  .total span { width: 14px; }
  .field { display: grid; grid-template-columns: 1fr auto auto; column-gap: 5px; align-items: center; padding: 6px 6px 6px 8px;
    background: var(--well); border: 1px solid var(--line); border-radius: 6px; flex: none; }
  .field input { min-height: 28px; font-size: 14.5px; font-weight: 600; background: transparent; border-color: transparent; padding: 2px 4px; min-width: 0; }
  .field input:hover, .field input:focus { border-color: var(--line-strong); background: var(--well); }
  .crop { grid-column: 1; grid-row: 2; color: var(--muted); font-size: 12.5px; padding-left: 5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .ico { grid-row: 1 / 3; min-height: 34px; padding: 0 8px; }
  .big { min-height: 48px; font-size: 16px; flex: none; }
  .name { display: flex; flex-direction: column; gap: 5px; color: var(--muted); }
  .name input { min-height: 44px; font-size: 16px; color: var(--ink); }
  .box { padding: 10px 12px; border-radius: 6px; border: 1px solid var(--line); background: var(--well); display: flex; flex-wrap: wrap; gap: 8px; align-items: center; flex: none; }
  .box:has(> :global(svg)) { flex-wrap: nowrap; }
  .box.ok { border-color: var(--accent); }
  .box.ok :global(svg) { color: var(--accent); }
  .box.warn { display: block; border-color: rgba(255, 178, 62, 0.6); background: rgba(255, 178, 62, 0.12); }
  .row { display: flex; gap: 8px; margin-top: 10px; }
  .tiny { font-size: 12px; margin-top: 2px; overflow-wrap: anywhere; }
  .working { display: flex; gap: 14px; align-items: flex-start; }
  .hint { position: absolute; left: calc(50% + 200px); top: 18px; transform: translateX(-50%); display: flex; gap: 10px; align-items: center;
    max-width: calc(100vw - 460px); padding: 9px 16px; background: rgba(12, 18, 22, 0.93); border: 1px solid var(--line); border-radius: 20px; pointer-events: none; }
  .base { position: absolute; right: 12px; top: 16px; display: flex; gap: 8px; align-items: center; min-height: 40px; background: rgba(12, 18, 22, 0.93); }
  .spin { width: 16px; height: 16px; flex: none; border-radius: 50%; border: 2px solid var(--track); border-top-color: var(--accent); animation: spin 0.8s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .map :global(.fs-tip) { background: rgba(12, 18, 22, 0.93); color: #e9f0f2; border: 1px solid rgba(255, 255, 255, 0.2); font-size: 13px; box-shadow: none; }
  .map :global(.fs-tip::before) { display: none; }
  .map :global(.leaflet-interactive) { outline: none; }
  @media (max-width: 760px) {
    .side { left: 8px; right: 8px; width: auto; top: auto; bottom: 8px; max-height: 56%; }
    .hint { left: 50%; top: 12px; max-width: calc(100vw - 130px); }
  }
</style>
