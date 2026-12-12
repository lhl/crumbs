// One fixed same-origin asset for every trip. No tile requests, coordinates
// in URLs or fallback to a third-party map service.
import { feature } from 'topojson-client';
import landUrl from 'world-atlas/land-50m.json?url';

let pending;
async function load() {
  const response = await fetch(landUrl, { mode: 'same-origin', credentials: 'omit' });
  if (!response.ok) throw Error('Coastline unavailable');
  const data = await response.json();
  const path = new Path2D();
  for (const item of feature(data, data.objects.land).features) {
    for (const polygon of item.geometry.coordinates) {
      for (const ring of polygon) {
        path.moveTo(...ring[0]);
        for (let i = 1; i < ring.length; i++) path.lineTo(...ring[i]);
        path.closePath();
      }
    }
  }
  return path;
}

export function coastline() {
  return pending ??= load().catch(e => { pending = null; throw e; });
}
