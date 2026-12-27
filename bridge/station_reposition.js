import {dryMiningFooting, walkDryCell} from './dry_footing.js';
import {inspectNavigationEdge} from './navigation_risk.js';
import {isDryPlacementTarget, playerOverlapsBlock, visiblePlacementSupport} from './placement.js';

const point = ({x, y, z}) => ({x, y, z});

function canCenter(bot, origin) {
  const {entity} = bot;
  return entity.onGround === true && !entity.isInWater && !entity.isInLava && bot.health > 0 &&
    ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension) &&
    entity.position.floored().equals(origin) && Math.abs(entity.position.y - origin.y) <= 0.025 &&
    dryMiningFooting(bot, origin) && inspectNavigationEdge(bot, entity.position, origin.offset(0.5, 0, 0.5),
      {policy: 'retreat', maxDrop: 0}).allowed;
}

// 只看玩家身体可能压住的同层邻格。发现一个可见支撑面后才检查回中路径。
export function observeStationReposition(bot) {
  const position = bot?.entity?.position;
  if (!position?.floored || !bot.world?.raycast || !bot.blockAt || !bot.entity.onGround) return null;
  const origin = position.floored();
  for (const [x, z] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
    const target = origin.offset(x, 0, z);
    if (!playerOverlapsBlock(bot.entity, target) || !isDryPlacementTarget(bot.blockAt(target)) ||
        !dryMiningFooting(bot, target) || !visiblePlacementSupport(bot, target)) continue;
    return canCenter(bot, origin) ? {origin: point(origin), target: point(target)} : null;
  }
  return null;
}

// 同格回中只处理已站稳的干地。调用方负责核对各自施工位置的约束。
export async function centerOnDryFooting(ctx, origin, available, before = null) {
  const {bot, actionToken: token} = ctx;
  const {world, entity, health} = bot;
  const current = () => !ctx.interrupted && !token?.cancelled && token?.isCurrent?.() !== false &&
    ctx.sameWorldSession?.() !== false && bot.world === world && bot.entity === entity;
  const safe = () => current() && bot.health >= health && canCenter(bot, origin) && available();
  if (!safe() || (before && !before())) return false;
  const step = {bot, log: ctx.log, sleep: ctx.sleep, get interrupted() { return !current(); }};
  if (await walkDryCell(step, origin, 'overworld', false, null, safe, {arrivalRadius: 0.185}) !== 'reached') return false;
  return safe();
}

export async function centerForStation(ctx, plan) {
  const {bot} = ctx;
  const {entity} = bot;
  const origin = entity.position.floored();
  if (!origin.equals(plan.origin)) return false;
  const target = origin.offset(plan.target.x - origin.x, 0, plan.target.z - origin.z);
  const available = () => !ctx.findHostile?.(8) && isDryPlacementTarget(bot.blockAt(target)) && dryMiningFooting(bot, target);
  const before = () => playerOverlapsBlock(entity, target) && visiblePlacementSupport(bot, target);
  return await centerOnDryFooting(ctx, origin, available, before) &&
    !playerOverlapsBlock(entity, target) && Boolean(visiblePlacementSupport(bot, target));
}
