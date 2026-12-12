// Longitude wraps at the largest unvisited interval. Keep missing legs
// in sequence so we never draw a connector across a gap in the evidence.
export function routeLayout(legs, width, height) {
  const points = legs.map(l => l.point).filter(Boolean);
  if (!points.length) return null;
  const xs = points.map(p => p[0]).sort((a, b) => a - b);
  const ys = points.map(p => p[1]);
  let west = xs[0], gap = 360 + west - xs.at(-1);
  for (let i = 1; i < xs.length; i++) {
    if (xs[i] - xs[i - 1] > gap) {
      gap = xs[i] - xs[i - 1];
      west = xs[i];
    }
  }
  const cx = west + (360 - gap) / 2;
  const south = Math.min(...ys), north = Math.max(...ys);
  const cy = (south + north) / 2;
  const aspect = Math.max(.2, Math.cos(cy * Math.PI / 180));
  const scale = Math.min((width - 72) / Math.max(1, (360 - gap) * aspect),
                         (height - 72) / Math.max(1.2, north - south));
  const sx = aspect * scale;
  const x0 = width / 2 - cx * sx, y0 = height / 2 + cy * scale;
  const pins = [], lines = [], drawn = new Set();
  let prev;
  for (const leg of legs) {
    if (!leg.point) {
      prev = null;
      continue;
    }
    const [lon, lat] = leg.point;
    const u = lon < west ? lon + 360 : lon;
    const x = x0 + u * sx, y = y0 - lat * scale;
    let pin = pins.find(p => Math.abs(x - p.x) < 42 && Math.abs(y - p.y) < 42);
    if (!pin) {
      pin = { x, y, u, id: pins.length, legs: [] };
      pins.push(pin);
    }
    pin.legs.push(leg);
    // Never draw the long way around the world if the trip crosses the map seam.
    if (prev && prev !== pin && Math.abs(pin.u - prev.u) < 180) {
      const key = [prev.id, pin.id].sort().join(',');
      if (!drawn.has(key)) lines.push([prev.x, prev.y, pin.x, pin.y]);
      drawn.add(key);
    }
    prev = pin;
  }
  return { pins, lines, sx, sy: scale, x0, y0 };
}
