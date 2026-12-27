import {HOSTILE_MOBS, RANGED_THREATS, creeperIsFusing} from './combat_encounter.js';
import {waterLike} from './water_escape.js';

const HAZARDS = new Set(['lava', 'lava_cauldron', 'magma_block', 'fire', 'soul_fire', 'campfire',
  'soul_campfire', 'cactus', 'sweet_berry_bush', 'powder_snow', 'wither_rose', 'pointed_dripstone']);
const PROJECTILES = new Set(['arrow', 'spectral_arrow', 'trident', 'small_fireball', 'fireball', 'dragon_fireball']);
const BODY_RADIUS = 0.29;
const BODY_HEIGHT = 1.8;
const EPSILON = 0.001;
const FULL_BLOCK = [[0, 0, 0, 1, 1, 1]];

export function navigationHazard(block) {
  if (!block) return 'terrain_unknown';
  if (HAZARDS.has(block.name)) return 'hazardous_block';
  if (waterLike(block)) return 'water';
  return null;
}

function at(bot, x, y, z) {
  const base = bot.entity.position;
  return bot.blockAt(base.offset(x - base.x, y - base.y, z - base.z), false);
}

function shapes(block) {
  return block?.shapes ?? (block?.boundingBox === 'block' ? FULL_BLOCK : []);
}

function footprint(foot) {
  return {x0: foot.x - BODY_RADIUS, x1: foot.x + BODY_RADIUS, z0: foot.z - BODY_RADIUS, z1: foot.z + BODY_RADIUS};
}

const overlaps = (a0, a1, b0, b1) => a0 < b1 - EPSILON && b0 < a1 - EPSILON;

function clearance(bot, foot, policy) {
  const {x0, z0, x1, z1} = footprint(foot);
  const bottom = Math.floor(foot.y + EPSILON);
  let water = false;
  for (let x = Math.floor(x0); x <= Math.floor(x1 - EPSILON); x++) {
    for (let z = Math.floor(z0); z <= Math.floor(z1 - EPSILON); z++) {
      // 围栏和墙的碰撞箱会从脚下那一格延伸进身体。
      for (let y = bottom - 1; y <= Math.floor(foot.y + BODY_HEIGHT - EPSILON); y++) {
        const block = at(bot, x, y, z);
        if (y >= bottom) {
          const hazard = navigationHazard(block);
          if (hazard === 'water') water = true;
          if (hazard && (hazard !== 'water' || policy !== 'swimming')) return {reason: hazard};
        }
        if (shapes(block).some(([sx, sy, sz, ex, ey, ez]) =>
          overlaps(x0, x1, x + sx, x + ex) && overlaps(foot.y, foot.y + BODY_HEIGHT, y + sy, y + ey) &&
          overlaps(z0, z1, z + sz, z + ez))) return {reason: 'body_collision'};
      }
    }
  }
  return {water};
}

function supportHeights(bot, point, low, high) {
  const x = Math.floor(point.x), z = Math.floor(point.z);
  const levels = [];
  for (let y = Math.floor(high); y >= Math.floor(low) - 1; y--) {
    const block = at(bot, x, y, z);
    if (navigationHazard(block)) continue;
    for (const [sx, , sz, ex, ey, ez] of shapes(block)) {
      const top = y + ey;
      if (top >= low - EPSILON && top <= high + EPSILON && point.x - x >= sx && point.x - x <= ex &&
          point.z - z >= sz && point.z - z <= ez) levels.push(top);
    }
  }
  return levels.sort((a, b) => b - a);
}

export function navigationStandAt(bot, point, {rise = 1.25, drop = 2, policy = 'cruise'} = {}) {
  const base = bot.entity.position;
  for (const y of supportHeights(bot, point, point.y - drop, point.y + rise)) {
    const foot = base.offset(point.x - base.x, y - base.y, point.z - base.z);
    if (!clearance(bot, foot, policy).reason) return foot;
  }
  return null;
}

export function hasNavigationCover(bot, threat, foot) {
  if (!threat?.position || !bot.world?.raycast) return false;
  const from = threat.position.offset(0, threat.eyeHeight ?? Math.min(1.65, (threat.height ?? 1.8) * 0.85), 0);
  return [0.85, bot.entity.eyeHeight ?? 1.62].every(height => {
    const to = foot.offset(0, height, 0);
    const delta = to.minus(from);
    const distance = delta.norm();
    return distance > 0.05 && Boolean(bot.world.raycast(from, delta.scaled(1 / distance), distance - 0.05));
  });
}

