import { apiFetch, setImg } from './api.js';
import { clockEvidence, parseOffset, utcOffset, utcPreview } from './photo-clock.js';

function el(tag, text) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  return node;
}

function evidence(clock, automatic = false) {
  if (!clock.local) return 'No time of day';
  return clockEvidence({
    precision: 'second', captured_local: clock.local,
    offset_min: automatic ? clock.automatic_offset_min : clock.offset_min,
    tz_source: automatic ? clock.method : clock.source,
  });
}

export function createClockEditor() {
  const dialog = document.getElementById('photo-offset');
  const body = document.getElementById('offset-content');
  const close = document.getElementById('offset-close');
  let request = 0, saving = false, reload = false;
  const endpoint = id => `/v1/media/${id}/offset`;

  function message(text) {
    const note = el('p', text);
    note.setAttribute('role', 'status');
    body.replaceChildren(note);
    dialog.scrollTop = 0;
  }

  async function save(clock, minutes) {
    if (saving) return;
    saving = close.disabled = true;
    message('Saving and rebuilding stops and trips offline…');
    try {
      const reply = await apiFetch(endpoint(clock.media_id), {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, signal: AbortSignal.timeout(180000),
        body: JSON.stringify({ key: clock.key, offset_min: minutes }),
      });
      const result = await reply.json();
      if (!reply.ok) return message(result.error || 'Could not save. Reopen the photo to try again.');
      const action = minutes == null ? 'Saved offset cleared.' : 'Offset saved.';
      message(`${action} ${evidence(result.clock)}.`);
      reload = true;
    } catch {
      message('Could not verify the result. Check the photo again after reloading.');
      reload = true;
    } finally {
      if (reload) close.textContent = 'Close and reload app';
      saving = close.disabled = false;
      close.focus();
    }
  }

  function render(clock) {
    const info = el('div');
    info.className = 'boundary-photo';
    const preview = el('img');
    preview.alt = '';
    const current = el('div');
    current.append(el('b', clock.local ? clock.local + ' local' : 'Local time unavailable'),
      el('div', evidence(clock)));
    info.append(preview, current);
    body.replaceChildren(info);
    setImg(preview, clock.media_id);
    const previous = clock.saved_offset_min;
    if (!clock.editable && previous == null) {
      body.append(el('p', 'Only photos with a local time and no recorded offset can be adjusted.'));
      return;
    }
    if (previous != null && clock.source !== 'owner') {
      body.append(el('p', `Inactive offset · ${utcOffset(previous)} for ${clock.saved_local} local.`));
    }
    body.append(el('p', 'Applies to this photo only. Saving or clearing rebuilds the archive offline and can change stops and trips.'));
    if (clock.editable) {
      const form = el('form');
      const label = el('label', 'UTC offset');
      const input = el('input');
      input.placeholder = '+05:45';
      input.autocomplete = 'off';
      input.spellcheck = false;
      input.value = utcOffset(clock.offset_min).slice(3).replace('−', '-');
      input.setAttribute('aria-describedby', 'offset-note');
      label.append(input);
      const note = el('div', 'Enter −12:00 to +14:00, or Z for UTC.');
      note.id = 'offset-note';
      const output = el('output');
      const submit = el('button', 'Save offset and rebuild');
      submit.className = 'primary';
      form.append(label, note, output, submit);
      function update() {
        const minutes = parseOffset(input.value);
        const utc = utcPreview(clock.local, minutes);
        submit.disabled = !utc || minutes === previous;
        output.textContent = utc || (input.value ? 'Check the offset and sign.' : 'Enter an offset to preview UTC.');
        input.setAttribute('aria-invalid', String(!!input.value && !utc));
        return minutes;
      }
      input.oninput = update;
      form.onsubmit = event => {
        event.preventDefault();
        const minutes = update();
        if (!submit.disabled) save(clock, minutes);
      };
      update();
      body.append(form);
    }
    if (previous != null) {
      const clear = el('button', 'Clear saved offset');
      clear.onclick = () => save(clock, null);
      const after = clock.source === 'owner' ? evidence(clock, true) : evidence(clock);
      body.append(el('p', 'After clearing · ' + after), clear);
    }
  }

  async function open(id) {
    const current = ++request;
    document.getElementById('offset-title').textContent = `Photo ${id} · Time`;
    message('Reading the photo time…');
    dialog.showModal();
    try {
      const response = await apiFetch(endpoint(id));
      const clock = await response.json();
      if (current !== request || !dialog.open) return;
      if (!response.ok) return message(clock.error || 'Photo unavailable.');
      render(clock);
    } catch {
      if (current === request) message('Could not read the time. Reopen the photo to try again.');
    }
  }

  close.onclick = () => dialog.close();
  dialog.oncancel = event => { if (saving) event.preventDefault(); };
  dialog.onclose = () => {
    request++;
    body.replaceChildren();
    if (reload) location.reload();
  };
  return photo => {
    const button = el('button', photo.saved_offset ? 'Review offset' : 'Set offset');
    button.setAttribute('aria-haspopup', 'dialog');
    button.setAttribute('aria-controls', dialog.id);
    button.onclick = () => open(photo.media_id);
    return button;
  };
}
