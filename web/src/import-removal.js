import { API, apiFetch } from './api.js';

const units = {
  photos: 'photos', videos: 'videos', alternate_paths: 'alternate paths', gps_points: 'GPS points',
  checkin_versions: 'check-in versions', plan_versions: 'plan versions', flight_versions: 'flight versions',
  place_credits: 'place credits', scans: 'SAM scans', boxes: 'region boxes', timeline_estimates: 'Timeline estimates',
};
const effects = {
  visit_links: 'Stop links removed', directory_links: 'Directory links removed', open_questions: 'Open questions removed',
  current_replacements: 'Other versions selected', swarm_details: 'Swarm details removed',
  listings_removed: 'Listings removed', listings_restored: 'Earlier listings restored',
  coverage_cells_invalidated: 'Coverage cells invalidated', legacy_coverage: 'Including legacy cells',
  keyframes: 'Video frames removed', live_photo_pairs: 'Live Photo pairs broken',
  stays_before: 'GPS stays before rebuild', stored_night_decisions: 'Night decisions kept',
  labeled_photos: 'Labeled photos', photo_offsets: 'Saved time offsets', planned_stay_answers: 'Planned stay answers',
  named_trips: 'Named trips', trip_boundaries: 'Edited trip boundaries', stop_boundaries: 'Edited stop boundaries',
  corrections: 'Owner corrections',
};

function add(parent, tag, text, cls = '') {
  const node = Object.assign(document.createElement(tag), { textContent: text, className: cls });
  parent.append(node);
  return node;
}

export function appendBatch(row, batch) {
  const count = (n, name) => `${n.toLocaleString()} ${n === 1 ? name.replace(/boxes$/, 'box').replace(/s$/, '') : name}`;
  add(row, 'b', `#${batch.id} · ${batch.title}`);
  if (batch.started_utc) add(row, 'small', `Started ${batch.started_utc} UTC`);
  const counts = Object.entries(batch.retained).map(([key, n]) => count(n, units[key] || key));
  add(row, 'small', counts.join(' · ') || 'No rows retained');
  if (batch.events) {
    const span = [batch.first_day, batch.last_day !== batch.first_day && batch.last_day].filter(Boolean);
    add(row, 'small', [count(batch.events, 'current events'), span.join(' to '),
      batch.undated && `${batch.undated.toLocaleString()} undated`].filter(Boolean).join(' · '));
  }
}

function describe(body, { batch, effects: changes, blocked }, stages) {
  appendBatch(add(body, 'article', ''), batch);
  if (blocked.length) {
    const reasons = add(body, 'section', '', 'removal-warning');
    add(reasons, 'strong', 'Removal blocked');
    for (const reason of blocked) add(reasons, 'p', reason);
    for (const key of ['scans', 'alternate_paths']) {
      for (const dep of changes[key] || []) {
        add(reasons, 'p', `Import #${dep.id} · ${units[key]} (${dep.rows.toLocaleString()})`);
      }
    }
    if (changes.missing_fields_batches) {
      add(reasons, 'p', `Files to replay · ${changes.missing_fields_batches.map(i => '#' + i).join(', ')}`);
    }
  }
  add(body, 'h2', 'What removal would change');
  add(body, 'p', 'The batch and all its retained rows would be removed from this archive. Original files, cached images and credentials stay on disk.');
  for (const [key, name] of Object.entries(effects)) {
    if (changes[key]) add(add(body, 'div', name, 'archive-row'), 'strong', changes[key].toLocaleString());
  }
  const outputs = Object.entries(changes.photo_outputs || {}).filter(([, n]) => n);
  if (outputs.length) {
    const details = add(body, 'details', '');
    add(details, 'summary', 'Photo analysis and metadata removed');
    for (const [name, n] of outputs) {
      add(add(details, 'div', name.replaceAll('_', ' '), 'archive-row'), 'strong', n.toLocaleString());
    }
  }
  if (changes.clear_sync_cursor) add(body, 'p', 'Sync coverage will reset. The next Foursquare sync will read all available history and may restore check-ins.');
  if (changes.affects_current_position) add(body, 'p', 'The latest device position will be lost. The current location may change or disappear.');
  if (changes.may_rebuild.length) {
    const names = changes.may_rebuild.map(s => stages[s] || s);
    add(body, 'p', `Local rebuild may update ${names.join(', ')}. This includes pending stages. Dates and groups may change.`);
  }
}

