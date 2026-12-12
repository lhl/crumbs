import { apiFetch } from './api.js';
import { fileImport } from './file-import.js';

const $ = (id) => document.getElementById(id);
const amount = (value) => value.toLocaleString();
const roles = { decision: 'Photo classification', vision: 'Photo reading', general: 'Ask agent' };

function element(tag, text, className = '') {
  return Object.assign(document.createElement(tag), { textContent: text, className });
}

function metric(title, count, detail = '') {
  const row = element('div', '', 'archive-row');
  const label = element('div', title);
  if (detail) label.append(element('small', detail));
  row.append(label, element('strong', count));
  return row;
}

function bytes(value) {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index++;
  }
  return `${value.toLocaleString(undefined, { maximumFractionDigits: 2 })} ${units[index]}`;
}

function storage() {
  const box = element('details', '', 'archive-storage');
  const body = element('div', '');
  const message = element('p', '');
  message.setAttribute('role', 'status');
  box.append(element('summary', 'Storage and backups'), message, body);
  let request = 0;
  box.ontoggle = async () => {
    const current = ++request;
    body.replaceChildren();
    if (!box.open) return;
    message.textContent = 'Checking the server’s database and analysis copies…';
    try {
      const response = await apiFetch('/v1/storage');
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (current !== request || !box.isConnected) return;
      const directories = { default: 'Default archive', shisa: 'Shisa archive', custom: 'Custom data directory' };
      message.textContent = `${directories[data.data_directory]} on the server${data.separate_database ? ' · separate database path' : ''}`;
      body.append(metric('Database', bytes(data.database_bytes), 'Live SQLite pages'),
        metric('Analysis copies', bytes(data.analysis_bytes), `${amount(data.analysis_referenced)} referenced JPEGs`),
        metric('Free for backups', bytes(data.destination_free_bytes), 'Default backup destination'));
      if (data.analysis_unavailable) {
        body.append(element('p', `${amount(data.analysis_unavailable)} analysis copies unavailable. Check with crumbs verify-photos before including images.`, 'archive-warning'));
      } else {
        body.append(metric('Estimate with images', bytes(data.analysis_bytes + data.database_bytes)));
      }
      if (!data.database_fits_estimate) {
        body.append(element('p', 'Low space for a database backup. Choose another destination.', 'archive-warning'));
      } else if (data.with_analysis_fits_estimate === false) {
        body.append(element('p', 'Space looks sufficient for the database alone. Choose a larger destination to include images.', 'archive-warning'));
      }
      if (data.same_volume) body.append(element('p', 'The default destination shares the database volume. Keep an independent copy on another device.'));
      body.append(element('p', 'Actual space depends on compaction and filesystem overhead. Original photos and credentials are excluded.'),
        element('p', 'On the server, use crumbs storage DIRECTORY to check another destination. Use crumbs backup DIRECTORY to copy the database. Add --with-analysis to include the JPEGs.'));
    } catch {
      if (current !== request) return;
      body.replaceChildren();
      message.textContent = 'Could not read storage. Check owner access and reopen this section.';
    }
  };
  return box;
}

const stages = {
  tz: 'photo times', group: 'stops', trips: 'home periods and trips', moments: 'moments', stays: 'GPS stays',
  segments: 'trip legs', correlate: 'stay links', 'place-links': 'venue identities',
  candidates: 'place candidates', reconcile: 'place matches',
};

function reviewPending() {
  const pending = element('button', 'Review pending stages');
  pending.onclick = () => {
    const target = document.querySelector('#archive .archive-rebuild button');
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: 'center' });
  };
  return pending;
}

