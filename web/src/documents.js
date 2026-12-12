// Fetch saved fields only on explicit request. Never fetch a document thumbnail.
import { apiFetch } from './api.js';

const kinds = {
  boarding_pass: 'Boarding pass', train_ticket: 'Train ticket',
  lodging_confirmation: 'Lodging confirmation', receipt: 'Receipt',
};
const basis = {
  'flight-route-day': 'Flight, route and departure date',
  'train-route-service': 'Stations, departure date and train number',
  'train-route-time': 'Stations, departure date and minute',
  'property-dates': 'Property and both dates',
  'merchant-day-time': 'Merchant and local date',
};
const provider = { tripit: 'TripIt', flighty: 'Flighty', foursquare: 'Foursquare', msgvault: 'Booking email' };
const el = (tag, text, className = '') => Object.assign(document.createElement(tag), { textContent: text, className });

function card(item, showPhoto) {
  const article = document.createElement('article');
  const f = item.fields;
  article.append(el('b', kinds[f.kind] || 'Document type unknown'));
  const details = [f.business, f.service];
  if (f.origin || f.destination) details.push(`${f.origin || '?'} → ${f.destination || '?'}`);
  if (f.kind) details.push(f.date || 'Date unknown');
  if (f.checkout) details.push('Checkout ' + f.checkout);
  if (f.time) details.push(f.time);
  if (details.some(Boolean)) article.append(el('p', details.filter(Boolean).join(' · ')));
  if (!item.candidates.length) article.append(el('small', 'No matching record found'));
  for (const link of item.candidates) {
    const note = el('div', '', 'document-source');
    const gap = link.gap_seconds == null ? '' : ` · ${Math.round(link.gap_seconds / 60)} min apart`;
    note.append(el('strong', `Possible match · ${provider[link.provider]}`), el('small', basis[link.basis] + gap));
    for (const record of link.records) {
      const end = record.ends_at ? ' → ' + record.ends_at : '';
      note.append(el('div', `${record.name} · ${record.starts_at}${end}`));
    }
    article.append(note);
  }
  if (item.candidate_count > item.candidates.length) {
    article.append(el('small', `Showing 8 of ${item.candidate_count} possible matches`));
  }
  const view = el('button', `View private photo ${item.media_id}`);
  view.onclick = () => showPhoto(item);
  article.append(view);
  return article;
}

export function documentBrowser(content, showPhoto) {
  const box = el('details', '', 'document-browser');
  box.innerHTML = `<summary>Private document readings</summary>
    <p>These are model estimates. Check the photo before relying on them.
      A possible match cannot verify a trip or purchase. Opening a photo can reveal personal details.</p>
    <div role="status"></div><div class="document-list"></div>`;
  content.append(box);
  const status = box.querySelector('[role=status]');
  const list = box.querySelector('.document-list');
  let serial = 0;

  async function load(offset = 0) {
    const id = ++serial;
    list.replaceChildren();
    status.textContent = 'Checking saved readings…';
    try {
      const response = await apiFetch(`/v1/documents?offset=${offset}`);
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (id !== serial || !box.isConnected || !box.open) return;
      if (!data.readings) {
        status.textContent = `No readings saved for ${data.model}. Use crumbs read-documents with individual photo IDs and the same profile.`;
        return;
      }
      status.textContent = data.items.length
        ? `${offset + 1}–${offset + data.items.length} of ${data.readings} · ${data.model} · latest readings first`
        : 'No readings on this page. Reopen to refresh.';
      for (const item of data.items) list.append(card(item, showPhoto));
      for (const [label, target] of [['Newer readings', data.previous], ['Older readings', data.next]]) {
        if (target == null) continue;
        const button = el('button', label);
        button.onclick = () => {
          box.querySelector('summary').focus();
          load(target);
        };
        list.append(button);
      }
    } catch {
      if (id === serial) status.textContent = 'Could not load saved readings. Reopen to try again.';
    }
  }
  box.ontoggle = () => {
    serial++;
    list.replaceChildren();
    status.textContent = '';
    if (box.open) load();
  };
}
