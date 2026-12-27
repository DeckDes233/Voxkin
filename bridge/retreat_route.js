const DEFAULT_MAX_POINTS = 64;
const DEFAULT_MIN_DISTANCE = 1.5;

function pointOf(position) {
  if (!position) return null;
  const point = { x: Number(position.x), y: Number(position.y), z: Number(position.z) };
  return Object.values(point).every(Number.isFinite) ? point : null;
}

function distance(a, b) {
  return Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
}

function cell(point) {
  return [point.x, point.y, point.z].map(Math.floor).join(',');
}

export function createRetreatFailures({now = Date.now, retryMs = 5000} = {}) {
  const entries = new Map();
  const keyOf = (from, to, scope) => `${scope.dimension}:${scope.danger}:${cell(from)}:${cell(to)}`;

  return {
    has(from, to, scope) {
      if (!from || !to) return false;
      const key = keyOf(from, to, scope);
      const entry = entries.get(key);
      if (entry && now() < entry.expiresAt) return true;
      entries.delete(key);
      return false;
    },
    remember(from, to, scope) {
      if (!from || !to) return;
      const key = keyOf(from, to, scope);
      entries.delete(key);
      entries.set(key, {from: {...from}, to: {...to}, dimension: scope.dimension, expiresAt: now() + retryMs});
      if (entries.size > 96) entries.delete(entries.keys().next().value);
    },
    invalidate(position, dimension) {
      for (const [key, {from, to, dimension: oldDimension}] of entries) {
        if (dimension === oldDimension && ['x', 'y', 'z'].every(axis =>
          position[axis] >= Math.min(from[axis], to[axis]) - 2 &&
          position[axis] <= Math.max(from[axis], to[axis]) + 2)) entries.delete(key);
      }
    },
    clear() { entries.clear(); },
  };
}

export function isRetreatPathFailure(error) {
  return ['NoPath', 'Timeout', 'CollectTimeout'].includes(error?.name);
}

// 记录已走过的落脚位置，切换维度时清空，避免沿旧世界坐标盲走。
export function createRetreatTrail({ maxPoints = DEFAULT_MAX_POINTS, minDistance = DEFAULT_MIN_DISTANCE } = {}) {
  const limit = Math.max(2, Math.floor(Number(maxPoints) || DEFAULT_MAX_POINTS));
  const spacing = Math.max(0, Number(minDistance) || 0);
  let dimension = null;
  const points = [];

  return {
    record(position, currentDimension = '') {
      const point = pointOf(position);
      if (!point) return false;
      const nextDimension = String(currentDimension || '');
      if (dimension !== nextDimension) {
        points.length = 0;
        dimension = nextDimension;
      }
      if (points.length && distance(points[points.length - 1], point) < spacing) return false;
      points.push(point);
      if (points.length > limit) points.splice(0, points.length - limit);
      return true;
    },
    snapshot(currentDimension = '') {
      if (dimension !== String(currentDimension || '')) return [];
      return points.map((point) => ({ ...point }));
    },
    clear() {
      points.length = 0;
      dimension = null;
    },
  };
}

// 仅返回当前点之后的历史路点，最新到最旧；调用者可逐点做地形与威胁检查。
export function retreatWaypoints(trail, currentPosition, { minDistance = 1.5, maxWaypoints = 12 } = {}) {
  const current = pointOf(currentPosition);
  if (!current || !Array.isArray(trail)) return [];
  const threshold = Math.max(0, Number(minDistance) || 0);
  const maximum = Math.max(1, Math.floor(Number(maxWaypoints) || 12));
  const candidates = [];
  for (let index = trail.length - 1; index >= 0 && candidates.length < maximum; index -= 1) {
    const point = pointOf(trail[index]);
    if (!point) continue;
    const gap = distance(current, point);
    if (gap <= 0.001 || gap < threshold) continue;
    if (candidates.length && distance(candidates[candidates.length - 1], point) < threshold) continue;
    candidates.push(point);
  }
  return candidates;
}

// 使用调用方提供的 pathfinder/Goal 构造器执行撤退，避免模块依赖游戏运行时。
// 每次抵达后都重新检查危险度；路点失效时跳过，成功必须有真实位移。
export async function retreatAlongTrail({
  trail,
  currentPosition,
  pathfinder,
  makeGoal,
  gotoWaypoint,
  safetyScore,
  isSafe = () => true,
  failures,
  scope,
  minDistance = 1.5,
  maxWaypoints = 12,
  interruptOnFuse = false,
  timeoutMs = 5000,
}) {
  if ((!pathfinder || typeof pathfinder.goto !== 'function') && typeof gotoWaypoint !== 'function') return false;
  if (typeof makeGoal !== 'function') return false;
  const origin = pointOf(typeof currentPosition === 'function' ? currentPosition() : currentPosition);
  if (!origin) return false;
  const initialSafety = typeof safetyScore === 'function' ? Number(safetyScore(origin)) : NaN;
  for (const waypoint of retreatWaypoints(trail, origin, { minDistance, maxWaypoints })) {
    if (!isSafe(waypoint)) continue;
    const from = pointOf(typeof currentPosition === 'function' ? currentPosition() : currentPosition);
    if (failures?.has(from, waypoint, scope)) continue;
    try {
      const goal = makeGoal(waypoint);
      if (typeof gotoWaypoint === 'function') await gotoWaypoint(goal, timeoutMs);
      else await pathfinder.goto(goal);
    } catch (error) {
      // 引爆威胁会随时间变化，不能当作静态障碍连续换路点。
      if (error?.code === 'fusing_creeper') {
        if (interruptOnFuse) throw error;
        continue;
      }
      if (['AbortError', 'GoalChanged', 'PathStopped'].includes(error?.name) ||
          ['STALE_ACTION_OWNER', 'navigation_cancelled', 'navigation_world_changed'].includes(error?.code)) return false;
      const current = pointOf(typeof currentPosition === 'function' ? currentPosition() : currentPosition);
      if (isRetreatPathFailure(error) && current && from && cell(current) === cell(from)) failures?.remember(from, waypoint, scope);
      continue;
    }
    const current = pointOf(typeof currentPosition === 'function' ? currentPosition() : currentPosition);
    if (!current || distance(origin, current) < minDistance) {
      if (current && from && distance(from, current) < 0.3) failures?.remember(from, waypoint, scope);
      continue;
    }
    if (typeof safetyScore !== 'function') return true;
    const resultingSafety = Number(safetyScore(current));
    if (Number.isFinite(initialSafety) && Number.isFinite(resultingSafety) && resultingSafety > initialSafety) return true;
  }
  return false;
}
