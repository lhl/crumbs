// Keep camera wall time separate from both the UTC estimate and the browser clock.
const methods = {
  'gps-time': 'GPS fix time',
  'gps-zone': 'GPS time zone',
  track: 'location track',
  propagated: 'a nearby photo with the same camera model',
  'propagated-other': 'a nearby photo',
  'checkin-bracket': 'check-ins before and after',
  'camera-default': 'the camera model’s usual offset',
};

export function utcOffset(minutes) {
  if (minutes == null) return '';
  const pad = n => String(n).padStart(2, '0');
  return `UTC${minutes < 0 ? '−' : '+'}${pad(Math.floor(Math.abs(minutes) / 60))}:${pad(Math.abs(minutes) % 60)}`;
}

export function clockEvidence(p, includeOffset = true) {
  if (p.precision !== 'second' || !p.captured_local) return '';
  const prefix = p.time_source === 'filename' ? 'Filename time · ' : '';
  if (p.offset_min == null) return prefix + 'UTC offset unknown';
  const zone = includeOffset ? utcOffset(p.offset_min) + ' · ' : '';
  if (p.tz_source === 'exif-offset') return prefix + zone + 'Recorded camera offset';
  if (p.tz_source === 'owner') return prefix + zone + 'Owner-set offset';
  const method = methods[p.tz_source];
  return prefix + zone + (method ? 'Offset estimated from ' + method : 'Estimated offset');
}
