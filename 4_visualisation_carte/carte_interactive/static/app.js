// Default ALF map for each word (CSV name without accents, before the first _).
const DEFAULT_MAPS = {
  // maps of 2_cartes/
  aller: '0022', apres: '0049', avoir: '0082', combien: '1406', deux: '0396', donner: '0417',
  faim: '0527', faut: '0535', fils: '0573', garder: '0626', grand: '0514', habitant: '0679',
  homme: '0119', jeune: '0722', jour: '0727', la: '0741', manger: '0807', mourir: '0882',
  pain: '0964', pays: '0983', pere: '1003', porc: '1061', porcs: '1061', rentrer: '1149',
  // words of 5_mots_1879/
  annees: '0044A', avait: '0095', belle: '0118', bonne: '0147', bruit: '0180', champs: '0226',
  chevreau: '0273', ciel: '0285', comme: '0310A', commenca: '0312', cosses: '1518', cou: '0328', doigt: '0416',
  donne: '0417', donnez: '0417', donnait: '0417', encore: '0458', entendit: '0466',
  fallait: '0536', frere: '1826', grande: '0514', habitants: '0679', ici: '0704', jours: '0727',
  leve: '0763', loin: '0780', mais: '0799', maison: '0801', mange: '0809', mangeaient: '0807',
  mangeons: '0807', meurs: '0882', mort: '0883', perdu: '1000', peu: '1007', pieds: '1012',
  pourceaux: '1061', prier: '1091', remplir: '1144', rentre: '1150', souliers: '1252',
  tomber: '1311', toujours: '1318', trouver: '1339', tue: '1733', veau: '1354', votre: '1569',
};
// exported from d3 category10
const PALETTE = ['#1f77b4', '#e6550d', '#2ca02c', '#d62728', '#9467bd', '#8c564b', '#e377c2',
  '#17becf', '#bcbd22', '#393b79', '#7f7f7f', '#f2b400', '#006d5b', '#ff7f7f', '#5b3a00'];
const SINGLE_COLOR = '#2b7bd6';

const $ = (id) => document.getElementById(id);
// nice trick from https://stackoverflow.com/a/37511463/2196124
const stripAccents = (s) => s.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
const getJSON = async (url) => {
  const r = await fetch(url);
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
};

let maps = [];             // list of ALF maps
let data = null;           // {columns, rows} of the current CSV
let georef = null;         // georeferencing of the current map
let points = [];           // [{el, row, place}]
let masked = new Set();    // categories hidden via the legend
let requestToken = 0;      // to ignore stale responses
let mapStatus = '';

const viewer = OpenSeadragon({
  element: 'map',
  prefixUrl: 'https://cdn.jsdelivr.net/npm/openseadragon@6.1.1/build/openseadragon/images/',
  showNavigator: true,
  maxZoomPixelRatio: 3,
  visibilityRatio: 0.3,
  //animationTime: 0.4, // default 1.2 is way too long
  gestureSettingsMouse: { clickToZoom: false, flickEnabled: true },
});viewer.addHandler('open', () => {
  placePoints(); applyOpacity();
  // "Chargement" stays until the map is drawn
  viewer.world.getItemAt(0).addOnceHandler('fully-loaded-change', () => {
    if (georef.map_id === $('alfMap').value) $('loading').hidden = true;
  });
});
viewer.addHandler('open-failed', (e) => {
  setStatus(`Impossible d'ouvrir la carte : ${e.message}`, true);
  $('loading').hidden = true;
});

function setStatus(text, isError = false) {
  $('status').textContent = text;
  $('status').className = isError ? 'error' : '';
}

function fillSelect(select, options, value) {
  select.replaceChildren(...options.map(([v, t]) => new Option(t, v)));
  if (value !== undefined) select.value = value;
}

// ALF map of the dataset's word, or null when none matches: one from DEFAULT_MAPS,
// otherwise the first map whose title contains the word (or its plural in -s / -x)
function wordMap(path) {
  const word = stripAccents(path.split('/').pop().replace(/\.csv$/, '').split('_')[0]);
  if (DEFAULT_MAPS[word]) return DEFAULT_MAPS[word];
  const forms = [word, word + 's', word + 'x'];
  const m = maps.find((m) => stripAccents(m.title).split(/\W+/).some((w) => forms.includes(w)));
  return m ? m.id : null;
}

function defaultMap(path) {
  return wordMap(path) ?? '0002';
}

// --- loading -------------------------------------------------------------