function updateControls(kind, data, reload) {
  const sync = kind === 'sync';
  const initial = sync ? data.checkin_sync : data.rebuild;
  const other = sync ? data.rebuild : data.checkin_sync;
  const endpoint = sync ? '/v1/sync/foursquare' : '/v1/rebuild';
  const box = element('div', '', `archive-update archive-${kind}`);
  const note = element('p', sync
    ? 'Contacts Foursquare using the server’s credential. Adds your check-ins to this archive. The first sync reads all available history. No model calls.'
    : 'Updates stale stages using stored evidence. Stops and trip IDs may change. No imports, network lookups or model calls.');
  const button = element('button', sync ? 'Sync Foursquare' : 'Rebuild locally');
  button.hidden = !sync && !data.stale.length && initial.state !== 'running';
  note.hidden = button.hidden;
  const message = element('p', '');
  message.setAttribute('role', 'status');
  box.append(note, button, message);

  function show(result) {
    button.disabled = result.state === 'running' || other?.state === 'running';
    message.classList.toggle('archive-warning', result.state === 'failed');
    if (result.state === 'done') {
      message.textContent = sync
        ? `Last web sync · ${amount(result.read)} read · ${amount(result.new)} new · ${amount(result.changed)} updated`
        : `Last web rebuild · ${result.completed.length} stages completed`;
    } else if (result.state === 'failed') {
      message.textContent = result.error;
    } else if (result.state === 'running' && sync) {
      message.textContent = `Syncing… ${amount(result.read)} read` +
        (result.reported == null ? '' : ` · ${amount(result.reported)} reported`);
    } else if (result.state === 'running') {
      message.textContent = `Rebuilding ${stages[result.stage] || 'local history'}… · ${result.completed.length} completed`;
    }
  }

  function unavailable() {
    show({ state: 'failed', error: 'Update status unavailable. Refresh Status to check before retrying.' });
  }

  async function watch() {
    if (!box.isConnected || !button.disabled) return;
    try {
      const r = await apiFetch(endpoint);
      if (!r.ok) throw new Error();
      const result = await r.json();
      if (!box.isConnected || !button.disabled) return;
      if (result.state !== 'running') return reload(kind);
      show(result);
      setTimeout(watch, 1200);
    } catch {
      if (box.isConnected && button.disabled) unavailable();
    }
  }

  button.onclick = async () => {
    document.querySelectorAll('#archive .archive-update button, #archive .file-import fieldset').forEach(b => { b.disabled = true; });
    show({ state: 'running', read: 0, completed: [] });
    setTimeout(watch, 1200);
    try {
      const r = await apiFetch(endpoint, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scope: sync ? 'checkins' : 'derived' }),
      });
      if (!box.isConnected) return;
      if (r.ok || [409, 500, 502].includes(r.status)) reload(kind);
      else unavailable();
    } catch {
      if (box.isConnected) unavailable();
    }
  };
  show(initial);
  if (sync && initial.state === 'done' && data.stale.length && data.rebuild && other.state !== 'running') {
    box.append(reviewPending());
  }
  if (initial.state === 'running') setTimeout(watch, 1200);
  return box;
}

function importHistory(sources) {
  const units = {
    photos: 'photos', alternate_paths: 'alternate paths', gps_points: 'GPS points',
    checkin_versions: 'check-in versions', plan_versions: 'plan versions', flight_versions: 'flight versions',
    place_credits: 'place credits', scans: 'SAM scans', boxes: 'region boxes',
    timeline_estimates: 'Timeline estimates',
  };
  const count = (n, label) => `${amount(n)} ${n === 1 ? label.replace(/boxes$/, 'box').replace(/s$/, '') : label}`;
  const details = element('details', '', 'archive-imports');
  const filter = document.createElement('select');
  filter.setAttribute('aria-label', 'Import source');
  filter.add(new Option('All sources', ''));
  for (const source of sources) filter.add(new Option(source.title, source.key));
  const items = document.createElement('div');
  const note = element('p', '');
  note.setAttribute('role', 'status');
  const more = element('button', 'Older imports');
  more.hidden = true;
  details.append(element('summary', 'Inspect import batches'),
    element('p', 'Each batch shows what it retained and the dates of its current events. Duplicate records may belong to an earlier batch. The start time does not guarantee completion.'),
    filter, items, note, more);
  let request = 0, cursor = null;
  async function load(before = null) {
    const current = ++request;
    const params = new URLSearchParams();
    if (filter.value) params.set('source', filter.value);
    if (before != null) params.set('before', before);
    else items.replaceChildren();
    note.textContent = 'Reading import batches…';
    more.hidden = true;
    try {
      const response = await apiFetch('/v1/imports?' + params);
      if (!response.ok) throw new Error();
      const page = await response.json();
      if (current !== request || !details.isConnected) return;
      for (const batch of page.items) {
        const row = element('article', '');
        row.append(element('b', `#${batch.id} · ${batch.title}`));
        if (batch.started_utc) row.append(element('small', `Started ${batch.started_utc} UTC`));
        const counts = Object.entries(batch.retained).map(([key, n]) => count(n, units[key] || key));
        row.append(element('small', counts.join(' · ') || 'No rows retained'));
        if (batch.events) {
          const span = [batch.first_day, batch.last_day !== batch.first_day && batch.last_day].filter(Boolean);
          const dates = span.join(' to ');
          row.append(element('small', [count(batch.events, 'current events'), dates,
            batch.undated && `${amount(batch.undated)} undated`].filter(Boolean).join(' · ')));
        }
        items.append(row);
      }
      cursor = page.next_before;
      note.textContent = items.childElementCount ? '' : 'No import batches for this source.';
      more.hidden = cursor == null;
    } catch {
      if (current !== request) return;
      note.textContent = 'Could not read import history. Close and reopen this section to retry.';
      more.hidden = before == null;
    }
  }
  details.ontoggle = () => { if (details.open) load(); };
  filter.onchange = () => load();
  more.onclick = () => load(cursor);
  return details;
}

