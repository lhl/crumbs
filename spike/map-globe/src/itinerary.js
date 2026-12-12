// Planned travel and the observations that may indicate an overnight stop.
// No proximity match is presented as a confirmed booking or a visit.
import { setImg } from './api.js';

const labels = {
  flight: 'Flight', lodging_in: 'Hotel check-in', lodging_out: 'Hotel checkout',
  car_pickup: 'Car pickup', car_dropoff: 'Car return', event: 'Calendar event',
};

export function drawPlans(container, entries, esc) {
  for (const item of entries) {
    const row = document.createElement('article');
    row.className = 'plan';
    const label = item.kind === 'flight'
      ? `${item.flight_number} · ${item.origin} → ${item.destination}` : (item.name || '');
    const timing = { timed: 'with UTC offset', floating: 'time zone unknown', date: 'all day · end date excluded' };
    row.innerHTML = `<b>${esc(labels[item.kind] || item.kind)}${label ? ' · ' + esc(label) : ''}</b>
        <div>${esc(item.starts_at)}${item.ends_at ? ' → ' + esc(item.ends_at) : ''}</div>
        <small>Plan · ${esc(item.provider)} · ${esc(item.status)} · ${esc(timing[item.time_kind])}</small>`;
    container.append(row);
  }
}

export function drawLodging(container, report, { esc, push, inTrip, showPhoto }) {
  function tripLink(el, r) {
    if (!inTrip && r.trip_id) {
      const btn = document.createElement('button');
      btn.textContent = r.trip || 'Trip';
      btn.onclick = () => push('trip', r.trip_id, r.trip || 'Trip');
      el.append(btn);
    }
  }
  const checks = report.other_checkins;
  if (checks.length) {
    const extra = document.createElement('details');
    extra.className = 'other-stays';
    extra.innerHTML = `<summary>Other lodging check-ins (${checks.length})</summary>
      <p>These check-ins fall during a trip. No overnight link was established.</p>`;
    for (const r of checks) {
      const item = document.createElement('div');
      item.innerHTML = `<b>${esc(r.name)}</b> · ${esc(r.provider)} · ${esc(r.checked_utc)} UTC `;
      tripLink(item, r);
      extra.append(item);
    }
    container.append(extra);
  }
  const nights = inTrip ? report.nights : [...report.nights].reverse();
  for (const n of nights) {
    const row = document.createElement('article');
    row.className = 'overnight';
    row.innerHTML = `<div class="night-head"><b>Night of ${esc(n.night)}</b></div>
      <small>Location history · ${esc(n.zone)} · ${n.points} points</small>
      <p>${esc(n.started_local)} → ${esc(n.ended_local)}</p>
      ${n.plans.map((p) => `<p><b>Scheduled stay</b> · ${esc(p.name)} · ${p.distance_m} m away</p>`).join('')}
      ${n.checkins.map((r) => `<p><b>${esc(r.provider)} check-in</b> · ${esc(r.name)} · ${r.distance_m} m away
        <small>${esc(r.checked_utc)} UTC</small></p>`).join('')}
      ${n.nearby.length ? `<details><summary>Nearby lodging (${n.nearby_count})</summary>
        <small>Closest ${n.nearby.length} by distance. Map listings alone cannot identify the stay.</small>
        ${n.nearby.map((p) => `<p>${esc(p.name)} · ${Math.round(p.distance_m)} m · ${esc(p.source)}</p>`).join('')}</details>` : ''}
      ${!n.plans.length && !n.checkins.length ? '<p>Place unknown</p>' : ''}`;
    tripLink(row.querySelector('.night-head'), n);
    container.append(row);
    for (const p of n.photos) {
      const btn = document.createElement('button');
      btn.className = 'stay-photo';
      btn.innerHTML = `<img alt=""><span>Possible lodging photo · ${p.distance_m} m<small>${esc(p.model)}</small></span>`;
      btn.onclick = () => showPhoto(p, n.trip_id);
      row.append(btn);
      setImg(btn.querySelector('img'), p.media_id, 'thumb');
    }
  }
}
