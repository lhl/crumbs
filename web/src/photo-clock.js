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

export function parseOffset(value) {
  const text = value.trim().replace('−', '-');
  if (/^z$/i.test(text)) return 0;
  const match = /^([+-])(\d{1,2}):([0-5]\d)$/.exec(text);
  if (!match) return null;
  const minutes = (+match[2] * 60 + +match[3]) * (match[1] === '-' ? -1 : 1);
  return minutes < -720 || minutes > 840 ? null : (minutes || 0);
}

export function utcPreview(local, minutes) {
  if (!local || minutes == null) return '';
  const wall = local.replace(' ', 'T');
  const time = Date.parse(wall + 'Z');
  if (!Number.isFinite(time) || new Date(time).toISOString().slice(0, 19) !== wall) return '';
  const utc = new Date(time - minutes * 60000);
  if (utc.getUTCFullYear() < 1 || utc.getUTCFullYear() > 9999) return '';
  return utc.toISOString().slice(0, 19).replace('T', ' ') + ' UTC';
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
