// Local Crumbs API client (`crumbs serve`, default http://127.0.0.1:8770).
// Optional overrides live in this browser only (never in the bundle):
//   localStorage.crumbsApi   = 'http://<host>:8770'
//   localStorage.crumbsToken = '<CRUMBS_API_TOKEN>'
export function apiSetting(key, fallback) {
  try { return localStorage.getItem(key) || fallback; } catch { return fallback; }
}

export const API = apiSetting('crumbsApi', 'http://127.0.0.1:8770');

export function apiFetch(path, opts = {}) {
  const token = apiSetting('crumbsToken', '');
  const headers = { ...(opts.headers || {}), ...(token ? { Authorization: `Bearer ${token}` } : {}) };
  return fetch(API + path, { ...opts, headers });
}

// Photo previews are stripped JPEGs from the API: thumb 256 px, small 640 px,
// large 1024 px. Without a token a plain <img src> works (and the browser
// caches it). With a token, images are fetched with the bearer header and
// kept as blob URLs, at most 6 downloads at a time.
const blobs = new Map();
const waiting = [];
let active = 0;
function limited(task) {
  return new Promise((resolve, reject) => {
    const run = () => {
      active++;
      task().then(resolve, reject).finally(() => { active--; if (waiting.length) waiting.shift()(); });
    };
    if (active < 6) run(); else waiting.push(run);
  });
}

export function mediaSrc(mediaId, size = 'thumb') {
  const path = `/v1/media/${mediaId}/preview?size=${size}`;
  if (!apiSetting('crumbsToken', '')) return Promise.resolve(API + path);
  if (!blobs.has(path)) {
    blobs.set(path, limited(async () => {
      const r = await apiFetch(path);
      if (!r.ok) throw new Error(String(r.status));
      return URL.createObjectURL(await r.blob());
    }).catch((e) => { blobs.delete(path); throw e; }));
  }
  return blobs.get(path);
}

// Fill an <img> with a photo preview; on failure swap in a "no preview" tile.
export function setImg(img, mediaId, size = 'thumb') {
  const fail = () => {
    if (!img.isConnected) return;
    img.replaceWith(Object.assign(document.createElement('span'), { className: 'thumb-missing', textContent: 'no preview' }));
  };
  img.onerror = fail;
  mediaSrc(mediaId, size).then((url) => { img.src = url; }, fail);
}
