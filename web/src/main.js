import maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';
import { setupBasemap } from './basemap.js';
import { generatePhotos, loadRealData, photoOrder, photoThumb, TRIPS, updateTripName } from './data.js';
import { apiFetch, setImg } from './api.js';
import { createStatus } from './status.js';
import { createInbox, nearbyChoices } from './review.js';
import { createHistory } from './history.js';
import { createGallery } from './gallery.js';
import { createLabeler } from './labels.js';
import { createCueReview } from './cues.js';
import { earlierNames, localTime, stopObservations, venueSummary } from './checkins.js';
import { drawPlans } from './itinerary.js';
import { drawStayPlan } from './stay-plans.js';
import { clockEvidence, utcOffset } from './photo-clock.js';

const sample = new URLSearchParams(location.search).get('sample') === '1';
let photos = sample ? generatePhotos() : [];
let activeTrip = 'all';
let playback = []; // Only photos with UTC instants participate in trails.
let currentIdx = 0;
let playing = false;
let playTimer = null;
let thumbMarkers = [];
let photoById = new Map();
let photoByMedia = new Map();
let photosByVisit = new Map();
let visitMeta = new Map();
let dataSource = sample ? 'Synthetic sample' : 'Loading map…';

function indexPhotos() {
  photoById = new Map(photos.map((p) => [p.id, p]));
  photoByMedia = new Map(photos.filter((p) => p.mediaId != null).map((p) => [p.mediaId, p]));
  photosByVisit = new Map();
  for (const p of photos) {
    if (p.visitId == null) continue;
    if (!photosByVisit.has(p.visitId)) photosByVisit.set(p.visitId, []);
    photosByVisit.get(p.visitId).push(p);
  }
}
indexPhotos();
const byMedia = (id) => photoByMedia.get(id);

const $ = (id) => document.getElementById(id);
// ?demo=1: presentation chrome for the demo video (no spike/debug controls),
// heatmap on, point clusters off. Same data, same map, same local tiles.
$('btn-stress').hidden = !sample;
if (sample) {
  $('map-mode').href = './';
  $('map-mode').textContent = 'Return to my archive';
  for (const id of ['btn-review', 'btn-history', 'btn-status', 'ask-box', 'glimmer-status', 'api-status']) $(id).hidden = true;
  $('map-mode').hidden = false;
}
const DEMO = new URLSearchParams(location.search).has('demo');
if (DEMO) document.body.classList.add('demo');
let heatOn = DEMO;

function createMap() {
  try {
    return new maplibregl.Map({
      container: 'map',
      center: [124, 30],
      zoom: 2.2,
      attributionControl: { compact: true },
    });
  } catch {
    // A browser without WebGL can still browse evidence and run local Ask.
    document.body.classList.remove('demo');
    document.body.classList.add('gallery-only');
    if (!sample) dataSource = 'Loading photos…';
    $('map').replaceChildren();
    $('map-unavailable').hidden = false;
    $('photo-card').textContent = 'Open a thumbnail or play timed photos.';
    $('history-close').textContent = $('review-close').textContent = 'Back to gallery';
    $('btn-play').textContent = '▶ Play photos';
    return null;
  }
}
const map = createMap();
map?.addControl(new maplibregl.NavigationControl({ visualizePitch: true }));

function visiblePhotos() {
  return activeTrip === 'all' ? photos : photos.filter((p) => p.tripId === activeTrip);
}

function toGeoJSON(list) {
  return {
    type: 'FeatureCollection',
    features: list.map((p) => ({
      type: 'Feature',
      geometry: { type: 'Point', coordinates: [p.lon, p.lat] },
      properties: { id: p.id, tripId: p.tripId, title: p.title, category: p.category, time: p.time },
    })),
  };
}

function trailFor(tripId, upToTime = Infinity) {
  if (tripId === 'unassigned' || upToTime == null) return [];
  return photos.filter((p) => p.tripId === tripId && Number.isFinite(p.time) && p.time <= upToTime)
    .map((p) => [p.lon, p.lat]);
}

function refreshSources() {
  const list = visiblePhotos();
  if (!layersReady) {
    updateStats(list);
    return;
  }
  map.getSource('photos')?.setData(toGeoJSON(list));
  map.getSource('heat')?.setData(toGeoJSON(photos));
  for (const trip of TRIPS) {
    if (map.getSource(`trail-${trip.id}`)) continue;
    map.addSource(`trail-${trip.id}`, { type: 'geojson', data: { type: 'Feature', geometry: { type: 'LineString', coordinates: trailFor(trip.id) } } });
    map.addLayer({ id: `trail-${trip.id}`, type: 'line', source: `trail-${trip.id}`,
      paint: { 'line-color': trip.color, 'line-width': 2.5, 'line-opacity': 0.35, 'line-dasharray': [2, 2] } });
  }
  renderThumbMarkers(list);
  updateStats(list);
}

