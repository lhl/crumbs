import { routeLayout } from './route-layout.js';
import topoLicense from 'topojson-client/LICENSE?raw';
import worldLicense from 'world-atlas/LICENSE?raw';

function paint(canvas, width, height, { sx, sy, x0, y0, lines }, coast) {
  const ratio = Math.min(2, window.devicePixelRatio);
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  const ctx = canvas.getContext('2d');
  ctx.scale(ratio, ratio);
  if (coast) {
    ctx.fillStyle = '#e7eee1';
    // Include any visible copy of the land across the date line.
    const span = 360 * sx;
    for (let dx = x0 + Math.ceil((-x0 - span / 2) / span) * span; dx < width + span / 2; dx += span) {
      ctx.save();
      ctx.transform(sx, 0, 0, -sy, dx, y0);
      ctx.fill(coast, 'evenodd');
      ctx.restore();
    }
  }
  ctx.beginPath();
  for (const [ax, ay, bx, by] of lines) {
    ctx.moveTo(ax, ay);
    ctx.lineTo(bx, by);
  }
  ctx.strokeStyle = '#176c59';
  ctx.lineWidth = 2;
  ctx.setLineDash([4, 4]);
  ctx.stroke();
}

export function tripMap(details, legs, openLeg, selectLegs) {
  const count = legs.filter(l => l.point).length;
  if (!count) return;
  const figure = document.createElement('figure');
  figure.className = 'trip-map';
  figure.innerHTML = `<div class="route" role="group" aria-label="Approximate leg locations">
    <canvas aria-hidden="true"></canvas></div>
    <figcaption><span>${count} of ${legs.length} mapped · dashed lines show order only</span>
    <details><summary>Map credits</summary><pre></pre></details></figcaption>`;
  figure.querySelector('pre').textContent = `Natural Earth · public domain\n\nworld-atlas\n${worldLicense}\ntopojson-client\n${topoLicense}`;
  details.querySelector('p').after(figure);
  const map = figure.querySelector('.route');
  const canvas = map.querySelector('canvas');
  let coast, loading, lastWidth, lastHeight;
  function render() {
    if (!details.open || !map.isConnected) return;
    const width = map.clientWidth, height = map.clientHeight;
    if (width < 96 || height < 96 || (width === lastWidth && height === lastHeight)) return;
    lastWidth = width;
    lastHeight = height;
    const layout = routeLayout(legs, width, height);
    paint(canvas, width, height, layout, coast);
    map.replaceChildren(canvas);
    for (const pin of layout.pins) {
      const first = pin.legs[0], group = pin.legs.length > 1;
      const btn = document.createElement('button');
      btn.style.left = `${pin.x}px`;
      btn.style.top = `${pin.y}px`;
      btn.textContent = `${first.position}${group ? '+' : ''}`;
      btn.title = group ? `Show ${pin.legs.length} legs near marker ${first.position}`
        : `Open leg ${first.position} · near ${first.area}`;
      btn.setAttribute('aria-label', btn.title);
      btn.onclick = () => group ? selectLegs(pin.legs) : openLeg(first);
      map.append(btn);
    }
    if (!loading) {
      loading = import('./shore.js').then(m => m.coastline()).then(path => {
        coast = path;
        if (map.isConnected && width === lastWidth && height === lastHeight) {
          paint(canvas, width, height, layout, coast);
        } else if (map.isConnected) {
          lastWidth = 0;
          render();
        }
      }).catch(() => {
        figure.querySelector('figcaption span').textContent += ' · coastline unavailable';
      });
    }
  }
  const resize = new ResizeObserver(render);
  resize.observe(map);
  details.addEventListener('toggle', render);
  render();
  return () => resize.disconnect();
}
