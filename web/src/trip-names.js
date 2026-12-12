// Owner-only edits are conditional on the exact trip seen by this tab.
import { apiFetch } from './api.js';

async function submit(form, title, name, onSaved, reload) {
  if (form.dataset.saving) return;
  form.dataset.saving = '1';
  const controls = form.querySelectorAll('button,input');
  controls.forEach(c => c.disabled = true);
  const status = form.querySelector('[role=status]');
  status.textContent = 'Saving…';
  try {
    const { trip_id = null, key, revision } = title;
    const response = await apiFetch('/v1/trip-name', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ trip_id, key, revision, name }),
    });
    const result = await response.json();
    if (response.status === 409) {
      status.textContent = 'This trip changed in another tab or during a rebuild. ';
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = 'Reload trips';
      button.onclick = reload;
      status.append(button);
      return;
    }
    if (!response.ok) throw new Error(result.error || 'Save failed.');
    onSaved(result);
  } catch (err) {
    status.textContent = `Could not save the name. ${err.message}`;
    controls.forEach(c => c.disabled = false);
    delete form.dataset.saving;
  }
}

export function tripNameEditor(parent, initial, saved, reload) {
  const details = document.createElement('details');
  details.className = 'trip-name';
  parent.append(details);
  function draw(title, changed = false) {
    const owner = title.source === 'owner';
    details.innerHTML = `<summary></summary>
      <form><label>Trip name<input maxlength="160" required autocomplete="off"></label>
        <p></p><div><button class="save-name">Save name</button>
        <button type="button" class="reset-name">Restore suggestion</button></div>
        <span role="status"></span>
      </form>`;
    const summary = details.querySelector('summary');
    summary.textContent = owner ? 'Named by you · Edit trip name' : title.suggested ? 'Suggested name · Rename trip' : 'Name this trip';
    const form = details.querySelector('form');
    const input = form.querySelector('input');
    input.value = title.name || '';
    form.querySelector('p').textContent = owner
      ? (title.suggested ? `Suggested · ${title.suggested}` : 'No suggested name.')
      : 'The trip name stays with these photos through a rebuild.';
    const reset = form.querySelector('.reset-name');
    reset.hidden = !owner;
    if (!title.suggested) reset.textContent = 'Clear name';
    function update(name) {
      submit(form, title, name, result => {
        saved(result, details.isConnected);
        if (details.isConnected) draw(result, true);
      }, reload);
    }
    reset.onclick = () => update(null);
    form.onsubmit = e => {
      e.preventDefault();
      if (!input.value.trim()) {
        form.querySelector('[role=status]').textContent = 'Enter a trip name.';
        input.focus();
      } else update(input.value.trim());
    };
    if (changed) {
      details.open = false;
      summary.focus({ preventScroll: true });
    }
  }
  draw(initial);
}

export function unmatchedNames(parent, names, cleared, reload) {
  if (!names?.length) return;
  const details = document.createElement('details');
  details.className = 'trip-name';
  details.innerHTML = `<summary>Unmatched trip names · ${names.length}</summary>
    <p>These photo groups changed. A name returns if its original group returns.
    You can copy it to a new trip or clear the saved name.</p>`;
  parent.prepend(details);
  for (const title of names) {
    const form = document.createElement('form');
    form.innerHTML = '<b></b> <button>Clear saved name</button> <span role="status"></span>';
    form.querySelector('b').textContent = `${title.name} · ${title.photos} photo${title.photos === 1 ? '' : 's'}`;
    form.onsubmit = e => {
      e.preventDefault();
      submit(form, title, null, () => {
        cleared(title);
        form.remove();
        const left = details.querySelectorAll('form').length;
        if (!left) details.remove();
        else details.querySelector('summary').textContent = `Unmatched trip names · ${left}`;
      }, reload);
    };
    details.append(form);
  }
}
