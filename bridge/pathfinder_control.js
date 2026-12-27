import goals from 'mineflayer-pathfinder/lib/goals.js';
import Move from 'mineflayer-pathfinder/lib/move.js';
import Movements from 'mineflayer-pathfinder/lib/movements.js';
import {assignNavigationIntent, coordinateArrival, managedNavigationBot, runNavigationGoal} from './navigation_session.js';
import {diagonalBodyCollision, inspectNavigationEdge, navigationHazard, navigationStandAt} from './navigation_risk.js';

export class VoxkinMovements extends Movements {
  constructor(bot, hunting) {
    super(bot);
    this.hunting = hunting;
  }

  getLandingBlock(node, dir) {
    if (this.canDig || this.maxDropDown !== 1 || Math.abs(dir.x) + Math.abs(dir.z) !== 1 || !this.hunting()) {
      return super.getLandingBlock(node, dir);
    }
    // 当前 pathfinder 用脚位减支撑方块 Y 判断落差。脚下降一格时，支撑方块正好在下两格。
    const base = this.getBlock(node, dir.x, -2, dir.z);
    if (!base.physical || base.liquid || base.height !== node.y - 1 || navigationHazard(base) ||
        !base.shapes?.some(([x, , z, xx, yy, zz]) => x === 0 && z === 0 && xx === 1 && yy === 1 && zz === 1)) return null;
    const landing = this.getBlock(node, dir.x, -1, dir.z);
    if (!landing.safe || landing.liquid || navigationHazard(landing)) return null;
    const from = node.offset(0.5, 0, 0.5);
    const to = from.offset(dir.x, -1, dir.z);
    return inspectNavigationEdge(this.bot, from, to, {policy: 'combat', maxDrop: 1, checkThreats: false}).allowed
      ? landing : null;
  }

  getMoveDiagonal(node, dir, neighbors) {
    const before = neighbors.length;
    super.getMoveDiagonal(node, dir, neighbors);
    if (neighbors.length === before || this.canDig || !this.hunting()) return;
    // 原库允许斜线两侧只通一侧。身体会经过两侧共用的角，先让 A* 绕开它。
    for (let i = neighbors.length - 1; i >= before; i--) {
      const next = neighbors[i];
      if (!next.toPlace.length && !next.toBreak.length && diagonalBodyCollision(this.bot, node, next)) {
        neighbors.splice(i, 1);
      }
    }
  }
}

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

class FollowGoal {
  constructor(bot, entity, range) {
    this.bot = bot;
    this.entity = entity;
    this.anchor = entity.position.clone();
    // A* 验算格中心，物理帧可以在中心前约半格结束。
    this.range = Math.max(0.75, range - 0.5);
    this.rangeSq = this.range ** 2;
    this.terrainChanged = false;
  }

  distance(node) {
    return Math.hypot(this.anchor.x - node.x - 0.5, this.anchor.y - node.y, this.anchor.z - node.z - 0.5);
  }

  heuristic(node) {
    return Math.max(0, this.distance(node) - this.range);
  }

  isEnd(node) {
    return this.distance(node) <= this.range;
  }

  hasChanged() {
    const minimum = this.bot.pathfinder.isMoving() ? 2 : 0.5;
    if (!this.terrainChanged && this.entity.position.distanceTo(this.anchor) < minimum) return false;
    this.terrainChanged = false;
    this.anchor = this.entity.position.clone();
    return true;
  }

  isValid() {
    return this.entity.isValid !== false && Boolean(this.entity.position);
  }
}

const shortestTurn = (from, to) => Math.atan2(Math.sin(to - from), Math.cos(to - from));
const limitTurn = (turn, maximum) => Math.max(-maximum, Math.min(maximum, turn));

function followSprintOverride(bot, goal, enabled) {
  const {pathfinder} = bot;
  const {movements} = pathfinder;
  if (!movements) return null;
  const descriptor = Object.getOwnPropertyDescriptor(movements, 'allowSprinting');
  if (!descriptor?.configurable || !descriptor.writable) return null;

  let base = descriptor.value;
  let following = enabled;
  // 只有本跟随目标读取临时值，其他动作的赋值始终写入共用配置。
  const get = () => pathfinder.goal === goal && pathfinder.movements === movements ? following : base;
  const release = () => {
    bot.removeListener('goal_updated', onGoal);
    const current = Object.getOwnPropertyDescriptor(movements, 'allowSprinting');
    if (current?.get === get && current.configurable) {
      Object.defineProperty(movements, 'allowSprinting', {...descriptor, value: base});
    }
  };
  const onGoal = active => { if (active !== goal) release(); };
  Object.defineProperty(movements, 'allowSprinting', {
    configurable: true, enumerable: descriptor.enumerable, get, set(value) { base = value; },
  });
  bot.on('goal_updated', onGoal);
  return {update(value) { following = value; }, release};
}

// 由独占的跟随任务持有。走路让 Pathfinder 控制；停下来才追踪玩家视角。
export class FollowMotion {
  constructor(bot, distance, {token} = {}) {
    this.bot = bot;
    this.distance = distance;
    this.token = token;
    this.goal = null;
    this.release = null;
    this.sprintSetting = null;
    this.lastAimAt = null;
    this.onBlockUpdate = (previous, current) => {
      if (!this.goal || bot.pathfinder.goal !== this.goal || bot.pathfinder.isMoving() || !previous || !current ||
          (previous.stateId ?? previous.type) === (current.stateId ?? current.type) ||
          current.position.distanceTo(bot.entity.position) > 6) return;
      this.goal.terrainChanged = true;
    };
  }