async function init() {
  const [datasets, mapList] = await Promise.all([getJSON('/api/datasets'), getJSON('/api/maps')]);
  maps = mapList;
  fillSelect($('alfMap'), maps.map((m) => [m.id, `${m.number} : ${m.title}`]));
  const sel = $('dataset');
  let group = null;
  for (const path of datasets) {
    const folder = path.slice(0, path.lastIndexOf('/'));
    if (folder !== group?.label) sel.append(group = Object.assign(document.createElement('optgroup'), { label: folder }));
    const option = new Option(path.slice(folder.length + 1), path);
    if (!wordMap(path)) {
      option.className = 'no-map';
      option.title = 'pas de carte ALF associée à ce mot';
    }
    group.append(option);
  }
  const last = localStorage.getItem('dataset');
  sel.value = datasets.includes(last) ? last : '5_mots_1879/jeune.csv';
  await loadDataset();
}

async function loadDataset() {
  const path = $('dataset').value;
  localStorage.setItem('dataset', path);
  data = await getJSON('/api/dataset?path=' + encodeURIComponent(path));
  const cols = data.columns;
  data.rows = mergeDuplicates(data.rows, cols.includes('mot') ? 'mot' : cols[0]);
  const ignore = ['latitude', 'longitude'];
  fillSelect($('labelColumn'), cols.filter((c) => !ignore.includes(c)).map((c) => [c, c]),
    cols.includes('mot') ? 'mot' : cols[0]);
  fillSelect($('colorColumn'), [['', '—'], ...cols.filter((c) => !ignore.includes(c)).map((c) => [c, c])],
    cols.includes('parabole.langue') ? 'parabole.langue' : '');
  masked.clear();
  $('alfMap').value = localStorage.getItem('map:' + path) || defaultMap(path);
  updateResetLink();
  await loadMap();
}

// Rows with the same word at the same place (a word of two verses, two paraboles of one
// place...) become one row: a column whose values differ lists them, joined by ", ".
function mergeDuplicates(rows, wordCol) {
  const groups = Map.groupBy(rows, (row) => [row[wordCol], row.longitude, row.latitude].join('|'));
  return [...groups.values()].map((group) => Object.fromEntries(Object.keys(group[0]).map((col) =>
    [col, [...new Set(group.map((row) => row[col]).filter(Boolean))].join(', ')])));
}

// show the "réinitialiser" link when the chosen map is not the default one
function updateResetLink() {
  $('resetMap').hidden = $('alfMap').value === defaultMap($('dataset').value);
}

async function loadMap() {
  const id = $('alfMap').value;
  const token = ++requestToken;
  $('loading').hidden = false;
  setStatus(`Calage de la carte ${id}... (prend 10-20 s la première fois)`);
  try {
    const g = await getJSON('/api/georef/' + id);
    if (token !== requestToken) return;
    georef = g;
    viewer.open(`/dzc/${maps.find((m) => m.id === id).image}.xml`);
  } catch (e) {
    if (token === requestToken) {
      setStatus(`Impossible de caler la carte ${id} : ${e.message}`, true);
      $('loading').hidden = true;
    }
  }
}

// --- points --------------------------------------------------------------

function toImage(lon, lat) {
  const u = lon - georef.lon0, v = lat - georef.lat0;
  let x = 0, y = 0, k = 0;
  for (let i = 0; i <= georef.order; i++) {
    for (let j = 0; j <= georef.order - i; j++, k++) {
      const t = u ** i * v ** j;
      x += georef.cx[k] * t;
      y += georef.cy[k] * t;
    }
  }
  return [x, y];
}

function placePoints() {
  viewer.clearOverlays();
  points = [];
  if (!data || !georef) return;
  const height = georef.height / georef.width;
  // part of the image showing the map: one half of a plate of two maps, else all of it
  // (with a margin for points along the edge, but none toward the other map of a plate)
  const [left, right] = georef.x_range ?? [0, 1], margin = 0.02;  // (missing from a server started before x_range)
  const xMin = left > 0 ? left : -margin, xMax = right < 1 ? right : 1 + margin;
  let noCoords = 0, offMap = 0;
  for (const row of data.rows) {
    const lon = parseFloat(String(row.longitude).replace(',', '.'));
    const lat = parseFloat(String(row.latitude).replace(',', '.'));
    if (!isFinite(lon) || !isFinite(lat)) { noCoords++; continue; }
    const [x, y] = toImage(lon, lat);
    if (x < xMin || x > xMax || y < -margin || y > height + margin) { offMap++; continue; }
    const el = document.createElement('div');
    el.className = 'pt';
    el.title = Object.entries(row).map(([k, v]) => `${k} : ${v}`).join('\n');
    el.append(document.createElement('i'), document.createElement('span'));
    viewer.addOverlay({ element: el, location: new OpenSeadragon.Point(x, y), placement: OpenSeadragon.Placement.TOP_LEFT });
    points.push({ el, row, place: `${lon},${lat}` });
  }
  const map = maps.find((m) => m.id === georef.map_id);
  const err = georef.median_error;
  mapStatus = [
    `Carte ALF ${map.number} : ${map.context_title}`,
    `${points.length} points placés` + (noCoords ? `, ${noCoords} sans coordonnées` : '') +
      (offMap ? `, ${offMap} hors de la carte` : ''),
    `Calage : écart médian aux points d'enquête ≈ ${(err * 100).toFixed(2)} % de la largeur` +
      (georef.matched_blocks !== null ? `, ${georef.matched_blocks} blocs recalés` : '') +
      (georef.matched_blocks !== null && georef.matched_blocks < 40
        ? '\n⚠ recalage peu sûr : vérifier que les points tombent près des bons numéros ALF' : ''),
  ].join('\n');
  applyStyle();
}

