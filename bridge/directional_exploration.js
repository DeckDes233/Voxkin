import {dryMiningFooting, followDryGround, followNetherPath, reachableDryGround, withDryGroundMovement} from './dry_footing.js';
import {inspectNavigationEdge} from './navigation_risk.js';
import {navigationDimension, navigationPosition} from './navigation_session.js';

const cell = p => ({x: Math.floor(p.x), y: Math.floor(p.y), z: Math.floor(p.z)});
const key = p => `${Math.floor(p.x)},${Math.floor(p.y)},${Math.floor(p.z)}`;
const validPoint = p => p && [p.x, p.y, p.z].every(Number.isFinite);
const edgeKey = (a, b) => `${key(a)}>${key(b)}`;

export async function exploreSegment(args, ctx) {
  return runDirectionalSegment(args, ctx);
}

export function runDirectionalSegment(args, ctx, options) {
  return runSegment(args, ctx, options, false);
}

export function runGatheringSegment(args, ctx, options) {
  if (typeof options?.authorize !== 'function') throw new TypeError('短程资源搜索需要调用方的安全检查');
  return runSegment(args, ctx, options, true);
}

async function runSegment(args, ctx, {authorize, accept, onCandidate, onWaypoint, timeoutMs = 60000} = {}, gathering) {
  const {bot} = ctx;
  const value = args.direction;
  if (!value || ![value.x, value.z].every(Number.isFinite) || (!value.x && !value.z)) {
    throw new Error('direction 需要非零的有限水平向量');
  }
  const magnitude = Math.max(Math.abs(value.x), Math.abs(value.z));
  const norm = Math.hypot(value.x / magnitude, value.z / magnitude);
  const direction = {x: value.x / magnitude / norm, z: value.z / magnitude / norm};
  const distance = args.distance ?? 24;
  if (!Number.isFinite(distance) || distance < 1 || distance > 48) throw new Error('distance 必须在 1–48 格之间');
  if (args.risk_policy != null && args.risk_policy !== 'survival') throw new Error('不支持指定的探索风险策略');
  const revision = args.intent_revision ?? 0;
  if (!Number.isSafeInteger(revision) || revision < 0) throw new Error('intent_revision 需要非负整数');
  if (args.allow_detours != null && typeof args.allow_detours !== 'boolean') throw new Error('allow_detours 需要布尔值');
  const detours = args.allow_detours !== false;
  if (!bot?.entity || !bot.pathfinder?.movements) throw new Error('定向探索需要已连接的角色与寻路器');
  const start = navigationPosition(bot), world = bot.world;
  const along = p => (p.x - start.x) * direction.x + (p.z - start.z) * direction.z;
  const across = p => Math.abs((p.z - start.z) * direction.x - (p.x - start.x) * direction.z);
  const prior = args.continuation?.dimension === start.dimension && args.continuation?.intent_revision === revision
    ? args.continuation : {};
  const visited = new Map();
  const visitedKeys = new Set(Array.isArray(prior.recent_cells) ? prior.recent_cells.slice(-128).filter(validPoint).map(key) : []);
  const failedEdges = Array.isArray(prior.failed_edges) ? prior.failed_edges.slice(-16).filter(edge =>
    validPoint(edge?.from) && validPoint(edge?.to) && Number.isFinite(edge.at_ms) &&
    edge.at_ms <= Date.now() && Date.now() - edge.at_ms < 60000) : [];
  const failed = new Set(failedEdges.map(edge => edgeKey(edge.from, edge.to)));
  const startKey = key(start);
  let previous = start;
  let discontinuity = false;
  let reason = 'exploration_frontier_blocked';
  let attempted = null;
  const deadline = Date.now() + timeoutMs;
  const sameWorld = () => bot.world === world && navigationDimension(bot) === start.dimension;
  const record = () => {
    if (!bot.entity || !sameWorld()) { discontinuity = true; return; }
    const p = navigationPosition(bot);
    const displacement = Math.hypot(previous.x - p.x, previous.y - p.y, previous.z - p.z);
    previous = p;
    if (displacement > 2.5 || !bot.entity.onGround || key(p) === startKey || visited.size >= 128) {
      if (displacement > 2.5) discontinuity = true;
      return;
    }
    visited.set(key(p), cell(p));
  };
  const ready = () => {
    if (ctx.interrupted) { reason = 'navigation_cancelled'; return false; }
    if (discontinuity || !sameWorld()) { reason = 'navigation_world_changed'; return false; }
    if (!gathering && (bot.health <= 10 || bot.food < 9)) { reason = 'resources_required'; return false; }
    if (Date.now() >= deadline) { reason = 'navigation_timeout'; return false; }
    return true;
  };
  let safetyError;
  const check = () => {
    try { authorize?.(); }
    catch (error) { safetyError = error; throw error; }
    if (!ready()) throw new Error('定向探索需要重新检查当前位置');
  };
  const onCorrection = () => {
    const actual = bot.entity?.position;
    if (!actual || !sameWorld() || Math.hypot(previous.x - actual.x, previous.y - actual.y, previous.z - actual.z) > 0.5) {
      discontinuity = true;
    }
  };

  bot.on?.('physicsTick', record);
  bot.on?.('forcedMove', onCorrection);
  try {
    if (ready()) check();
    if (ready() && !dryMiningFooting(bot, bot.entity.position)) {
      if (!bot.entity.isInWater || typeof ctx.swimToShore !== 'function') reason = 'footing_unverified';
      else if (await ctx.swimToShore('定向探索先靠岸', 16000, 8)) reason = 'recovered_dry_ground';
      else reason = 'shore_unreachable';
    } else if (ready()) {
      const nether = start.dimension === 'the_nether';
      const radius = Math.ceil(Math.max(distance + 4, distance * (detours ? 1.6 : 1.4)));
      const scan = await reachableDryGround(ctx, Math.min(6000, (distance + 6) ** 2 * 3), radius,
        nether, false, -Infinity, false, null, true, {
          check,
          allowStep(from, to) {
            if (failed.has(edgeKey(from, to))) return false;
            const f = from.offset(0.5, 0, 0.5), t = to.offset(0.5, 0, 0.5);
            if (!detours && (along(t) < -0.5 || across(t) > 1.35)) return false;
            if (detours && (along(t) < -Math.min(8, distance / 2) || across(t) > Math.min(20, distance))) return false;
            return inspectNavigationEdge(bot, f, t, {policy: 'exploration', maxDrop: 1, checkThreats: false}).allowed;
          },
        });
      check();
      const startCell = scan.here;
      const maxSteps = Math.max(5, distance * (detours ? 1.8 : 1.5));
      const choices = [];
      for (const to of scan.points) {
        const foot = to.offset(0.5, 0, 0.5);
        if (failed.has(edgeKey(startCell, to)) || (!detours && along(foot) < 1) || accept?.(foot) === false) continue;
        let depth = 0;
        let from = to;
        let fresh = 0;
        while (scan.parents.has(from.toString()) && depth <= maxSteps) {
          depth++;
          if (!visitedKeys.has(key(from))) fresh++;
          from = scan.parents.get(from.toString());
        }
        const useful = Math.min(distance, 2);
        if (depth < 1 || depth > maxSteps || !fresh || (along(foot) < useful && across(foot) < useful)) continue;
        const risk = inspectNavigationEdge(bot, foot, foot, {policy: 'exploration'});
        if (!risk.allowed) continue;
        const forward = along(foot);
        // 寻路器可在格中心前约 0.35 格停步，候选给实际投影留一点到达余量。
        const aimDistance = distance + 0.55;
        const score = Math.min(forward, aimDistance) * 3 - Math.max(0, forward - aimDistance) * 2 - across(foot) * 0.55 +
          fresh * 0.35 - depth * 0.24 - risk.cost * 3 - (visitedKeys.has(key(to)) ? 14 : 0);
        choices.push({to, score});
      }
      const best = choices.sort((a, b) => b.score - a.score)[0];
      if (best) {
        attempted = {from: cell(startCell), to: cell(best.to)};
        onCandidate?.(best.to);
        const walking = Object.create(ctx);
        walking.walkOnce = (x, y, z, radius, timeout) => ctx.walkOnce(x, y, z, radius, Math.max(1, Math.min(timeout, deadline - Date.now())));
        const outcome = await withDryGroundMovement(bot, () => nether
          ? followNetherPath(ctx, scan.parents, best.to)
          : followDryGround(walking, scan.parents, best.to, check, onWaypoint, {walkElevationChanges: start.dimension === 'overworld'}), gathering);
        reason = outcome === 'reached' ? 'exploration_frontier_reached' : outcome === 'cancelled' ? 'navigation_cancelled' : 'exploration_edge_blocked';
        if (outcome !== 'reached' && outcome !== 'cancelled') failedEdges.push({...attempted, at_ms: Date.now()});
      }
    }
  } catch (error) {
    if (safetyError) throw safetyError;
    if (ready()) {
      reason = error.code ?? 'exploration_edge_blocked';
      if (attempted) failedEdges.push({...attempted, at_ms: Date.now()});
      ctx.log?.('定向探索停步', error.message);
    }
  } finally {
    bot.removeListener?.('physicsTick', record);
    bot.removeListener?.('forcedMove', onCorrection);
  }
  record();
  const end = bot.entity ? navigationPosition(bot) : previous;
  const verified = sameWorld() && !discontinuity;
  const net = verified ? along(end) : 0;
  const effects = verified ? [...visited.values()] : [];
  const moved = verified && Math.hypot(end.x - start.x, end.z - start.z) >= 0.5;
  const status = !ready() && reason === 'navigation_cancelled' ? 'cancelled' : !verified ? 'unknown' : net >= distance && bot.entity.onGround
    ? 'succeeded' : moved || effects.length ? 'partial' : 'blocked';
  return {status, reason: status === 'succeeded' ? 'segment_distance_verified' : reason,
    detail: verified ? `从实际脚位前进 ${net.toFixed(1)} 格，记录 ${effects.length} 处经过的脚位` : '世界或位置发生变化，当前路段需要重新观察',
    observed: {position: verified ? end : undefined, direction_projection: net},
    effects: {visited_cells: effects},
    continuation: verified ? {dimension: start.dimension, intent_revision: revision, frontier: end,
      failed_edges: failedEdges.slice(-16), recent_cells: [...new Map([...(Array.isArray(prior.recent_cells) ? prior.recent_cells.slice(-128).filter(validPoint).map(p => [key(p), p]) : []), ...visited]).values()].slice(-128)}
      : undefined};
}
