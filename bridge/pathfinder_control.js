import goals from 'mineflayer-pathfinder/lib/goals.js';

const SURVIVAL_BLOCK_REACH = 4.5;

export function blockInReach(bot, block, feet = bot.entity.position) {
  const eye = feet.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  const position = block.position;
  const reach = SURVIVAL_BLOCK_REACH;
  if (eye.distanceTo(position.offset(0.5, 0.5, 0.5)) > reach + 1.5) return false;
  const hit = (point, matcher) => {
    const delta = point.minus(eye);
    const distance = delta.norm();
    if (distance === 0) return false;
    const first = bot.world.raycast(eye, delta.scaled(1 / distance), Math.min(reach, distance + 0.001), matcher);
    if (!first?.position.equals(position)) return false;
    return Boolean(matcher) || eye.distanceTo(first.intersect) <= reach;
  };
  if (!block.shapes.length) {
    // 小麦等没有碰撞箱的方块仍有交互目标，前方的实体碰撞箱仍会挡住视线。
    const center = position.offset(0.5, 0.5, 0.5);
    return eye.distanceTo(center) <= reach && hit(center, (candidate, ray) =>
      position.equals(candidate.position) || ray.intersect(candidate.shapes, candidate.position));
  }
  for (const [x0, y0, z0, x1, y1, z1] of block.shapes) {
    const center = position.offset((x0 + x1) / 2, (y0 + y1) / 2, (z0 + z1) / 2);
    const x = Math.max(position.x + x0, Math.min(position.x + x1, eye.x));
    const y = Math.max(position.y + y0, Math.min(position.y + y1, eye.y));
    const z = Math.max(position.z + z0, Math.min(position.z + z1, eye.z));
    const nearest = position.offset(x - position.x, y - position.y, z - position.z);
    if (eye.distanceTo(nearest) > reach) continue;
    if (hit(center) || hit(nearest)
        || (x !== eye.x && hit(center.offset(x - center.x, 0, 0)))
        || (y !== eye.y && hit(center.offset(0, y - center.y, 0)))
        || (z !== eye.z && hit(center.offset(0, 0, z - center.z)))) return true;
  }
  return false;
}

export class BlockReachGoal extends goals.GoalLookAtBlock {
  constructor(bot, block) {
    super(block.position, bot.world, {reach: SURVIVAL_BLOCK_REACH, entityHeight: bot.entity.eyeHeight});
    this.bot = bot;
    this.block = block;
  }

  isEnd(node) {
    // A* 使用格坐标，实际交互使用脚下的小数坐标。两者使用同一套眼睛到目标的视线。
    return blockInReach(this.bot, this.block, node.offset(0.5, 0, 0.5));
  }
}

export function stopPathfinderAndClearGoal(pathfinder) {
  if (typeof pathfinder?.stop !== 'function' || typeof pathfinder.setGoal !== 'function') return false;
  pathfinder.stop();
  pathfinder.setGoal(null);
  return true;
}

export function pathfinderGoalPosition(bot, goal) {
  const {position, onGround} = bot.entity;
  const feet = position.floored();
  if (goal.isEnd(feet) || onGround !== true || position.y - feet.y <= 0.001) return feet;
  const support = bot.blockAt(feet, false);
  const x = position.x - feet.x, y = position.y - feet.y, z = position.z - feet.z;
  // 与 A* 的起点表示一致。半砖等方块的真实脚位仍在其所在格，通行格在上面。
  const onPartialBlock = support?.shapes?.some(([x0, , z0, x1, y1, z1]) =>
    y1 < 1 && Math.abs(y1 - y) < 0.01 && x >= x0 && x <= x1 && z >= z0 && z <= z1);
  return onPartialBlock ? feet.offset(0, 1, 0) : feet;
}

export function travelCompletionGoals(x, y, z, radius, allowHorizontalArrival) {
  const exact = new goals.GoalNear(x, y, z, radius);
  return allowHorizontalArrival ? [exact, new goals.GoalXZ(x, z)] : [exact];
}

// stop() 是软停止；清空 goal 才会让当前 goto 的 Promise 结束并释放监听器。
export async function gotoWithTimeout(pathfinder, goal, timeoutMs, message = '寻路超时', currentPosition) {
  let timedOut = false;
  const movement = pathfinder.goto(goal);
  const timer = setTimeout(() => {
    if (pathfinder.goal && pathfinder.goal !== goal) return;
    timedOut = true;
    stopPathfinderAndClearGoal(pathfinder);
  }, timeoutMs);
  try {
    const result = await movement;
    if (currentPosition && !goal.isEnd(currentPosition().floored())) {
      const error = new Error('寻路已结束，但实际坐标尚未进入目标范围');
      error.name = 'NoPath';
      throw error;
    }
    return result;
  } finally {
    clearTimeout(timer);
    if (pathfinder.goal === goal) stopPathfinderAndClearGoal(pathfinder);
    if (timedOut) {
      const error = new Error(message);
      error.name = 'CollectTimeout';
      throw error;
    }
  }
}

// 路上已经实际入包时，释放这一次拾取的目标和 Mineflayer goto 的监听器。
export async function gotoUntilInventoryGain(pathfinder, goal, inventory, gained, cancelled, walk) {
  if (!cancelled() && gained()) return;
  const onSlot = () => {
    if (!cancelled() && gained() && pathfinder.goal === goal) stopPathfinderAndClearGoal(pathfinder);
  };
  inventory.on('updateSlot', onSlot);
  try {
    await walk();
  } catch (error) {
    if (cancelled() || !gained()) throw error;
  } finally {
    inventory.removeListener('updateSlot', onSlot);
  }
}

export function waitForInventoryGain(inventory, gained, timeoutMs, token) {
  if (gained() || token?.cancelled) return Promise.resolve();
  return new Promise(resolve => {
    const hooks = token?.cancelHooks || (token ? (token.cancelHooks = new Set()) : null);
    const finish = () => {
      clearTimeout(timer);
      hooks?.delete(finish);
      inventory.removeListener('updateSlot', onSlot);
      resolve();
    };
    const onSlot = () => { if (gained()) finish(); };
    const timer = setTimeout(finish, timeoutMs);
    inventory.on('updateSlot', onSlot);
    hooks?.add(finish);
  });
}
