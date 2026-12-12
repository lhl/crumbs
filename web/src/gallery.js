// Photo gallery (side panel grid) and full-size viewer (overlay).
// Works on the app's photo objects: real ones carry `mediaId` and load
// previews from the API; synthetic ones fall back to generated placeholders.
import { setImg } from './api.js';
import { photoThumb } from './data.js';
import { attachRegions } from './regions.js';

const PAGE = 120;
// Category filter for the grid; remembered across galleries (and reloads, when storage works).
const FILTERS = [
  ['all', 'All', () => true],
  ['food', '🍽️ Food', (p) => p.category === 'food'],
  ['other', 'Not food', (p) => p.category !== 'food'],
];
let filter = 'all';
try { filter = localStorage.getItem('crumbs.galleryFilter') || 'all'; } catch { /* storage blocked */ }
if (!FILTERS.some(([k]) => k === filter)) filter = 'all';
const esc = (t) => String(t ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function fillImg(img, p, size) {
  if (p.mediaId != null) setImg(img, p.mediaId, size);
  else img.src = photoThumb(p, size === 'thumb' ? 160 : 640);
}

// Load thumbnails only when they scroll near the panel's viewport.
const lazy = new IntersectionObserver((entries) => {
  for (const e of entries) {
    if (!e.isIntersecting) continue;
    lazy.unobserve(e.target);
    fillImg(e.target, e.target.__photo, 'thumb');
  }
}, { rootMargin: '300px' });

export function createGallery({ panel, viewer, describe, actions = [], neighbors }) {
  let clearRegions;
  let all = []; // photos handed to show(), before the category filter
  let title = '', subtitle = '';
  let glist = []; // what the panel grid shows (filtered)
  let shown = 0;
  let list = []; // what the viewer steps through (a gallery, a visit, an Ask card)
  let index = -1;
  let version = 0;
  let origin = null;

  function renderPage(grid) {
    const end = Math.min(glist.length, shown + PAGE);
    const frag = document.createDocumentFragment();
    for (let i = shown; i < end; i++) {
      const p = glist[i];
      const b = document.createElement('button');
      b.className = 'g-item';
      b.title = p.capturedAt || (Number.isFinite(p.time) ? new Date(p.time).toLocaleString() : 'Undated');
      b.dataset.i = String(i);
      const img = document.createElement('img');
      img.alt = '';
      img.__photo = p;
      b.appendChild(img);
      if (p.category && p.category !== 'unclassified') {
        b.appendChild(Object.assign(document.createElement('span'), { className: `g-cat cat-${p.category}`, textContent: p.emoji || '' }));
      }
      frag.appendChild(b);
      lazy.observe(img);
    }
    grid.appendChild(frag);
    shown = end;
    panel.querySelector('.g-more').hidden = shown >= glist.length;
  }

  function show(t, photos, sub = '') {
    all = photos;
    title = t;
    subtitle = sub;
    draw();
  }

  function draw() {
    const pass = FILTERS.find(([k]) => k === filter)[2];
    glist = filter === 'all' ? all : all.filter(pass);
    shown = 0;
    const counts = Object.fromEntries(FILTERS.map(([k, , f]) => [k, k === 'all' ? all.length : all.filter(f).length]));
    const chips = FILTERS.map(([k, label]) =>
      `<button class="g-chip${k === filter ? ' on' : ''}" data-f="${k}" aria-pressed="${k === filter}">${label} <span class="muted">${counts[k].toLocaleString()}</span></button>`).join('');
    const n = glist.length;
    panel.innerHTML = `<div class="g-head"><div><b>${esc(title)}</b> <span class="muted">${n.toLocaleString()} photo${n === 1 ? '' : 's'}${subtitle ? ` · ${esc(subtitle)}` : ''}</span></div>
      ${all.length ? `<div class="g-filters" role="group" aria-label="Filter photos">${chips}</div>` : ''}</div>
      <div class="g-grid"></div><button class="g-more" hidden>Show more</button>
      ${n ? '' : `<div class="muted g-empty">${all.length ? 'No photos match this filter.' : 'No photos here.'}</div>`}`;
    panel.querySelectorAll('.g-chip').forEach((b) => b.addEventListener('click', () => {
      filter = b.dataset.f;
      try { localStorage.setItem('crumbs.galleryFilter', filter); } catch { /* storage blocked */ }
      draw();
    }));
    const grid = panel.querySelector('.g-grid');
    grid.addEventListener('click', (e) => {
      const b = e.target.closest('.g-item');
      if (b) open(glist, Number(b.dataset.i));
    });
    panel.querySelector('.g-more').addEventListener('click', () => renderPage(grid));
    renderPage(grid);
    panel.scrollTop = 0;
  }

  function render() {
    const p = list[index];
    if (!p) return;
    const current = ++version;
    const img = Object.assign(document.createElement('img'), { className: 'v-img', alt: '' });
    // Replace the entire node so a slow preview cannot overwrite a later one.
    clearRegions?.();
    viewer.querySelector('.v-frame').replaceChildren(img);
    clearRegions = p.mediaId == null ? null : attachRegions(viewer, p.mediaId, img);
    fillImg(img, p, 'large');
    viewer.querySelector('.v-meta').innerHTML = describe(p);
    viewer.querySelector('.v-pos').textContent = `${index + 1} / ${list.length}`;
    viewer.querySelector('.v-prev').disabled = index <= 0;
    viewer.querySelector('.v-next').disabled = index >= list.length - 1;
    const bar = viewer.querySelector('.v-actions');
    const strip = viewer.querySelector('.v-related');
    strip.replaceChildren();
    bar.innerHTML = '';
    if (origin) {
      const back = Object.assign(document.createElement('button'), { textContent: 'Back to original' });
      back.onclick = () => open(origin.list, origin.index);
      bar.append(back);
      viewer.querySelector('.v-pos').textContent += ` · cosine ${p.cosine.toFixed(3)}`;
      for (const [i, other] of list.entries()) {
        const b = document.createElement('button');
        b.setAttribute('aria-label', `Similar photo ${i + 1}, cosine ${other.cosine.toFixed(3)}`);
        b.setAttribute('aria-pressed', i === index);
        b.innerHTML = '<img alt="">';
        b.onclick = () => { index = i; render(); };
        strip.append(b);
        fillImg(b.firstChild, other, 'thumb');
      }
      const active = strip.children[index];
      strip.scrollLeft = active.offsetLeft - (strip.clientWidth - active.offsetWidth) / 2;
    }
    for (const a of actions) {
      if (a.when && !a.when(p)) continue;
      const btn = Object.assign(document.createElement('button'), { textContent: a.label });
      btn.addEventListener('click', () => a.run(p));
      bar.appendChild(btn);
    }
    if (neighbors && p.mediaId != null) {
      const find = Object.assign(document.createElement('button'), { textContent: 'Similar photos' });
      find.onclick = async () => {
        find.disabled = true;
        find.textContent = 'Comparing…';
        try {
          const hits = await neighbors(p.mediaId);
          if (version !== current) return;
          if (!hits.length) throw new Error('No other photos with compatible embeddings');
          origin = { list, index };
          list = hits;
          index = 0;
          render();
          bar.firstElementChild.focus();
        } catch (e) {
          if (version !== current) return;
          find.disabled = false;
          find.textContent = 'Similar photos';
          viewer.querySelector('.v-pos').textContent = e.message;
        }
      };
      bar.append(find);
    }
  }

  function open(photos, i) {
    origin = null;
    list = photos;
    index = Math.max(0, Math.min(i, photos.length - 1));
    viewer.hidden = false;
    document.body.classList.add('viewing');
    render();
    viewer.querySelector('.v-close').focus();
  }

  function close() {
    version++;
    clearRegions?.();
    clearRegions = null;
    origin = null;
    viewer.hidden = true;
    document.body.classList.remove('viewing');
  }

  function step(d) {
    const n = index + d;
    if (n >= 0 && n < list.length) { index = n; render(); }
  }

  viewer.innerHTML = `<div class="v-backdrop"></div>
    <div class="v-box" role="dialog" aria-label="Photo viewer">
      <div class="v-top"><span class="v-pos muted" role="status"></span><button class="v-close" aria-label="Close">✕</button></div>
      <div class="v-stage"><button class="v-prev" aria-label="Previous">‹</button><div class="v-frame"></div><button class="v-next" aria-label="Next">›</button></div>
      <div class="v-regions"></div>
      <div class="v-related"></div>
      <div class="v-meta"></div><div class="v-actions"></div>
    </div>`;
  viewer.querySelector('.v-backdrop').addEventListener('click', close);
  viewer.querySelector('.v-close').addEventListener('click', close);
  viewer.querySelector('.v-prev').addEventListener('click', () => step(-1));
  viewer.querySelector('.v-next').addEventListener('click', () => step(1));
  document.addEventListener('keydown', (e) => {
    if (viewer.hidden || document.querySelector('dialog[open]') || e.target.closest('select')) return;
    if (e.key === 'Escape') close();
    else if (e.key === 'ArrowLeft') step(-1);
    else if (e.key === 'ArrowRight') step(1);
  });

  function rename(previous, name) {
    if (title !== previous) return;
    title = name;
    panel.querySelector('.g-head b').textContent = name;
  }

  return { show, open, close, rename, shown: () => glist };
}
