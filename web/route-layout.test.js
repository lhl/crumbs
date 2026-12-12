import assert from 'node:assert/strict';
import test from 'node:test';
import { routeLayout } from './src/route-layout.js';

const layout = (...points) => routeLayout(points.map((point, id) => ({ point, id })), 340, 180);

test('the date line takes the short route with north up', () => {
  const { pins: [a, b], lines, sx } = layout([179, 60], [-179, 61]);
  assert.ok(a.x < b.x && b.y < a.y);
  assert.ok(Math.abs((b.x - a.x) / sx - 2) < 1e-8);
  assert.equal(lines.length, 1);
});

test('no route across missing observations or the projection seam', () => {
  assert.equal(layout(null, null), null);
  assert.equal(layout([10, 40], null, [14, 45]).lines.length, 0);
  const world = layout([-170, 20], [0, 20], [90, 20], [179, 20]);
  assert.equal(world.lines.length, 2);
});

test('a cluster keeps all member legs and draws a repeated connection once', () => {
  const { pins, lines } = layout([12, 60], [40, 59], [12, 60], [12.1, 60]);
  assert.deepEqual(pins.map(p => p.legs.map(l => l.id)), [[0, 2, 3], [1]]);
  assert.equal(lines.length, 1);
  assert.equal(layout([-180, 90], [180, 90]).pins.length, 1);
});

test('markers stay accessible even for a dense and far-ranging trip', () => {
  const legs = Array.from({ length: 300 }, (_, i) => ({
    point: [(i * 103) % 360 - 180, (i * 7) % 180 - 90], id: i,
  }));
  const { pins } = routeLayout(legs, 300, 190);
  assert.equal(pins.flatMap(p => p.legs).length, legs.length);
  for (const p of pins) {
    assert.ok(p.x >= 30 && p.x <= 270 && p.y >= 30 && p.y <= 160);
    for (const q of pins) {
      if (p !== q) assert.ok(Math.abs(p.x - q.x) >= 42 || Math.abs(p.y - q.y) >= 42);
    }
  }
});