function report(body, data, reload, saved) {
  const { counts, pending, stale, unfinished_runs: issues, foursquare, remote_roles: remote } = data;
  const summary = element('div', '', 'archive-overview');
  for (const [key, title] of [['media_items', 'Photos'], ['visits', 'Stops'], ['trips', 'Trips'], ['stays', 'GPS stays']]) {
    const group = element('div', '');
    group.append(element('strong', amount(counts[key])), element('small', title));
    summary.append(group);
  }
  body.replaceChildren(summary, element('h2', 'Processing'));
  if (stale.length) {
    const line = element('p', `Refresh needed for ${stale.map((name) => stages[name] || name).join(', ')}.`, 'archive-warning');
    if (!data.rebuild) line.append(element('code', 'crumbs run --no-inference'));
    body.append(line);
  }
  if (data.rebuild && (stale.length || data.rebuild.state !== 'idle')) {
    body.append(updateControls('rebuild', data, reload));
  }
  for (const issue of issues) body.append(element('p', `${issue.stage} · ${issue.status} · check crumbs runs`, 'archive-warning'));
  for (const [role, title, key] of [['decision', 'Classified', 'classify'], ['vision', 'Photos read', 'extract'], ['embed', 'Visual embeddings', 'embed']]) {
    const total = role === 'decision' ? counts.current_classification : role === 'vision' ? counts.current_extraction : counts.active_embeddings;
    body.append(metric(title, amount(total), pending[key] ? `${amount(pending[key])} pending` : 'No pending work'));
  }
  body.append(metric('Photo descriptions', amount(counts.descriptions), `${amount(counts.captions)} with captions · optional`));
  body.append(metric('Stored moments', amount(counts.current_moments), 'Timed photo groups within stops'));
  body.append(element('h2', 'Models and privacy'));
  for (const [key, label] of Object.entries(roles)) {
    const batch = data.batch?.[key];
    const note = batch?.servers > 1 ? ` · ${batch.servers} batch servers, ${batch.remote} remote` : '';
    const line = metric(label, remote.includes(key) ? 'Remote' : 'Local address', data.models[key] + note);
    if (remote.includes(key) || batch?.remote) line.classList.add('archive-warning');
    body.append(line);
  }
  if (data.selected_evidence.some((name, i) => name !== data.models[['decision', 'vision'][i]])) {
    body.append(element('p', `Using stored results from ${data.selected_evidence.join(' and ')}.`));
  }
  body.append(element('p', 'Remote models receive inputs off this server. A local address can also forward requests through a proxy. This report reads configuration and stored data only.'));
  body.append(storage());
  body.append(element('h2', 'Sources'), fileImport(data, reload, saved, reviewPending), importHistory(data.sources));
  for (const source of data.sources) {
    const detail = [source.evidence, source.latest_import && `Import recorded ${source.latest_import} UTC`].filter(Boolean).join(' · ');
    body.append(metric(source.title, amount(source.records), detail));
    if (source.key === 'foursquare' && data.checkin_sync) {
      body.append(updateControls('sync', data, reload));
    }
    if (source.key !== 'foursquare' || !foursquare) continue;
    const total = foursquare.latest_reported == null ? '' : ` · ${amount(foursquare.latest_reported)} reported`;
    body.append(element('p', `Last completed sync ${foursquare.completed_at} UTC${total}`));
    const full = foursquare.last_full;
    if (full) {
      let note = `Full scan on ${full.completed_at} UTC read ${amount(full.readable)} check-ins.`;
      if (full.reported != null) note += ` Foursquare reported ${amount(full.reported)}.`;
      if (full.reported_but_unavailable) note += ` ${amount(full.reported_but_unavailable)} were unavailable.`;
      body.append(element('p', note, full.reported_but_unavailable ? 'archive-warning' : ''));
    }
  }
  body.append(element('p', 'Run crumbs sources in the terminal for import and sync commands.'));
}