export async function previewRemoval(id, stages) {
  const path = `/v1/imports/${id}/removal`;
  const dialog = document.createElement('dialog');
  dialog.id = 'import-removal';
  dialog.setAttribute('aria-labelledby', 'removal-title');
  dialog.innerHTML = `<div class="archive-bar">
    <h1 id="removal-title">Preview removal</h1>
    <button autofocus>Close</button>
    </div><div class="removal-content"><div></div><p role="status"></p></div>`;
  const close = dialog.querySelector('button');
  const body = dialog.querySelector('.removal-content > div');
  const message = dialog.querySelector('[role=status]');
  const controller = new AbortController();
  let saving = false, reload = false;
  close.onclick = () => dialog.close();
  dialog.oncancel = e => { if (saving) e.preventDefault(); };
  dialog.onclose = () => {
    controller.abort();
    dialog.remove();
    if (reload) location.reload();
  };
  document.body.append(dialog);
  message.textContent = 'Checking dependencies…';
  dialog.showModal();
  try {
    const response = await apiFetch(path, { signal: controller.signal });
    if (response.status === 404) {
      message.textContent = 'Import unavailable. Refresh Status to check the list.';
      return;
    }
    if (!response.ok) throw new Error();
    const result = await response.json();
    if (!dialog.open) return;
    if (result.batch.id !== id) throw new Error();
    describe(body, result, stages);
    message.textContent = '';
    if (result.blocked.length || !result.confirmation) return;
    const warning = add(body, 'section', '', 'removal-warning');
    add(warning, 'strong', 'This cannot be undone. Check your backup first.');
    add(warning, 'p', `Archive server · ${new URL(API, location.href).origin}`);
    const storage = add(warning, 'button', 'Check storage and backups', 'check-storage');
    storage.onclick = () => {
      dialog.close();
      const section = document.querySelector('.archive-storage');
      if (!section) return;
      section.open = true;
      section.querySelector('summary').focus({ preventScroll: true });
      section.scrollIntoView({ block: 'center' });
    };
    const label = add(warning, 'label', `Type ${id} to confirm the batch number`);
    const input = Object.assign(add(label, 'input', ''), { inputMode: 'numeric', autocomplete: 'off' });
    const remove = add(warning, 'button', `Remove import #${id}`);
    remove.disabled = true;
    input.oninput = () => { remove.disabled = input.value !== String(id); };
    remove.onclick = async () => {
      if (saving || input.value !== String(id)) return;
      saving = close.disabled = input.disabled = remove.disabled = true;
      message.textContent = 'Removing import and checking local history…';
      message.scrollIntoView({ block: 'nearest' });
      try {
        const saved = await apiFetch(path, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ action: 'remove', confirmation: result.confirmation }),
          signal: AbortSignal.timeout(180000),
        });
        if (saved.status === 409) {
          message.textContent = 'Archive busy or changed. Close and preview the import again.';
        } else if (saved.status === 404) {
          message.textContent = 'Import unavailable. Refresh Status to check the list.';
        } else {
          if (!saved.ok || (await saved.json()).removed !== id) throw new Error();
          reload = true;
          close.textContent = 'Reload app';
          message.textContent = `Removed import #${id}. Close to reload your history.`;
        }
      } catch {
        message.textContent = 'Could not confirm removal. Refresh Status and check the import list before retrying.';
      } finally {
        saving = close.disabled = false;
        warning.remove();
        if (reload) body.replaceChildren();
        close.focus({ preventScroll: true });
        message.scrollIntoView({ block: 'nearest' });
      }
    };
  } catch {
    body.replaceChildren();
    message.textContent = 'Could not preview this import. Close and try again.';
  }
}
