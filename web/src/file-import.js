import { API, apiFetch } from './api.js';

const formats = {
  swarm: ['Swarm · personal JSON', '.json', 'Choose one part such as checkins1.json. Save check-in positions and preserve current listings. For the entire ZIP, run crumbs import-swarm locally.'],
  'foursquare-history': ['Foursquare · older JSON', '.json', 'Keep current check-ins. Add missing ones and older versions.'],
  foursquare: ['Foursquare · current JSON', '.json', 'New versions can replace current details. For an older export, use older JSON.'],
  wanderings: ['Wanderings · GeoJSON', '.geojson,.json', 'Save recorded times, locations and accuracy.'],
  'google-timeline': ['Google Timeline · JSON', '.json', 'Save Google visit estimates only. Skip raw signals, paths and profile labels.'],
  tripit: ['TripIt · iCalendar', '.ics', 'Save travel plans, including times and available locations.'],
  calendar: ['Calendar · iCalendar', '.ics', 'Save events and eligible titles. Recurring series are skipped.'],
  flighty: ['Flighty · CSV', '.csv', 'Save flight times, airports and cancellation history.'],
};
const labels = {
  read: 'read', added: 'new', new: 'new', changed: 'updated', historical: 'earlier versions',
  revised: 'revised', older: 'older versions ignored', skipped_recurring: 'recurring entries skipped',
  events: 'events', date_only: 'date only', flights: 'flights', cancelled: 'canceled', points: 'points',
  non_visits: 'non-visit segments skipped', without_coordinates: 'without coordinates',
  positions: 'positions', distinct: 'unique IDs',
};
const limit = 16 * 1024 * 1024;
const count = r => `${r.writes.toLocaleString()} observation${r.writes === 1 ? '' : 's'}`;

function describe(box, result) {
  const head = document.createElement('strong');
  const saved = result.state === 'saved';
  head.textContent = `${formats[result.source][0]} · ${saved ? 'Saved ' : ''}${count(result)}${saved ? '' : ' to save'}`;
  const stats = document.createElement('p');
  stats.textContent = Object.entries(result.stats).filter(([key, n]) => labels[key] && n)
    .map(([key, n]) => {
      if (key === 'historical' && result.source === 'swarm') return `${n.toLocaleString()} archived · current details kept`;
      const unit = n === 1 ? labels[key].replace(/entries/, 'entry').replace(/(segment|version|event|flight|point|position|ID)s\b/, '$1') : labels[key];
      return `${n.toLocaleString()} ${unit}`;
    }).join(' · ');
  const span = document.createElement('small');
  const days = [result.first_day, result.first_day !== result.last_day && result.last_day].filter(Boolean);
  const basis = { UTC: 'UTC', calendar: 'calendar dates', departure: 'departure dates', source: 'source dates' };
  span.textContent = [days.join(' to '), days.length && basis[result.basis],
    result.undated && `${result.undated.toLocaleString()} undated`].filter(Boolean).join(' · ');
  box.replaceChildren(head, stats, span);
}

