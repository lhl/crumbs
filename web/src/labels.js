import { apiFetch, setImg } from './api.js';

export function createLabeler() {
  const dialog = document.getElementById('labels');
  const content = document.getElementById('label-content');
  const summary = document.getElementById('label-summary');
  const message = document.getElementById('label-message');
  const close = document.getElementById('label-close');
  let version = 0;

  async function request(path, options) {
    const r = await apiFetch('/v1/labels/' + path, options);
    const result = await r.json();
    if (!r.ok) throw new Error(result.error || r.status);
    return result;
  }

  function choices(box, key, values, selected, type) {
    for (const value of values) {
      const label = document.createElement('label');
      const input = Object.assign(document.createElement('input'), {
        type, name: key, value, checked: selected.includes(value), required: type === 'radio',
      });
      label.append(input, value);
      box.append(label);
    }
  }

  async function load(id, after, saved = false) {
    const current = ++version;
    const sample = id == null;
    if (!dialog.open) dialog.showModal();
    content.replaceChildren();
    message.textContent = '';
    summary.textContent = 'Loading photo…';
    dialog.scrollTop = 0;
    try {
      const data = await request(id ?? ('sample' + (after ? `?after=${after}` : '')));
      if (version !== current) return;
      const item = data.item;
      summary.textContent = `${saved ? 'Saved. ' : ''}${data.labeled} / ${data.total} labeled · ` +
        (sample ? 'Sample with predictions hidden' : 'Your labels for model evaluation');
      if (!item) {
        message.textContent = 'End of sample. Reopen to see any photos you skipped.';
        return;
      }
      content.innerHTML = `<div class="label-preview"><img alt="Photo to label"></div>
        <form>
          <fieldset class="label-choices"><legend>Category</legend></fieldset>
          <fieldset class="label-choices"><legend>Visible evidence</legend></fieldset>
          <label><input type="checkbox" name="evidence_complete"> I checked all visible evidence options
            <span class="muted">Only check this if every unselected option is absent.</span></label>
          <label>Other evidence <span class="muted">One per line</span><textarea rows="1" name="extra"></textarea></label>
          <label>Dishes <span class="muted">One per line</span><textarea rows="2" name="dishes"></textarea></label>
          <label>Place, if known<input name="place" maxlength="250"></label>
          <label>Venue name visible in the photo <span class="muted">Copy one name exactly, or leave unscored.</span>
            <input name="visible_name" maxlength="250"></label>
          <label><input type="checkbox" name="no_name"> No legible venue name</label>
          <div class="muted">Labels stay local. Saving adds a revision and leaves model results and visit answers intact.</div>
          <div class="label-buttons"><button type="submit" class="on" disabled>${sample ? 'Save and next' : 'Save label'}</button>
          ${sample ? '<button type="button">Skip</button>' : ''}</div>
        </form>`;
      const form = content.querySelector('form');
      const submit = form.querySelector('[type=submit]');
      const img = content.querySelector('img');
      img.onload = () => { submit.disabled = false; };
      setImg(img, item.media_id, 'large');
      choices(form.querySelectorAll('fieldset')[0], 'category', data.categories, [item.category], 'radio');
      choices(form.querySelectorAll('fieldset')[1], 'evidence', data.evidence, item.evidence, 'checkbox');
      form.elements.evidence_complete.checked = item.evidence_complete;
      form.elements.extra.value = item.evidence.filter(x => !data.evidence.includes(x)).join('\n');
      form.elements.dishes.value = item.dishes.join('\n');
      form.elements.place.value = item.place;
      const visible = form.elements.visible_name, absent = form.elements.no_name;
      visible.value = item.visible_name || '';
      visible.disabled = absent.checked = item.visible_name === '';
      absent.onchange = () => { visible.disabled = absent.checked; };
      if (sample) form.querySelector('[type=button]').onclick = () => load(null, item.media_id);
      form.onsubmit = async (e) => {
        e.preventDefault();
        if (submit.disabled || form.inert) return;
        form.inert = true;
        close.disabled = true;
        message.textContent = 'Saving…';
        const fields = new FormData(form);
        const lines = (key) => fields.get(key).split('\n').map(s => s.trim()).filter(Boolean);
        const body = { category: fields.get('category'), revision: item.revision, sample,
          evidence_complete: fields.has('evidence_complete'),
          evidence: [...fields.getAll('evidence'), ...lines('extra')], dishes: lines('dishes'), place: fields.get('place'),
          visible_name: absent.checked ? '' : visible.value.trim() || null };
        try {
          const result = await request(item.media_id, {
            method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
          });
          if (version !== current) return;
          if (sample) return load(null, item.media_id, true);
          item.revision = result.revision;
          message.textContent = 'Label saved.';
        } catch (error) {
          if (version === current) message.textContent = error.message;
        } finally {
          close.disabled = false;
          form.inert = false;
        }
      };
      form.oninput = () => { message.textContent = ''; };
    } catch (error) {
      if (version === current) summary.textContent = (saved ? 'Saved. ' : '') + 'Could not load photo. ' + error.message;
    }
  }
  close.onclick = () => dialog.close();
  dialog.addEventListener('cancel', e => { if (close.disabled) e.preventDefault(); });
  dialog.addEventListener('close', () => { version++; content.replaceChildren(); });
  document.getElementById('label-sample').onclick = () => load(null);
  return id => load(id);
}
