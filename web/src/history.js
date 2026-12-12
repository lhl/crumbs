// Owner-only drill-down. The map contains only geotagged photos, so the
// visit inspector also builds viewer objects from the evidence response.
import { checkinBrowser } from './checkins.js';
import { nearbyCheckins } from './checkin-evidence.js';
import { apiFetch, setImg } from './api.js';
import { drawConnections, drawLodging, drawPlans } from './itinerary.js';
import { dayCell, drawEvents, legend } from './events.js';
import { photoBrowser, descriptionMarkup } from './photo-search.js';
import { tripNameEditor, unmatchedNames } from './trip-names.js';
import { homeReview } from './home-review.js';
import { readingWarning, stopReview } from './review.js';
import { documentBrowser } from './documents.js';
import { boundaryReview } from './boundaries.js';
import { videoBrowser } from './videos.js';
import { tripMap } from './trip-map.js';
import { tripDates, dateNav } from './trip-days.js';
import { clockEvidence, utcOffset } from './photo-clock.js';

const get = (id) => document.getElementById(id);
const count = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`;
const dateRange = (a, b) => a === b ? a : `${a} – ${b}`;
const time = (stamp) => stamp?.slice(11, 16) || '';

function modelSource(label, model, checkpoint, method, run) {
  if (!model) return '';
  return [label, model, checkpoint, method, run ? `run #${run}` : null].filter(Boolean).join(' · ');
}

function classificationSource(photo) {
  const label = photo.classification_stage === 'classify-photos' ? 'Classification by request' : 'Classification';
  return modelSource(label, photo.classifier, photo.triage, photo.classification_method, photo.classification_run);
}

function extractionSource(photo) {
  const label = photo.extraction_stage === 'read-photos' ? 'Extraction by request' :
    photo.extraction_stage === 'reread-extractions' ? 'Replacement for an invalid reading' : 'Extraction';
  return modelSource(label, photo.reader, photo.extraction, photo.extraction_method, photo.extraction_run);
}

