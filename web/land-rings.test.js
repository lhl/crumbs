import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { feature } from 'topojson-client';
import { landPieces } from './src/land-rings.js';

function area(ring) {
  return Math.abs(ring.slice(1).reduce((sum, [x, y], i) =>
    sum + ring[i][0] * y - ring[i][1] * x, 0)) / 2;
}

test('a small island spanning the date line stays small on both edges', () => {
  const pieces = landPieces([[[179, 1], [-178, 1], [-178, 3], [179, 3], [179, 1]]]);
  assert.equal(pieces.length, 2);
  assert.deepEqual(pieces.map(([ring]) => area(ring)).sort(), [2, 4]);
  assert.ok(pieces.every(([ring]) => ring.every(([x]) => Math.abs(x) >= 178)));
});

test('the bundled coastline keeps its inland holes and closes only at the pole', () => {
  const file = createRequire(import.meta.url).resolve('world-atlas/land-50m.json');
  const data = JSON.parse(readFileSync(file, 'utf8'));
  const land = feature(data, data.objects.land);
  let polarEdges = 0, holes = 0;
  for (const { geometry } of land.features) {
    assert.equal(geometry.type, 'MultiPolygon');
    for (const polygon of geometry.coordinates) {
      const parts = landPieces(polygon);
      assert.ok(parts.length);
      for (const part of parts) {
        holes += part.length - 1;
        for (const ring of part) {
          assert.ok(ring.length >= 4);
          assert.deepEqual(ring[0], ring.at(-1));
          for (let i = 1; i < ring.length; i++) {
            const [x, y] = ring[i];
            assert.ok(Math.abs(x) <= 180 && Math.abs(y) <= 90);
            if (Math.abs(x - ring[i - 1][0]) > 180) {
              assert.ok(y < -89 && ring[i - 1][1] === y);
              polarEdges++;
            }
          }
        }
      }
    }
  }
  assert.equal(polarEdges, 1);
  assert.ok(holes > 0);
});
