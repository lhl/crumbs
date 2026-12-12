// Stop and trip edits share confirmation, stale-response and undo handling.
import { apiFetch, setImg } from './api.js';

const el = (tag, text, className = '') => Object.assign(document.createElement(tag), { textContent: text, className });

function elapsed(seconds) {
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor(seconds % 86400 / 3600);
  const minutes = Math.floor(seconds % 3600 / 60);
  return [days && days + 'd', hours && hours + 'h', minutes && minutes + 'm'].filter(Boolean).join(' ') || 'under 1 min';
}

function stop(parent, row, showTrip) {
  const box = el('div', '', 'boundary-stop');
  const info = el('div', '');
  const img = document.createElement('img');
  img.alt = '';
  img.loading = 'lazy';
  if (showTrip) info.append(el('strong', row.trip || 'Unnamed trip'));
  const when = row.local.slice(0, 16);
  info.append(el('div', row.near ? `${when} · near ${row.near}` : when),
    el('small', `Stop ${row.visit_id} · ${row.photos} photo${row.photos === 1 ? '' : 's'}`));
  box.append(img, info);
  parent.append(box);
  setImg(img, row.cover);
}

function photo(parent, row) {
  const box = el('div', '', 'boundary-photo');
  const img = document.createElement('img');
  img.alt = '';
  img.loading = 'lazy';
  const info = el('div', '');
  info.append(el('strong', row.local), el('small', `Photo #${row.id} · Stop ${row.visit_id}`),
    el('small', `${row.count} photo${row.count === 1 ? '' : 's'} in stop${row.answered ? ' · reviewed' : ''}`));
  box.append(img, info);
  parent.append(box);
  setImg(img, row.id);
}

function photoGap(item) {
  const distance = item.distance_m == null ? 'Distance unknown'
    : item.distance_m >= 1000 ? `${(item.distance_m / 1000).toLocaleString(undefined, { maximumFractionDigits: 1 })} km`
      : `${item.distance_m} m`;
  const clock = item.gap_seconds ? `${elapsed(item.gap_seconds)} apart` : 'Same second · ordered by photo ID';
  return `${clock} · ${distance} · ${item.separate ? 'two stops' : 'same stop'}`;
}

function impact(item, decision, level) {
  if (item.detached) return 'This change no longer applies. Clearing it prevents it from returning with the original photos.';
  const joining = decision === 'join' || (decision === 'clear' && item.decision === 'split');
  if (level === 'stop') {
    const result = joining
      ? 'The two stops will become one, dated from the first photo. Check the gap and distance before joining.'
      : 'The stop will split between these photos.';
    return result + ' Place answers may return to review. Trip boundaries and names may change. Original photos stay untouched.';
  }
  const result = joining
    ? 'These trips will become one. Nights and plans in the gap may appear. Stops outside these trips stay outside.'
    : 'These stops will be on separate trips. Nights and plans in the gap may no longer appear on either trip.';
  return result + ' Saved names stay with their original photo groups.';
}

