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
export const LOCAL_STYLE = localStyle();

const STYLES = {
  'protomaps-local': LOCAL_STYLE,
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

export function setupBasemap(maplibregl) {
  const protocol = new Protocol();
  maplibregl.addProtocol('pmtiles', protocol.tile);
  const status = document.getElementById('tile-status');
  const online = document.getElementById('online-map');
  const select = document.getElementById('style-select');
  const warning = document.getElementById('map-warning');
  let active = local;
  select.value = local;

  // Check both real headers through the same range reader and cache as the map.
  const archives = Object.values(LOCAL_STYLE.sources).map(source => {
    const reader = new PMTiles(source.url.slice('pmtiles://'.length));
    protocol.add(reader);
    return reader.getHeader();
  });
  status.textContent = 'Checking local maps…';
  Promise.allSettled(archives).then(([globe, regions]) => {
    const missing = [globe.status === 'rejected' && 'globe', regions.status === 'rejected' && 'regional'].filter(Boolean);
    status.textContent = missing.length
      ? `Local ${missing.join(' and ')} tiles unavailable · check tools/fetch-tiles.sh and range support`
      : 'Local globe and regional tiles';
  });

  return function connect(apply) {
    function choose(key) {
      active = select.value = key;
      status.hidden = active !== local;
      online.hidden = active === local;
      online.querySelector('span').textContent = select.selectedOptions[0].textContent;
      apply(STYLES[key]);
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
  };
}