  stop(abrupt = true) {
    const pathfinder = this.bot.pathfinder;
    const goal = this.goal;
    this.bot.removeListener('blockUpdate', this.onBlockUpdate);
    this.sprintSetting?.release();
    this.goal = null;
    this.release?.();
    this.release = null;
    this.sprintSetting = null;
    this.lastAimAt = null;
    if (goal && pathfinder.goal === goal) {
      if (abrupt) stopPathfinderAndClearGoal(pathfinder);
      else pathfinder.setGoal(null);
    }
  }

  async update(target, now = performance.now()) {
    if (this.token?.cancelled) return;
    this.token?.assertCurrent?.();
    const {bot} = this;
    const pathfinder = bot.pathfinder;
    if (this.goal && (this.goal.entity !== target || pathfinder.goal !== this.goal)) this.stop();
    if (pathfinder.goal && pathfinder.goal !== this.goal) return;

    const position = bot.entity.position;
    const gap = position.distanceTo(target.position);
    if (this.goal && gap <= this.distance + 0.35) this.stop(false);
    if (this.goal && (gap > this.distance + 8 || gap < this.distance + 4)) {
      this.sprintSetting?.update(gap > this.distance + 8);
    }
    if (this.goal) return;
    // 在停止和重新开走之间留出约半格，避免跟随目标的细小移动打断站位。
    if (gap > this.distance + 0.75) {
      this.goal = new FollowGoal(bot, target, this.distance);
      this.sprintSetting = followSprintOverride(bot, this.goal, gap > this.distance + 8);
      this.release = assignNavigationIntent(bot, this.goal, this.token, 'cruise');
      this.lastAimAt = null;
      bot.on('blockUpdate', this.onBlockUpdate);
      try {
        pathfinder.setGoal(this.goal, true);
      } catch (error) {
        try { this.stop(); }
        finally { throw error; }
      }
      return;
    }

    const dx = target.position.x - position.x;
    const dz = target.position.z - position.z;
    const dy = target.position.y + 1.6 - position.y - (bot.entity.eyeHeight ?? 1.62);
    const horizontal = Math.hypot(dx, dz);
    if (horizontal < 0.05) return;
    const yaw = bot.entity.yaw;
    const pitch = bot.entity.pitch;
    const yawError = shortestTurn(yaw, Math.atan2(-dx, -dz));
    const pitchError = Math.atan2(dy, horizontal) - pitch;
    const elapsed = this.lastAimAt === null ? 0.1 : Math.min(0.1, Math.max(0, now - this.lastAimAt) / 1000);
    this.lastAimAt = now;
    if (![yawError, pitchError].every(Number.isFinite) || (Math.abs(yawError) < 0.035 && Math.abs(pitchError) < 0.035)) return;
    await bot.look(yaw + limitTurn(yawError, elapsed * 150 * Math.PI / 180),
      pitch + limitTurn(pitchError, elapsed * 120 * Math.PI / 180), true);
  }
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

class CoordinateTravelGoal extends goals.GoalNear {
  constructor(bot, x, y, z, radius) {
    super(x, y, z, radius);
    this.bot = bot;
    this.target = {x, y, z};
    this.radius = radius;
  }

  heuristic(node) {
    return Math.max(0, Math.hypot(node.x + 0.5 - this.target.x, node.y - this.target.y,
      node.z + 0.5 - this.target.z) - this.radius);
  }

  isEnd(node) {
    const {bot, target, radius} = this;
    if (!(node instanceof Move)) {
      // A* 读 Move，插件跑完路线时传实际脚位的 Vec3。此时才验收实际位置。
      return bot.entity.onGround !== false && coordinateArrival(bot.entity.position, target, radius);
    }
    const center = node.offset(0.5, 0, 0.5);
    const innerRadius = radius >= 1.5 ? radius - 0.5 : radius;
    if (!coordinateArrival(center, target, radius + 0.55)) return false;
    const foot = node.toBreak.length || node.toPlace.length ? center
      : navigationStandAt(bot, center, {rise: 0.03, drop: 0.55});
    return Boolean(foot && coordinateArrival(foot, target, innerRadius));
  }
}

export function travelCompletionGoals(x, y, z, radius, allowHorizontalArrival, bot) {
  const exact = bot && radius > 0 ? new CoordinateTravelGoal(bot, x, y, z, radius) : new goals.GoalNear(x, y, z, radius);
  return allowHorizontalArrival ? [exact, new goals.GoalXZ(x, z)] : [exact];
}

// stop() 是软停止；清空 goal 才会让当前 goto 的 Promise 结束并释放监听器。
export async function gotoWithTimeout(pathfinder, goal, timeoutMs, message = '寻路超时', currentPosition) {
  const bot = managedNavigationBot(pathfinder);
  if (bot) return runNavigationGoal(bot, goal, timeoutMs, {message,
    verify: currentPosition && (() => goal.isEnd(currentPosition().floored()))});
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
