import { apiFetch } from './api.js';
import { localTime, possibleStops, reasons } from './checkin-evidence.js';

export { localTime };

const states = {
  linked: 'Shared venue ID', suggested: 'Possible match', ambiguous: 'Ambiguous match',
  conflict: 'Conflicting evidence', unlocated: 'Missing coordinates',
};

export function earlierNames(item) {
  return (item.earlier_names || []).map((p) =>
    `Earlier record · ${p.name}${p.different_id ? ' · venue ID differs' : ''}`).join(' / ');
}

export function venueSummary(item) {
  const n = (count, unit) => `${count.toLocaleString()} ${unit}${count === 1 ? '' : 's'}`;
  const span = item.dates === 1 ? item.first_day : `${item.first_day} to ${item.last_day}`;
  return [`${n(item.count, 'check-in')} on ${n(item.dates, 'date')}`, span,
    item.utc_fallbacks ? n(item.utc_fallbacks, 'UTC fallback') : '',
    item.linked ? `${item.linked.toLocaleString()} linked to photo stops` : 'No photo stop links'].filter(Boolean).join(' · ');
}

function stopSummary(list, counts, filter, start) {
  const n = (count, word) => `${count.toLocaleString()} ${word}${count === 1 ? '' : 's'}`;
  const box = document.createElement('section');
  box.className = 'checkin-summary';
  const lead = document.createElement('strong');
  lead.textContent = (filter.support ? 'Before filtering by support · ' : '')
    + `${n(counts.included, 'check-in')} included · ${n(counts.with_dwell, 'stop')} with GPS support`;
  const details = document.createElement('details');
  const title = document.createElement('summary');
  title.textContent = 'How stops are counted';
  details.append(title);
  const lines = [
    `${n(counts.matching_checkins, 'matching check-in')}. Set aside · ${counts.linked.toLocaleString()} linked to photo stops · ${counts.near_photo_stop.toLocaleString()} other possible photo matches · ${counts.incomplete_venue.toLocaleString()} with incomplete venue details.`,
    `A possible photo match falls within ${counts.photo_window_min} minutes and ${counts.radius_m} m of a photo stop. This includes disputed links.`,
    `${n(counts.repeated, 'group')} with multiple check-ins. Consecutive records need the same venue ID, date and known offset, within ${counts.max_span_min} minutes and ${counts.radius_m} m of the first check-in. A photo stop starting in between breaks the group.`,
    'Times show the recorded check-ins. Arrival and departure are unknown. A GPS dwell means the check-in fell inside a nearby dwell interval.',
  ];
  for (const text of lines) details.append(Object.assign(document.createElement('p'), { textContent: text }));
  const { view, support, ...matches } = filter;
  const select = document.createElement('select');
  select.setAttribute('aria-label', 'Stop support');
  select.add(new Option(`All possible stops (${counts.stops.toLocaleString()})`, ''));
  select.add(new Option(`GPS support (${counts.with_dwell.toLocaleString()})`, 'gps'));
  select.add(new Option(`Multiple check-ins (${counts.repeated.toLocaleString()})`, 'repeated'));
  select.value = support || '';
  select.onchange = () => start({ ...matches, view, ...(select.value ? { support: select.value } : {}) });
  const timeline = document.createElement('button');
  timeline.textContent = support ? 'Show check-ins without stop filters' : 'Show matching check-ins';
  timeline.onclick = () => start(matches);
  box.append(lead, details, select, timeline);
  if (counts.near_photo_stop && counts.overlap_reasons) {
    const summary = document.createElement('p');
    summary.textContent = Object.entries(counts.overlap_reasons).filter(([, n]) => n)
      .map(([reason, n]) => `${reasons[reason]} (${n.toLocaleString()})`).join(' · ');
    details.append(summary);
    const others = document.createElement('button');
    others.textContent = ['same-day', 'no-photos'].includes(matches.photos)
      ? 'Inspect overlaps across photo dates' : 'Inspect photo overlaps';
    others.onclick = () => start({ ...matches, photos: 'overlap' });
    details.append(others);
  }
  list.append(box);
}