// Photo thumbnails as DOM markers only for the *selected trip* (bounded count);
// the clustered GeoJSON layer carries the all-trips and stress-test scale.
function renderThumbMarkers(list) {
  for (const m of thumbMarkers) m.remove();
  thumbMarkers = [];
  if (activeTrip === 'all' || list.length > 300) return;
  for (const p of list) {
    const el = document.createElement('button');
    el.className = 'thumb-marker';
    el.dataset.id = p.id;
    const img = document.createElement('img');
    img.alt = '';
    if (p.mediaId != null) setImg(img, p.mediaId, 'thumb'); else img.src = photoThumb(p, 68);
    el.appendChild(img);
    el.addEventListener('click', () => { selectPhoto(p.id, { fly: false }); openInContext(p); });
    thumbMarkers.push(new maplibregl.Marker({ element: el, anchor: 'center' }).setLngLat([p.lon, p.lat]).addTo(map));
  }
}

function updateStats(list = visiblePhotos()) {
  playback = list.filter((p) => Number.isFinite(p.time));
  updateScrub();
  const timed = list.length === playback.length ? '' : ` · ${playback.length.toLocaleString()} timed`;
  const mapped = `${list.length.toLocaleString()} mapped photo${list.length === 1 ? '' : 's'}`;
  $('stats').textContent = `${mapped}${timed} · ${TRIPS.length} trip${TRIPS.length === 1 ? '' : 's'} · ${dataSource}`;
}

// -- Photos: gallery panel + full-size viewer ---------------------------------
const esc = (t) => String(t ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
// The camera's wall-clock time where the photo was taken, with its UTC offset when known.
function when(p) {
  if (p.precision === 'day' && p.capturedAt) return `${p.capturedAt.slice(0, 10)} · Date only`;
  if (p.capturedAt) return [p.capturedAt.slice(0, 16), utcOffset(p.offsetMin)].filter(Boolean).join(' ');
  return Number.isFinite(p.time) ? new Date(p.time).toLocaleString() : 'Undated';
}
const tripName = (id) => TRIPS.find((t) => t.id === id)?.name ?? (id === 'unassigned' ? 'no trip' : id);

function describe(p) {
  const v = visitMeta.get(p.visitId);
  const visit = v ? `Visit ${esc(String(v.started_at).slice(0, 16))} → ${esc(String(v.ended_at).slice(11, 16))} · ${v.photo_count} photo${v.photo_count === 1 ? '' : 's'}` : 'not in a visit';
  const ev = (p.evidence || []).map((e) => `<span class="chip">${esc(e)}</span>`).join('');
  const clock = clockEvidence({ captured_local: p.capturedAt, precision: p.precision,
    offset_min: p.offsetMin, tz_source: p.tzSource, time_source: p.timeSource }, false);
  return `<div><b>${esc(when(p))}</b> · ${esc(p.emoji || '')} ${esc(p.category)} ${ev}</div>
    ${clock ? `<div class="muted">${esc(clock)}</div>` : ''}
    <div class="muted">${esc(p.title)} · <span data-trip-label="${esc(p.tripId)}">${esc(tripName(p.tripId))}</span> · ${visit}${p.lat != null ? ` · ${p.lat.toFixed(4)}, ${p.lon.toFixed(4)}` : ''}</div>`;
}

const labelPhoto = createLabeler();
if (!sample) createCueReview();
const gallery = createGallery({
  panel: $('gallery'),
  viewer: $('viewer'),
  describe,
  async neighbors(id) {
    const r = await apiFetch(`/v1/media/${id}/similar`);
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || r.status);
    return data.results.map((p) => ({
      ...evidencePhoto(p.media_id, p.visit_id, p.trip_id, p), cosine: p.cosine,
    }));
  },
  actions: [
    { label: 'Show on map', when: (p) => map && p.lat != null, run: (p) => { backToMap(); selectPhoto(p.id, { fly: true }); } },
    { label: 'All photos from this visit', when: (p) => (photosByVisit.get(p.visitId)?.length || 0) > 1,
      run: (p) => { backToMap(); showVisit(p.visitId); } },
    { label: 'Visit evidence', when: (p) => p.mediaId != null && p.visitId != null,
      run: (p) => { gallery.close(); archive.open(p.visitId); } },
    { label: 'Label photo', when: (p) => p.mediaId != null, run: (p) => labelPhoto(p.mediaId) },
  ],
});

