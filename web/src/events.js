// Source clocks remain separate. The calendar groups by displayed date only.
import { localTime } from './checkins.js';
import { drawPlans } from './itinerary.js';
import { setImg } from './api.js';
import { drawVideos } from './videos.js';
import { clockEvidence } from './photo-clock.js';

const label = { photos: 'Photos', videos: 'Videos', checkins: 'Check-ins', travel: 'Plans and flights',
  timeline: 'Google estimates', gps: 'GPS (UTC)' };
const keys = Object.keys(label);
const dot = key => `<i class="day-${key}" aria-hidden="true"></i>`;

export function legend() {
  return `<div class="day-key">${keys.map(k => `<span>${dot(k)} ${label[k]}</span>`).join('')}</div>`;
}

export function dayCell(d, day, esc) {
  if (!d) return `<span>${day}</span>`;
  const present = keys.filter(k => d[k]);
  const stops = d.visits ? `${d.visits} stop${d.visits === 1 ? '' : 's'}` : '';
  const title = [d.key, stops, ...present.map(k => `${label[k]} · ${d[k]}`)].filter(Boolean).join(', ');
  return `<button data-day="${esc(d.key)}" aria-label="${esc(title)}" title="${esc(title)}">
    <b>${day}</b><small>${stops}</small><div class="day-dots">${present.map(dot).join('')}</div></button>`;
}

export function drawEvents(content, data, { esc, showPhotos, showPhoto }) {
  const { photos, checkins, tracks, travel } = data;
  const section = document.createElement('section');
  section.className = 'day-events';
  content.append(section);
  if (checkins.length) {
    const row = document.createElement('article');
    row.innerHTML = `<b>Foursquare · ${checkins.length} check-in${checkins.length === 1 ? '' : 's'}</b>`;
    for (const item of checkins) {
      const el = document.createElement('div');
      el.innerHTML = `${esc(item.name || 'Unknown venue')}<small>${esc(localTime(item))}${item.category ? ' · ' + esc(item.category) : ''}</small>`;
      row.append(el);
    }
    section.append(row);
  }
  if (data.timeline?.length) {
    const row = document.createElement('article');
    row.className = 'timeline-estimates';
    row.innerHTML = `<b>Google Timeline · estimated visits</b><small>These are provider estimates. Presence is unverified.</small>`;
    for (const item of data.timeline) {
      const el = document.createElement('div');
      el.innerHTML = `${esc(item.name || 'Place name unknown')}<small>${esc(item.starts_at)} → ${esc(item.ends_at)}</small>`;
      row.append(el);
    }
    section.append(row);
  }
  if (travel.length) drawPlans(section, travel, esc);
  drawVideos(section, data.videos || [], esc, showPhoto);
  for (const track of tracks) {
    const row = document.createElement('article');
    const times = [track.first_utc, track.last_utc].map(s => s.slice(11, 19));
    row.innerHTML = `<b>${esc(track.source)} · ${track.count.toLocaleString()} GPS point${track.count === 1 ? '' : 's'}</b>
      <small>${esc([...new Set(times)].join(' – '))} UTC · may span different local dates</small>`;
    section.append(row);
  }
  const ungrouped = photos.filter(p => p.visit_day !== p.captured_local.slice(0, 10));
  if (!ungrouped.length) return;
  const row = document.createElement('article');
  row.innerHTML = `<b>Outside this day's stops · ${ungrouped.length} photo${ungrouped.length === 1 ? '' : 's'}</b>
    <div class="day-photo-grid"></div><button>More photos</button>`;
  section.append(row);
  const grid = row.querySelector('.day-photo-grid');
  const more = row.lastElementChild;
  function add() {
    const start = grid.childElementCount;
    for (const [pos, p] of ungrouped.slice(start, start + 16).entries()) {
      const btn = document.createElement('button');
      const label = p.precision === 'day' ? 'Date only' : p.captured_local.slice(11, 16);
      btn.innerHTML = `<img alt=""><small>${esc(label)} · ${esc(p.time_source || 'unknown')}</small>
        ${p.precision === 'second' ? `<small>${esc(clockEvidence(p))}</small>` : ''}
        ${p.visit_day ? `<small>Visit on ${esc(p.visit_day)}</small>` : ''}`;
      btn.onclick = () => showPhotos({ evidence: { photos: ungrouped } }, start + pos);
      grid.append(btn);
      setImg(btn.querySelector('img'), p.media_id, 'thumb');
    }
    more.hidden = grid.childElementCount >= ungrouped.length;
  }
  more.onclick = add;
  add();
}