export function stopObservations(box, item) {
  const rows = item.observations;
  const caption = document.createElement('small');
  caption.textContent = [item.category, `${rows.length.toLocaleString()} check-in${rows.length === 1 ? '' : 's'}`]
    .filter(Boolean).join(' · ');
  box.append(caption);
  for (const row of rows) {
    const line = document.createElement('div');
    line.className = 'checkin-instant';
    const stamp = localTime(row, true);
    const names = [row.name !== item.name && row.name, row.category !== item.category && row.category, earlierNames(row)];
    line.textContent = [stamp, ...names].filter(Boolean).join(' · ');
    if (row.dwells) {
      const evidence = document.createElement('small');
      evidence.className = 'origin';
      const d = row.nearest_dwell_m;
      evidence.textContent = `GPS dwell · ${row.dwells > 1 ? 'nearest ' : ''}center ${d < 1 ? 'under 1' : Math.round(d).toLocaleString()} m away`;
      line.append(evidence);
    }
    box.append(line);
  }
}

function directory(row, entries) {
  if (!entries?.length) return;
  for (const e of entries) {
    const line = document.createElement('small');
    const reason = e.basis === 'provider-id'
      ? e.state === 'conflict' ? 'shared ID, distant location' : e.names_agree === 0 ? 'name differs' : ''
      : e.state === 'conflict' ? 'different ID' : e.basis === 'compact' ? 'similar spelling' : 'same name';
    line.textContent = [states[e.state], e.name, e.source, reason,
      e.distance_m == null ? '' : `${e.distance_m.toLocaleString()} m`].filter(Boolean).join(' · ');
    if (e.state === 'linked') line.className = 'origin';
    row.append(line);
  }
  if (entries[0].total > entries.length) {
    const note = document.createElement('small');
    note.textContent = `${entries[0].total - entries.length} more directory entries`;
    row.append(note);
  }
}

