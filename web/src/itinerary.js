// Planned travel and the observations that may indicate an overnight stop.
// No proximity match is presented as a confirmed booking or a visit.
import { apiFetch, setImg } from './api.js';
import { planCheckins } from './plan-checkins.js';

const labels = {
  flight: 'Flight', lodging_in: 'Hotel check-in', lodging_out: 'Hotel checkout',
  car_pickup: 'Car pickup', car_dropoff: 'Car return', event: 'Calendar event',
  lodging: 'Lodging reservation', train: 'Train', ticket: 'Event ticket', restaurant: 'Table reservation',
};

const providers = { calendar: 'iCalendar', msgvault: 'Booking email', tripit: 'TripIt', flighty: 'Flighty' };

export function drawConnections(container, connections, push) {
  const panel = document.createElement('details');
  panel.className = 'trip-flights';
  panel.open = connections.length <= 3;
  const summary = document.createElement('summary');
  summary.textContent = `${connections.length} possible flight connection${connections.length === 1 ? '' : 's'}`;
  panel.append(summary);
  for (const f of connections) {
    const row = document.createElement('article');
    const route = document.createElement('b');
    route.textContent = [f.flight_number, `${f.origin} → ${f.destination}`, f.diverted && 'diverted'].filter(Boolean).join(' · ');
    const info = document.createElement('small');
    info.textContent = `${providers[f.provider] || f.provider} · ${f.basis} airport times · boarding unverified`;
    const pair = document.createElement('div');
    function link(label, airport, stamp, stop) {
      const btn = document.createElement('button');
      const minutes = Math.round(stop.gap_seconds / 60);
      btn.textContent = `${airport} · ${stamp}`;
      const title = document.createElement('b');
      title.textContent = label;
      const detail = document.createElement('small');
      const gap = minutes >= 60 ? `${Math.floor(minutes / 60)} h ${minutes % 60} min` : `${minutes} min`;
      detail.textContent = `Photo stop · ${gap} gap · ${stop.distance_km} km from ${airport}${stop.in_trip ? '' : ' · outside trip'}`;
      btn.prepend(title);
      btn.append(detail);
      btn.onclick = () => push('visit', stop.visit_id, `Photo stop · ${label}`);
      pair.append(btn);
    }
    link('Before departure', f.origin, f.departure, f.before);
    link('After arrival', f.destination, f.arrival, f.after);
    row.append(route, info, pair);
    panel.append(row);
  }
  container.append(panel);
}

function flightClock(item, dateOnly) {
  if (!item) return 'unknown';
  if (dateOnly) return `${item.airport} ${item.local.slice(0, 10)} (time uncertain)`;
  const basis = { gate_out: 'gate', gate_in: 'gate', takeoff: 'takeoff', landing: 'landing' };
  return `${item.airport} ${item.local.replace('T', ' ')} (${basis[item.basis]})`;
}

function drawFlight(row, item, esc) {
  const route = `${item.origin} → ${item.destination}`;
  row.innerHTML = `<b>Flight · ${esc(item.flight_number || '')} ${esc(route)}</b>
    ${item.diverted_to ? `<div>Diverted to ${esc(item.diverted_to)}</div>` : ''}`;
  for (const type of ['scheduled', 'actual']) {
    const clocks = item.times[type];
    if (!clocks) continue;
    const line = document.createElement('div');
    const label = type === 'actual' ? 'Actual' : 'Scheduled';
    const dep = flightClock(clocks.departure, clocks.date_only);
    const arr = flightClock(clocks.arrival, clocks.date_only);
    line.textContent = `${label} · ${dep} → ${arr}`;
    row.append(line);
  }
  if (!Object.keys(item.times).length) row.append(document.createTextNode(' · ' + item.starts_at));
  const info = document.createElement('small');
  const resolved = item.starts_utc && item.ends_utc;
  info.textContent = `Flighty · airport local times · ${resolved ? 'UTC estimated with ' + item.zone_source : 'UTC interval unknown'} · boarding unverified`;
  row.append(info);
}

export function drawPlans(container, entries, esc) {
  for (const item of entries) {
    const row = document.createElement('article');
    row.className = 'plan';
    const departure = item.date_basis ? `<small>${esc(item.date_basis)} · ${esc(item.departure_day)}</small>` : '';
    if (item.provider === 'flighty') {
      drawFlight(row, item, esc);
      if (departure) row.insertAdjacentHTML('afterbegin', departure);
      planCheckins(row, item);
      container.append(row);
      continue;
    }
    const label = item.kind === 'flight'
      ? `${item.flight_number} · ${item.origin} → ${item.destination}` : [item.train_number, item.name].filter(Boolean).join(' · ');
    const timing = { timed: 'with UTC offset', floating: 'time zone unknown', date: 'all day · end date excluded' };
    const provider = providers[item.provider] || item.provider;
    const note = item.provider === 'msgvault' ? ' · attendance unverified' : '';
    row.innerHTML = `${departure}<b>${esc(labels[item.kind] || item.kind)}${label ? ' · ' + esc(label) : ''}</b>
        <div>${esc(item.starts_at)}${item.ends_at ? ' → ' + esc(item.ends_at) : ''}</div>
        <small>Plan · ${esc(provider)} · ${esc(item.status)} · ${esc(timing[item.time_kind])}${note}</small>`;
    planCheckins(row, item);
    container.append(row);
  }
}

