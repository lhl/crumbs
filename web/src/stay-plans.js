// A plan review concerns the entire property and date interval. Keep the
// GPS night editor independent. Changed bookings need their own answers.
import { apiFetch } from './api.js';
import { planCheckins } from './plan-checkins.js';

function line(parent, tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  parent.append(node);
  return node;
}

function answer(item) {
  if (item.review?.decision === 'stay') return 'You confirmed this stay';
  if (item.review?.decision === 'dismiss') return 'You marked this stay as different or cancelled';
  return 'Stay unverified';
}

function edit(row, item, label, detached) {
  const box = document.createElement('details');
  box.className = 'plan-review';
  const summary = line(box, 'summary', '');
  line(box, 'p', detached
    ? 'This plan changed or is no longer active. Your old answer is kept separately.'
    : 'Did you stay at this property for the full dates shown? GPS night answers are separate.');
  const controls = document.createElement('div');
  box.append(controls);
  const note = line(box, 'small', '');
  note.setAttribute('role', 'status');
  const choices = detached ? [] : [['stay', 'Stayed as planned'], ['dismiss', 'Different or cancelled']];
  choices.push(['clear', 'Clear answer']);
  const buttons = new Map();
  for (const [decision, text] of choices) {
    const button = line(controls, 'button', text);
    button.type = 'button';
    button.onclick = () => save(decision);
    buttons.set(decision, button);
  }
  function update() {
    label.textContent = answer(item);
    row.dataset.plan = item.review.key;
    row.dataset.revision = String(item.review.revision);
    summary.textContent = detached ? 'Review old answer' : item.review.decision ? 'Change answer' : 'Review this plan';
    buttons.get('clear').hidden = !item.review.decision;
  }
  async function save(decision) {
    if (controls.inert) return;
    controls.inert = true;
    note.textContent = 'Saving…';
    const { key, revision } = item.review;
    try {
      const response = await apiFetch('/v1/lodging/plans', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key, revision, decision }),
      });
      const data = await response.json();
      if (!response.ok) {
        note.textContent = data.error || 'Unable to save the planned stay answer.';
        return;
      }
      if (detached) {
        label.textContent = 'Old answer cleared';
        box.remove();
        return;
      }
      item.review = data;
      update();
      note.textContent = '';
      box.open = false;
      summary.focus();
    } catch {
      note.textContent = 'Could not confirm the save. Reopen Stays to check your answer.';
    } finally {
      controls.inert = false;
    }
  }
  update();
  row.append(box);
}

export function drawStayPlan(container, item, mode = 'read') {
  const row = document.createElement('article');
  row.className = 'stay-plan';
  const detached = mode === 'detached';
  line(row, 'b', item.name);
  const duration = detached ? '' : ` · ${item.nights} planned night${item.nights === 1 ? '' : 's'}`;
  line(row, 'div', `${item.arrival} → ${item.departure}${duration}`);
  const source = item.provider === 'tripit' ? 'TripIt' : 'Booking email';
  line(row, 'small', [source, item.near && `near ${item.near}`].filter(Boolean).join(' · '));
  const label = line(row, 'small', answer(item));
  if (!detached) {
    if (item.overlaps) line(row, 'small', `Dates overlap ${item.overlaps} other plan${item.overlaps === 1 ? '' : 's'}.`);
    line(row, 'small', item.gps_dates.length ? `Related GPS nights · ${item.gps_dates.join(', ')}` : 'No related GPS nights');
    if (item.provider === 'tripit') {
      planCheckins(row, { provider: item.provider, id: item.events[0], kind: 'lodging_in', name: item.name }, item);
    }
  }
  if (mode !== 'read') edit(row, item, label, detached);
  container.append(row);
  return row;
}
