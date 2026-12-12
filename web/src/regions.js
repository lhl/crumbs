// Owner-only SAM evidence. Crop bytes live only while this photo is open.
import { apiFetch } from './api.js';

export function attachRegions(viewer, mediaId, image) {
  const controls = viewer.querySelector('.v-regions');
  const frame = viewer.querySelector('.v-frame');
  const request = new AbortController();
  const path = `/v1/media/${mediaId}/regions`;
  const outline = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  outline.setAttribute('aria-hidden', 'true');
  const enlarged = Object.assign(document.createElement('img'), { className: 'v-crop', alt: '' });
  let current = null;
  let url = null;
  let pending;

  function reset() {
    pending?.abort();
    enlarged.remove();
    if (url) URL.revokeObjectURL(url);
    url = null;
    image.hidden = false;
    outline.remove();
  }

  function draw() {
    const w = image.naturalWidth, h = image.naturalHeight;
    if (!current || url || !w || !h || request.signal.aborted) return;
    // SVG's default xMidYMid meet matches the photo's object-fit: contain.
    outline.setAttribute('viewBox', `0 0 ${w} ${h}`);
    const rect = document.createElementNS(outline.namespaceURI, 'rect');
    for (const [key, scale] of [['x', w], ['y', h], ['width', w], ['height', h]]) {
      rect.setAttribute(key, current[key] * scale);
    }
    outline.replaceChildren(rect);
    frame.append(outline);
  }

  async function load() {
    const response = await apiFetch(path, { signal: request.signal });
    if (!response.ok) return;
    const { regions } = await response.json();
    if (request.signal.aborted || !regions?.length) return;
    controls.innerHTML = `<select aria-label="Inferred SAM regions"><option value="">SAM 3.1 · ${regions.length} inferred</option></select>
      <button hidden>Zoom to region</button><span role="status"></span>`;
    const select = controls.querySelector('select');
    const zoom = controls.querySelector('button');
    const status = controls.querySelector('span');
    for (const [i, r] of regions.entries()) {
      select.add(new Option(`SAM · ${r.prompt} · score ${r.score.toFixed(2)}`, String(i)));
    }
    function show() {
      reset();
      status.textContent = '';
      current = select.value === '' ? null : regions[Number(select.value)];
      zoom.hidden = !current;
      zoom.disabled = false;
      zoom.textContent = 'Zoom to region';
      draw();
    }
    select.onchange = show;
    zoom.onclick = async () => {
      if (url) return show();
      zoom.disabled = true;
      pending = new AbortController();
      const { signal } = pending;
      status.textContent = 'Loading crop…';
      try {
        const r = await apiFetch(`${path}/${current.id}`, { signal });
        if (!r.ok) throw new Error();
        const blob = await r.blob();
        if (signal.aborted) return;
        url = URL.createObjectURL(blob);
        enlarged.src = url;
        enlarged.alt = `Inferred ${current.prompt} crop`;
        outline.remove();
        image.hidden = true;
        frame.append(enlarged);
        status.textContent = r.headers.get('X-Crumbs-Crop-Source') === 'original'
          ? 'Cropped from original' : 'Cropped from analysis copy';
        zoom.textContent = 'Whole photo';
      } catch {
        if (!signal.aborted) status.textContent = 'Crop unavailable';
      } finally {
        if (!signal.aborted) zoom.disabled = false;
      }
    };
  }

  image.addEventListener('load', draw, { signal: request.signal });
  load().catch(() => {}); // Older or restricted servers may only provide previews.
  return () => {
    request.abort();
    reset();
    controls.replaceChildren();
  };
}
