// Only load check-in names and times for a plan the owner has expanded.
import { apiFetch } from './api.js';
import { localTime } from './checkins.js';

function line(parent, tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  parent.append(node);
  return node;
}

function group(panel, label, matches) {
  const { total, items } = matches;
  const show = total > items.length ? ` · showing ${items.length}` : '';
  const block = document.createElement('div');
  block.className = 'plan-window';
  line(block, 'strong', `${label} · ${total} check-in${total === 1 ? '' : 's'}${show}`);
  for (const item of items) {
    const title = [item.name || 'Unknown venue', item.category].filter(Boolean).join(' · ');
    const row = line(block, 'div', title);
    const detail = item.gap_seconds != null
      ? `${Math.round(item.gap_seconds / 60)} min gap`
      : item.names_agree == null ? 'Name unavailable' : item.names_agree ? 'Names agree' : 'Names differ';
    line(row, 'small', localTime(item));
    line(row, 'small', `${item.distance_m.toLocaleString()} m away · ${detail}`);
  }
  panel.append(block);
}

function show(panel, data) {
  const info = data.nearby_checkins;
  const flight = data.kind === 'flight';
  if (!info) {
    panel.textContent = flight
      ? 'Comparison unavailable. This needs a non-tentative flight with known airports and complete times.'
      : 'Comparison unavailable. This needs a matching TripIt check-in and checkout with locations and dates.';
    return;
  }
  panel.replaceChildren();
  if (flight) {
    line(panel, 'div', `Foursquare · Within ${info.radius_m / 1000} km of each airport and ${info.hours} h of ${info.basis} times. Boarding unverified.`);
    group(panel, `Before departure · ${info.origin}`, info.before);
    group(panel, `After arrival · ${info.destination}`, info.after);
  } else {
    line(panel, 'div', `Foursquare · Lodging within ${info.radius_m} m of the planned check-in. Proximity alone cannot verify a stay.`);
    group(panel, `${info.arrival} to ${info.departure}`, info);
    if (info.total) line(panel, 'small', `${info.name_matches} of ${info.total} match the planned name after normalization.`);
  }
}

export function planCheckins(row, plan, stay = null) {
  if (plan.kind !== 'flight' && !(plan.provider === 'tripit' && ['lodging_in', 'lodging_out'].includes(plan.kind))) return;
  const details = document.createElement('details');
  details.className = 'plan-checkins';
  line(details, 'summary', 'Compare nearby check-ins');
  const panel = line(details, 'div', '');
  panel.setAttribute('role', 'status');
  let request;
  details.ontoggle = async () => {
    request?.abort();
    panel.replaceChildren();
    if (!details.open) return;
    request = new AbortController();
    const { signal } = request;
    panel.textContent = 'Checking Foursquare history…';
    try {
      const response = await apiFetch(`/v1/plans/${plan.provider}/${plan.id}/checkins`, { signal });
      if (!response.ok && response.status !== 404) throw new Error();
      const data = response.ok ? await response.json() : null;
      if (signal.aborted || !details.isConnected || !details.open) return;
      const keys = stay ? ['provider', 'kind', 'id', 'name'] : ['provider', 'kind', 'id', 'status', 'starts_at', 'ends_at', 'starts_utc', 'ends_utc',
        'name', 'origin', 'destination', 'diverted_to', 'flight_number'];
      const pair = data?.nearby_checkins;
      const changed = stay && (!pair || pair.arrival !== stay.arrival || pair.departure !== stay.departure
        || pair.events?.join(',') !== stay.events.join(','));
      if (!data || changed || keys.some(k => plan[k] !== data[k])) {
        panel.textContent = 'This plan changed. Refresh History to see the latest record.';
        return;
      }
      show(panel, data);
    } catch {
      if (!signal.aborted && details.isConnected && details.open) {
        panel.textContent = 'Unable to load check-ins. Close and reopen to try again.';
      }
    }
  };
  row.append(details);
}
