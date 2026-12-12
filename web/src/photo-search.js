// Literal search uses stored evidence. Related readings use a local text encoder.
import { setImg } from './api.js';
import { keyframes } from './videos.js';
import { clockEvidence } from './photo-clock.js';
import { createClockEditor } from './clock-editor.js';

export function photoBrowser({ tools, content, panel, status, read, push, esc, showPhotos }) {
  const editClock = createClockEditor();
  let filter, dishList;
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
    const recurring = current.scope === 'recurring';
    group.closest('label').hidden = semantic || recurring;
    input.placeholder = semantic ? 'Describe a dish or scene' :
      recurring ? 'Words in a dish name' : 'Caption, label, text, dish or date';
    if (recurring || filter?.scope === 'recurring') content.replaceChildren();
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
    const note = {
      privacy: 'Possible privacy cues only. Always check before sharing.',
      uncertain: 'The reader returned clues despite saying it could not determine the evidence.',
      recovered: 'Some labels may be missing because the classifier stopped early.',
    }[current.scope] || 'Captions, text and labels are model readings.';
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
    const dish = page.selected_dish;
    if (dish || current.period || current.trip) {
      const bar = document.createElement('div');
      bar.className = 'result-pages';
      if (dish) bar.append(button('Back to dish names', () => {
        input.value = dishList.filter.q;
        results(dishList.filter, dishList.top);
      }));
      if (current.period || current.trip) bar.append(button('All dates and trips', () =>
        results({ scope: 'recurring', q: input.value.trim(), grouped: '0', offset: 0 })));
      grid.before(bar);
    }
    if (dish) {
      status.textContent = `${dish.name} · ${dish.dates} dates · ${range} photos · Visible dish readings`;
    } else if (recurring) {
      status.textContent = `${range} · Dish names seen on two or more dates. Model readings can’t show who ate or liked a dish.`;
    }
    const restrictions = [page.trip_name || (current.trip && 'Selected trip'), current.period].filter(Boolean);
    if (restrictions.length) status.textContent = `${restrictions.join(' · ')} · ${status.textContent}`;
    for (const [i, p] of items.entries()) {
      const cell = document.createElement('div');
      cell.className = 'photo-match';
      const when = p.captured_local?.slice(0, p.precision === 'day' ? 10 : 16) || 'Undated';
      const image = button('', () => showPhotos({ evidence: { photos: items } }, i));
      image.setAttribute('aria-label', `Open photo ${p.media_id} · ${when}`);
      image.innerHTML = '<img alt="">';
      setImg(image.firstChild, p.media_id, 'thumb');
      const text = document.createElement('div');
      if (recurring && !dish) {
        const summary = p.dish;
        text.className = 'repeated-dish';
        text.innerHTML = `<strong>${esc(summary.name)}</strong><b>${summary.dates} dates</b>
          <small>${esc(summary.first)} – ${esc(summary.latest)}</small>`;
        cell.append(image, text, button(`View ${summary.photos} photos`, () => {
          dishList = { filter: current, top: panel.scrollTop };
          input.value = current.q;
          results({ ...current, dish: summary.id, offset: 0 });
        }));
        grid.append(cell);
        continue;
      }
      text.innerHTML = `<b>${esc(when)}</b>
        <small>Photo ${p.media_id} · ${esc(p.category || 'unclassified')}</small>
        ${p.classification_recovered ? '<small>Labels recovered from a partial reply.</small>' : ''}
        ${p.precision === 'second' ? `<small>${esc(clockEvidence(p))}</small>` : ''}
        ${p.caption ? `<p>${esc(p.caption)}</p>` : ''}
        ${!p.related && p.uncertain_reading ? '<div class="reading-warning">Uncertain reading. Check text, names and dishes against the photo.</div>' : ''}
        ${p.snippets.map(s => `<small><b>${esc(s.field)}</b> · ${esc(s.value)}</small>`).join('')}`;
      cell.append(image, text);
      if (p.related) {
        const r = p.related;
        const match = document.createElement('div');
        match.className = 'related-reading';
        const count = r.photos === 1 ? '' : ` · ${r.photos.toLocaleString()} photos`;
        match.innerHTML = `<small>${esc(r.field)} · model reading</small>
          <strong>${esc(r.value)}</strong><small>Cosine ${r.cosine.toFixed(3)}${count}</small>
          ${r.uncertain_reading ? '<div class="reading-warning">Uncertain reading. Check this match against the photo.</div>' : ''}`;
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
    const unit = recurring && !dish ? 'dish names' : 'photos';
    if (previous != null) pages.append(button(`Previous ${unit}`, () => results({ ...filter, offset: previous })));
    if (next != null) pages.append(button(`Next ${unit}`, () => results({ ...filter, offset: next })));
    content.append(pages);
    panel.scrollTop = top;
  }

  return function browse(restore) {
    let state = restore && filter || { scope: 'all', q: '', grouped: '0', offset: 0 };
    if (restore?.dishFilters) {
      state = { q: '', grouped: '0', offset: 0, ...restore.dishFilters };
      dishList = { filter: state, top: 0 };
      if (restore.dish) state = { ...state, dish: restore.dish };
    }
    tools.innerHTML = `<form class="photo-search">
      <input type="search" aria-label="Search photos" placeholder="Caption, label, text, dish or date" maxlength="160">
      <select aria-label="Photo scope">
        <option value="all">All photos</option>
        <option value="recurring">Repeated dishes</option>
        <option value="related" hidden>Related dishes &amp; captions</option>
        <option value="text">With visible text</option>
        <option value="uncertain">Uncertain readings</option>
        <option value="recovered">Recovered labels</option>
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
      const grouped = group.checked && !['related', 'recurring'].includes(scope.value) ? '1' : '0';
      const next = { q: input.value.trim(), scope: scope.value, grouped, offset: 0 };
      if (next.scope === 'recurring' && filter?.scope === 'recurring') {
        if (filter.period) next.period = filter.period;
        if (filter.trip) next.trip = filter.trip;
      }
      results(next);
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
