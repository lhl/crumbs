// Literal search uses stored evidence. Related readings use a local text encoder.
import { setImg } from './api.js';
import { keyframes } from './videos.js';
import { clockEvidence } from './photo-clock.js';
import { createClockEditor } from './clock-editor.js';

export function photoBrowser({ tools, content, panel, status, read, push, esc, showPhotos }) {
  const editClock = createClockEditor();
  let filter;
  function button(label, handler) {
    const b = document.createElement('button');
    b.textContent = label;
    b.type = 'button';
    b.onclick = handler;
    return b;
  }

  async function results(current, top = 0) {
    const form = tools.querySelector('.photo-search');
    const scope = form.querySelector('select');
    const input = form.querySelector('[type=search]');
    const group = form.querySelector('[type=checkbox]');
    const semantic = current.scope === 'related';
    group.closest('label').hidden = semantic;
    input.placeholder = semantic ? 'Describe a dish or scene' : 'Caption, label, text, dish or date';
    if (semantic && !current.q) {
      filter = current;
      status.textContent = 'Enter a phrase to find related dish readings and captions across languages.';
      content.replaceChildren();
      input.focus();
      return;
    }
    const request = read(current, '/v1/photos');
    if (semantic) {
      content.replaceChildren();
      status.textContent = 'Finding related readings… The local model may take a moment to load on the first search.';
    }
    const page = await request;
    if (!page || scope.value !== current.scope) return;
    scope.querySelector('[value=related]').hidden = !page.related_available;
    filter = current;
    const { items, total, matched, offset, next, previous } = page;
    const note = current.scope === 'privacy'
      ? 'Possible privacy cues only. Always check before sharing.'
      : 'Captions, text and labels are model readings.';
    const range = items.length ? `${offset + 1}–${offset + items.length} of ${total.toLocaleString()}` : 'No matches';
    const folded = matched > total ? ` · ${matched.toLocaleString()} photos including similar shots` : '';
    if (page.related) {
      const { expected, indexed } = page.related;
      const count = total === 1 ? '1 related reading' : `${total} related readings`;
      const missing = indexed < expected ? ' Some readings are missing. Run crumbs index-text to update.' : '';
      status.textContent = `${count} · Closest by meaning, excluding literal matches. Similarity can be misleading.${missing}`;
    } else status.textContent = `${range}${folded} · ${note}`;
    const grid = document.createElement('div');
    grid.className = 'photo-results';
    content.replaceChildren(grid);
    for (const [i, p] of items.entries()) {
      const cell = document.createElement('div');
      cell.className = 'photo-match';
      const when = p.captured_local?.slice(0, p.precision === 'day' ? 10 : 16) || 'Undated';
      const image = button('', () => showPhotos({ evidence: { photos: items } }, i));
      image.setAttribute('aria-label', `Open photo ${p.media_id} · ${when}`);
      image.innerHTML = '<img alt="">';
      setImg(image.firstChild, p.media_id, 'thumb');
      const text = document.createElement('div');
      text.innerHTML = `<b>${esc(when)}</b>
        <small>Photo ${p.media_id} · ${esc(p.category || 'unclassified')}</small>
        ${p.precision === 'second' ? `<small>${esc(clockEvidence(p))}</small>` : ''}
        ${p.caption ? `<p>${esc(p.caption)}</p>` : ''}
        ${p.snippets.map(s => `<small><b>${esc(s.field)}</b> · ${esc(s.value)}</small>`).join('')}`;
      cell.append(image, text);
      if (p.related) {
        const r = p.related;
        const match = document.createElement('div');
        match.className = 'related-reading';
        const count = r.photos === 1 ? '' : ` · ${r.photos.toLocaleString()} photos`;
        match.innerHTML = `<small>${esc(r.field)} · model reading</small>
          <strong>${esc(r.value)}</strong><small>Cosine ${r.cosine.toFixed(3)}${count}</small>`;
        text.prepend(match);
        if (r.value.length <= input.maxLength) {
          cell.append(button('Find this text', () => {
            input.value = r.value;
            scope.value = 'all';
            group.checked = false;
            form.requestSubmit();
          }));
        }
      }
      for (const clip of p.paired_videos || []) cell.append(keyframes(clip, true));
      if (p.burst) {
        const { photos, minimum } = p.burst;
        const view = button(`View ${photos.length} shots`, () => showPhotos({ evidence: { photos } }, 0));
        view.title = `Within a minute · lowest visual similarity ${minimum.toFixed(3)}`;
        cell.append(view);
      }
      if (p.saved_offset || (p.precision === 'second' && p.tz_source !== 'exif-offset')) {
        cell.append(editClock(p));
      }
      if (p.visit_id) {
        cell.append(button('See evidence', () => push('visit', p.visit_id, `Photo ${p.media_id} · Visit evidence`)));
      } else if (p.captured_local) {
        const day = p.captured_local.slice(0, 10);
        cell.append(button('See day', () => push('day', day, day)));
      }
      grid.append(cell);
    }
    const pages = document.createElement('div');
    pages.className = 'result-pages';
    if (previous != null) pages.append(button('Previous photos', () => results({ ...filter, offset: previous })));
    if (next != null) pages.append(button('Next photos', () => results({ ...filter, offset: next })));
    content.append(pages);
    panel.scrollTop = top;
  }

  return function browse(restore) {
    const state = restore && filter || { scope: 'all', q: '', grouped: '0', offset: 0 };
    tools.innerHTML = `<form class="photo-search">
      <input type="search" aria-label="Search photos" placeholder="Caption, label, text, dish or date" maxlength="160">
      <select aria-label="Photo scope">
        <option value="all">All photos</option>
        <option value="related" hidden>Related dishes &amp; captions</option>
        <option value="text">With visible text</option>
        <option value="caption">With captions</option>
        <option value="privacy">With privacy cues</option>
        <option value="ungrouped">Outside stops</option>
        <option value="estimated">Estimated offsets</option>
        <option value="adjusted">Saved offsets</option>
        <option value="no-offset">Missing UTC offset</option>
        <option value="date-only">Date only</option>
        <option value="undated">Undated</option>
      </select><button>Search</button>
      <label><input type="checkbox"> Group similar shots</label></form>`;
    const form = tools.firstChild;
    const input = form.querySelector('input');
    const scope = form.querySelector('select');
    const group = form.querySelector('[type=checkbox]');
    input.value = state.q;
    scope.value = state.scope;
    group.checked = state.grouped === '1';
    form.onsubmit = e => {
      e.preventDefault();
      const grouped = group.checked && scope.value !== 'related' ? '1' : '0';
      results({ q: input.value.trim(), scope: scope.value, grouped, offset: 0 });
    };
    scope.onchange = () => form.requestSubmit();
    group.onchange = () => form.requestSubmit();
    return results(state, restore?.top);
  };
}

export function descriptionMarkup(description, esc) {
  if (!description) return '';
  const d = description.data;
  const rows = Object.entries(d).filter(([key, v]) =>
    key !== 'caption' && v != null && (!Array.isArray(v) || v.length));
  const source = [...new Set([description.model, description.checkpoint])].filter(Boolean);
  return `<div class="description">
    <b>Model description</b>${d.caption ? `<p>${esc(d.caption)}</p>` : ''}
    <details><summary>Inferred cues</summary>
      ${rows.map(([key, v]) => `<small><b>${esc(key.replaceAll('_', ' '))}</b> · ${esc(
        (Array.isArray(v) ? v.join(', ') : String(v)).replaceAll('_', ' '))}</small>`).join('')}
      <small>Privacy cues can be incomplete. Check before sharing.</small>
    </details><small>${source.map(esc).join(' · ')}</small></div>`;
}