function exposure(bot, from, to, policy) {
  let cost = 0;
  for (const entity of Object.values(bot.entities ?? {})) {
    if (!entity?.position || entity.isValid === false || entity === bot.entity) continue;
    const distance = to.distanceTo(entity.position);
    if (PROJECTILES.has(entity.name) && distance < 6) {
      const velocity = entity.velocity;
      if (!velocity) continue;
      const speedSquare = velocity.x ** 2 + velocity.y ** 2 + velocity.z ** 2;
      if (speedSquare <= 0.01) continue;
      const delta = to.offset(0, 0.9, 0).minus(entity.position);
      const t = (delta.x * velocity.x + delta.y * velocity.y + delta.z * velocity.z) / speedSquare;
      if (t > 0 && t <= 8 && delta.minus(velocity.scaled(t)).norm() < 0.75 && !hasNavigationCover(bot, entity, to)) cost += 20;
    }
    if (distance > 12 || !HOSTILE_MOBS.has(entity.name) || hasNavigationCover(bot, entity, to)) continue;
    const nearer = distance < from.distanceTo(entity.position) - 0.05;
    if (entity.name === 'creeper' && distance < 3 && nearer && creeperIsFusing(entity, bot.registry)) {
      return {reason: 'fusing_creeper', cost};
    }
    if (policy !== 'combat' && (nearer || policy !== 'retreat')) cost += (12 - distance) / (RANGED_THREATS.has(entity.name) ? 2 : 4);
  }
  return {cost};
}

export function diagonalBodyCollision(bot, from, to) {
  // Move 只有整数格，半砖上的脚可能低半格。先查两端支撑面，无法确定时交给执行前的完整扫掠。
  const footY = p => supportHeights(bot, p.offset(0.5, 0, 0.5), p.y - 0.99, p.y)[0];
  const start = footY(from), end = footY(to);
  if (start == null || end == null) return false;
  const center = from.offset((to.x - from.x + 1) / 2, Math.max(start, end) - from.y, (to.z - from.z + 1) / 2);
  return clearance(bot, center, 'combat').reason === 'body_collision';
}

export function inspectNavigationEdge(bot, from, to, {policy = 'cruise', jump = false, maxDrop = 2,
  airborne = false, checkThreats = true} = {}) {
  const end = clearance(bot, to, policy);
  if (end.reason) return {allowed: false, reason: end.reason, cost: Infinity};
  if (from.y - to.y > maxDrop && !airborne) return {allowed: false, reason: 'unsafe_drop', cost: Infinity};
  if (!end.water && !supportHeights(bot, to, to.y - 0.04, to.y + 0.04).length) {
    return {allowed: false, reason: 'unsupported_landing', cost: Infinity};
  }
  const dx = to.x - from.x, dz = to.z - from.z;
  const length = Math.hypot(dx, dz);
  const rise = to.y - from.y;
  const steps = Math.ceil(length / 0.2);
  // 台阶先腾空上升，落差先穿过上缘再下降。抽样沿用真实脚位与实体碰撞宽度。
  const top = Math.max(from.y, to.y);
  for (let i = 1; i < steps; i++) {
    const t = i / steps;
    const foot = from.offset(dx * t, top - from.y + (jump && from.y === to.y ? Math.sin(Math.PI * t) * 0.9 : 0), dz * t);
    const risk = clearance(bot, foot, policy);
    if (risk.reason) return {allowed: false, reason: risk.reason, cost: Infinity};
    if (policy !== 'swimming' && !airborne && !jump && !supportHeights(bot, foot, top - maxDrop, top + 0.04).length) {
      return {allowed: false, reason: 'unsupported_edge', cost: Infinity};
    }
  }
  if (from.y > to.y + 0.25) {
    for (let y = to.y + 0.25; y <= from.y; y += 0.25) {
      const sweep = clearance(bot, to.offset(0, y - to.y, 0), policy);
      if (sweep.reason) return {allowed: false, reason: sweep.reason, cost: Infinity};
    }
  }
  if (rise > 0.6 || jump) {
    // 近处升阶只需抬脚到台面。低顶可以缩短跳高，跨沟仍需原有的跳跃净空。
    const gapJump = jump && (rise <= 0 || length > 1.55);
    const height = gapJump ? Math.max(1.25, rise) : rise;
    const lift = clearance(bot, from.offset(0, height, 0), policy);
    if (lift.reason) return {allowed: false, reason: lift.reason, cost: Infinity};
  }
  const threat = checkThreats ? exposure(bot, from, to, policy) : {cost: 0};
  return {allowed: !threat.reason, reason: threat.reason ?? null, cost: threat.cost + (end.water ? 4 : 0)};
}
