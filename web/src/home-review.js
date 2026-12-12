// Request approximate home areas only while the owner is reviewing them.
import { apiFetch } from './api.js';

function item(tag, text, className = '') {
  return Object.assign(document.createElement(tag), { textContent: text, className });
}

const state = { confirm: 'Confirmed by you', exclude: 'Excluded by you' };
const action = { confirm: 'Confirm home', exclude: 'Exclude period', clear: 'Clear answer' };

export function homeReview() {
  const dialog = document.getElementById('home-periods');
  const body = document.getElementById('home-content');
  const close = document.getElementById('home-close');
  const refresh = document.getElementById('home-refresh');
  let request = 0, saving = false, changed = false;

  function row(p, data, focus) {
    const box = document.createElement('article');
    const heading = item('h2', p.area ? `Near ${p.area}` : 'Area unknown');
    heading.tabIndex = -1;
    const dates = `${p.started_on} – ${p.ended_on}`;
    box.append(heading, item('small', `${dates} · ${p.nights} observed nights`),
      item('strong', state[p.decision] || 'Suggested home'));
    body.append(box);
    if (focus) {
      heading.focus({ preventScroll: true });
      box.scrollIntoView({ block: 'nearest' });
    }
    if (data.stale) return;
    const choices = item('div', '', 'home-actions');
    const note = item('p', '');
    note.hidden = true;
    note.setAttribute('role', 'status');
    box.append(note, choices);

    function button(label, fn, primary = false) {
      const b = item('button', label, primary ? 'primary' : '');
      b.onclick = fn;
      choices.append(b);
      return b;
    }

    function choose(decision) {
      if (p.active === (decision !== 'exclude')) return save(decision);
      note.textContent = !p.active
        ? 'Using this period again can change trip boundaries and nights away.'
        : data.active === 1
          ? 'This is the last active period. Excluding it hides inferred trips and nights away until you restore a home.'
          : 'Travel will use the previous active home, or the first remaining home. Trips and nights away can change.';
      note.hidden = false;
      choices.replaceChildren();
      button('Cancel', () => draw().focus()).focus();
      button('Apply and rebuild trips', () => save(decision), true);
    }

    async function save(decision) {
      if (saving) return;
      saving = true;
      close.disabled = refresh.disabled = true;
      body.querySelectorAll('button').forEach(b => b.disabled = true);
      note.hidden = false;
      note.textContent = 'Saving and checking trips…';
      try {
        const reply = await apiFetch('/v1/home-periods', {
          signal: AbortSignal.timeout(60000),
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: p.key, revision: p.revision, decision }),
        });
        const result = await reply.json();
        if (!reply.ok) {
          note.textContent = `${result.error || 'Could not save.'} Refresh to try again.`;
          return;
        }
        changed ||= result.rebuilt.length > 0;
        render(result, p.key);
      } catch {
        note.textContent = 'Could not verify the save. Refresh before trying again.';
      } finally {
        saving = false;
        close.disabled = refresh.disabled = false;
      }
    }

    function draw() {
      choices.replaceChildren();
      note.hidden = true;
      if (p.decision !== 'confirm') button(action.confirm, () => choose('confirm'), true);
      if (p.active) button(action.exclude, () => choose('exclude'));
      if (p.decision && p.decision !== 'clear') button(action.clear, () => choose('clear'));
      return choices.firstElementChild;
    }
    draw();
  }

  function render(data, focusKey) {
    body.replaceChildren();
    close.textContent = changed ? 'Close and reload app' : 'Close';
    const count = item('strong', `${data.active} active · ${data.trips} trip${data.trips === 1 ? '' : 's'}`);
    count.setAttribute('role', 'status');
    body.append(count, item('p', `Estimates use nighttime photos and GPS. Crumbs compares each day to a home area to find trips more than ${data.away_km} km away. A long stay can look like a move.`));
    if (changed) body.append(item('p', 'Trips updated. Closing this window reloads the app. Your photos and answers are saved.'));
    if (data.stale) body.append(item('p', 'Rebuild pending stages in Status before reviewing home periods.', 'archive-warning'));
    if (data.detached) body.append(item('p', data.detached === 1 ? 'One earlier answer no longer matches these estimates.'
      : `${data.detached} earlier answers no longer match these estimates.`));
    if (!data.items.length) body.append(item('p', 'No home periods yet. Crumbs needs several nights of location evidence.'));
    for (const p of data.items) row(p, data, p.key === focusKey);
  }

  async function load() {
    const id = ++request;
    refresh.disabled = true;
    body.textContent = 'Checking home periods…';
    try {
      const reply = await apiFetch('/v1/home-periods', { signal: AbortSignal.timeout(30000) });
      if (!reply.ok) throw new Error();
      const data = await reply.json();
      if (id === request && dialog.open) render(data);
    } catch {
      if (id === request) body.textContent = 'Could not load home periods. Refresh to try again.';
    } finally {
      if (id === request) refresh.disabled = false;
    }
  }

  close.onclick = () => dialog.close();
  refresh.onclick = load;
  dialog.oncancel = e => { if (saving) e.preventDefault(); };
  dialog.onclose = () => {
    request++;
    body.replaceChildren();
    dialog.scrollTop = 0;
    if (changed) location.reload();
  };
  return () => { dialog.showModal(); load(); };
}
