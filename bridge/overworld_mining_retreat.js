import {dryFootCell, walkDryCell} from './dry_footing.js';
import {inspectNavigationEdge, navigationStandAt} from './navigation_risk.js';
import {navigationDimension} from './navigation_session.js';
import {observeOverworldMiningExits, overworldMiningRetreatEdge} from './overworld_mining_exits.js';

const point = ({x, y, z}) => ({x, y, z});
const sameCell = (a, b) => a.x === b.x && a.y === b.y && a.z === b.z;
const inColumn = (position, cell) => Math.floor(position.x) === cell.x && Math.floor(position.z) === cell.z;
const center = cell => cell.offset(0.5, 0, 0.5);
const CENTER_RADIUS = 0.185;

export async function walkObservedMiningRetreat(ctx, target) {
  const {bot, actionToken: token} = ctx;
  const {world, entity} = bot;
  const origin = dryFootCell(bot, entity.position);
  const initialHealth = bot.health;
  const steps = [];
  const sameWorld = () => bot.world === world && bot.entity === entity && navigationDimension(bot) === 'overworld' &&
    ctx.sameWorldSession?.() !== false;
  const current = () => !ctx.interrupted && !token?.cancelled && token?.isCurrent?.() !== false;
  const checkOwner = () => {
    token?.assertCurrent?.();
    if (!current()) throw Object.assign(new Error('矿道返程已取消'), {code: 'navigation_cancelled'});
  };
  const stoodAt = cell => sameWorld() && entity.onGround === true && !entity.isInWater && !entity.isInLava &&
    sameCell(dryFootCell(bot, entity.position), cell) &&
    Boolean(navigationStandAt(bot, entity.position, {rise: 0.025, drop: 0.025, policy: 'retreat'}));
  const result = (stopReason, detail) => ({
    status: stopReason ? steps.length ? 'partial' : 'failed' : 'succeeded',
    reason: stopReason && steps.length && sameWorld() ? 'coordinate_unreachable' : stopReason, detail,
    observed: {origin: point(origin), position: sameWorld() ? point(entity.position) : null,
      target: point(target), steps, on_ground: sameWorld() && entity.onGround === true, dimension: navigationDimension(bot),
      ...(stopReason && {stop_reason: stopReason})},
  });
  const stopped = (reason = 'mining_retreat_edge_changed') => sameWorld()
    ? result(reason, '已停止矿道返程，未确认站上目标格') : result('navigation_world_changed', '矿道返程期间世界已变化');

  checkOwner();
  if (!sameWorld()) return stopped();
  if ([target.x, target.y, target.z].some(value => !Number.isInteger(value)) || !stoodAt(origin)) {
    return stopped('mining_retreat_footing_unverified');
  }
  if (sameCell(origin, target)) return result(null, '已站稳在矿道返程目标格');

  const route = observeOverworldMiningExits(bot)?.retreat?.path;
  const end = route?.findIndex(cell => sameCell(cell, target)) ?? -1;
  if (end < 1) return stopped('mining_retreat_route_unverified');

  const walkContext = {bot, sleep: ctx.sleep, log: ctx.log, get interrupted() { return !current() || !sameWorld(); }};
  for (let index = 1; index <= end; index++) {
    checkOwner();
    const previous = route[index - 1];
    const next = route[index];
    const from = origin.offset(previous.x - origin.x, previous.y - origin.y, previous.z - origin.z);
    const to = origin.offset(next.x - origin.x, next.y - origin.y, next.z - origin.z);
    const edgeClear = () => current() && sameWorld() && bot.health >= initialHealth &&
      overworldMiningRetreatEdge(bot, from, to);
    if (!stoodAt(from) || !edgeClear()) return stopped();

    const fromCenter = center(from);
    const isCentered = () => Math.hypot(entity.position.x - fromCenter.x, entity.position.z - fromCenter.z) <= CENTER_RADIUS;
    if (!isCentered()) {
      // 先走到本格正中间，再从较低的顶板下起跳。每一段单独等物理落稳。
      const canCenter = () => edgeClear() && inColumn(entity.position, from) && Math.abs(entity.position.y - from.y) <= 0.025 &&
        inspectNavigationEdge(bot, entity.position, fromCenter, {policy: 'retreat', maxDrop: 0}).allowed;
      if (!canCenter() || await walkDryCell(walkContext, from, 'overworld', true, null, canCenter,
        {arrivalRadius: CENTER_RADIUS}) !== 'reached') {
        checkOwner();
        return stopped('mining_retreat_step_unreachable');
      }
    }

    const dryTakeoff = () => stoodAt(from) && edgeClear() && inspectNavigationEdge(bot, entity.position, center(to),
      {policy: 'retreat', maxDrop: 1}).allowed;
    if (!dryTakeoff()) return stopped();
    const inStep = () => {
      const position = entity.position;
      return edgeClear() && !entity.isInWater && !entity.isInLava &&
        (inColumn(position, from) || inColumn(position, to)) && position.y >= from.y - 0.025 && position.y <= to.y + 1.27;
    };
    const status = await walkDryCell(walkContext, to, 'overworld', true, null, inStep, {arrivalRadius: CENTER_RADIUS});
    checkOwner();
    if (status !== 'reached' || !stoodAt(to)) return stopped('mining_retreat_step_unreachable');
    steps.push(point(to));
  }
  return result(null, '沿已核验的干地退路站稳在目标格');
}
