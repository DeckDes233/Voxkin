const colors = {
  grid: '#213247',
  track: '#75e0ba',
  plan: '#83b8ff',
  gaze: '#efc475',
  travel: '#d4adff',
  revisit: '#ef96a3',
  target: '#83b8ff',
};

export const finite = (value) => typeof value === 'number' && Number.isFinite(value);
export const isPoint = (point) => point && ['x', 'y', 'z'].every((axis) => finite(point[axis]));
export const coordinates = (point) => isPoint(point) ? ['x', 'y', 'z'].map((axis) => point[axis].toFixed(1)).join(' / ') : '—';

function visiblePoints(list) {
  return Array.isArray(list) ? list.slice(-160).filter(isPoint) : [];
}

const cellKey = ({x, y, z}) => [Math.floor(x), Math.floor(y), Math.floor(z)].join(':');

function revisitedCells(track) {
  const seen = new Set();
  const revisits = new Map();
  let lastCell;
  for (const point of track) {
    const cell = cellKey(point);
    if (cell === lastCell) continue;
    if (seen.has(cell)) revisits.set(cell, point);
    seen.add(cell);
    lastCell = cell;
  }
  return [...revisits.values()];
}

function chartProjection(points, width, height) {
  const minX = Math.min(...points.map(({x}) => x));
  const maxX = Math.max(...points.map(({x}) => x));
  const minZ = Math.min(...points.map(({z}) => z));
  const maxZ = Math.max(...points.map(({z}) => z));
  const scale = Math.min((width - 64) / Math.max(8, maxX - minX), (height - 64) / Math.max(8, maxZ - minZ));
  const offsetX = (width - scale * (minX + maxX)) / 2;
  const offsetZ = (height - scale * (minZ + maxZ)) / 2;
  return {scale, offsetX, offsetZ, project: ({x, z}) => [x * scale + offsetX, z * scale + offsetZ]};
}

function line(ctx, points, color, dash = [], width = 1.6) {
  if (points.length < 2) return;
  ctx.beginPath();
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.setLineDash(dash);
  points.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
  ctx.stroke();
  ctx.setLineDash([]);
}

function dot(ctx, x, y, radius, color, filled) {
  ctx.beginPath();
  ctx.arc(x, y, radius, 0, Math.PI * 2);
  if (filled) {
    ctx.fillStyle = color;
    ctx.fill();
  } else {
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.5;
    ctx.stroke();
  }
}

function arrow(ctx, [x, y], yaw, color, length) {
  if (!finite(yaw)) return;
  // Mineflayer lookAt: yaw = atan2(-dx, -dz)，Z 正方向在图中向下。
  const angle = Math.PI / 2 - yaw;
  const end = [x - Math.sin(yaw) * length, y - Math.cos(yaw) * length];
  const tails = [-0.45, 0.45].map((offset) =>
    [end[0] + Math.cos(angle + offset) * 7, end[1] + Math.sin(angle + offset) * 7]);
  line(ctx, [[x, y], end], color, [], 2);
  line(ctx, [tails[0], end, tails[1]], color, [], 2);
}

export function createRouteView({canvas, empty, probe, showTrack, showPlan}) {
  const ctx = canvas.getContext('2d');
  let frame = null;
  let fallbackTrack = [];
  let samples = [];
  let pointer = null;
  let raf = 0;

  function draw() {
    raf = 0;
    if (!ctx) return;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    if (width < 65 || height < 65) return;
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
      canvas.width = Math.round(width * ratio);
      canvas.height = Math.round(height * ratio);
    }
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, width, height);
    samples = [];
    const nav = frame?.navigation;
    const current = isPoint(nav?.position) ? nav.position : frame?.position;
    empty.hidden = Boolean(isPoint(current));
    if (!isPoint(current)) {
      updateProbe();
      return;
    }

    const track = showTrack.checked ? visiblePoints(nav?.recent_positions ?? fallbackTrack) : [];
    const plan = showPlan.checked ? visiblePoints(nav?.path) : [];
    const target = isPoint(nav?.target) ? nav.target : null;
    const visit = revisitedCells(track);
    const {scale, offsetX, offsetZ, project} = chartProjection(
      [...track, ...plan, ...(target ? [target] : []), current], width, height);
    const unit = 2 ** Math.max(0, Math.ceil(Math.log2(28 / scale)));
    const spacing = Math.max(unit * scale, 12);
    for (let x = ((offsetX % spacing) + spacing) % spacing; x < width; x += spacing) {
      line(ctx, [[x, 0], [x, height]], colors.grid, [], 0.8);
    }
    for (let y = ((offsetZ % spacing) + spacing) % spacing; y < height; y += spacing) {
      line(ctx, [[0, y], [width, y]], colors.grid, [], 0.8);
    }
    line(ctx, plan.map(project), colors.plan, [5, 5]);
    for (const point of plan) dot(ctx, ...project(point), 2, colors.plan, false);
    line(ctx, track.map(project), colors.track, [], 2.2);
    if (track.length) dot(ctx, ...project(track[0]), 3, colors.track, false);
    for (const point of visit) dot(ctx, ...project(point), 4, colors.revisit, false);
    if (target) {
      const [x, y] = project(target);
      line(ctx, [[x - 6, y], [x, y - 6], [x + 6, y], [x, y + 6], [x - 6, y]], colors.target);
    }
    const origin = project(current);
    arrow(ctx, origin, nav?.yaw_rad ?? frame.yaw, colors.gaze, 26);
    arrow(ctx, origin, nav?.travel_yaw_rad, colors.travel, 37);
    dot(ctx, ...origin, 4.5, colors.track, true);
    samples = [
      [current, '当前位置'], ...(target ? [[target, '目标']] : []),
      ...visit.map((point) => [point, '重访采样']), ...plan.map((point) => [point, '路径节点']),
      ...track.map((point) => [point, '实走采样']),
    ].map(([point, label]) => ({point, at: project(point), label}));
    updateProbe();
  }

  function schedule() {
    if (!raf) raf = requestAnimationFrame(draw);
  }

  function updateProbe() {
    if (!pointer || !samples.length) {
      probe.hidden = true;
      return;
    }
    const bounds = canvas.getBoundingClientRect();
    const x = pointer.x - bounds.left;
    const y = pointer.y - bounds.top;
    let nearest;
    let distance = 14;
    for (const sample of samples) {
      const fromPointer = Math.hypot(sample.at[0] - x, sample.at[1] - y);
      if (fromPointer < distance) {
        nearest = sample;
        distance = fromPointer;
      }
    }
    probe.hidden = !nearest;
    if (nearest) probe.textContent = nearest.label + ' · ' + coordinates(nearest.point);
  }

  new ResizeObserver(schedule).observe(canvas);
  showTrack.addEventListener('change', schedule);
  showPlan.addEventListener('change', schedule);
  canvas.addEventListener('pointermove', (event) => {
    pointer = {x: event.clientX, y: event.clientY};
    updateProbe();
  });
  canvas.addEventListener('pointerleave', () => {
    pointer = null;
    updateProbe();
  });

  return {
    update(next, track) {
      frame = next;
      fallbackTrack = track;
      if (!frame) probe.hidden = true;
      schedule();
    },
  };
}
