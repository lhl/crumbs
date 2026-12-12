// The provider supplies a wall-clock offset for some observations. Never
// substitute the viewer's current time zone when an offset is absent.
export function localTime(item, seconds = false) {
  const m = item.offset_min;
  const stamp = item.time.slice(0, seconds ? 19 : 16);
  if (m == null) return `${stamp} UTC · local offset unknown`;
  const pad = (n) => String(n).padStart(2, '0');
  return `${stamp} · UTC${m < 0 ? '−' : '+'}${pad(Math.floor(Math.abs(m) / 60))}:${pad(Math.abs(m) % 60)}`;
}

export const reasons = {
  venues: 'Several nearby venues',
  stops: 'Several nearby photo stops',
  both: 'Several venues and photo stops',
  repeat: 'Another check-in represents this venue',
  competing: 'A second check-in here overlaps several stops',
  rejected: 'You rejected this link',
  confirmed: 'A different link is already confirmed',
  pending: 'Possible link pending a rebuild',
};

function text(parent, tag, value) {
  const element = document.createElement(tag);
  element.textContent = value;
  parent.append(element);
  return element;
}

function relation(item) {
  const distance = item.distance_m < 1 ? 'Under 1 m' : `${Math.round(item.distance_m).toLocaleString()} m`;
  const minutes = Math.ceil(item.gap_s / 60);
  const gap = item.gap_s % 60 ? `under ${minutes} min` : `${minutes} min`;
  const timing = item.phase === 'during' ? 'during this stop' : `${gap} ${item.phase} this stop`;
  return `${distance} away · ${timing}`;
}

export function possibleStops(parent, overlap, push) {
  const box = document.createElement('div');
  box.className = 'checkin-overlap';
  text(box, 'b', reasons[overlap.reason]);
  if (overlap.stops.length < overlap.total) text(box, 'small', `Showing ${overlap.stops.length} of ${overlap.total} stops`);
  for (const item of overlap.stops) {
    const row = text(box, 'div', '');
    const date = item.started_at?.slice(0, 10);
    const start = item.started_at?.slice(0, 16);
    const end = item.ended_at?.slice(0, 16);
    const last = end && end !== start ? `–${end.startsWith(date) ? end.slice(11) : end}` : '';
    const camera = start ? `${start}${last}` : 'Unknown camera time';
    text(row, 'strong', camera);
    text(row, 'small', `Camera time · ${item.photo_count} photo${item.photo_count === 1 ? '' : 's'}`);
    text(row, 'small', [relation(item), item.venues > 1 ? `${item.venues} venues` : '',
      item.rejected && overlap.reason !== 'rejected' ? reasons.rejected : '',
      item.reserved && overlap.reason !== 'confirmed' ? reasons.confirmed : ''].filter(Boolean).join(' · '));
    const go = text(row, 'button', 'Inspect photo stop');
    go.setAttribute('aria-label', `Inspect photo stop · ${camera}`);
    go.onclick = () => push('visit', item.visit_id, date ? `Photo evidence · ${date}` : 'Photo evidence');
  }
  parent.append(box);
}

export function nearbyCheckins(items, link) {
  const box = document.createElement('div');
  box.className = 'checkin-overlap';
  const canLink = link && items.some(item => item.choice);
  text(box, 'b', canLink ? 'Which check-in matches these photos?' : 'Other check-ins near this stop');
  text(box, 'p', canLink ?
    'Confirm one to link it to this stop and use its place name. If you’re unsure, leave it unlinked.' :
    'A nearby check-in can refer to a different place. These records have no link to this stop.');
  for (const item of items) {
    const row = text(box, 'div', '');
    text(row, 'strong', [item.name, item.category].filter(Boolean).join(' · '));
    text(row, 'small', localTime(item, true));
    text(row, 'small', relation(item));
    text(row, 'small', [reasons[item.reason], item.stops > 1 ? `${item.stops} possible stops` : ''].filter(Boolean).join(' · '));
    if (link && item.choice) {
      const button = text(row, 'button', 'Confirm this check-in');
      button.type = 'button';
      button.setAttribute('aria-label', `Confirm this check-in · ${item.name} · ${localTime(item, true)}`);
      const message = text(row, 'span', '');
      message.setAttribute('role', 'status');
      button.onclick = () => link(item.choice, message);
    }
  }
  return box;
}
