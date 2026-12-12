import { PMTiles, Protocol } from 'pmtiles';
import { layers as protomapsLayers, namedFlavor } from '@protomaps/basemaps';

const ATTRIBUTION = '© OpenStreetMap contributors';
function localStyle() {
  // Two local archives: a z0-5 whole-planet globe backdrop, and z0-15 regional detail.
  // Zoom-gated layer sets hand off around z6-7 (the regional low zooms also exist, so
  // there is deliberate overlap rather than a coverage gap). Same glyphs/sprites for both.
  const low = protomapsLayers('protomaps-globe', namedFlavor('light'), { lang: 'en' })
    .map((l) => ({ ...l, id: `${l.id}-globe`, maxzoom: Math.min(l.maxzoom ?? 24, 7) }));
  const detail = protomapsLayers('protomaps', namedFlavor('light'), { lang: 'en' })
    .map((l) => ({ ...l, minzoom: Math.max(l.minzoom ?? 0, 6) }));
  return {
    version: 8,
    glyphs: `${location.origin}/fonts/{fontstack}/{range}.pbf`,
    sprite: `${location.origin}/sprites/v4/light`,
    sources: {
      'protomaps-globe': { type: 'vector', url: `pmtiles://${location.origin}/tiles/protomaps-globe.pmtiles`, attribution: ATTRIBUTION },
      protomaps: { type: 'vector', url: `pmtiles://${location.origin}/tiles/protomaps-demo.pmtiles`, attribution: ATTRIBUTION },
    },
    layers: [...low, ...detail],
  };
}
// Streaming variant: no download at all — the pmtiles protocol issues HTTP range requests
// straight against the remote planet archive, so only viewed tiles are ever transferred.
// The archive host sees which tiles you view.
const STREAM_STYLE = {
  version: 8,
  glyphs: 'https://protomaps.github.io/basemaps-assets/fonts/{fontstack}/{range}.pbf',
  sprite: 'https://protomaps.github.io/basemaps-assets/sprites/v4/light',
  sources: {
    protomaps: { type: 'vector', url: 'pmtiles://https://data.source.coop/protomaps/openstreetmap/v4.pmtiles', attribution: ATTRIBUTION },
  },
  layers: protomapsLayers('protomaps', namedFlavor('light'), { lang: 'en' }),
};
const STYLES = {
  'protomaps-stream': STREAM_STYLE,
  'openfreemap-liberty': 'https://tiles.openfreemap.org/styles/liberty',
  'openfreemap-positron': 'https://tiles.openfreemap.org/styles/positron',
  'carto-voyager': 'https://basemaps.cartocdn.com/gl/voyager-gl-style/style.json',
  // Low-volume demonstration only.
  'osm-raster': {
    version: 8,
    sources: {
      osm: {
        type: 'raster',
        tiles: ['https://tile.openstreetmap.org/{z}/{x}/{y}.png'],
        tileSize: 256,
        attribution: '© OpenStreetMap contributors',
      },
    },
    layers: [{ id: 'osm', type: 'raster', source: 'osm' }],
  },
};

const local = 'protomaps-local';

async function localTiles(protocol, status, select) {
  const style = localStyle();
  const archives = Object.entries(style.sources).map(async ([id, source]) => {
    const reader = new PMTiles(source.url.slice('pmtiles://'.length));
    protocol.add(reader);
    try {
      await reader.getHeader();
      return null;
    } catch {
      delete style.sources[id];
      return id === 'protomaps-globe' ? 'globe' : 'regional';
    }
  });
  status.textContent = 'Checking local maps…';
  const missing = (await Promise.all(archives)).filter(Boolean);
  if (!missing.length) {
    status.textContent = 'Local globe and regional tiles';
    return style;
  }
  const partial = missing.length === 1;
  const localOption = select.querySelector(`[value="${local}"]`);
  // Skip missing sources and their opaque background. A small geographic
  // outline keeps photos in context without asking a remote tile provider.
  style.layers = style.layers.filter(layer => layer.source && style.sources[layer.source]);
  if (!partial) {
    delete style.sprite;
    delete style.glyphs;
  }
  const notice = `Local ${missing.join(' and ')} tiles unavailable`;
  try {
    const { land } = await import('./shore.js');
    const data = await land();
    style.sources.land = { type: 'geojson', data, attribution: 'Natural Earth · world-atlas' };
    style.layers.unshift(
      { id: 'ocean', type: 'background', paint: { 'background-color': '#c6e3ed' } },
      { id: 'continents', type: 'fill', source: 'land', paint: { 'fill-color': '#e7eee1' } },
      { id: 'coast', type: 'line', source: 'land', paint: { 'line-color': '#8bb6b0', 'line-width': 0.7 } },
    );
    localOption.textContent = partial ? 'Local · Coastlines and available tiles' : 'Local · Coastlines only';
    status.textContent = `${notice} · using approximate coastlines`;
  } catch {
    localOption.textContent = partial ? 'Local · Partial map' : 'Local · Photos only';
    status.textContent = `${notice} · coastline unavailable`;
  }
  return style;
}

export function setupBasemap(maplibregl, apply) {
  const protocol = new Protocol();
  maplibregl.addProtocol('pmtiles', protocol.tile);
  const status = document.getElementById('tile-status');
  const online = document.getElementById('online-map');
  const select = document.getElementById('style-select');
  const warning = document.getElementById('map-warning');
  let active = local;
  select.value = local;

  let tiles;
  localTiles(protocol, status, select).then(style => {
    tiles = style;
    if (active === local) apply(tiles);
  });
  function choose(key) {
    active = select.value = key;
    status.hidden = active !== local;
    online.hidden = active === local;
    online.querySelector('span').textContent = select.selectedOptions[0].textContent;
    // Remove a remote style immediately even if local assets are still loading.
    apply(key === local ? tiles ?? { version: 8, sources: {}, layers: [] } : STYLES[key]);
  }
  online.querySelector('button').onclick = () => choose(local);
  select.onchange = () => {
    const next = select.value;
    if (next === active) return;
    if (next === local) return choose(local);
    warning.querySelector('strong').textContent = select.selectedOptions[0].textContent;
    select.value = active;
    warning.returnValue = '';
    warning.onclose = () => {
      if (warning.returnValue === 'connect') choose(next);
    };
    warning.showModal();
  };
}
