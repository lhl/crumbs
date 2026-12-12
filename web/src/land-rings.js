// world-atlas uses spherical rings. Canvas and MapLibre need the pieces on
// either side of the date line to stay separate in longitude/latitude space.
function unwrap(ring, anchor) {
  let last = ring[0][0], min = last, max = last;
  const path = ring.map(([lon, lat]) => {
    last = lon + 360 * Math.round((last - lon) / 360);
    min = Math.min(min, last);
    max = Math.max(max, last);
    return [last, lat];
  });
  if (Math.abs(last - path[0][0]) > 180) {
    // Antarctica winds once around the pole. Close along the map edge.
    const pole = Math.sign(ring[0][1]) * 89.999;
    path.push([last, pole], [path[0][0], pole], path[0]);
  }
  const center = (min + max) / 2;
  const shift = 360 * Math.round(((anchor ?? 0) - center) / 360);
  return { center: center + shift, path: path.map(([x, y]) => [x + shift, y]) };
}

function clip(path, edge) {
  const result = [];
  function add(point) {
    const last = result.at(-1);
    if (!last || last[0] !== point[0] || last[1] !== point[1]) result.push(point);
  }
  const inside = x => edge > 0 ? x <= edge : x >= edge;
  for (let i = 1; i < path.length; i++) {
    const [x, y] = path[i - 1], [u, v] = path[i];
    if (inside(x)) add(path[i - 1]);
    if (inside(x) !== inside(u)) add([edge, y + (v - y) * (edge - x) / (u - x)]);
  }
  if (result.length < 3) return [];
  add(result[0]);
  return result;
}

export function landPieces(polygon) {
  const [outer, ...holes] = polygon;
  if (!outer.some(([x], i) => i && Math.abs(x - outer[i - 1][0]) > 180)) return [polygon];
  const { center, path } = unwrap(outer);
  const rings = [path, ...holes.filter(h => h.some(p => p[1] !== h[0][1])).map(h => unwrap(h, center).path)];
  const pieces = [];
  for (const shift of [-360, 0, 360]) {
    const split = rings.map(r => clip(clip(r.map(([x, y]) => [x + shift, y]), -180), 180));
    if (split[0].length) pieces.push(split.filter(r => r.length));
  }
  return pieces;
}