function showVisit(visitId) {
  const list = photosByVisit.get(visitId) || [];
  const v = visitMeta.get(visitId);
  gallery.show(v ? `Visit ${String(v.started_at).slice(0, 10)}` : 'Visit', list,
    v ? `${String(v.started_at).slice(11, 16)}–${String(v.ended_at).slice(11, 16)}` : '');
}

// Open the viewer on one photo, stepping through its visit (or the gallery it came from).
function openInContext(p, list = null) {
  const ctx = list || photosByVisit.get(p.visitId) || [p];
  gallery.open(ctx, Math.max(0, ctx.indexOf(p)));
}

function showInView() {
  if (!map) return;
  const b = map.getBounds();
  const list = visiblePhotos().filter((p) => b.contains([p.lon, p.lat]));
  gallery.show('Photos in view', list);
}

function showDefaultGallery() {
  const list = visiblePhotos();
  gallery.show(activeTrip === 'all' ? 'All mapped photos' : tripName(activeTrip), list);
}

function updateScrub() {
  const scrub = $('scrub');
  scrub.disabled = !playback.length;
  $('btn-play').disabled = playback.length < 2;
  scrub.value = String(Math.round((Math.max(0, currentIdx) / Math.max(1, playback.length - 1)) * 1000));
  const p = playback[currentIdx];
  $('clock').textContent = p ? when(p) : playback.length ? 'Outside playback' : 'No timed photos';
  scrub.setAttribute('aria-valuetext', $('clock').textContent);
}

function selectPhoto(id, { fly }) {
  const p = photoById.get(id);
  if (!p) return;
  currentIdx = playback.indexOf(p);
  if (currentIdx < 0) setPlaying(false);
  const card = $('photo-card');
  card.innerHTML = `<button class="card-img" title="Open photo"><img alt=""></button>${describe(p)}`;
  const img = card.querySelector('img');
  if (p.mediaId != null) setImg(img, p.mediaId, 'small'); else img.src = photoThumb(p, 240);
  card.querySelector('.card-img').addEventListener('click', () => openInContext(p));
  document.querySelectorAll('.thumb-marker').forEach((el) => el.classList.toggle('on', el.dataset.id === id));
  // Trail progress: draw the active trip's trail up to this photo.
  const src = layersReady ? map.getSource('trail-progress') : null;
  src?.setData({ type: 'Feature', geometry: { type: 'LineString', coordinates: trailFor(p.tripId, p.time) } });
  if (fly && map) map.flyTo({ center: [p.lon, p.lat], zoom: Math.max(map.getZoom(), 11), speed: 1.2 });
  updateScrub();
}

let projection = 'globe';
function setProjection(kind) {
  // MapLibre GL JS v5 native projections: 'globe' | 'mercator'. Same sources/layers keep working.
  projection = kind;
  if (layersReady) {
    map.setProjection({ type: kind === 'globe' ? 'globe' : 'mercator' });
    if (kind === 'globe') map.setSky({ 'atmosphere-blend': ['interpolate', ['linear'], ['zoom'], 0, 1, 5, 1, 7, 0] });
  }
  $('btn-globe').classList.toggle('on', kind === 'globe');
  $('btn-flat').classList.toggle('on', kind !== 'globe');
}