export function boundaryReview() {
  const dialog = document.getElementById('boundaries');
  const body = document.getElementById('boundary-content');
  const title = document.getElementById('boundary-title');
  const close = document.getElementById('boundary-close');
  const refresh = document.getElementById('boundary-refresh');
  let request = 0, saving = false, changed = false, level, target;
  const endpoint = () => `/v1/${level}-boundaries`;
  const type = () => level === 'stop' ? 'Stop' : 'Trip';
  const summary = decision => ({ split: `${type()} split`, join: `${type()}s joined`, clear: 'Edit cleared' })[decision];

  function message(text) {
    const note = el('p', text);
    note.setAttribute('role', 'status');
    body.replaceChildren(note);
    dialog.scrollTop = 0;
  }

  async function save(item, decision, state) {
    if (saving) return;
    saving = close.disabled = refresh.disabled = true;
    message(level === 'stop' ? 'Saving and rebuilding stops, trips and place rankings…' : 'Saving and rebuilding trips…');
    try {
      const reply = await apiFetch(endpoint(), {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: AbortSignal.timeout(180000),
        body: JSON.stringify({ key: item.key, state, decision }),
      });
      const result = await reply.json();
      if (!reply.ok) {
        message(result.error || 'Could not save changes. Refresh to try again.');
        return;
      }
      changed = true;
      target = null;
      close.textContent = 'Close and reload app';
      title.textContent = `${type()} edits`;
      const total = level === 'stop' ? result.stops : result.trips;
      await load(`${summary(decision)}. Your archive has ${total.toLocaleString()} ${level}${total === 1 ? '' : 's'}.`);
    } catch {
      message('Could not verify the change. Refresh and check your edits before trying again.');
    } finally {
      saving = close.disabled = refresh.disabled = false;
      close.focus();
    }
  }

  function card(container, item, state) {
    const row = el('article', '');
    container.append(row);
    const action = item.action || 'clear';
    if (level === 'stop' && item.before) {
      photo(row, item.before);
      row.append(el('span', photoGap(item), 'boundary-gap'));
      photo(row, item.after);
    } else if (item.before) {
      stop(row, item.before, item.separate);
      row.append(el('span', `${elapsed(item.gap_seconds)} apart · ${item.separate ? 'two trips' : 'same trip'}`, 'boundary-gap'));
      stop(row, item.after, item.separate);
    } else {
      row.append(el('strong', `${item.before_local || item.before_day} → ${item.after_local || item.after_day}`),
        el('small', `${item.photos} photos in original groups`));
    }
    if (item.decision) row.append(el('p', summary(item.decision) + (item.detached ? ' · no longer matched' : ' · active')));
    const controls = el('div', '', 'boundary-actions');
    row.append(controls);
    const labels = { split: 'Split here', join: `Join ${level}s`, clear: 'Undo edit' };
    const edit = el('button', item.detached ? 'Clear unmatched edit' : labels[action]);
    controls.append(edit);
    edit.onclick = () => {
      const note = el('p', impact(item, action, level));
      const cancel = el('button', 'Cancel');
      const apply = el('button', `Apply and rebuild ${level}s`, 'primary');
      controls.replaceChildren(note, cancel, apply);
      cancel.onclick = () => { controls.replaceChildren(edit); edit.focus(); };
      apply.onclick = () => save(item, action, state);
      cancel.focus();
    };
  }

  function render(data) {
    if (target && level === 'stop') {
      body.append(el('strong', `Stop ${target.visit_id}`),
        el('p', 'Choose a gap between photos. Times are camera local. Gaps use elapsed time.'));
    } else if (target) {
      body.append(el('strong', data.trip || 'Unnamed trip'),
        el('p', 'Choose a gap between stops. Times are camera local. Gaps use elapsed time.'));
    } else {
      body.append(el('p', 'Each change follows its original photo groups. Unmatched edits can apply again if those groups return.'));
    }
    if (!data.items.length) {
      body.append(el('p', target ? `No editable gaps for this ${level}.` : 'No saved boundary edits.'));
      return;
    }
    const search = el('input', '');
    search.type = 'search';
    search.placeholder = level === 'stop' ? 'Filter by date, time or #photo' : 'Filter by date, place or trip';
    search.setAttribute('aria-label', search.placeholder);
    const list = el('div', '');
    if (target) body.append(search);
    body.append(list);
    function draw() {
      list.replaceChildren();
      const q = search.value.trim().toLocaleLowerCase();
      const matches = !q ? data.items : data.items.filter(r => [r.before, r.after].some(s =>
        level === 'stop' && q.startsWith('#') ? q === '#' + s.id
          : [s.local, s.near, s.trip].join(' ').toLocaleLowerCase().includes(q)));
      const more = el('button', 'Show more');
      let offset = 0;
      function next() {
        more.remove();
        for (const item of matches.slice(offset, offset + 12)) card(list, item, data.state);
        offset += 12;
        if (offset < matches.length) list.append(more);
      }
      more.onclick = next;
      if (!matches.length) list.append(el('p', level === 'stop' ? 'No matching photos.' : 'No matching stops.'));
      next();
    }
    search.oninput = draw;
    draw();
  }

  async function load(notice = '') {
    const id = ++request;
    refresh.disabled = true;
    message(`Checking current ${level}s…`);
    try {
      const params = !target ? '' : level === 'stop' ? '?visit=' + target.visit_id : '?trip=' + encodeURIComponent(target);
      const response = await apiFetch(endpoint() + params);
      const data = await response.json();
      if (id !== request || !dialog.open) return;
      if (!response.ok) return message(data.error || `Could not load ${level}s.`);
      if (target && level === 'stop' && target.stop_key !== data.stop_key) {
        return message('The photos in this stop changed. Reopen History to review the current stop.');
      }
      message(notice);
      render(data);
    } catch {
      if (id === request) message(`Could not load ${level} boundaries. Refresh to try again.`);
    } finally {
      if (id === request) refresh.disabled = false;
    }
  }

  close.onclick = () => dialog.close();
  refresh.onclick = () => load();
  dialog.oncancel = e => { if (saving) e.preventDefault(); };
  dialog.onclose = () => {
    request++;
    body.replaceChildren();
    if (changed) location.reload();
  };
  function opener(kind, selected, source) {
    const what = source === 'owner' ? 'Review edited boundaries' : `Split or join ${kind}s`;
    const button = el('button', selected ? what : kind === 'stop' ? 'Stop edits' : 'Trip edits');
    button.setAttribute('aria-haspopup', 'dialog');
    button.setAttribute('aria-controls', dialog.id);
    button.onclick = () => {
      level = kind;
      target = selected;
      title.textContent = `${type()} ${target ? 'boundaries' : 'edits'}`;
      dialog.showModal();
      load();
    };
    return button;
  }
  return {
    trip: (key, source) => opener('trip', key, source),
    stop: item => opener('stop', item, item?.boundary_source),
  };
}