export function fileImport(data, reload, saved, reviewPending) {
  const details = document.createElement('details');
  details.className = 'file-import';
  details.innerHTML = `<summary>Import a file</summary>
    <p class="destination"></p>
    <fieldset>
      <label>Source and format<select><option value="">Choose a source</option></select></label>
      <p class="scope"></p>
      <label>Export file<input type="file" disabled></label>
      <div class="import-feedback">
        <div class="proposed"></div>
        <p role="status"></p>
      </div>
      <button class="preview" disabled>Preview import</button>
      <button class="save" hidden>Save import</button>
      <button class="cancel" hidden>Clear</button>
    </fieldset>`;
  const find = s => details.querySelector(s);
  const group = find('fieldset');
  const select = find('select'), input = find('input');
  const summary = find('.proposed'), message = find('[role=status]');
  const preview = find('.preview'), save = find('.save'), cancel = find('.cancel');
  const destination = new URL(API, location.href);
  const local = ['localhost', '127.0.0.1', '[::1]'].includes(destination.hostname);
  const note = find('.destination');
  note.textContent = `Preview and save each send the full file to ${destination.origin}. No model calls. Up to 16 MiB. Use the CLI for larger files.`;
  if (!local) {
    note.classList.add('archive-warning');
    note.textContent += destination.protocol === 'https:' ? ' This is a remote server.' : ' This server is off-device and uses plain HTTP.';
  }
  for (const [id, [label]] of Object.entries(formats)) select.add(new Option(label, id));
  let approval;
  function reset(clear = false) {
    approval = null;
    if (clear) input.value = '';
    const file = input.files[0];
    preview.hidden = false;
    const zip = file && /\.zip$/i.test(file.name);
    preview.disabled = !file || !file.size || file.size > limit || !!zip;
    save.hidden = true;
    cancel.hidden = !file;
    summary.replaceChildren();
    message.textContent = zip ? 'Choose an uncompressed file. Use crumbs import-swarm locally for a Swarm ZIP.'
      : file && preview.disabled ? 'Choose a nonempty file up to 16 MiB.' : '';
    message.classList.toggle('archive-warning', !!message.textContent);
  }
  select.onchange = () => {
    input.disabled = !select.value;
    const format = formats[select.value];
    input.accept = format?.[1] || '';
    find('.scope').textContent = format?.[2] || '';
    reset(true);
  };
  input.onchange = () => reset();
  cancel.onclick = () => { reset(true); input.focus(); };
  details.ontoggle = () => { if (!details.open) reset(true); };

  async function submit(code) {
    const file = input.files[0];
    if (!file || group.disabled || file.size > limit) return;
    const source = select.value;
    group.disabled = true;
    const controls = [...document.querySelectorAll('#archive .archive-update button:enabled')];
    controls.forEach(b => { b.disabled = true; });
    message.textContent = code ? 'Saving observations…' : 'Checking file against this archive…';
    message.classList.remove('archive-warning');
    const headers = { 'Content-Type': 'application/octet-stream' };
    if (code) headers['X-Crumbs-Confirm'] = code;
    try {
      // A Swarm ZIP can include private account files and photos. Keep it
      // off the configured server even if somebody renamed it to .json.
      const prefix = await file.slice(0, 2).text();
      if (file !== input.files[0] || !details.isConnected) return;
      if (prefix === 'PK') {
        reset();
        preview.disabled = true;
        message.textContent = 'Choose an uncompressed file. Use crumbs import-swarm locally for a Swarm ZIP.';
        message.classList.add('archive-warning');
        return;
      }
      const response = await apiFetch('/v1/imports/file?source=' + encodeURIComponent(source), {
        method: 'POST', headers, body: file, redirect: 'error',
      });
      if (!response.ok) throw response;
      const result = await response.json();
      if (!details.isConnected) return;
      if (code && result.state === 'saved') return reload('file', result);
      if (file !== input.files[0] || result.state !== 'preview' || source !== result.source) return;
      describe(summary, result);
      approval = result.confirm;
      preview.hidden = !!approval;
      save.hidden = !approval;
      message.textContent = approval ? 'Preview only. Save these changes to your archive?' : 'Nothing new to save.';
    } catch (error) {
      if (file !== input.files[0]) return;
      reset();
      const errors = {
        400: 'File unreadable or conflicting. Check the selected source and export format.',
        401: 'Owner access required.', 403: 'Owner access required.',
        409: 'Archive busy or preview out of date. Preview again when updates finish.',
        413: 'File too large. Use the CLI for this export.',
      };
      message.textContent = errors[error.status] || (code
        ? 'Save could not be verified. Refresh Status and inspect import batches before retrying.'
        : 'Preview unavailable. Check the Crumbs API and retry.');
      message.classList.add('archive-warning');
    } finally {
      group.disabled = false;
      controls.forEach(b => { b.disabled = false; });
      if (approval) save.focus();
    }
  }
  preview.onclick = () => submit(null);
  save.onclick = () => { if (approval) submit(approval); };
  group.disabled = data.rebuild?.state === 'running' || data.checkin_sync?.state === 'running';
  if (saved) {
    details.open = true;
    describe(summary, saved);
    message.textContent = 'Import saved. Open History again to see current source records.';
    if (data.stale.length) summary.append(reviewPending());
  }
  return details;
}