export function createStatus() {
  const dialog = $('archive');
  const content = $('archive-content');
  const refresh = $('archive-refresh');
  let request = 0;
  async function load(focus = '', saved = null) {
    const version = ++request;
    refresh.disabled = true;
    content.textContent = 'Checking your archive…';
    try {
      const r = await apiFetch('/v1/status');
      if (version !== request) return;
      if (r.status === 401 || r.status === 403) {
        content.textContent = 'Owner access required. Check your API token.';
        return;
      }
      if (!r.ok) throw new Error();
      const data = await r.json();
      if (version === request) {
        report(content, data, load, saved);
        if (focus === 'file') {
          const box = content.querySelector('.file-import');
          box.querySelector('summary').focus({ preventScroll: true });
          box.scrollIntoView({ block: 'center' });
        }
        if (focus === 'sync' || focus === 'rebuild') {
          const box = content.querySelector(`.archive-${focus}`);
          if (box && focus === 'rebuild' && data.rebuild.state === 'done' && !data.stale.length) {
            const restart = element('button', 'Reload app with updated history');
            restart.onclick = () => location.reload();
            box.append(restart);
          }
          box?.querySelector('button:not([hidden])')?.focus({ preventScroll: true });
          box?.scrollIntoView({ block: 'center' });
        }
      }
    } catch {
      if (version === request) content.textContent = 'Could not load archive status. Check that crumbs serve is running.';
    } finally {
      if (version === request) refresh.disabled = false;
    }
  }
  $('btn-status').addEventListener('click', () => {
    dialog.showModal();
    load();
  });
  $('archive-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => {
    request++;
    content.replaceChildren();
    dialog.scrollTop = 0;
  });
  refresh.addEventListener('click', () => load());
  pollHealth();
}

function pollHealth() {
  const toggle = $('ask-agent');
  let preference = null;
  let scope = null;
  let checking = false;
  toggle.addEventListener('change', () => { preference = toggle.checked; });
  const pill = (id, cls, text, title = '') => {
    Object.assign($(id), { className: `pill ${cls}`, textContent: text, title });
  };

  async function check() {
    if (checking || document.hidden) return;
    checking = true;
    let g = null;
    let remote = [];
    try {
      const r = await apiFetch('/v1/health');
      if (!r.ok) throw new Error();
      const d = await r.json();
      if (!d.counts) {
        pill('api-status', 'warn', 'Owner access required', 'Check your API token');
      } else {
        pill('api-status', 'ok', 'API ✓', `${amount(d.counts.media_items)} photos`);
        g = d.glimmer;
        remote = d.remote_roles?.filter((role) => role === 'general' || role === 'vision') ?? ['unknown'];
      }
    } catch {
      pill('api-status', 'down', 'API offline', 'Start crumbs serve');
    } finally {
      checking = false;
    }
    const ready = g?.state === 'ready';
    if (!g) pill('glimmer-status', 'unknown', 'Ask model ?');
    else if (ready) pill('glimmer-status', 'ok', 'Ask model ✓', `${g.model || 'Ready'} · ${g.latency_ms} ms · checked ${g.checked_at}`);
    else pill('glimmer-status', g.state === 'loading' ? 'warn' : 'down', `Ask model ${g.state}`);
    const nextScope = g ? JSON.stringify([remote, g.model]) : scope;
    if (scope !== nextScope) preference = null;
    scope = nextScope;
    toggle.disabled = !ready;
    toggle.checked = ready && (preference ?? remote.length === 0);
    const notes = [];
    if (remote.includes('general')) notes.push('The agent sends questions and lookup results to a remote model.');
    if (remote.includes('vision')) notes.push('The agent may send photos to a remote vision model.');
    if (remote.includes('unknown')) notes.push('This API does not report whether models are remote.');
    if (!ready) notes.push('Ask uses the built-in parser while the model is unavailable.');
    $('agent-note').textContent = notes.length ? ' ' + notes.join(' ') : '';
  }
  check();
  setInterval(check, 15000);
  document.addEventListener('visibilitychange', check);
}
