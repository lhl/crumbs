// Dates came from the source's own clock. Don't shift them to the viewer's timezone.
const format = new Intl.DateTimeFormat('en', { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
const label = day => format.format(new Date(day + 'T00:00:00Z'));
const count = (n, word) => `${n.toLocaleString()} ${word}${n === 1 ? '' : 's'}`;

export function tripDates(container, days, parent, openDay) {
  const gaps = days.filter(d => !d.stops).length;
  const details = document.createElement('details');
  details.className = 'trip-dates';
  details.open = !!parent.selectedDate;
  const summary = document.createElement('summary');
  summary.textContent = `Trip dates · ${count(days.length, 'day')}${gaps ? ' · ' + gaps + ' without photo stops' : ''}`;
  const hint = document.createElement('p');
  hint.textContent = 'Photo stops use their first local date. Nights use the preceding evening. ' +
    (days[0].checkins == null ? 'No UTC window for check-ins.' :
      'Check-ins use their recorded offset or UTC. A time match alone can include unrelated places.');
  const filter = document.createElement('div');
  const list = document.createElement('div');
  list.className = 'date-list';
  details.append(summary, hint, filter, list);
  container.append(details);
  const months = [...new Set(days.map(d => d.day.slice(0, 7)))];
  if (months.length > 1) {
    const month = document.createElement('select');
    month.setAttribute('aria-label', 'Month within trip');
    month.add(new Option('All months', ''));
    for (const m of months) month.add(new Option(m, m));
    month.value = parent.dateMonth = months.includes(parent.dateMonth) ? parent.dateMonth : '';
    month.onchange = () => { parent.dateMonth = month.value; draw(); };
    filter.append(month);
  } else parent.dateMonth = '';
  if (gaps) {
    const toggle = document.createElement('label');
    const input = Object.assign(document.createElement('input'), { type: 'checkbox', checked: !!parent.gaps });
    input.onchange = () => { parent.gaps = input.checked; draw(); };
    toggle.append(input, ' Only dates without photo stops');
    filter.append(toggle);
  } else parent.gaps = false;

  function draw(restore = false) {
    list.replaceChildren();
    const selected = days.filter(d => (!parent.gaps || !d.stops) && d.day.startsWith(parent.dateMonth));
    const dates = selected.map(d => d.day);
    for (const d of selected) {
      const button = document.createElement('button');
      const day = document.createElement('b');
      const detail = document.createElement('span');
      day.textContent = label(d.day);
      detail.textContent = [d.stops ? count(d.stops, 'stop') : 'No photo stops',
        d.photos && count(d.photos, 'photo'), d.checkins && count(d.checkins, 'check-in'),
        d.nights && count(d.nights, 'GPS night')].filter(Boolean).join(' · ');
      button.append(day, detail);
      button.onclick = () => openDay(d.day, dates);
      list.append(button);
      if (restore && parent.selectedDate === d.day) {
        button.focus({ preventScroll: true });
        button.scrollIntoView({ block: 'nearest' });
      }
    }
    if (!selected.length) list.textContent = 'No dates match these filters.';
  }
  draw(true);
}

export function dateNav(tools, day, dates, move) {
  const pos = dates.indexOf(day);
  const back = document.createElement('button'), next = document.createElement('button');
  back.className = next.className = 'date-nav';
  back.textContent = 'Previous date';
  next.textContent = 'Next date';
  back.disabled = pos === 0;
  next.disabled = pos === dates.length - 1;
  back.onclick = () => move(dates[pos - 1]);
  next.onclick = () => move(dates[pos + 1]);
  tools.append(back, `${pos + 1} / ${dates.length}`, next);
}