export function drawStayPlan(container, item) {
  const row = document.createElement('article');
  row.className = 'stay-plan';
  const line = (tag, text) => row.append(Object.assign(document.createElement(tag), { textContent: text }));
  line('b', item.name);
  line('div', `${item.arrival} → ${item.departure} · ${item.nights} planned night${item.nights === 1 ? '' : 's'}`);
  line('small', [providers[item.provider], item.near && `near ${item.near}`, 'Stay unverified'].filter(Boolean).join(' · '));
  if (item.overlaps) line('small', `Dates overlap ${item.overlaps} other plan${item.overlaps === 1 ? '' : 's'}.`);
  line('small', item.gps_dates.length ? `Related GPS nights · ${item.gps_dates.join(', ')}` : 'No related GPS nights');
  if (item.provider === 'tripit') {
    planCheckins(row, { provider: item.provider, id: item.events[0], kind: 'lodging_in', name: item.name }, item);
  }
  container.append(row);
  return row;
}

export function drawLodging(container, report, { esc, push, inTrip, showPhoto, onReview }) {
  function tripLink(el, r) {
    if (!inTrip && r.trip_id) {
      const btn = document.createElement('button');
      btn.textContent = r.trip || 'Trip';
      btn.onclick = () => push('trip', r.trip_id, r.trip || 'Trip');
      el.append(btn);
    }
  }
  if (report.scheduled?.length) {
    const plans = document.createElement('details');
    plans.className = 'stay-plans';
    plans.open = !report.nights.length;
    const summary = document.createElement('summary');
    summary.textContent = `Planned stays (${report.scheduled.length}) · ${report.planned_dates} distinct night${report.planned_dates === 1 ? '' : 's'}`;
    plans.append(summary);
    for (const item of report.scheduled) {
      const row = drawStayPlan(plans, item);
      for (const day of item.gps_dates) {
        const open = document.createElement('button');
        open.textContent = `See day · ${day}`;
        open.onclick = () => push('day', day, day);
        row.append(open);
      }
    }
    container.append(plans);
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
    row.dataset.night = n.review.key;
    row.innerHTML = `<div class="night-head"><b>Night of ${esc(n.night)}</b></div>
      <small>Location history · ${n.near ? 'near ' + esc(n.near) + ' · ' : ''}${esc(n.zone)} · ${n.points} points</small>
      <p>${esc(n.started_local)} → ${esc(n.ended_local)}</p>
      ${n.plans.map((p) => p.provider === 'msgvault'
        ? `<p><b>Booking email</b> · ${esc(p.name)}<small>${esc(p.arrival)} → ${esc(p.departure)} · Name matches a nearby check-in. Stay unverified.</small></p>`
        : `<p><b>Scheduled stay</b> · ${esc(p.name)} · ${p.distance_m} m away</p>`).join('')}
      ${n.checkins.map((r) => `<p><b>${esc(r.provider)} check-in</b> · ${esc(r.name)} · ${r.distance_m} m away
        <small>${esc(r.checked_utc)} UTC</small></p>`).join('')}
      ${n.nearby.length ? `<details><summary>Nearby lodging (${n.nearby_count})</summary>
        <small>Closest ${n.nearby.length} by distance. Map listings alone cannot identify the stay.</small>
        ${n.nearby.map((p) => `<p>${esc(p.name)} · ${Math.round(p.distance_m)} m · ${esc(p.source)}</p>`).join('')}</details>` : ''}`;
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
    reviewNight(row, n, onReview);
  }
}

function reviewNight(row, night, onReview) {
  const details = document.createElement('details');
  details.className = 'stay-review';
  details.innerHTML = `<summary></summary><form>
    <label>Where did you stay? <span>Optional name</span><input maxlength="250" autocomplete="off"></label>
    <div><button type="submit" class="stay-confirm">Confirm stay</button>
      <button type="button" class="stay-dismiss">Not a stay</button>
      <button type="button" class="stay-clear">Clear answer</button></div>
    <small role="status"></small></form>`;
  const summary = details.querySelector('summary');
  const form = details.querySelector('form');
  const input = form.querySelector('input');
  const clear = form.querySelector('.stay-clear');
  const message = form.querySelector('[role=status]');
  const list = document.createElement('datalist');
  list.id = `lodging-${night.review.key}`;
  for (const name of new Set([...night.plans, ...night.checkins, ...night.nearby].map(p => p.name).filter(Boolean))) {
    list.append(new Option(name, name));
  }
  input.setAttribute('list', list.id);
  form.append(list);

  function update() {
    const { decision, name } = night.review;
    const confirmed = decision === 'stay', dismissed = decision === 'dismiss';
    summary.textContent = confirmed ? `You confirmed · ${name || 'Stay, name unknown'}`
      : dismissed ? 'You marked this as not a stay' : 'Unconfirmed · Review this night';
    input.value = name || '';
    clear.hidden = !confirmed && !dismissed;
    details.classList.toggle('answered', !clear.hidden);
  }

  async function save(decision) {
    if (form.inert) return;
    form.inert = true;
    message.textContent = 'Saving…';
    const { key, revision } = night.review;
    try {
      const response = await apiFetch('/v1/lodging', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key, revision, decision, name: decision === 'stay' ? input.value.trim() : null }),
      });
      const result = await response.json();
      if (!response.ok) {
        message.textContent = result.error || 'Unable to save this answer.';
        return;
      }
      const wasConfirmed = night.review.decision === 'stay';
      night.review = result;
      update();
      message.textContent = '';
      details.open = false;
      summary.focus();
      onReview?.(night.segment_id, Number(result.decision === 'stay') - Number(wasConfirmed));
    } catch {
      message.textContent = 'Could not confirm the save. Reopen Stays to check the answer.';
    } finally {
      form.inert = false;
    }
  }

  form.onsubmit = (event) => { event.preventDefault(); save('stay'); };
  form.querySelector('.stay-dismiss').onclick = () => save('dismiss');
  clear.onclick = () => save('clear');
  update();
  row.append(details);
}
