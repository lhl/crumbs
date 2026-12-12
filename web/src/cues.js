import { apiFetch, setImg } from './api.js';

const hints = {
  sample: 'Predictions hidden. Skipped photos return when you restart.',
  stratified: 'Mixes positive, negative and uncertain predictions where available. Each prediction stays hidden.',
  review: 'Only your answers for this cue. Saving adds a revision.',
};

export function createCueReview() {
  const get = key => document.getElementById('cue-' + key);
  const dialog = get('review'), close = get('close'), key = get('key'), mode = get('mode');
  const actions = get('actions'), progress = get('progress'), preview = get('preview');
  const skip = get('skip'), restart = get('restart');
  const buttons = actions.querySelectorAll('[data-verdict]');
  let version = 0;

  function saving(busy) {
    close.disabled = key.disabled = mode.disabled = actions.inert = busy;
  }

  function problem(note) {
    actions.hidden = true;
    restart.hidden = false;
    progress.textContent = note;
  }

  async function load(after, saved = false) {
    const current = ++version;
    const params = new URLSearchParams({ cue: key.value, mode: mode.value });
    if (after) params.set('after', after);
    preview.replaceChildren();
    restart.hidden = actions.hidden = true;
    progress.textContent = 'Loading photo…';
    get('hint').textContent = hints[mode.value];
    for (const button of buttons) button.disabled = true;
    let data;
    try {
      const r = await apiFetch('/v1/cues?' + params);
      if (!r.ok) throw new Error();
      data = await r.json();
    } catch {
      if (current === version) problem('Could not load this sample. Try restarting it.');
      return;
    }
    if (current !== version) return;
    const { cue, item, available, reviewed } = data;
    key.replaceChildren(...Object.entries(data.options).map(([value, name]) => new Option(name, value)));
    key.value = cue;
    const count = data.mode === 'review' ? '' : `${reviewed} / ${available} checked · `;
    const summary = (saved ? 'Saved. ' : '') + count;
    if (!item) {
      if (!available && data.mode === 'stratified') {
        problem('No current model reads for this cue. Choose All photos to check it independently.');
      } else if (!available && data.mode === 'review') {
        problem('No answers for this cue yet.');
      } else {
        problem(summary + 'End of sample.');
      }
      return;
    }
    progress.textContent = summary + (item.verdict ? `Your answer was “${item.verdict}”.` : 'Answers stay local.');
    const img = Object.assign(document.createElement('img'), { alt: 'Photo to check' });
    preview.append(img);
    img.onload = () => {
      if (current === version) for (const button of buttons) button.disabled = false;
    };
    setImg(img, item.media_id, 'large');
    actions.hidden = false;
    skip.onclick = () => load(item.media_id);
    for (const button of buttons) {
      button.onclick = async () => {
        if (button.disabled || actions.inert || version !== current) return;
        saving(true);
        progress.textContent = 'Saving…';
        try {
          const r = await apiFetch('/v1/cues/' + item.media_id, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ cue, mode: data.mode, revision: item.revision, ticket: item.ticket,
              verdict: button.dataset.verdict }),
          });
          if (version !== current) return;
          if (r.status === 409) return problem('This photo or answer changed. Restart to see the current version.');
          if (!r.ok) throw new Error();
          load(item.media_id, true);
        } catch {
          if (current === version) problem('Could not verify the save. Restart to check your answers.');
        } finally {
          saving(false);
        }
      };
    }
  }

  get('open').onclick = () => {
    dialog.showModal();
    load();
  };
  key.onchange = mode.onchange = restart.onclick = () => load();
  close.onclick = () => dialog.close();
  dialog.oncancel = event => { if (close.disabled) event.preventDefault(); };
  dialog.onclose = () => {
    version++;
    preview.replaceChildren();
  };
}
