import { apiFetch } from './api.js';

export function nearbyChoices(focus, candidates, esc, answerReview) {
  const form = focus.querySelector('form.review');
  if (form && candidates.length) {
    const list = document.createElement('section');
    list.className = 'candidate-list';
    list.innerHTML = '<h2>Nearby candidates</h2>';
    for (const p of candidates) {
      const row = document.createElement('div');
      row.className = 'candidate';
      const distance = p.distance_m == null ? '' : ` · ${Math.round(p.distance_m)} m`;
      row.innerHTML = `<div><b>${esc(p.name)}</b>${distance}
        <div class="muted">${esc(p.evidence)} · ${esc(p.source)}</div></div>`;
      if (p.choice) {
        const pick = document.createElement('button');
        pick.type = 'button';
        pick.textContent = 'Confirm this place';
        pick.setAttribute('aria-label', `Confirm ${p.name}${distance}`);
        pick.addEventListener('click', () => answerReview(form, 'select', p.choice));
        row.appendChild(pick);
      } else {
        const tag = document.createElement('span');
        tag.textContent = 'In question';
        row.appendChild(tag);
      }
      list.appendChild(row);
    }
    form.appendChild(list);
  }
}

async function openQuestion(data) {
  const action = data.request ? 'request' : 'reopen';
  const response = await apiFetch(`/v1/review/${action}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data[action]),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || response.status);
}

export function stopReview(card, data, refresh) {
  if (!data || (!data.request && !data.reopen && !data.changed)) return;
  const box = document.createElement('div');
  box.className = 'stop-review';
  card.append(box);
  if (data.changed) {
    box.textContent = 'The saved answer covers a different set of photos.';
    return;
  }
  box.innerHTML = data.reopen ? `<details><summary>Review again</summary>
    <p>This withdraws the answer and keeps a copy in history.</p>
    <button>Reopen question</button></details>` : '<button>Review this stop</button>';
  const control = box.querySelector('button');
  const message = document.createElement('div');
  message.setAttribute('role', 'status');
  box.append(message);
  control.addEventListener('click', async () => {
    control.disabled = true;
    message.textContent = 'Opening question…';
    try {
      await openQuestion(data);
      if (card.isConnected) refresh();
    } catch (error) {
      message.textContent = `Could not open the question. ${error.message}`;
      control.disabled = false;
    }
  });
}

export function createInbox({ renderCards, answerReview, esc, onOpen, onClose }) {
  const get = (id) => document.getElementById(id);
  const panel = get('inbox');
  const button = get('btn-review');
  const status = get('inbox-status');
  const kind = get('review-kind');
  const progress = get('review-calibration');
  const filters = { '': 'All questions', place: 'Place candidates', checkin: 'Check-in links',
    sign: 'Sign readings', 'unknown-food': 'Unnamed food stops', regroup: 'Regrouped stops', manual: 'Other requests' };
  const focus = get('inbox-focus');
  const history = get('inbox-history');
  let request = 0;

  function close() {
    if (panel.hidden) return;
    request++;
    panel.hidden = true;
    button.setAttribute('aria-expanded', 'false');
    button.focus();
    onClose();
  }

  async function reopen(control, data) {
    control.disabled = true;
    const message = control.parentElement.querySelector('[role=status]');
    message.textContent = 'Reopening…';
    try {
      await openQuestion({ reopen: data });
      if (panel.hidden) return;
      kind.value = '';
      await refresh();
      panel.scrollTop = 0;
      kind.focus({ preventScroll: true });
    } catch (error) {
      message.textContent = `Could not reopen. ${error.message}`;
      control.disabled = false;
    }
  }

  async function refresh() {
    if (panel.hidden) return;
    const current = ++request;
    status.textContent = 'Loading review questions…';
    progress.textContent = '';
    focus.replaceChildren();
    history.replaceChildren();
    try {
      const filter = kind.value;
      const response = await apiFetch('/v1/review/inbox' + (filter ? '?kind=' + encodeURIComponent(filter) : ''));
      const { question, counts, history: recent, open_by_kind, calibration, error } = await response.json();
      if (!response.ok) throw new Error(error || response.status);
      if (current !== request) return;
      kind.replaceChildren(...Object.entries(filters).map(([value, label]) => {
        const n = value ? open_by_kind[value] : counts.open;
        return new Option(`${label} (${n || 0})`, value, false, filter === value);
      }));
      status.textContent = `${counts.open || 0} left overall · ${counts.answered || 0} answered · ${counts.skipped || 0} skipped`;
      const { positives, negatives, min_answers, ready } = calibration;
      progress.textContent = `Place candidates · ${positives} confirmed · ${negatives} rejected. ` +
        (ready ? 'Ready for a ranking report with crumbs calibrate.'
          : `Calibration needs at least ${min_answers} judgments with both answers represented. Typed names don’t count.`);
      history.innerHTML = recent.map((r, i) => `<li>
        <b>${esc(r.status)}${r.name ? ' · ' + esc(r.name) : ''}</b>
        <div>${esc(r.question)}</div><time>${esc(r.created_at)} UTC</time>
        ${r.reopen ? `<details><summary>Review again</summary>
          <p>This withdraws the answer and keeps a copy in history.</p>
          <button type="button" data-reopen="${i}">Reopen question</button>
          <div role="status"></div></details>` : ''}
      </li>`).join('') || '<li>No answers yet.</li>';
      for (const control of history.querySelectorAll('[data-reopen]')) {
        control.addEventListener('click', () => reopen(control, recent[Number(control.dataset.reopen)].reopen));
      }
      if (!question) {
        focus.textContent = counts.open ? 'No questions left in this group. Choose All questions to continue.'
          : 'No open questions. Run crumbs reconcile to rank the next set of visits.';
        return;
      }
      renderCards(focus, [question.visit]);
      nearbyChoices(focus, question.candidates, esc, answerReview);
    } catch (e) {
      if (current === request) status.textContent = `Could not load the inbox. ${e.message}. Check the API and refresh.`;
    }
  }

  button.addEventListener('click', () => {
    if (!panel.hidden) return close();
    onOpen();
    panel.hidden = false;
    button.setAttribute('aria-expanded', 'true');
    get('review-close').focus();
    refresh();
  });
  get('review-close').addEventListener('click', close);
  get('review-refresh').addEventListener('click', refresh);
  kind.addEventListener('change', refresh);
  return { refresh, close };
}