function addLayers() {
  // Where-you-went heatmap over every geotagged photo (all trips), under the point layers.
  map.addSource('heat', { type: 'geojson', data: toGeoJSON(photos) });
  map.addLayer({ id: 'photo-heat', type: 'heatmap', source: 'heat',
    layout: { visibility: heatOn ? 'visible' : 'none' },
    paint: {
      // Many photos share a spot (a meal is a dozen shots), so each point weighs little.
      'heatmap-weight': 0.012,
      'heatmap-intensity': ['interpolate', ['linear'], ['zoom'], 0, 0.5, 6, 1, 12, 2.5],
      'heatmap-radius': ['interpolate', ['linear'], ['zoom'], 0, 7, 4, 14, 9, 22, 14, 30],
      'heatmap-opacity': 0.85,
      'heatmap-color': ['interpolate', ['linear'], ['heatmap-density'],
        0, 'rgba(255,183,3,0)', 0.1, 'rgba(255,183,3,0.6)', 0.35, '#fb8500', 0.65, '#e63946', 1, '#9d0208'],
    } });
  map.addSource('photos', { type: 'geojson', data: toGeoJSON(visiblePhotos()), cluster: true, clusterRadius: 48, clusterMaxZoom: 13 });
  map.addLayer({ id: 'clusters', type: 'circle', source: 'photos', filter: ['has', 'point_count'],
    paint: { 'circle-color': '#4361ee', 'circle-opacity': 0.85, 'circle-radius': ['step', ['get', 'point_count'], 16, 50, 22, 250, 30] } });
  map.addLayer({ id: 'cluster-count', type: 'symbol', source: 'photos', filter: ['has', 'point_count'],
    layout: { 'text-field': ['get', 'point_count_abbreviated'], 'text-font': ['Noto Sans Bold'], 'text-size': 12 }, paint: { 'text-color': '#fff' } });
  map.addLayer({ id: 'photo-points', type: 'circle', source: 'photos', filter: ['!', ['has', 'point_count']],
    paint: { 'circle-color': ['match', ['get', 'tripId'], 'kyoto', '#e4572e', 'taipei', '#2a9d8f', '#4361ee'], 'circle-radius': 6, 'circle-stroke-width': 2, 'circle-stroke-color': '#fff' } });

  if (DEMO) for (const id of ['clusters', 'cluster-count', 'photo-points']) map.setLayoutProperty(id, 'visibility', 'none');
  map.addSource('trail-progress', { type: 'geojson', data: { type: 'Feature', geometry: { type: 'LineString', coordinates: [] } } });
  map.addLayer({ id: 'trail-progress', type: 'line', source: 'trail-progress',
    layout: { 'line-cap': 'round', 'line-join': 'round' }, paint: { 'line-color': '#111', 'line-width': 4, 'line-opacity': 0.85 } });
}

function bindPhotoEvents() {
  // A cluster opens its photos in the gallery and zooms toward it.
  map.on('click', 'clusters', async (e) => {
    const f = map.queryRenderedFeatures(e.point, { layers: ['clusters'] })[0];
    const src = map.getSource('photos');
    if (!f || !src) return;
    const id = f.properties.cluster_id;
    const n = f.properties.point_count;
    const leaves = await src.getClusterLeaves(id, Math.min(n, 5000), 0);
    if (src !== map.getSource('photos')) return;
    const list = leaves.map((l) => photoById.get(l.properties.id)).filter(Boolean).sort(photoOrder);
    gallery.show('Photos here', list, n > list.length ? `first ${list.length.toLocaleString()} of ${n.toLocaleString()}` : '');
    const zoom = await src.getClusterExpansionZoom(id);
    if (src === map.getSource('photos')) map.easeTo({ center: f.geometry.coordinates, zoom });
  });
  map.on('click', 'photo-points', (e) => {
    const p = photoById.get(e.features[0].properties.id);
    if (!p) return;
    selectPhoto(p.id, { fly: false });
    openInContext(p);
  });
  for (const id of ['clusters', 'photo-points']) {
    map.on('mouseenter', id, () => { map.getCanvas().style.cursor = 'pointer'; });
    map.on('mouseleave', id, () => { map.getCanvas().style.cursor = ''; });
  }
}

window.__spikeMap = map; // spike debugging handle
let layersReady = false;
map?.once('style.load', bindPhotoEvents);
map?.on('load', () => {
  const first = visiblePhotos()[0];
  if (first) selectPhoto(first.id, { fly: false });
});

map?.on('style.load', () => {
  if (!map.getSource('photos')) addLayers();
  layersReady = true;
  setProjection(projection);
  refreshSources();
});

