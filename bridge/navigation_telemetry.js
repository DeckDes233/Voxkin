import {navigationViewSnapshot} from './navigation_session.js';

const MAX_PATH_POINTS = 48;
const MAX_TRACE_POINTS = 64;
const MAX_VISITED_CELLS = 128;

const telemetry = new WeakMap();
const motionControls = ['forward', 'back', 'left', 'right', 'jump'];

function point(value) {
  return value && [value.x, value.y, value.z].every(Number.isFinite)
    ? {x: value.x, y: value.y, z: value.z} : null;
}

function angle(value) {
  return Number.isFinite(value) ? Math.atan2(Math.sin(value), Math.cos(value)) : null;
}

function goalTarget(goal) {
  return point(goal?.entity?.position ?? goal?.block?.position ?? goal?.pos ?? goal);
}

function cellKey({x, y, z}) {
  return `${Math.floor(x)},${Math.floor(y + 0.05)},${Math.floor(z)}`;
}

function movementMode(bot) {
  if (bot.pathfinder?.goal) return 'path';
  return motionControls.some(control => bot.getControlState?.(control)) ? 'manual' : 'idle';
}

function distanceBetween(a, b) {
  return Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
}

export function installNavigationTelemetry(bot, {now = Date.now, trace} = {}) {
  let latest = null;
  let world = null;
  let dimension = '';
  let previous = null;
  let path = [];
  let status = null;
  let resetReason = null;
  let replans = 0;
  let failures = 0;
  let revisions = 0;
  let goalUpdates = 0;
  let discontinuities = 0;
  let recentPositions = [];
  let distance = 0;
  let visits = new Set();
  let cells = [];
  let revisits = 0;
  let firstLivelockAt = null;
  let lastTraceAt = -Infinity;
  let lastTraceViewEvent = 0;
  let lastSampleAt = -Infinity;
  let lastPointAt = -Infinity;
  let manualRoute = null;

  function clearPositionHistory() {
    latest = null;
    previous = null;
    recentPositions = [];
    visits = new Set();
    cells = [];
    lastPointAt = -Infinity;
  }

  function noteCell(position) {
    const cell = cellKey(position);
    if (cells.at(-1) === cell) return;
    if (visits.has(cell)) {
      revisits++;
      visits.delete(cell);
    }
    visits.add(cell);
    if (visits.size > MAX_VISITED_CELLS) visits.delete(visits.values().next().value);
    cells.push(cell);
    if (cells.length > 4) cells.shift();
  }

  function sample() {
    const position = point(bot.entity?.position);
    if (!position) return;
    const timestamp = Math.max(now(), lastSampleAt + 1);
    lastSampleAt = timestamp;
    const mode = manualRoute ? 'manual' : movementMode(bot);
    const liveTarget = manualRoute?.target ?? goalTarget(bot.pathfinder?.goal);
    const currentDimension = String(bot.game?.dimension || '');
    if (world !== bot.world || dimension !== currentDimension) {
      clearPositionHistory();
      path = [];
      world = bot.world;
      dimension = currentDimension;
    }
    const yaw = angle(bot.entity.yaw);
    const pitch = angle(bot.entity.pitch);
    let travel = null;
    let step = 0;
    if (previous) {
      const dx = position.x - previous.x;
      const dz = position.z - previous.z;
      const horizontal = Math.hypot(dx, dz);
      step = distanceBetween(position, previous);
      if (horizontal > 2 || step > 5) {
        // 服务端的位置修正、传送和换维度不能作为步行距离。
        discontinuities++;
        clearPositionHistory();
        step = 0;
      } else {
        if (mode !== 'idle' || latest?.mode !== 'idle') distance += step;
        if (horizontal >= 0.01) travel = angle(Math.atan2(-dx, -dz));
      }
    }
    if (timestamp - lastPointAt >= 200) {
      recentPositions.push(position);
      if (recentPositions.length > MAX_TRACE_POINTS) recentPositions.shift();
      lastPointAt = timestamp;
    }
    if (mode === 'idle') cells = [];
    else noteCell(position);
    const livelock = cells.length === 4 && cells[0] === cells[2] && cells[1] === cells[3];
    if (livelock && firstLivelockAt === null) firstLivelockAt = timestamp;
    const pendingPath = manualRoute?.path ?? path;
    while (pendingPath.length && Math.abs(pendingPath[0].x - position.x) <= 0.35 &&
        Math.abs(pendingPath[0].z - position.z) <= 0.35 && Math.abs(pendingPath[0].y - position.y) < 1) {
      pendingPath.shift();
    }
    previous = position;
    latest = {
      sampled_at_ms: timestamp,
      position,
      yaw_rad: yaw,
      pitch_rad: pitch,
      travel_yaw_rad: travel,
      mode,
      target: liveTarget,
      path_status: manualRoute ? 'observed_dry_steps' : status,
      path_reset_reason: manualRoute ? null : resetReason,
      replans,
      failures,
      revisits,
      distance_walked: distance,
      distance_to_target: liveTarget ? distanceBetween(position, liveTarget) : null,
      livelock,
      first_livelock_at_ms: firstLivelockAt,
      goal_updates: goalUpdates,
      path_updates: revisions,
      position_discontinuities: discontinuities,
      ...navigationViewSnapshot(bot, {includeEvents: false}),
    };
    if (trace && timestamp - lastTraceAt >= 100) {
      const fresh = navigationViewSnapshot(bot, {afterEvent: lastTraceViewEvent})?.view_events ?? [];
      const dropped = fresh.length ? fresh[0].sequence - lastTraceViewEvent - 1 : 0;
      trace({...latest, dimension, horizontal_movement: travel !== null, view_events: fresh,
        ...(dropped > 0 ? {view_events_dropped: dropped} : {})});
      if (fresh.length) lastTraceViewEvent = fresh.at(-1).sequence;
      lastTraceAt = timestamp;
    }
  }

  bot.on('goal_updated', goal => {
    path = [];
    cells = [];
    if (goal) {
      goalUpdates++;
      status = 'planning';
      resetReason = null;
    }
  });
  bot.on('path_update', result => {
    revisions++;
    path = (result.path ?? []).slice(0, MAX_PATH_POINTS).map(point).filter(Boolean);
    status = result.status;
    if (status === 'noPath' || status === 'timeout') failures++;
  });
  bot.on('path_reset', reason => {
    path = [];
    if (reason === 'goal_updated') return;
    resetReason = reason;
    status = 'planning';
    replans++;
  });
  bot.on('goal_reached', () => {
    path = [];
    status = 'goal_reported_reached';
  });
  bot.on('path_stop', () => { path = []; });
  bot.on('forcedMove', () => {
    discontinuities++;
    clearPositionHistory();
  });
  bot.on('physicsTick', sample);
  telemetry.set(bot, {
    snapshot: () => latest && {
      ...latest,
      ...navigationViewSnapshot(bot),
      path: [...(manualRoute?.path ?? path)],
      recent_positions: [...recentPositions],
    },
    manualActive: () => Boolean(manualRoute),
    trackManual(cells) {
      const nodes = cells.map(cell => point(cell.offset(0.5, 0, 0.5))).filter(Boolean);
      const route = {target: nodes.at(-1), path: nodes.slice(0, MAX_PATH_POINTS)};
      manualRoute = route;
      return () => { if (manualRoute === route) manualRoute = null; };
    },
  });
}

export function navigationSnapshot(bot) {
  return telemetry.get(bot)?.snapshot() ?? null;
}

export function navigationActive(bot) {
  return Boolean(bot?.entity && (telemetry.get(bot)?.manualActive() || movementMode(bot) !== 'idle'));
}

export function trackManualNavigation(bot, cells) {
  return telemetry.get(bot)?.trackManual(cells) ?? (() => {});
}