export function checkinBrowser({ tools, content, panel, status, read, push, esc, openTrip }) {
  let filter = {}, offset = 0, ranking = null;
  let expanded = false;

  function preferences(item, row, list, inactive) {
    const choice = item.preference;
    if (!choice) return;
    const actions = document.createElement('div');
    actions.className = 'venue-actions';
    const label = item.name || 'Unknown venue';
    actions.setAttribute('role', 'group');
    actions.setAttribute('aria-label', `Your choices for ${label}`);
    row.firstElementChild.append(actions);

    async function change(field, button) {
      const next = field === 'clear'
        ? { key: choice.key, saved: false, liked: false }
        : { ...choice, [field]: !choice[field] };
      for (const control of list.querySelectorAll('[data-choice]')) control.disabled = true;
      button.textContent = 'Updating…';
      let error;
      try {
        const response = await apiFetch(`/v1/checkins/${item.id}/preference`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(next),
          signal: AbortSignal.timeout(15000),
        });
        const result = await response.json();
        if (!response.ok) error = result.error || 'Could not update this venue.';
      } catch {
        error = 'Could not verify the result. Refresh before trying again.';
      }
      if (!list.isConnected || panel.hidden) return;
      const top = panel.scrollTop;
      if (error) {
        const note = document.createElement('span');
        note.setAttribute('role', 'alert');
        note.textContent = error;
        const refresh = document.createElement('button');
        refresh.textContent = 'Refresh check-ins';
        refresh.onclick = () => load({ top });
        actions.replaceChildren(note, refresh);
        refresh.focus();
        return;
      }
      const draft = Array.from(tools.querySelectorAll('input'), el => el.value);
      load({ top, focus: button.dataset.choice, draft });
    }

    function action(field, text) {
      const button = document.createElement('button');
      button.textContent = text;
      button.dataset.choice = `${item.id}-${field}`;
      if (field !== 'clear') button.setAttribute('aria-pressed', String(choice[field]));
      button.onclick = () => change(field, button);
      actions.append(button);
    }
    if (inactive) {
      actions.append([choice.saved && 'Saved', choice.liked && 'Liked'].filter(Boolean).join(' · '));
      action('clear', 'Clear choices');
    } else {
      action('saved', choice.saved ? 'Saved' : 'Save venue');
      action('liked', choice.liked ? 'Liked' : 'Like');
    }
  }

  async function load(restore) {
    content.replaceChildren();
    const page = await read({ ...filter, offset }, '/v1/checkins');
    if (!page) return;
    if (offset && !page.items.length && page.previous != null) {
      offset = page.previous;
      return load();
    }
    const inactive = filter.preference === 'inactive';
    tools.innerHTML = `<form class="checkin-search">
      <input type="search" aria-label="Search check-ins" placeholder="Place, category or date" maxlength="200">
      <button>Search</button>
      <select aria-label="Check-in view"><option value="">Newest check-ins</option>
        <option value="stops">Check-in stops</option>
        <option value="venues">Venues · most check-ins</option>
        <option value="returns">Venues · multiple dates</option>
      </select>
      <select aria-label="Venue preference"><option value="">All preferences</option>
        <option value="saved">Saved venues</option>
        <option value="liked">Liked venues</option>
      </select>
      <button type="button" class="clear-filters">All check-ins</button>
      <button type="button" aria-controls="checkin-options" aria-expanded="${expanded}">More filters</button>
      <div id="checkin-options">
        <input type="search" aria-label="Check-in area" placeholder="City, region or country" maxlength="120">
        <select aria-label="Check-in year"><option value="">All years</option>
          ${page.years.map((y) => `<option>${esc(y)}</option>`).join('')}
        </select>
        <select aria-label="Check-in month"><option value="">All months</option>
          ${Array.from({ length: 12 }, (_, i) => `<option value="${String(i + 1).padStart(2, '0')}">${new Date(2020, i, 1).toLocaleString('en', { month: 'short' })}</option>`).join('')}
        </select>
        <select aria-label="Directory evidence"><option value="">All directory evidence</option>
          ${Object.entries(states).map(([state, label]) => `<option value="${state}">${label}</option>`).join('')}
        </select>
        <select aria-label="Check-in photos"><option value="">All photo evidence</option>
          <option value="linked">Linked to a photo stop</option>
          <option value="unlinked">No photo stop link</option>
          <option value="overlap">Near a stop, no link</option>
          <option value="same-day">Photos on date, no link</option>
          <option value="no-photos">No photos on date</option>
        </select>
      </div>
    </form>`;
    const form = tools.querySelector('form');
    if (page.trip) {
      const trip = document.createElement('div');
      trip.className = 'checkin-trip';
      trip.innerHTML = `<b>During ${esc(page.trip.name)}</b> <button type="button">Back to trip</button>
        <div>Between the first and last recorded stops. A time match can include unrelated venues.</div>`;
      trip.querySelector('button').onclick = () => openTrip(page.trip);
      tools.prepend(trip);
    }
    const [input, area] = form.querySelectorAll('input');
    const [view, preference, year, month, evidence, photos] = form.querySelectorAll('select');
    input.value = restore?.draft?.[0] ?? filter.q ?? '';
    area.value = restore?.draft?.[1] ?? filter.area ?? '';
    year.value = filter.year || '';
    month.value = filter.month || '';
    evidence.value = filter.directory || '';
    photos.value = filter.photos || '';
    view.value = filter.view || '';
    preference.value = filter.preference || '';
    const more = form.querySelector('[aria-controls=checkin-options]');
    function displayFilters() {
      const active = [filter.area, ...[month, year, evidence, photos].map(el =>
        el.value && el.selectedOptions[0].textContent)].filter(Boolean);
      more.setAttribute('aria-expanded', String(expanded));
      more.textContent = expanded ? 'Fewer filters' : ['More filters', ...active].join(' · ');
    }
    more.onclick = () => { expanded = !expanded; displayFilters(); };
    displayFilters();
    form.querySelector('.clear-filters').hidden = !Object.keys(filter).length;
    form.querySelector('.clear-filters').onclick = () => start();
    if (inactive) {
      form.replaceChildren(form.querySelector('.clear-filters'));
    } else if (page.inactive) {
      const review = document.createElement('button');
      review.type = 'button';
      review.textContent = `Inactive choices (${page.inactive.toLocaleString()})`;
      review.onclick = () => start({ preference: 'inactive' });
      form.append(review);
    }
    if (ranking) {
      const back = document.createElement('button');
      back.type = 'button';
      back.textContent = 'Back to venues';
      back.onclick = () => {
        const previous = ranking;
        ({ filter, offset } = previous);
        ranking = null;
        load(previous);
      };
      form.append(back);
    }
    function apply() {
      const next = filter.venue_at ? { venue_at: filter.venue_at } : {};
      if (filter.trip) next.trip = filter.trip;
      if (input.value.trim()) next.q = input.value.trim();
      if (area.value.trim()) next.area = area.value.trim();
      if (year.value) next.year = year.value;
      if (month.value) next.month = month.value;
      if (evidence.value) next.directory = evidence.value;
      if (photos.value) next.photos = photos.value;
      if (view.value) next.view = view.value;
      if (view.value === 'stops' && filter.support) next.support = filter.support;
      if (preference.value) next.preference = preference.value;
      return start(next, !view.value && next.venue_at ? ranking : null);
    }
    form.onsubmit = (e) => { e.preventDefault(); apply(); };
    year.onchange = apply;
    month.onchange = apply;
    evidence.onchange = apply;
    photos.onchange = () => {
      if (view.value === 'stops' && photos.value === 'overlap') view.value = '';
      apply();
    };
    view.onchange = () => {
      if (view.value === 'stops' && photos.value === 'overlap') photos.value = '';
      apply();
    };
    preference.onchange = apply;
    input.onsearch = () => { if (!input.value && filter.q) apply(); };
    area.onsearch = () => { if (!area.value && filter.area) apply(); };
    const full = page.sync?.last_full;
    const sync = page.sync ? ` · Last synced ${page.sync.completed_at.slice(0, 16)} UTC` : '';
    const gap = full?.reported_but_unavailable
      ? ` · Last full sync returned ${full.readable.toLocaleString()} of ${full.reported.toLocaleString()} reported` : '';
    const where = (filter.venue_at ? ' at this venue' : '') + (filter.area ? ' · approximate area' : '');
    const stops = page.view === 'stops';
    const groups = stops ? ` possible stop${page.total === 1 ? '' : 's'} without a photo match`
      : page.view ? ` venues · ${page.matching_checkins.toLocaleString()} matching check-ins`
      + (page.without_venue_id ? ` · ${page.without_venue_id.toLocaleString()} omitted without venue ID` : '') : '';
    status.textContent = inactive
      ? page.total ? 'These choices have no current check-ins at the original venue. Clear them here or keep them for future matches.'
        : 'No inactive choices.'
      : page.total
      ? `Foursquare · ${offset + 1}–${offset + page.items.length} of ${page.total.toLocaleString()}${groups}${where}${sync}${gap}`
      : stops ? 'No check-in stops without a photo match for these filters.'
      : filter.preference ? `No matching ${filter.preference === 'saved' ? 'saved' : 'liked'} venues.`
      : page.view === 'returns' ? 'No matching venues on multiple dates.'
      : page.view ? 'No matching check-ins with a venue ID.'
      : Object.keys(filter).length ? 'No check-ins matched these filters.'
        : 'No check-ins yet. Use crumbs sync-foursquare or crumbs import-foursquare.';
    const list = document.createElement('div');
    list.className = 'checkin-list';
    content.append(list);
    if (stops) stopSummary(list, page.stop_counts, filter, start);
    if (!page.view && filter.photos === 'overlap' && page.total) {
      const note = document.createElement('p');
      note.className = 'checkin-summary';
      note.textContent = 'These check-ins overlap a photo stop in time and distance. The links are unconfirmed. Filters may hide competing venues.';
      list.append(note);
    }
    for (const item of page.items) {
      const row = document.createElement('div');
      row.className = 'checkin-row';
      if (inactive) {
        row.innerHTML = `<div><strong>${esc(item.name || 'Unknown venue')}</strong>
          <small>${esc(item.category || 'Previous venue')}</small></div>`;
        preferences(item, row, list, true);
        list.append(row);
        continue;
      }
      if (page.view && !stops) {
        row.innerHTML = `<div><strong>${esc(item.name || 'Unknown venue')}</strong>
          <small>${esc([item.category, venueSummary(item)].filter(Boolean).join(' · '))}</small></div>
          <button>See check-ins</button>`;
        row.querySelector('button').onclick = () => {
          const { view, ...matches } = filter;
          start({ ...matches, venue_at: item.id }, { filter, offset, top: panel.scrollTop });
        };
        preferences(item, row, list, false);
        list.append(row);
        continue;
      }
      row.innerHTML = `<div><strong>${esc(item.name || 'Unknown venue')}</strong></div>`;
      if (stops) stopObservations(row.firstElementChild, item);
      else {
        for (const text of [[item.category, localTime(item)].filter(Boolean).join(' · '), earlierNames(item)]) {
          if (text) row.firstElementChild.append(Object.assign(document.createElement('small'), { textContent: text }));
        }
      }
      directory(row.firstElementChild, item.directory);
      if (item.overlap) possibleStops(row.firstElementChild, item.overlap, push);
      preferences(item, row, list, false);
      if (item.at_venue > 1 && !filter.venue_at) {
        const repeats = document.createElement('button');
        repeats.textContent = `${item.at_venue.toLocaleString()} here`;
        if (filter.trip) repeats.textContent += ' · all dates';
        repeats.onclick = () => start({ venue_at: item.id });
        row.append(repeats);
      }
      if (item.visit_id != null) {
        const link = document.createElement('button');
        const confirmed = item.link_source === 'user';
        link.textContent = confirmed ? 'Confirmed photo stop' : 'Related photo stop';
        link.title = confirmed ? 'You confirmed this link.' : 'Matched by time and distance. Check the visit evidence.';
        link.onclick = () => push('visit', item.visit_id, `Photo evidence · ${item.time.slice(0, 10)}`);
        row.append(link);
      }
      const day = item.time.slice(0, 10);
      const open = document.createElement('button');
      open.textContent = 'See day';
      open.title = `Show records on ${day}${item.offset_min == null ? ' (UTC)' : ''}`;
      open.onclick = () => push('day', day, day);
      row.append(open);
      list.append(row);
    }
    const labels = (page.view && !stops) || inactive ? ['Previous venues', 'More venues'] : ['Newer', 'Older'];
    for (const [label, position] of [[labels[0], page.previous], [labels[1], page.next]]) {
      if (position == null) continue;
      const button = document.createElement('button');
      button.textContent = label;
      button.onclick = () => { offset = position; load(); };
      list.append(button);
    }
    panel.scrollTop = restore?.top || 0;
    if (restore?.focus) {
      const target = list.querySelector(`[data-choice="${restore.focus}"]`);
      (target || form.querySelector('button')).focus({ preventScroll: true });
    }
  }

  function start(params = {}, previous = null) {
    ranking = previous;
    filter = params;
    offset = 0;
    return load();
  }

  return (restore) => restore && !restore.filters ? load(restore) : start(restore?.filters);
}
