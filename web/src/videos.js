// Only request a stored keyframe when the owner opens a clip or picks an offset.
import { apiFetch } from './api.js';

const timeSources = { 'video-date': 'Capture metadata', 'path-date': 'Folder date', filename: 'Filename' };

function elapsed(ms) {
  const minutes = Math.floor(ms / 60000);
  const seconds = String(Math.floor(ms / 1000) % 60).padStart(2, '0');
  const fraction = ms % 1000 ? '.' + String(ms % 1000).padStart(3, '0') : '';
  return `${minutes}:${seconds}${fraction}`;
}

function clock(item) {
  if (!item.captured_local) return 'Date unknown';
  if (item.precision === 'day') return item.captured_local + ' · date only';
  if (item.offset_min == null) return item.captured_local + ' · offset unknown';
  const mins = Math.abs(item.offset_min);
  const offset = `${item.offset_min < 0 ? '−' : '+'}${Math.floor(mins / 60)}:${String(mins % 60).padStart(2, '0')}`;
  return `${item.captured_local} UTC${offset}`;
}

export function drawVideos(content, items, esc) {
  for (const item of items) {
    const article = document.createElement('article');
    article.className = 'video-clip';
    const count = item.frames.length;
    const duration = item.duration_ms == null ? 'Duration unknown' : elapsed(item.duration_ms);
    article.innerHTML = `<b>Video · ${esc(clock(item))}</b>
      <small>${duration} · ${esc(item.width)} × ${esc(item.height)} encoded${item.geotagged ? ' · GPS present' : ''}</small>
      <small>Time source · ${esc(timeSources[item.time_source] || 'Unknown')}</small>
      <details><summary>View ${count} private keyframe${count === 1 ? '' : 's'}</summary>
        <div role="group" aria-label="Keyframe offsets"></div><div aria-live="polite"></div></details>`;
    content.append(article);
    const details = article.querySelector('details');
    const options = details.querySelector('[role=group]');
    const view = details.lastElementChild;
    let pending;
    async function display(ms) {
      pending?.abort();
      const controller = pending = new AbortController();
      const { signal } = controller;
      for (const button of options.children) button.setAttribute('aria-pressed', Number(button.value) === ms);
      view.textContent = 'Loading keyframe…';
      try {
        const response = await apiFetch(`/v1/videos/${item.id}/frames/${ms}`, { signal });
        if (!response.ok || response.headers.get('Content-Type') !== 'image/jpeg') throw new Error();
        const blob = await response.blob();
        if (signal.aborted || !details.isConnected || !details.open) return;
        const img = new Image();
        img.alt = `Video keyframe at ${elapsed(ms)}`;
        const url = URL.createObjectURL(blob);
        img.onload = () => URL.revokeObjectURL(url);
        img.onerror = () => {
          URL.revokeObjectURL(url);
          if (!signal.aborted) view.textContent = 'Keyframe unavailable.';
        };
        img.src = url;
        view.replaceChildren(img);
      } catch {
        if (!signal.aborted) view.textContent = 'Keyframe unavailable.';
      }
    }
    for (const ms of item.frames) {
      const button = document.createElement('button');
      button.value = String(ms);
      button.textContent = elapsed(ms);
      button.onclick = () => display(ms);
      options.append(button);
    }
    details.ontoggle = () => {
      if (!details.open || !details.isConnected) {
        pending?.abort();
        view.replaceChildren();
      } else if (count) display(item.frames[0]);
      else view.textContent = 'Keyframes unavailable.';
    };
  }
}

export function videoBrowser({ content, tools, status, more, read, esc }) {
  const scope = document.createElement('select');
  scope.setAttribute('aria-label', 'Video dates');
  scope.innerHTML = '<option value="all">All videos</option><option value="undated">Undated only</option>';
  tools.append(scope);
  async function load(offset = 0) {
    if (!offset) {
      content.replaceChildren();
      more.hidden = true;
    }
    const page = await read({ scope: scope.value, offset }, '/v1/videos');
    if (!page) return;
    const total = page.total.toLocaleString();
    status.textContent = page.total
      ? `${total} video${page.total === 1 ? '' : 's'} · ${page.undated.toLocaleString()} undated · Select a time to inspect a still.`
      : scope.value === 'all' ? 'No videos yet. Use crumbs import-videos with a local file or folder.' : 'No undated videos.';
    drawVideos(content, page.items, esc);
    more.hidden = page.next == null;
    more.onclick = () => load(page.next);
  }
  scope.onchange = () => load();
  return load();
}
