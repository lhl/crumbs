import { apiFetch } from './api.js';

export function createInbox({ renderCards, esc, onOpen, onClose }) {
  const get = (id) => document.getElementById(id);
  const panel = get('inbox');
  const button = get('btn-review');
  const status = get('inbox-status');
  const kind = get('review-kind');
  const progress = get('review-calibration');
  const filters = { '': 'All questions', place: 'Place candidates', checkin: 'Check-in links',
    sign: 'Sign readings', 'unknown-food': 'Unnamed food stops', regroup: 'Regrouped stops' };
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
      history.innerHTML = recent.map((r) => `<li>
        <b>${esc(r.status)}${r.name ? ' · ' + esc(r.name) : ''}</b>
        <div>${esc(r.question)}</div><time>${esc(r.created_at)} UTC</time>
      </li>`).join('') || '<li>No answers yet.</li>';
      if (!question) {
        focus.textContent = counts.open ? 'No questions left in this group. Choose All questions to continue.'
          : 'No open questions. Run crumbs reconcile to rank the next set of visits.';
        return;
      }
      renderCards(focus, [question.visit]);
      if (question.candidates.length) {
        const list = document.createElement('section');
        list.innerHTML = '<h2>Nearby candidates</h2>' + question.candidates.map((p) =>
          `<div class="candidate"><b>${esc(p.name)}</b> · ${Math.round(p.distance_m)} m
            <div class="muted">${esc(p.evidence)} · ${esc(p.source)}</div></div>`).join('');
        focus.appendChild(list);
      }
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