// Controls
$('btn-globe').addEventListener('click', () => setProjection('globe'));
function setHeat(on) {
  heatOn = on;
  if (layersReady && map.getLayer('photo-heat')) map.setLayoutProperty('photo-heat', 'visibility', on ? 'visible' : 'none');
  $('btn-heat').classList.toggle('on', on);
}
$('btn-heat').addEventListener('click', () => setHeat(!heatOn));
setHeat(heatOn);
$('btn-flat').addEventListener('click', () => setProjection('flat'));
if (map) setupBasemap(maplibregl, style => {
  layersReady = false;
  map.setStyle(style, { diff: false });
});
const tripSelect = $('trip-select');
function fillTripOptions() {
  tripSelect.innerHTML = '<option value="all">All trips</option>';
  for (const t of TRIPS) { const o = document.createElement('option'); o.value = t.id; o.textContent = t.name; tripSelect.appendChild(o); }
  tripSelect.value = activeTrip;
}
fillTripOptions();
showDefaultGallery();
updateStats();
if (!sample) loadRealData(apiFetch).then((real) => {
  if (!real) {
    dataSource = 'No mapped photos';
    $('map-mode').hidden = false;
    updateStats();
    return;
  }
  dataSource = 'Live from the local API';
  photos = real.photos;
  visitMeta = real.visits;
  indexPhotos();
  activeTrip = 'all'; currentIdx = 0;
  fillTripOptions();
  showDefaultGallery();
  updateStats();
  if (layersReady || !map) {
    refreshSources();
    const first = visiblePhotos()[0];
    if (first) selectPhoto(first.id, { fly: false });
  }
}).catch((error) => {
  dataSource = error.message === 'Owner access required' ? error.message : 'Map unavailable';
  $('map-mode').hidden = false;
  updateStats();
});
tripSelect.addEventListener('change', (e) => {
  setPlaying(false);
  activeTrip = e.target.value; currentIdx = 0; refreshSources();
  const list = visiblePhotos();
  if (map && list.length) {
    const bounds = new maplibregl.LngLatBounds();
    for (const p of list) bounds.extend([p.lon, p.lat]);
    map.fitBounds(bounds, { padding: 60, maxZoom: 13 });
  }
  if (list.length) selectPhoto(list[0].id, { fly: false });
  showDefaultGallery();
});
$('btn-inview').addEventListener('click', showInView);
$('btn-stress').addEventListener('click', (e) => {
  photos = generatePhotos({ stress: 5000 });
  indexPhotos();
  showDefaultGallery();
  e.target.disabled = true; e.target.textContent = '+5,000 added';
  refreshSources();
});
$('scrub').addEventListener('input', (e) => {
  currentIdx = Math.round((Number(e.target.value) / 1000) * (playback.length - 1));
  if (playback[currentIdx]) selectPhoto(playback[currentIdx].id, { fly: false });
});
function setPlaying(on) {
  playing = on && playback.length > 1;
  $('btn-play').textContent = playing ? '⏸ Pause' : map ? '▶ Play trail' : '▶ Play photos';
  clearInterval(playTimer);
  if (playing) {
    if (currentIdx < 0 || currentIdx >= playback.length - 1) selectPhoto(playback[0].id, { fly: false });
    playTimer = setInterval(() => {
      if (currentIdx + 1 >= playback.length) { setPlaying(false); return; }
      selectPhoto(playback[currentIdx + 1].id, { fly: false });
    }, 450);
  }
}
$('btn-play').addEventListener('click', () => setPlaying(!playing));

if (!sample) createStatus();

function placeHtml(c) {
  const p = c.place;
  if (p.name) {
    const cls = p.status === 'confirmed' ? 'src ok' : 'src';
    return `${esc(p.name)}${p.status === 'confirmed' ? ' ✓' : '?'} <span class="${cls}">${esc(p.source)}</span>`;
  }
  if (c.text_names.length) return `<span class="unnamed">unconfirmed</span> <span class="src">photo text: ${c.text_names.slice(0, 2).map((t) => `“${esc(t)}”`).join(' · ')}</span>`;
  return '<span class="unnamed">unnamed place</span>';
}

function checkinLine(item) {
  const source = item.provenance !== 'user' ? 'Check-in' :
    item.superseded ? 'Earlier check-in version you confirmed' : 'Confirmed check-in';
  const distance = item.distance_m == null ? '' : `${Math.round(item.distance_m)} m away`;
  const timing = item.gap_s == null ? '' : item.gap_s ? `${Math.ceil(item.gap_s / 60)} min from stop` : 'during stop';
  return [source, item.name, distance, timing].filter(Boolean).map(esc).join(' · ');
}

function cardHtml(c) {
  const clues = Object.entries(c.visual_clues || {}).map(([key, value]) =>
    `${esc(key.replaceAll('_', ' '))} · ${esc(value)}`).join(' · ');
  const dishes = c.dishes.map((d) => `<span class="dish" title="${esc(d.basis)}">${esc(d.name)}<i>${esc(d.basis)}</i></span>`).join('');
  const thumbs = c.media.map((m, i) => `<button class="card-thumb" data-i="${i}" aria-label="Open evidence photo ${i + 1}"><img alt="" data-media="${m}"></button>`).join('');
  const rejected = c.place.rejected ? `<div class="muted">You said it wasn't ${esc(c.place.rejected)}.</div>` : '';
  let review = '';
  if (c.review) {
    const canConfirm = ['checkin', 'sign'].includes(c.review.kind) || c.review.kind === 'place' && c.review.place_id;
    review = `<form class="review" data-q="${c.review.question_id}">
      <strong>${esc(c.review.question)}</strong>
      ${canConfirm ? '<button type="button" data-answer="confirm">Yes</button><button type="button" data-answer="reject">No</button>' : ''}
      <button type="button" data-answer="skip">Skip</button>
      <label><input aria-label="Place name" maxlength="200" placeholder="${canConfirm ? 'Another place' : 'Place name'}" required />
      <button type="submit" data-answer="name">Save name</button></label>
      <span role="status"></span>
    </form>`;
  }
  return `<div class="ask-card" data-visit="${c.visit_id}">
    <div class="ask-head"><b>${esc(c.date || 'undated')}</b>${c.moment ? ` <span class="src">${esc(c.moment)}</span>` : ''} · ${placeHtml(c)}</div>
    ${c.checkin ? `<div class="muted">${checkinLine(c.checkin)}</div>` : ''}
    ${thumbs ? `<div class="thumbs">${thumbs}</div>` : ''}
    ${clues ? `<div class="muted visual-clues">Model clues · ${clues}</div>` : ''}
    ${dishes ? `<div class="dishes">${dishes}</div>` : ''}
    ${c.uncertain_reading ? '<div class="reading-warning">A photo reading here is uncertain. Check names and dishes against the images.</div>' : ''}
    ${rejected}${review}
  </div>`;
}

