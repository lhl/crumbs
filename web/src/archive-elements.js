export function element(tag, text, className = '') {
  return Object.assign(document.createElement(tag), { textContent: text, className });
}

export function metric(title, count, detail = '') {
  const row = element('div', '', 'archive-row');
  const label = element('div', title);
  if (detail) label.append(element('small', detail));
  row.append(label, element('strong', count));
  return row;
}
