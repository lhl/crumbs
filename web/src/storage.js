import { API, apiFetch } from './api.js';
import { element, metric } from './archive-elements.js';

function bytes(value) {
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
  let index = 0;
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024;
    index++;
  }
  return `${value.toLocaleString(undefined, { maximumFractionDigits: 2 })} ${units[index]}`;
}

function receipt(record) {
  const result = element('div', '', 'backup-receipt');
  result.append(element('strong', `Verified database · ${bytes(record.database_bytes)}`),
    element('small', `${record.photos.toLocaleString()} photo records · images excluded`),
    element('code', `backups/${record.snapshot}`));
  return result;
}

function backupControls(plan, refresh) {
  const box = element('section', '', 'backup-controls');
  if (plan.last_verified) {
    box.append(element('small', 'Last web backup this server session'), receipt(plan.last_verified));
  }
  if (plan.state === 'failed') box.append(element('p', 'The most recent backup attempt failed.', 'archive-warning'));
  const check = element('button', 'Refresh storage');
  check.onclick = refresh;
  if (plan.state === 'running') {
    box.append(element('p', 'Creating and verifying a database backup…'), check);
    return box;
  }
  if (!plan.confirmation) {
    box.append(element('p', `A server backup needs ${bytes(plan.required_free_bytes)} free, including space for other writes. Check another destination with the CLI.`, 'archive-warning'), check);
    return box;
  }
  const review = element('button', 'Review database backup');
  const panel = element('div', '', 'backup-review');
  const confirm = element('button', 'Create database backup', 'primary');
  const cancel = element('button', 'Cancel');
  const status = element('p', '');
  status.setAttribute('role', 'status');
  panel.hidden = true;
  panel.append(element('strong', 'Back up this database?'),
    element('p', `Save a private copy in the backups folder on ${new URL(API, location.href).origin}. It includes location history, stored model readings and owner decisions. Images and API credentials are excluded.`),
    element('p', `The server checks for ${bytes(plan.required_free_bytes)} free, including space for other writes. Closing this window won’t stop a backup once started.`),
    confirm, cancel);
  box.append(review, panel, status);
  review.onclick = () => {
    review.hidden = true;
    panel.hidden = false;
    cancel.focus({ preventScroll: true });
    panel.scrollIntoView({ block: 'nearest' });
  };
  cancel.onclick = () => {
    panel.hidden = true;
    review.hidden = false;
    review.focus();
  };
  confirm.onclick = async () => {
    if (confirm.disabled) return;
    confirm.disabled = true;
    panel.remove();
    status.textContent = 'Creating and verifying the backup on the server…';
    try {
      const response = await apiFetch('/v1/backups', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ scope: 'database', confirmation: plan.confirmation }),
        signal: AbortSignal.timeout(300000),
      });
      if (response.status === 409) {
        status.textContent = 'Another update started or this request was already used. Refresh storage before retrying.';
      } else if (response.status === 507) {
        status.textContent = 'Insufficient space on the server. Check another destination using crumbs storage DIRECTORY.';
      } else {
        if (!response.ok) throw new Error();
        const saved = await response.json();
        if (!saved.verified || saved.analysis_included) throw new Error();
        status.textContent = 'Backup complete. Refresh storage for current free space.';
        box.replaceChildren(status, receipt(saved));
      }
    } catch {
      status.textContent = 'Could not confirm the backup. Refresh storage to check the latest result before retrying.';
    }
    if (!box.isConnected) return;
    box.append(check);
    check.focus({ preventScroll: true });
    box.scrollIntoView({ block: 'nearest' });
  };
  return box;
}

export function storage() {
  const box = element('details', '', 'archive-storage');
  const body = element('div', '');
  const message = element('p', '');
  message.setAttribute('role', 'status');
  box.append(element('summary', 'Storage and backups'), message, body);
  let request = 0;
  async function load() {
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
        metric('Analysis copies', bytes(data.analysis_bytes), `${data.analysis_referenced.toLocaleString()} referenced JPEGs`),
        metric('Free for backups', bytes(data.destination_free_bytes), 'At last storage check'));
      if (data.analysis_unavailable) {
        body.append(element('p', `${data.analysis_unavailable.toLocaleString()} analysis copies unavailable. Check with crumbs verify-photos before including images.`, 'archive-warning'));
      } else {
        body.append(metric('Estimate with images', bytes(data.analysis_bytes + data.database_bytes)));
      }
      if (!data.database_fits_estimate) {
        body.append(element('p', 'Low space for a database backup. Choose another destination.', 'archive-warning'));
      } else if (data.with_analysis_fits_estimate === false) {
        body.append(element('p', 'Space looks sufficient for the database alone. Choose a larger destination to include images.', 'archive-warning'));
      }
      if (data.same_volume) body.append(element('p', 'The default destination shares the database volume. Keep an independent copy on another device.'));
      if (data.database_backup) body.append(backupControls(data.database_backup, () => {
        box.querySelector('summary').focus();
        load();
      }));
      body.append(element('p', 'Actual space depends on compaction and filesystem overhead. Original photos and credentials are excluded.'),
        element('p', 'On the server, use crumbs storage DIRECTORY to check another destination. Use crumbs backup DIRECTORY to copy the database. Add --with-analysis to include the JPEGs.'));
    } catch {
      if (current !== request) return;
      body.replaceChildren();
      message.textContent = 'Could not read storage. Check owner access and reopen this section.';
    }
  }
  box.ontoggle = load;
  return box;
}