function renderCards(container, cards, stop) {
  container.innerHTML = cards.map(cardHtml).join('');
  container.querySelectorAll('img[data-media]').forEach((img) => setImg(img, Number(img.dataset.media), 'thumb'));
  container.querySelectorAll('.ask-card').forEach((el, k) => {
    const c = cards[k];
    const list = c.media.map((m) => evidencePhoto(m, c.visit_id, stop?.trip_id,
      stop?.evidence?.photos.find((p) => p.id === m)));
    el.querySelectorAll('.card-thumb').forEach((b) => b.addEventListener('click', () => gallery.open(list, Number(b.dataset.i))));
  });
  container.querySelectorAll('.review').forEach((form) => {
    form.addEventListener('submit', (event) => { event.preventDefault(); answerReview(form, 'name'); });
    form.querySelectorAll('[type=button]').forEach((b) => b.addEventListener('click', () => answerReview(form, b.dataset.answer)));
  });
  if (stop?.place_review?.candidates) {
    nearbyChoices(container, stop.place_review.candidates, esc, answerReview, stop.evidence?.other_checkins);
  }
}

function evidencePhoto(id, visitId, tripId, row) {
  if (row?.precision === 'day') return {
    ...(byMedia(id) || {}), id: `m${id}`, mediaId: id, title: `photo ${id}`, capturedAt: row.captured_local,
    category: row.category || 'unclassified', precision: 'day', offsetMin: null, visitId, tripId: 'unassigned',
  };
  return byMedia(id) || {
    id: `m${id}`, mediaId: id, title: `photo ${id}`, capturedAt: row?.captured_local,
    category: row?.category || 'unclassified', offsetMin: row?.offset_min, visitId,
    precision: row?.precision, tzSource: row?.tz_source, timeSource: row?.time_source,
    tripId: tripId ? `trip-${tripId}` : 'unassigned',
  };
}

function backToMap() {
  gallery.close();
  inbox.close();
  archive.close();
}

const inbox = createInbox({ renderCards, answerReview, esc, onOpen: () => { setPlaying(false); archive.close(); },
  onClose: () => map?.resize() });
const archive = createHistory({
  renderCards, esc,
  onTripName(row) {
    const changed = updateTripName(row);
    if (!changed) return;
    fillTripOptions();
    if (activeTrip === changed.id) gallery.rename(changed.previous, changed.name);
    for (const el of document.querySelectorAll('[data-trip-label]')) {
      if (el.dataset.tripLabel === changed.id) el.textContent = changed.name;
    }
  },
  onOpen: () => { setPlaying(false); inbox.close(); },
  onClose: () => map?.resize(),
  showPhoto(p, tripId) {
    gallery.open([evidencePhoto(p.media_id, p.visit_id, tripId, p)], 0);
  },
  showPhotos(stop, i) {
    const list = stop.evidence.photos.map((r) => evidencePhoto(r.id ?? r.media_id, r.visit_id ?? stop.visit_id, stop.trip_id, r));
    gallery.open(list, i);
  },
});