function applyStyle() {
  const labelCol = $('labelColumn').value;
  const colorCol = $('colorColumn').value;
  const filterText = $('highlight').value.trim();
  let filter = null;
  if (filterText) {
    try { filter = new RegExp(filterText, 'i'); } catch { filter = { test: (s) => s.toLowerCase().includes(filterText.toLowerCase()) }; }
  }

  // categories (most frequent first) and their colors
  const counts = new Map();
  for (const p of points) {
    const cat = colorCol ? (p.row[colorCol] ?? '') : '';
    counts.set(cat, (counts.get(cat) || 0) + 1);
  }
  const categories = [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const colors = new Map(categories.map(([cat], i) => [cat, colorCol ? PALETTE[i % PALETTE.length] : SINGLE_COLOR]));

  let matchCount = 0;
  const byPlace = new Map();  // shown points, by coordinates
  for (const p of points) {
    const text = p.row[labelCol] ?? '';
    const cat = colorCol ? (p.row[colorCol] ?? '') : '';
    const matches = !filter || filter.test(text);
    if (matches) matchCount++;
    p.el.lastChild.textContent = text;
    p.el.style.setProperty('--c', colors.get(cat));
    p.el.classList.toggle('faded', !matches);
    p.el.classList.toggle('masked', masked.has(cat));
    if (!masked.has(cat)) byPlace.set(p.place, [...(byPlace.get(p.place) || []), p]);
  }

  // shown points at the same place: laid out in a ring around it (in pixels, whatever the zoom)
  for (const group of byPlace.values()) {
    const n = group.length, radius = n > 1 ? Math.max(11, 2.1 * n) : 0;
    group.forEach((p, rank) => {
      const angle = 2 * Math.PI * rank / n - Math.PI / 2;
      p.el.style.setProperty('--dx', `${(radius * Math.cos(angle)).toFixed(1)}px`);
      p.el.style.setProperty('--dy', `${(radius * Math.sin(angle)).toFixed(1)}px`);
      p.el.classList.toggle('left', Math.cos(angle) < -0.01);  // label on the left of the point
    });
  }

  setStatus(mapStatus + (filter ? `\n${matchCount} forme(s) correspondant au filtre` : ''));
  $('legend').replaceChildren(...(colorCol ? categories : []).map(([cat, n]) => {
    const d = document.createElement('div');
    d.className = masked.has(cat) ? 'masked' : '';
    d.title = 'cliquer pour masquer / afficher';
    const swatch = document.createElement('i');
    swatch.style.background = colors.get(cat);
    const name = document.createElement('span');
    name.textContent = cat === '' ? '(vide)' : cat;
    const count = document.createElement('small');
    count.textContent = n;
    d.append(swatch, name, count);
    d.onclick = () => { masked.has(cat) ? masked.delete(cat) : masked.add(cat); applyStyle(); };
    return d;
  }));
}

function applyOpacity() {
  viewer.world.getItemAt(0)?.setOpacity($('opacity').value / 100);
}

// --- interface -----------------------------------------------------------

$('dataset').onchange = () => loadDataset().catch((e) => setStatus(e.message, true));
$('alfMap').onchange = () => {
  // only remember choices that differ from the default map
  const key = 'map:' + $('dataset').value;
  if ($('alfMap').value === defaultMap($('dataset').value)) localStorage.removeItem(key);
  else localStorage.setItem(key, $('alfMap').value);
  updateResetLink();
  loadMap();
};
$('resetMap').onclick = (e) => {
  e.preventDefault();
  localStorage.removeItem('map:' + $('dataset').value);
  $('alfMap').value = defaultMap($('dataset').value);
  updateResetLink();
  loadMap();
};
$('labelColumn').onchange = applyStyle;
$('colorColumn').onchange = () => { masked.clear(); applyStyle(); };
$('highlight').oninput = applyStyle;
$('labelSize').oninput = (e) => document.body.style.setProperty('--label-size', e.target.value + 'px');
$('opacity').oninput = applyOpacity;

init().catch((e) => {
  setStatus('Erreur : ' + e.message, true);
  $('loading').hidden = true;
});
