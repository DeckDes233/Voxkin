import { dryFootCell, dryMiningFooting } from './dry_footing.js';
import { CARDINAL_HEADINGS, isPassableBlock, safeStairOpening } from './mining_site.js';
import { inspectNavigationEdge, navigationHazard } from './navigation_risk.js';
import { surfaceSkyLight } from './water_escape.js';

const point = p => ({x: p.x, y: p.y, z: p.z});
const center = p => p.offset(0.5, 0, 0.5);

export function overworldMiningRetreatEdge(bot, from, to) {
  const rise = to.y - from.y;
  if (Math.abs(to.x - from.x) + Math.abs(to.z - from.z) !== 1 || rise < 0 || rise > 1) return false;
  if (!dryMiningFooting(bot, from) || !dryMiningFooting(bot, to)) return false;
  if (rise > 0) {
    const extraHeadroom = bot.blockAt(from.offset(0, 2, 0), false);
    if (extraHeadroom?.boundingBox !== 'empty' || navigationHazard(extraHeadroom)) return false;
  }
  return inspectNavigationEdge(bot, center(from), center(to), {policy: 'retreat', maxDrop: 1}).allowed;
}

function openingObstruction(bot, at) {
  for (const p of [at, at.offset(0, 1, 0), ...CARDINAL_HEADINGS.map(h => at.offset(h.x, 0, h.z))]) {
    const block = bot.blockAt(p, false);
    const hazard = navigationHazard(block);
    const reason = hazard === 'terrain_unknown' ? 'unknown_terrain' : hazard;
    if (reason) return {position: point(p), block: block?.name ?? null, reason};
  }
  const roof = at.offset(0, 1, 0);
  return {position: point(roof), block: bot.blockAt(roof, false)?.name ?? null, reason: 'falling_block'};
}

export function inspectOverworldMiningStep(bot, from, heading, {coveredOnly = false} = {}) {
  const front = from.offset(heading.x, 0, heading.z);
  const raised = front.offset(0, 1, 0);
  const result = {direction: heading.name, position: point(front), loaded: true, feasible: false};
  if (overworldMiningRetreatEdge(bot, from, raised)) result.up_step = point(raised);
  const stop = (reason, message, pos, block) => ({...result, reason, message,
    ...(pos ? {obstruction: {position: point(pos), block: block?.name ?? null, reason}} : {})});

  const supportAt = front.offset(0, -1, 0);
  const support = bot.blockAt(supportAt, false);
  const frontBlock = bot.blockAt(front, false);
  const above = bot.blockAt(raised, false);
  if (!support || !frontBlock || !above) {
    const missing = !support ? supportAt : !frontBlock ? front : raised;
    return {...stop('unknown_terrain', '横移的落点、支撑或净空尚未加载', missing), loaded: false};
  }
  if (coveredOnly) {
    for (const p of [from, front]) {
      const roof = p.offset(0, 2, 0);
      const sky = surfaceSkyLight(bot, roof);
      if (!Number.isFinite(sky)) {
        return {...stop('unknown_terrain', '横移的顶板或天光未得到确认', roof), loaded: false};
      }
      if (sky !== 0) return stop('not_covered', '前方无法确认有遮挡', roof);
    }
  }
  if (support.boundingBox !== 'block' || navigationHazard(support) || !dryMiningFooting(bot, from)) {
    return stop('unsafe_support', '横移前方缺少安全支撑', supportAt, support);
  }
  // 先清头部再清脚部。投影只为复核开口规则，不改动已加载世界。
  const cleared = new Set();
  const projected = Object.create(bot);
  projected.blockAt = (p, ...args) => cleared.has(p.floored().toString())
    ? {name: 'air', boundingBox: 'empty', shapes: [], position: p}
    : bot.blockAt(p, ...args);
  for (const [at, block] of [[raised, above], [front, frontBlock]]) {
    const hazard = navigationHazard(block);
    if (hazard) return stop(hazard, '横移的脚位或净空中有危险方块', at, block);
    if (isPassableBlock(block)) continue;
    if (!safeStairOpening(projected, at)) {
      const obstruction = openingObstruction(projected, at);
      return {...result, loaded: obstruction.reason !== 'unknown_terrain', reason: obstruction.reason,
        obstruction, message: '开挖会暴露流体、落块或未知地形'};
    }
    cleared.add(at.toString());
  }
  if (result.up_step && cleared.has(front.toString())) {
    return stop('up_stair_support', '横挖会破坏可步行上阶的支撑', front, frontBlock);
  }
  const geometry = inspectNavigationEdge(projected, center(from), center(front), {policy: 'exploration', maxDrop: 0});
  if (!geometry.allowed) {
    const unknown = geometry.reason === 'terrain_unknown';
    return {...stop(unknown ? 'unknown_terrain' : geometry.reason, '开挖后的落脚点或横移路径无法核验', front, frontBlock),
      loaded: !unknown};
  }
  return {...result, feasible: true, reason: null, requires_dig: cleared.size > 0};
}

function findUpwardRetreat(bot, origin) {
  const queue = [{position: origin, parent: null, depth: 0}];
  const visited = new Set([origin.toString()]);
  let highest = queue[0];
  for (let index = 0; index < queue.length && index < 64; index += 1) {
    const current = queue[index];
    if (current.position.y > highest.position.y) highest = current;
    if (current.position.y >= origin.y + 2) break;
    if (current.depth >= 10) continue;
    for (const {x, z} of CARDINAL_HEADINGS) {
      for (const dy of [1, 0]) {
        const to = current.position.offset(x, dy, z);
        const key = to.toString();
        if (queue.length >= 64 || visited.has(key) || !overworldMiningRetreatEdge(bot, current.position, to)) continue;
        visited.add(key);
        queue.push({position: to, parent: current, depth: current.depth + 1});
      }
    }
  }
  if (highest.position.y === origin.y) return null;
  const path = [];
  for (let node = highest; node; node = node.parent) path.push(point(node.position));
  return {position: point(highest.position), path: path.reverse()};
}

export function observeOverworldMiningExits(bot) {
  if (String(bot?.game?.dimension).replace(/^minecraft:/, '') !== 'overworld' ||
      !bot.entity?.onGround || !bot.entity.position?.floored || typeof bot.blockAt !== 'function') return null;
  const origin = dryFootCell(bot, bot.entity.position);
  if (!dryMiningFooting(bot, origin) || surfaceSkyLight(bot, origin.offset(0, 2, 0)) !== 0) return null;
  const candidates = CARDINAL_HEADINGS.map(heading => {
    const {message, ...evidence} = inspectOverworldMiningStep(bot, origin, heading, {coveredOnly: true});
    const supportAt = origin.offset(heading.x, -2, heading.z);
    const support = bot.blockAt(supportAt, false);
    // 与下探阶梯使用同一格。只有已加载并带完整支撑顶面的干方块才报告实心。
    const solid = support?.boundingBox === 'block' && !navigationHazard(support) &&
      support.shapes?.some(([x0, , z0, x1, y1, z1]) => x0 === 0 && z0 === 0 && x1 === 1 && y1 === 1 && z1 === 1);
    const descentSupport = {position: point(supportAt), loaded: Boolean(support), name: support?.name ?? null, solid: Boolean(solid)};
    return {...evidence, descent_support: descentSupport};
  });
  return {origin: point(origin), candidates, retreat: findUpwardRetreat(bot, origin)};
}
