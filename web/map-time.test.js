import assert from 'node:assert/strict';
import test from 'node:test';
import { parseMapData } from './src/data.js';
import { clockEvidence } from './src/photo-clock.js';

test('camera evidence distinguishes recorded, inferred and unknown offsets', () => {
  const photo = { precision: 'second', captured_local: '2024-03-01 10:10:00' };
  assert.equal(clockEvidence(photo), 'UTC offset unknown');
  assert.equal(clockEvidence({ ...photo, precision: 'day' }), '');
  assert.equal(clockEvidence({ ...photo, offset_min: 0, tz_source: 'exif-offset' }),
    'UTC+00:00 · Recorded camera offset');
  assert.equal(clockEvidence({ ...photo, time_source: 'filename', offset_min: -210, tz_source: 'checkin-bracket' }),
    'Filename time · UTC−03:30 · Offset estimated from check-ins before and after');
});

test('untimed points stay on the map without borrowing the browser time zone', () => {
  function point(id, local, utc = null, precision = 'second') {
    return { geometry: { coordinates: [id, id] }, properties: {
      media_id: id, captured_at: local, captured_utc: utc, precision,
    } };
  }
  const { photos } = parseMapData({ features: [
    point(1, null, null, null),
    point(2, '2024-02-29 00:00:00', null, 'day'),
    point(3, '2024-03-01 08:30:00'),
    point(4, '2024-03-01 06:00:00', '2024-02-29 22:00:00'),
    point(5, '2024-02-29 18:00:00', '2024-02-29 23:00:00'),
  ] }, 'test');
  assert.deepEqual(photos.map(p => p.mediaId), [4, 5, 2, 3, 1]);
  assert.equal(photos[0].time, Date.UTC(2024, 1, 29, 22));
  assert.equal(photos[2].capturedAt, '2024-02-29');
  assert.deepEqual(photos.slice(2).map(p => p.time), [null, null, null]);
});