export function createHistory({ renderCards, esc, onOpen, onClose, showPhotos, showPhoto, onTripName }) {
  const panel = get('history');
  const toggle = get('btn-history');
  const title = get('history-title');
  const tools = get('history-tools');
  const content = get('history-content');
  const status = get('history-status');
  const more = get('history-more');
  const back = get('history-back');
  const tabs = panel.querySelectorAll('[data-section]');
  let index, request = 0, stack = [], section = 'places', query = '', month = '';
  let releaseMap;

  function close() {
    if (panel.hidden) return;
    request++;
    releaseMap?.();
    panel.hidden = true;
    content.querySelector('.document-browser')?.remove();
    for (const clip of content.querySelectorAll('.video-clip, .keyframes')) clip.remove();
    toggle.setAttribute('aria-expanded', 'false');
    toggle.focus();
    onClose();
  }

  function reset(heading) {
    releaseMap?.();
    releaseMap = null;
    more.hidden = true;
    more.disabled = false;
    back.hidden = !stack.length;
    content.replaceChildren();
    tools.replaceChildren();
    for (const tab of tabs) tab.setAttribute('aria-pressed', tab.dataset.section === section);
    title.textContent = heading;
    title.focus();
    panel.scrollTop = 0;
  }

  async function read(params = {}, path = '/v1/history') {
    const id = ++request;
    status.textContent = 'Loading history…';
    more.disabled = true;
    try {
      const r = await apiFetch(path + '?' + new URLSearchParams(params));
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || r.status);
      if (id === request) return data;
    } catch (e) {
      if (id === request) status.textContent = `Could not load history. ${e.message}. Reopen History to refresh.`;
    } finally {
      if (id === request) more.disabled = false;
    }
  }

  function calendar(data) {
    const days = data.days;
    const months = [...new Set(days.map((d) => d.key.slice(0, 7)))].sort();
    if (!months.length) {
      tools.append(boundaries.stop());
      status.textContent = 'No dated sources yet.';
      return;
    }
    if (!months.includes(month)) month = months.at(-1);
    const pos = months.indexOf(month);
    const fmt = new Intl.DateTimeFormat(undefined, { month: 'long', year: 'numeric', timeZone: 'UTC' });
    const first = (m) => new Date(m + '-01T00:00:00Z');
    tools.innerHTML = `<button aria-label="Earlier month" ${pos ? '' : 'disabled'}>‹</button>
      <select aria-label="Month">${months.map((m) => `<option value="${esc(m)}" ${m === month ? 'selected' : ''}>${esc(fmt.format(first(m)))}</option>`).join('')}</select>
      <button aria-label="Later month" ${pos === months.length - 1 ? 'disabled' : ''}>›</button>`;
    function jump(m) { month = m; calendar(data); }
    tools.querySelector('select').onchange = (e) => jump(e.target.value);
    tools.firstElementChild.onclick = () => jump(months[pos - 1]);
    tools.lastElementChild.onclick = () => jump(months[pos + 1]);
    tools.append(boundaries.stop());
    const here = new Map(days.filter((d) => d.key.startsWith(month)).map((d) => [d.key, d]));
    const missing = ['photos', 'videos'].filter(k => data.undated[k])
      .map(k => count(data.undated[k], 'undated ' + k.slice(0, -1)));
    status.textContent = `${count(here.size, 'day')} with records · source dates` +
      (missing.length ? ` · ${missing.join(' and ')} outside the calendar` : '');
    const date = first(month);
    const cells = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map((d) => `<b>${d}</b>`);
    cells.push('<span></span>'.repeat((date.getUTCDay() + 6) % 7));
    for (let day = 1; date.toISOString().startsWith(month); day++, date.setUTCDate(day)) {
      const d = here.get(date.toISOString().slice(0, 10));
      cells.push(dayCell(d, day, esc));
    }
    content.innerHTML = `${legend()}<div class="calendar">${cells.join('')}</div>`;
    for (const b of content.querySelectorAll('[data-day]')) b.onclick = () => push('day', b.dataset.day, b.dataset.day);
  }

  function results(initial = 24) {
    const isPlace = section === 'places';
    const items = index[section].filter((item) => [item.title, item.suggested, ...(item.aliases || []), item.first, item.last]
      .join(' ').toLowerCase().includes(query.trim().toLowerCase()));
    status.textContent = isPlace
      ? `${count(items.length, 'place')} · ${count(index.unknown_places, 'stop')} still unnamed. Suggestions need your review.`
      : `${count(items.length, 'trip')} · based on visits away from home and your edits`;
    content.innerHTML = '<div class="history-grid"></div>';
    const grid = content.firstElementChild;
    if (!isPlace) {
      const snapshot = index;
      unmatchedNames(content, index.detached_trip_names, row => {
        snapshot.detached_trip_names = snapshot.detached_trip_names.filter(t => t !== row);
      }, reloadTrips);
    }
    function add(limit = 24) {
      for (const item of items.slice(grid.childElementCount, grid.childElementCount + limit)) {
        const b = document.createElement('button');
        b.className = 'history-tile';
        const state = item.confirmed === item.count ? 'confirmed' : item.confirmed ? `${item.confirmed} confirmed` : 'suggested';
        b.innerHTML = `${item.cover ? '<img alt="">' : ''}<span><b>${esc(item.title)}</b>
          ${item.aliases ? `<small>Also listed as ${esc(item.aliases.join(' · '))}</small>` : ''}
          <small>${esc(dateRange(item.first, item.last))}</small>
          <small>${count(item.count, 'visit')} · ${count(item.photos, 'photo')}</small>
          ${item.name_source === 'owner' ? '<small class="origin">Named by you</small>' : ''}
          ${item.boundary_source === 'owner' ? '<small class="origin">Boundaries edited by you</small>' : ''}
          ${isPlace ? `<small class="origin">${esc(item.basis)} · ${state}</small>` : ''}</span>`;
        b.onclick = () => push(isPlace ? 'place' : 'trip', item.key, item.title);
        grid.append(b);
        if (item.cover) setImg(b.querySelector('img'), item.cover, 'thumb');
      }
      more.hidden = grid.childElementCount >= items.length;
    }
    more.onclick = () => add();
    add(initial);
  }

  const showCheckins = checkinBrowser({ tools, content, panel, status, read, push, esc, openTrip });
  const showHomes = homeReview();
  const boundaries = boundaryReview();
  const showSearch = photoBrowser({ tools, content, panel, status, read, push, esc, showPhotos });

  async function browse(restore) {
    request++;
    stack = [];
    reset('History');
    if (!index) return;
    if (section === 'days') {
      const data = await read({}, '/v1/events');
      if (data) calendar(data);
      return;
    }
    if (section === 'checkins') return showCheckins(restore);
    if (section === 'photos') return showSearch(restore);
    if (section === 'videos') return videoBrowser({ content, tools, status, more, read, esc, showPhoto });
    if (section === 'plans') {
      status.textContent = index.plans.length
        ? `${count(index.plans.length, 'event')} · Plans, reservations and flight records. Attendance is unverified.`
        : 'No plans yet. Import a calendar, Flighty CSV or selected booking emails.';
      documentBrowser(content, showPhoto);
      drawPlans(content, [...index.plans].reverse(), esc);
      return;
    }
    if (section === 'stays') {
      const report = await read({}, '/v1/lodging');
      if (!report) return;
      status.textContent = report.has_home
        ? `${count(report.nights.length, 'night')} away · Based on stops spanning 03:00. Review a night to record where you stayed.`
        : report.scheduled?.length ? 'Showing plans only. GPS nights away require a home baseline from location history.'
        : 'No home baseline yet. Import location history and run crumbs run to find overnight stops.';
      drawLodging(content, report, { esc, push, showPhoto });
      if (restore?.plan) {
        const { key, revision } = restore.plan;
        const row = [...content.querySelectorAll('.stay-plans:not(.old-plans) .stay-plan')]
          .find(r => r.dataset.plan === key && r.dataset.revision === String(revision));
        if (row) {
          row.closest('.stay-plans').open = true;
          row.querySelector('.plan-review summary').focus({ preventScroll: true });
          row.scrollIntoView({ block: 'center' });
        } else status.textContent = 'The plan or answer changed. Ask again to refresh the result.';
      } else if (restore?.night) {
        const row = [...content.querySelectorAll('.overnight')].find(r => r.dataset.night === restore.night);
        if (row) {
          row.querySelector('.stay-review summary').focus({ preventScroll: true });
          row.scrollIntoView({ block: 'center' });
        } else status.textContent = 'The overnight stop changed. Ask again to refresh the result.';
      } else if (restore) panel.scrollTop = restore.top;
      return;
    }
    const input = document.createElement('input');
    input.type = 'search';
    input.placeholder = `Filter ${section} by name or date`;
    input.setAttribute('aria-label', input.placeholder);
    input.value = query;
    input.oninput = () => { query = input.value; results(); };
    tools.append(input);
    if (section === 'trips') {
      const button = document.createElement('button');
      button.textContent = 'Review home periods';
      button.setAttribute('aria-haspopup', 'dialog');
      button.setAttribute('aria-controls', 'home-periods');
      button.onclick = showHomes;
      tools.append(button, boundaries.trip());
    }
    results(restore?.tiles);
    if (restore) panel.scrollTop = restore.top;
  }

  function directoryClue(group) {
    const rows = group.listings.map((p) => `<div><b>${esc(p.name)}</b>
      · ${esc((p.kind || p.sector).replaceAll('_', ' '))} · ${Math.round(p.distance_m)} m · ${esc(p.source)}</div>`);
    return `<div class="directory-clue">
      <b>Nearby name match</b> · “${esc(group.read)}”
      ${rows.join('')}
      <small>${group.total > 1 ? count(group.total, 'possible listing') + ' · ' : ''}Distance from photo GPS. Visit unverified.</small>
    </div>`;
  }

  function earlierCheckins(prior) {
    const state = stack.at(-1);
    const details = document.createElement('details');
    details.className = 'earlier-checkins';
    details.open = Boolean(state.earlier);
    details.ontoggle = () => { state.earlier = details.open; };
    const shown = prior.examples.length;
    const partial = shown < prior.venues;
    details.innerHTML = `<summary>Earlier check-ins nearby · ${count(prior.venues, 'venue')}</summary>
      <p>Foursquare · within ${prior.radius_m} m of this stop, over a day earlier. These records don’t confirm a return visit.${partial ? ` Showing ${shown} venues, name matches first.` : ''}</p>`;
    for (const p of prior.examples) {
      const row = document.createElement('div');
      row.innerHTML = `<div><b>${esc(p.name)}</b>
        <small>${p.distance_m} m · ${count(p.dates, 'earlier date')}${p.name_match ? ' · Matches a name read in the photos' : ''}</small></div>
        <button>See ${esc(p.day)}</button>`;
      row.querySelector('button').onclick = () => push('day', p.day, p.day);
      details.append(row);
    }
    return details;
  }

  function inspect(box, stop) {
    const e = stop.evidence;
    const ranking = e.ranking.map((p) => `<li><b>${esc(p.name)}</b> · ${esc(p.source)}${p.score == null ? '' : ` · ${esc(p.score)} points`}
      <div>${p.why.map(esc).join(' · ')}</div>${readingWarning(p)}</li>`).join('');
    box.innerHTML = `<h2>Place evidence</h2>
      <p>Map ranking · ${esc(e.score_status || 'not scored')}${e.notes.length ? ' · ' + e.notes.map(esc).join(', ') : ''}</p>
      ${ranking ? `<ol>${ranking}</ol>` : ''}
      ${e.stays.map((s) => `<p>Location history · dwell ${esc(s.time_relation)} · ${Math.round(s.center_distance_m)} m away</p>`).join('')}
      <h2>Photo evidence</h2>
      <p>Labels and text are model readings. A menu item alone doesn’t establish what you ordered.</p>`;
    if (e.other_checkins?.length && !stop.card.review) {
      box.querySelector('h2:last-of-type').before(nearbyCheckins(e.other_checkins));
    }
    if (e.earlier_checkins?.venues) {
      box.querySelector('h2:last-of-type').before(earlierCheckins(e.earlier_checkins));
    }
    const starts = new Map(e.moments.map((m) => [m.media[0], m]));
    const differentClocks = new Set(e.moments.map(m => m.offset_min)).size > 1;
    for (const [i, p] of e.photos.entries()) {
      const moment = starts.get(p.id);
      if (moment) {
        const h = document.createElement('h3');
        let clock = dateRange(moment.start, moment.end);
        if (differentClocks && moment.offset_min != null) {
          clock += ` ${utcOffset(moment.offset_min)}`;
        }
        h.textContent = `${moment.date} · ${clock} · ${count(moment.media.length, 'photo')}`;
        box.append(h);
        if (moment.meal_hint) {
          const clue = document.createElement('small');
          const hint = moment.meal_hint;
          clue.textContent = `Possible ${hint.kind} · ${hint.basis} · ${dateRange(hint.start, hint.end)}`;
          clue.className = 'meal-hint';
          box.append(clue);
        }
      }
      const row = document.createElement('div');
      row.className = 'evidence-row';
      const labels = [...p.names, ...p.dishes].map((x) => `${esc(x.name)} (${esc(x.basis || 'inferred').replaceAll('_', ' ')})`);
      row.innerHTML = `<button aria-label="Open photo ${i + 1}"><img alt=""></button>
        <div><b>${esc(time(p.captured_local))} · ${esc(p.category || 'unclassified')}</b>
        <small>${esc(clockEvidence(p))}</small>
        ${p.uncertain_reading ? '<div class="reading-warning">The reader marked this photo uncertain. Check the clues against the image.</div>' : ''}
        ${labels.length ? `<p>${labels.join(' · ')}</p>` : ''}
        ${(p.directory || []).map(directoryClue).join('')}
        ${descriptionMarkup(p.description, esc)}
        ${p.text ? `<details><summary>Visible text</summary><p>${esc(p.text)}</p></details>` : ''}
        <small>${esc(classificationSource(p))}${p.classification_confidence ? ` · model confidence ${esc(p.classification_confidence)}` : ''}</small>
        ${p.classification_recovered ? '<small>Recovered from a partial reply. Some evidence labels may be missing.</small>' : ''}
        <small>${esc(extractionSource(p))}</small></div>`;
      row.querySelector('button').onclick = () => showPhotos(stop, i);
      box.append(row);
      setImg(row.querySelector('img'), p.id, 'thumb');
    }
  }

  function outline(legs) {
    const parent = stack.at(-1);
    const details = document.createElement('details');
    details.className = 'trip-legs';
    details.open = legs.length <= 6 || !!parent.leg;
    details.innerHTML = `<summary>${count(legs.length, 'trip leg')} · approximate areas</summary>
      <p>Grouped by distance and time. Names come from overnight GPS points or nearby towns.
      Gaps can separate visits to the same area.</p>
      <div class="leg-list"></div>`;
    content.append(details);
    const list = details.querySelector('.leg-list');
    const filter = document.createElement('input');
    filter.type = 'search';
    filter.placeholder = 'Find an area or date';
    filter.setAttribute('aria-label', 'Filter trip legs');
    if (legs.length > 6) list.before(filter);
    let selected;
    const clear = document.createElement('button');
    clear.className = 'reset-marker';
    clear.hidden = true;
    list.before(clear);
    const name = leg => leg.area ? `Near ${leg.area} · ${leg.country}` : 'Area unknown';
    const datesOf = leg => dateRange(leg.first_day || 'Unknown date', leg.last_day || 'Unknown date');
    function openLeg(leg) {
      parent.leg = leg.id;
      delete parent.selectedDate;
      push('segment', leg.id, `${name(leg)} · ${datesOf(leg)}`);
    }
    function selectLegs(group) {
      selected = group;
      filter.value = '';
      clear.hidden = !group;
      if (group) clear.textContent = `Showing ${group.length} nearby legs · Show all`;
      draw();
      list.querySelector('button')?.focus();
    }
    clear.onclick = () => selectLegs(null);
    releaseMap = tripMap(details, legs, openLeg, selectLegs);

    function draw(restoreFocus = false) {
      const text = filter.value.trim().toLowerCase();
      list.replaceChildren();
      for (const leg of selected || legs) {
        const area = name(leg);
        const dates = datesOf(leg);
        if (!`${area} ${dates}`.toLowerCase().includes(text)) continue;
        const btn = document.createElement('button');
        const source = { overnight: 'overnight GPS', stops: 'photo stops', unknown: 'no reliable area' };
        btn.innerHTML = `<b>${leg.position}. ${esc(area)}</b>
          <small>${esc(dates)} · ${source[leg.basis]}</small>
          <span>${count(leg.visits, 'visit')} · ${count(leg.nights, 'GPS night')}
          ${leg.confirmed ? ' · ' + leg.confirmed + ' confirmed' : ''}</span>`;
        btn.onclick = () => openLeg(leg);
        list.append(btn);
        if (restoreFocus && parent.leg === leg.id && !text) {
          btn.focus({ preventScroll: true });
          btn.scrollIntoView({ block: 'nearest' });
        }
      }
      if (!list.childElementCount) list.textContent = 'No matching legs.';
    }
    filter.oninput = () => {
      selected = null;
      clear.hidden = true;
      draw();
    };
    draw(true);
    return (id, change) => {
      const leg = legs.find(l => l.id === id);
      if (leg && change) {
        leg.confirmed += change;
        const top = list.scrollTop;
        draw();
        list.scrollTop = top;
      }
    };
  }

  function reloadTrips() {
    section = 'trips';
    query = '';
    open();
  }

  function editTitle(initial) {
    const snapshot = index;
    const current = stack.at(-1);
    function apply(row, visible) {
      const item = snapshot?.trips.find(t => t.key === row.trip_id);
      const heading = row.name || 'Unnamed trip';
      if (item) Object.assign(item, { title: heading, name_source: row.source, suggested: row.suggested });
      current.heading = heading;
      if (visible && stack.at(-1) === current) title.textContent = heading;
      onTripName(row);
    }
    apply(initial, true);
    tripNameEditor(tools, initial, apply, reloadTrips);
  }

  async function timeline(offset = 0) {
    const current = stack.at(-1);
    const { kind, key, heading, expectedTrip, on } = current;
    if (!offset) reset(heading);
    const page = await read({ [kind]: key, offset, ...(on ? { on } : {}) });
    if (!page) return;
    if (expectedTrip && (page.trip_key || page.trip_name?.key) !== expectedTrip) {
      reset(heading);
      status.textContent = 'This trip changed. Return to Trips to find its current stops.';
      return;
    }
    if (page.trip_name) {
      editTitle(page.trip_name);
      tools.append(boundaries.trip(page.trip_name.key, page.boundary_source));
      if (page.checkins_in_window) {
        const button = document.createElement('button');
        button.textContent = `${count(page.checkins_in_window, 'check-in')} during trip`;
        button.onclick = () => openCheckins({ trip: page.trip_name.key });
        tools.append(button);
      }
    }
    status.textContent = `${count(page.total, 'visit')} · ${kind === 'day' || on ? 'source dates' : 'camera local time'}`;
    function openDay(day, dates, replace = false) {
      if (replace) stack.pop();
      const parent = stack.at(-1);
      parent.selectedDate = day;
      delete parent.leg;
      parent.expectedTrip = page.trip_key;
      stack.push({ kind: 'trip', key, heading: `${day} · ${parent.heading}`, expectedTrip: page.trip_key, on: day, dates });
      timeline();
    }
    if (page.trip_days?.length) tripDates(content, page.trip_days, current, openDay);
    if (page.trip_day) {
      dateNav(tools, on, current.dates, day => openDay(day, current.dates, true));
      const checks = page.trip_day.checkins;
      status.textContent += checks == null ? ' · No UTC window for check-ins' : ' · Check-ins grouped by time';
      if (checks?.length) drawEvents(content, { checkins: checks, travel: [], photos: [], tracks: [] }, { esc });
    }
    if (page.events) drawEvents(content, page.events, { esc, showPhotos, showPhoto });
    const onReview = page.segments?.length ? outline(page.segments) : null;
    if (page.flight_connections?.length) drawConnections(content, page.flight_connections, push);
    if ((kind === 'segment' || on) && page.lodging) {
      drawLodging(content, page.lodging, { esc, push, showPhoto, inTrip: true });
    } else if (page.plans?.length || page.lodging?.nights.length || page.lodging?.other_checkins.length) {
      const details = document.createElement('details');
      details.className = 'trip-context';
      details.innerHTML = `<summary>Plans and overnight evidence · ${count(page.plans.length, 'event')} · ${count(page.lodging.nights.length, 'night')}</summary>
        <p>Plans and nearby hotels are clues. Only your answers confirm a stay.</p>`;
      content.append(details);
      drawPlans(details, page.plans, esc);
      drawLodging(details, page.lodging, { esc, push, showPhoto, inTrip: true, onReview });
    }
    for (const s of page.stops) {
      const row = document.createElement('article');
      const nav = document.createElement('div');
      nav.className = 'stop-nav';
      nav.textContent = `${dateRange(time(s.start), time(s.end))} · ${count(s.photos, 'photo')}`;
      function link(target, value, name, label = name) {
        if (kind === target || value == null) return;
        const b = document.createElement('button');
        b.textContent = label;
        b.onclick = () => push(target, value, name);
        nav.append(b);
      }
      link('day', s.date, s.date, 'Day');
      link('trip', s.trip_id, s.trip || 'Trip', 'Trip');
      link('place', s.place_key, s.place.name, 'Place');
      link('visit', s.visit_id, `Visit · ${s.date}`, 'See evidence');
      const card = document.createElement('div');
      row.append(nav, card);
      content.append(row);
      renderCards(card, [s.card], s);
      if (s.evidence) {
        if (s.stop_key) nav.append(boundaries.stop(s));
        stopReview(card, s.place_review, refresh);
        const box = document.createElement('section');
        row.append(box);
        inspect(box, s);
      }
    }
    more.hidden = page.next == null;
    more.onclick = () => timeline(page.next);
  }

  function push(kind, key, heading) {
    stack.push({ kind, key, heading, top: panel.scrollTop, tiles: content.querySelectorAll('.history-tile').length });
    timeline();
  }

  async function refresh(restore) {
    if (panel.hidden) return;
    const data = await read();
    if (!data) return;
    index = data;
    if (stack.at(-1)?.kind === 'place' && !index.places.some((p) => p.key === stack.at(-1).key)) stack.pop();
    if (stack.length) timeline();
    else browse(restore);
  }

  function open(visitId, restore) {
    onOpen();
    panel.hidden = false;
    toggle.setAttribute('aria-expanded', 'true');
    index = null;
    stack = visitId == null ? [] : [{ kind: 'visit', key: visitId, heading: 'Visit evidence' }];
    if (restore?.trip) {
      const trip = restore.trip;
      stack = [{ kind: 'trip', key: trip.id, heading: trip.name, expectedTrip: trip.key }];
    }
    reset('History');
    refresh(restore);
  }

  function openCheckins(filters) {
    section = 'checkins';
    open(null, { filters });
  }

  function openDishes(dishFilters, dish) {
    section = 'photos';
    open(null, { dishFilters, dish });
  }

  function openNight(night) {
    section = 'stays';
    open(null, { night });
  }

  function openPlan({ key, revision }) {
    section = 'stays';
    open(null, { plan: { key, revision } });
  }

  function openTrip(trip) {
    section = 'trips';
    query = '';
    open(null, { trip });
  }

  for (const tab of tabs) tab.onclick = () => {
    section = tab.dataset.section;
    query = '';
    if (index) browse();
  };
  back.onclick = () => {
    const previous = stack.pop();
    if (stack.length) timeline();
    else browse(previous);
  };
  toggle.onclick = () => panel.hidden ? open() : close();
  get('history-close').onclick = close;
  return { open, close, refresh, openCheckins, openDishes, openNight, openPlan, openTrip };
}