async function answerReview(box, answer, choice, message = box.querySelector(':scope > [role=status]')) {
  if (box.dataset.saving) return;
  const body = { answer };
  if (answer === 'select' || answer === 'link') body.choice = choice;
  if (body.answer === 'name') {
    body.name = box.querySelector('input').value.trim();
    if (!body.name) return;
  }
  box.dataset.saving = '1';
  const controls = box.closest('.ask-card').querySelectorAll('.review button, .directory-review :is(button, input, select)');
  controls.forEach((b) => { b.disabled = true; });
  message.textContent = 'Saving…';
  try {
    const r = await apiFetch(`/v1/review/${box.dataset.q}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const d = await r.json();
    if (!r.ok) throw new Error(d.error || r.status);
    const fromInbox = box.closest('#inbox');
    for (const form of document.querySelectorAll(`.review[data-q="${box.dataset.q}"]`)) {
      const tmp = document.createElement('div');
      renderCards(tmp, [d.visit]);
      form.closest('.ask-card').replaceWith(tmp.firstElementChild);
    }
    if (fromInbox) inbox.refresh();
    archive.refresh();
  } catch (e) {
    delete box.dataset.saving;
    controls.forEach((b) => { b.disabled = false; });
    message.textContent = `Could not save. ${e.message}`;
  }
}

let askRequest = 0;
async function runAsk() {
  const q = $('ask-q').value.trim();
  if (!q) return;
  const request = ++askRequest;
  const box = $('ask-answer');
  box.className = '';
  const agent = $('ask-agent').checked;
  box.textContent = agent ? 'The Ask model is planning lookups over your local index…' : 'Asking the local index…';
  try {
    const r = await apiFetch(`/v1/ask?q=${encodeURIComponent(q)}${agent ? '&agent=1' : ''}`);
    const d = await r.json();
    if (request !== askRequest) return;
    if (!r.ok) throw new Error(d.error || r.status);
    if (d.dishes) {
      box.innerHTML = `<div class="ask-summary">${esc(d.answer.split('\n')[0])}</div>`;
      if (!d.dishes.length) return;
      box.insertAdjacentHTML('beforeend', '<div class="muted">From your archive · Model readings can’t show who ate or liked a dish.</div>');
      for (const dish of d.dishes) {
        const row = document.createElement('button');
        row.type = 'button';
        row.className = 'ask-dish';
        row.innerHTML = `<img alt=""><span><b>${esc(dish.name)}</b>
          <small>${dish.dates} dates · View ${dish.photos} photos</small>
          <small>${esc(dish.first)} – ${esc(dish.latest)}</small></span>`;
        setImg(row.querySelector('img'), dish.media_id, 'thumb');
        row.onclick = () => archive.openDishes(d.dish_filters, dish.id);
        box.append(row);
      }
      const more = document.createElement('button');
      more.type = 'button';
      more.textContent = 'Open matching dish names';
      more.onclick = () => archive.openDishes(d.dish_filters);
      box.append(more);
      return;
    }
    if (d.trips) {
      const evidenceCounts = row => [['checkins', 'check-in'], ['nights', 'GPS night']]
        .filter(([key]) => row[key])
        .map(([key, word]) => ` · ${row[key]} ${word}${row[key] === 1 ? '' : 's'}`).join('');
      box.innerHTML = `<div class="ask-summary">${esc(d.answer.split('\n')[0])}</div>
        <div class="muted">Local trip history · Approximate areas${d.trips.some(t => t.checkins) ? ' · Check-ins grouped by time' : ''}</div>`;
      for (const trip of d.trips) {
        const row = document.createElement('article');
        row.className = 'ask-trip';
        row.innerHTML = `<b>#${trip.id} · ${esc(trip.name)}</b> <span class="src">${esc(trip.source)} title</span>
          <div>${esc(trip.first)} → ${esc(trip.last)} · ${trip.stops} stop${trip.stops === 1 ? '' : 's'}
            · ${trip.photos} photo${trip.photos === 1 ? '' : 's'}${evidenceCounts(trip)}</div>
          ${trip.days.map(day => `<div class="muted">${esc(day.day)} · ${esc(day.areas.join(' → ') || 'Area unknown')}
            · ${day.stops} stop${day.stops === 1 ? '' : 's'}${evidenceCounts(day)}</div>`).join('')}
          ${trip.days.length && trip.day_count > trip.days.length ? `<small>First ${trip.days.length} of ${trip.day_count} recorded days</small>` : ''}
          <button type="button">Open trip</button>`;
        row.querySelector('button').onclick = () => archive.openTrip(trip);
        box.append(row);
      }
      return;
    }
    if (d.flights) {
      box.innerHTML = `<div class="ask-summary">${esc(d.answer.split('\n')[0])}</div>
        <div class="muted">Local flight records</div>`;
      drawPlans(box, d.flights, esc);
      return;
    }
    if (d.scheduled) {
      box.innerHTML = `<div class="ask-summary">${esc(d.answer.split('\n')[0])}</div>
        <div class="muted">Local lodging plans · Checkout date excluded</div>`;
      for (const item of d.scheduled) {
        const row = drawStayPlan(box, item);
        const show = document.createElement('button');
        show.textContent = 'See plan';
        show.onclick = () => archive.openPlan(item.review);
        row.append(show);
      }
      return;
    }
    if (d.lodging) {
      box.innerHTML = `<div class="ask-summary">${esc(d.answer.split('\n')[0])}</div>
        <div class="muted">Local overnight history</div>`;
      for (const item of d.lodging) {
        const row = document.createElement('div');
        row.className = 'ask-night';
        row.innerHTML = `<b>${esc(item.night)}</b> · ${esc(item.summary)} <button>${item.events ? 'See plan' : 'See night'}</button>`;
        row.querySelector('button').onclick = () => item.events ? archive.openPlan(item) : archive.openNight(item.key);
        box.append(row);
      }
      return;
    }
    if (d.checkins) {
      const items = d.checkin_venues || d.checkins;
      box.innerHTML = `<div class="ask-summary">${esc(d.answer.split('\n')[0])}</div>
        <div class="muted">Local check-in history</div>
        ${items.map(item => `<div class="ask-checkin"><b>${esc(item.name || 'Unknown venue')}</b>
          ${item.earlier_names?.length ? `<div class="muted">${esc(earlierNames(item))}</div>` : ''}
          <div class="muted">${esc(d.checkin_venues ? venueSummary(item) : localTime(item))}</div></div>`).join('')}`;
      if (d.checkin_stops) {
        box.append(Object.assign(document.createElement('small'), {
          textContent: 'Recorded check-in times only. Visit duration is unknown.',
        }));
        for (const item of d.checkin_stops) {
          const row = document.createElement('div');
          row.className = 'ask-checkin';
          row.append(Object.assign(document.createElement('strong'), { textContent: item.name }));
          stopObservations(row, item);
          box.append(row);
        }
      }
      if (d.checkin_filters) {
        const more = document.createElement('button');
        more.textContent = d.checkin_stops ? 'Open check-in stops'
          : d.checkin_venues ? 'Open matching venues' : 'Open matching check-ins';
        more.onclick = () => archive.openCheckins(d.checkin_filters);
        box.append(more);
      }
      return;
    }
    // The agent writes a short cited answer; the parser's first line is a header.
    const a = d.agent;
    const text = a?.used ? d.answer.replace(/\s*\[[vp]\d+\]/g, '') : (d.results?.length ? (d.answer || '').split('\n')[0] : d.answer);
    const steps = (a?.trace || []).filter((s) => s.step === 'tool')
      .map((s) => `${esc(s.tool)}(${esc(Object.values(s.args || {}).join(', '))}) → ${s.error ? esc(s.error) : `${s.found ?? 0} found`}`);
    const traceHtml = a ? `<details class="agent-trace"><summary>${a.used
      ? `${esc(a.model || 'Ask model')} · ${steps.length} lookup${steps.length === 1 ? '' : 's'} · ${a.latency_s}s`
      : esc(a.error || 'agent not used')}</summary>${steps.map((x) => `<div>${x}</div>`).join('')}</details>` : '';
    box.innerHTML = `<div class="ask-summary ${d.status === 'unknown' ? 'unknown' : ''} ${a?.used ? 'agent' : ''}">${esc(text)}</div>${traceHtml}<div class="ask-cards"></div>`;
    renderCards(box.querySelector('.ask-cards'), d.results || []);
  } catch (e) {
    if (request !== askRequest) return;
    box.className = 'muted';
    box.textContent = e instanceof TypeError
      ? 'Local API offline — start it with: python3 -m crumbs.cli serve'
      : `Ask failed: ${e.message}`;
  } finally {
    // On phones the map precedes Ask and the playback bar covers the bottom.
    // Reveal the response only while the question is still in view.
    if (request === askRequest && box.offsetHeight && matchMedia('(max-width: 720px)').matches) {
      const form = $('ask-box');
      const { top, bottom } = form.getBoundingClientRect();
      const limit = Math.min(innerHeight, $('timeline').getBoundingClientRect().top);
      if (top >= 0 && top < limit && bottom > limit) form.scrollIntoView({ block: 'start' });
    }
  }
}
$('ask-btn').addEventListener('click', runAsk);
$('ask-q').addEventListener('keydown', (e) => { if (e.key === 'Enter') runAsk(); });

// Frame-rate diagnostics belong to the synthetic stress view.
if (sample && map && !DEMO) {
  let frames = 0, last = performance.now();
  function loop(now) {
    frames++;
    if (now - last >= 1000) { $('fps').textContent = `${frames} fps`; frames = 0; last = now; }
    requestAnimationFrame(loop);
  }
  requestAnimationFrame(loop);
}
