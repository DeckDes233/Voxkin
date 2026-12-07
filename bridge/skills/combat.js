// 战斗技能模块：狩猎被动生物、与烈焰人交战、猎取末影人、破坏末地水晶、举盾格挡。
import {
  assessCombatEncounter, bestMeleeWeapon, blazeBehindCover, blazeRangedAim, combatEquipment, COMBAT_SEARCH_HOSTILE_RADIUS, confirmedBlazeDeath,
  rememberBlazeDeath, RANGED_THREATS as rangedEncounterThreats, retreatSafetyScore, witherSkeletonBehindRock,
} from '../combat_encounter.js';
import { CombatSession, meleeAim } from '../combat_session.js';
import { inspectNavigationEdge } from '../navigation_risk.js';
import { droppedItemName } from '../resource_sites.js';
import {
  blazeMeleeAim, currentBlazeGallery, galleryGhastFireball, ghastBehindGalleryCover, skeletonBehindGalleryCover,
} from '../blaze_gallery.js';
import { behindBlazeScreen, blazeDoorway, blazeMeleeDeferred, blazeScreen, completeBlazeDoorway, deferBlazeMelee, insideBlazeShieldAngle, shelteredBlazeApproach, tuckBehindBlazeScreen, turnBlazeCorner } from '../blaze_doorway.js';
import {
  besideDrop, dryFootCell, dryMiningFooting, findNetherGroundRoute, followDryGroundCells, followNetherPath,
  netherRouteExclusion, reachableDryGround, reachableNetherGround, shelteredNetherEdge, supportedInwardDescent,
  walkDryCell, withDryGroundMovement,
} from '../dry_footing.js';
import { surfaceSkyLight } from '../water_escape.js';
//
// 约束（见 docs/plans/SKILL_MODULE_CONTRACT.md）：
// - 只用 ctx 提供的能力，不 import 任何运行时依赖；bot 从 ctx.bot 取。
// - 战斗结果只根据真实读取的血量、实体状态与背包数量来写，不凭空说「已击杀」。
// - 纯逻辑（选目标、危险度、天色）单独导出，方便脱离游戏单测。
//
// 待接入（ctx 目前没有，集成阶段补）：
// - waitForCombat / waitForQuietAround / waitForHealth 不在 ctx 表里，本模块自己实现了 waitHealth。
// - 没有「格挡状态」的服务端回读，只能用副手槽位加 bot.usingHeldItem 判断盾有没有举起来。
// - 没有「末影人瞬移落点」的额外信息，只能靠重新扫描 bot.entities 追踪。
const HUNT_TIMEOUT_MS = 150000;
const HUNT_SEARCH_MAX_STEPS = 8;
const HUNT_SEARCH_STEP_TIMEOUT_MS = 12000;
const BLAZE_TIMEOUT_MS = 180000;
const ENDERMAN_TIMEOUT_MS = 180000;
const CRYSTAL_TIMEOUT_MS = 180000;
const ENDERMAN_SEARCH_MIN_HEALTH = 8;
// 搜索不到目标时最多空等的时长，超过就按失败收尾。
const SEARCH_WAIT_MS = 20000;
const SHEEP_SEARCH_MAX_STEPS = 48;
const SHEEP_SEARCH_STEP_TIMEOUT_MS = 18000;
const SHEEP_HOSTILE_RECOVERY_MAX_ATTEMPTS = 2;
const SHEEP_HOSTILE_RECHECK_ATTEMPTS = 4;
// 近战可命中的距离上限（格）。
const MELEE_RANGE = 3.0;
const MELEE_REACH = 3.6;
// 烈焰人：弓在 7 格以外打，6 格以内太近要后撤。
const BLAZE_RANGED_MIN = 7;
const BLAZE_RANGED_MAX = 14;
const BLAZE_STUCK_STEPS = 3;
// 火球的有效躲避半径。
const PROJECTILE_ALERT_RANGE = 16;
// 爆炸安全距离：末地水晶炸开的伤害半径差不多这么大。
const BLAST_SAFE_DISTANCE = 6;
// 可狩猎的被动生物与对应掉落物（生肉）。
export const HUNTABLE = ['cow', 'pig', 'sheep', 'chicken', 'rabbit'];
export const MEAT_BY_MOB = {
  cow: 'beef',
  pig: 'porkchop',
  sheep: 'mutton',
  chicken: 'chicken',
  rabbit: 'rabbit',
};
// 生肉对应的熟肉，用于在结果里提示还差什么。
export const COOKED_BY_MEAT = {
  beef: 'cooked_beef',
  porkchop: 'cooked_porkchop',
  mutton: 'cooked_mutton',
  chicken: 'cooked_chicken',
  rabbit: 'cooked_rabbit',
};
// 会朝 bot 飞过来的投射物。
export const BLAZE_PROJECTILES = [
  'fireball',
  'small_fireball',
  'large_fireball',
  'fire_charge',
  'dragon_fireball',
];
// ctx.blockLabel 不认识这些生物，这里自己给中文名。
const MOB_LABELS = {
  cow: '牛',
  pig: '猪',
  sheep: '羊',
  chicken: '鸡',
  rabbit: '兔子',
  blaze: '烈焰人',
  enderman: '末影人',
  spider: '蜘蛛',
};
const COMBAT_MATERIAL_SOURCES = {
  feather: 'chicken',
  string: 'spider',
};
const SHEEP_COLORS = [
  'white', 'orange', 'magenta', 'light_blue', 'yellow', 'lime', 'pink', 'gray',
  'light_gray', 'cyan', 'purple', 'blue', 'brown', 'green', 'red', 'black',
];
// 远程怪：它们不用靠近就能打到 bot，威胁权重更高。
const RANGED_THREATS = new Set([
  'blaze',
  'ghast',
  'wither',
  'pillager',
  'skeleton',
  'stray',
  'crossbow_illager',
]);
const RANGED_THREAT_BONUS = 5;
// 正在靠近的目标按「快到了」折算成更近的距离。
const CLOSING_WEIGHT = 4;
// 一次战斗最多挥多少次，防止打不死时一直耗在同一个目标上。
const MAX_HUNT_ATTACKS = 8;
const MAX_BLAZE_ATTACKS = 40;
const MAX_ENDERMAN_ATTACKS = 40;
// 够不着目标时最多空试多少次，超过就换目标或收手。
const MAX_STUCK_STEPS = 20;
// 同一个目标最多交战几轮，超过就收手换目标。
const MAX_ENGAGEMENTS = 4;

function clamp(value, min, max, fallback = min) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.min(Math.max(number, min), max);
}

function throwIfInterrupted(ctx, action) {
  if (ctx.interrupted) throw new Error(`${action}被新的指令打断`);
}

// 三维距离，纯函数，方便单测。
function distance3(from, to) {
  if (!from || !to) return Infinity;
  const dx = Number(to.x) - Number(from.x);
  const dy = Number(to.y) - Number(from.y);
  const dz = Number(to.z) - Number(from.z);
  if (![dx, dy, dz].every(Number.isFinite)) return Infinity;
  return Math.hypot(dx, dy, dz);
}

// 实体高度兜底：服务端没给 height 时不能拿它算瞄准点，否则会出现 NaN 坐标。
export function entityHeight(entity) {
  const height = Number(entity && entity.height);
  return Number.isFinite(height) && height > 0 ? height : 1.8;
}

// 候选目标每 tick 朝 bot 靠近的水平速度；没有速度就按 0 算。
function closingSpeed(candidate, botPos) {
  const velocity = candidate && candidate.velocity;
  if (!velocity) return 0;
  const vx = Number(velocity.x) || 0;
  const vz = Number(velocity.z) || 0;
  const length = Math.hypot(vx, vz);
  if (length < 0.0001) return 0;
  const dx = Number(botPos.x) - Number(candidate.position.x);
  const dz = Number(botPos.z) - Number(candidate.position.z);
  const norm = Math.hypot(dx, dz) || 1;
  return (vx * dx + vz * dz) / norm;
}

// 从候选目标里挑最危险的一个：距离近的、正在靠近的、远程怪优先。
// candidates: [{ name, position, velocity }]，botPos: { x, y, z }。
export function pickThreat(candidates, botPos) {
  if (!Array.isArray(candidates) || candidates.length === 0 || !botPos) return null;
  let best = null;
  let bestScore = Infinity;
  for (const candidate of candidates) {
    if (!candidate || !candidate.position) continue;
    const distance = distance3(botPos, candidate.position);
    if (!Number.isFinite(distance)) continue;
    const bonus = RANGED_THREATS.has(candidate.name) ? RANGED_THREAT_BONUS : 0;
    const score = distance - closingSpeed(candidate, botPos) * CLOSING_WEIGHT - bonus;
    if (score < bestScore) {
      bestScore = score;
      best = candidate;
    }
  }
  return best;
}

// 爆炸（末地水晶、恶魂火球）对 bot 的危险度。
export function blastDanger(targetPos, botPos) {
  const distance = distance3(botPos, targetPos);
  if (!Number.isFinite(distance)) {
    return { distance: Infinity, level: 'none', safe: true };
  }
  let level = 'danger';
  if (distance >= BLAST_SAFE_DISTANCE * 2) level = 'far';
  else if (distance >= BLAST_SAFE_DISTANCE) level = 'near';
  return { distance, level, safe: distance >= BLAST_SAFE_DISTANCE };
}

// 距离天黑还剩多少 tick；ctx 没给时间信息时返回 null。
export function daylightLeft(time) {
  const timeOfDay = Number(time && time.timeOfDay);
  if (!Number.isFinite(timeOfDay)) return null;
  if (timeOfDay < 12000) return Math.round(12000 - timeOfDay);
  if (timeOfDay > 23000) return Math.round(24000 - timeOfDay);
  return 0;
}

// 生物能不能打、掉什么肉。
export function meatFor(mobName) {
  return MEAT_BY_MOB[String(mobName || '').toLowerCase()] || null;
}

// 在候选被动生物里挑最近的、值得追的一个。
export function pickHuntTarget(candidates, botPos) {
  if (!Array.isArray(candidates) || candidates.length === 0 || !botPos) return null;
  let best = null;
  let bestDistance = Infinity;
  for (const candidate of candidates) {
    if (!candidate || !candidate.position) continue;
    const distance = distance3(botPos, candidate.position);
    if (!Number.isFinite(distance) || distance > bestDistance) continue;
    bestDistance = distance;
    best = candidate;
  }
  return best;
}

function observedMobHealth(bot, entity) {
  const index = bot.registry?.entitiesByName?.[entity.name]?.metadataKeys?.indexOf('health');
  const health = entity.metadata?.[index] ?? entity.health;
  return Number.isFinite(health) && health > 0 ? health : 20;
}

// 扫描真实实体。烈焰人受伤后优先收尾，避免把伤害分散到整群。
function findEntity(ctx, name, radius, exclude = null) {
  const bot = ctx.bot;
  const origin = bot.entity.position;
  let best = null;
  let bestScore = Infinity;
  for (const entity of Object.values(bot.entities || {})) {
    if (!entity || !entity.position) continue;
    if (entity.isValid === false) continue;
    if (entity.name !== name || exclude?.has(entity.id)) continue;
    const distance = origin.distanceTo(entity.position);
    if (distance > radius || (name === 'blaze' && (confirmedBlazeDeath(entity) || blazeBehindCover(bot, entity)))) continue;
    if (name === 'blaze' && blazeMeleeDeferred(bot, entity) && !blazeRangedAim(bot, entity, ctx.findRangedWeapon?.()) &&
        !(currentBlazeGallery(bot) && blazeMeleeAim(bot,entity))) continue;
    const score = distance + (name === 'blaze' && distance <= 12 ? observedMobHealth(bot, entity) : 20);
    if (score < bestScore) {
      bestScore = score;
      best = entity;
    }
  }
  return best;
}

// 扫描全部可狩猎生物，返回最近的。
function findHuntable(ctx, speciesList, radius, dryOnly = false, unreachable, maxHeightDifference = Infinity) {
  const bot = ctx.bot;
  const origin = bot.entity.position;
  const candidates = [];
  for (const entity of Object.values(bot.entities || {})) {
    if (!entity || !entity.position || entity.isValid === false) continue;
    if (!speciesList.includes(entity.name) || unreachable?.has(entity)) continue;
    if (entity.type === 'player') continue;
    const distance = origin.distanceTo(entity.position);
    if (distance > radius || Math.abs(entity.position.y - origin.y) > maxHeightDifference) continue;
    if (dryOnly && !dryMiningFooting(bot, entity.position)) continue;
    candidates.push({ name: entity.name, entity, position: entity.position, distance });
  }
  const picked = pickHuntTarget(candidates, origin);
  return picked ? picked.entity : null;
}

export function nearbyFoodAnimal(bot) {
  const origin = bot?.entity?.position;
  if (!origin) return false;
  const needsRecovery = bot.health <= 10 && bot.food < 18;
  const canForage = bot.health > 10 && bot.time?.isDay
    && ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension);
  if (!needsRecovery && !canForage) return false;
  // 快照只需要猎物是否存在，发现第一只站在干地上的动物就返回。
  return Object.values(bot.entities || {}).some(entity =>
    entity?.position && entity.isValid !== false && entity.type !== 'player' && HUNTABLE.includes(entity.name)
    && origin.distanceTo(entity.position) <= 24 && dryMiningFooting(bot, entity.position));
}

function sheepWoolState(ctx, sheep) {
  const keys = ctx.registry?.entitiesByName?.sheep?.metadataKeys;
  if (!Array.isArray(keys)) return null;
  const woolIndex = keys.indexOf('wool');
  const babyIndex = keys.indexOf('baby');
  const metadata = sheep?.metadata;
  if (woolIndex < 0 || !metadata || typeof metadata !== 'object') return null;
  const wool = Number(metadata[woolIndex] ?? 0);
  if (!Number.isInteger(wool)) return null;
  return {
    color: SHEEP_COLORS[wool & 0x0f],
    sheared: (wool & 0x10) !== 0,
    baby: babyIndex >= 0 && metadata[babyIndex] === true,
  };
}

function sheepCandidates(ctx, radius, color, processed) {
  const origin = ctx.bot.entity.position;
  const candidates = [];
  for (const sheep of Object.values(ctx.bot.entities || {})) {
    if (!sheep || sheep.name !== 'sheep' || !sheep.position || sheep.isValid === false) continue;
    if (processed.has(sheep.id)) continue;
    const state = sheepWoolState(ctx, sheep);
    if (!state || state.sheared || state.baby || !state.color || (color && state.color !== color)) {
      continue;
    }
    const distance = origin.distanceTo(sheep.position);
    if (distance > radius) continue;
    candidates.push({ sheep, color: state.color, distance });
  }
  return candidates.sort((left, right) => left.distance - right.distance);
}

function assertSafeSheepSearchConditions(ctx, minFood, minHealth) {
  const bot = ctx.bot;
  if (ctx.interrupted) throw new Error('寻找羊时被新的指令打断');
  const health = Number(bot.health);
  if (!Number.isFinite(health) || health <= minHealth) {
    throw new Error(`血量未知或不足（血量 ${Number.isFinite(health) ? health : '未知'}），停止寻找羊`);
  }
  const food = bot.food;
  if (!Number.isFinite(food) || food < minFood) {
    throw new Error(`饥饿值未知或过低（${Number.isFinite(food) ? food : '未知'}），停止寻找羊`);
  }
  if (typeof ctx.isSleepTime !== 'function' || ctx.isSleepTime()) {
    throw new Error('现在是夜晚或无法确认白天，停止外出寻找羊');
  }
  if (typeof ctx.isThunderstorm !== 'function' || ctx.isThunderstorm()) {
    throw new Error('雷暴或天气状态未知，停止外出寻找羊');
  }
  const timeOfDay = Number(bot.time?.timeOfDay);
  if (!Number.isFinite(timeOfDay) || timeOfDay < 0 || timeOfDay >= 12000) {
    throw new Error('无法确认当前处于白天，停止外出寻找羊');
  }
}

async function ensureSafeSheepSearch(ctx, recovery, minFood = 8, minHealth = 12) {
  assertSafeSheepSearchConditions(ctx, minFood, minHealth);
  if (typeof ctx.nearbyHostiles !== 'function') {
    throw new Error('附近有敌对生物或无法确认安全，停止外出寻找羊');
  }
  const hostiles = ctx.nearbyHostiles(COMBAT_SEARCH_HOSTILE_RADIUS);
  if (!hostiles) throw new Error('附近有敌对生物或无法确认安全，停止外出寻找羊');
  if (hostiles.length === 0) return;

  if (
    typeof ctx.findHostile !== 'function' ||
    typeof ctx.retreatFrom !== 'function' ||
    typeof ctx.sleep !== 'function'
  ) {
    throw new Error('附近有敌对生物或无法确认安全，停止外出寻找羊');
  }

  while (recovery.attempts < SHEEP_HOSTILE_RECOVERY_MAX_ATTEMPTS) {
    assertSafeSheepSearchConditions(ctx, minFood, minHealth);
    const target = ctx.findHostile(16);
    if (!target || !target.position) {
      throw new Error('附近有敌对生物或无法确认安全，停止外出寻找羊');
    }
    recovery.attempts += 1;
    if (typeof ctx.log === 'function') {
      ctx.log('剪羊搜索遇到敌对生物', `${target.name || '未知'}；尝试撤离 ${recovery.attempts}/${SHEEP_HOSTILE_RECOVERY_MAX_ATTEMPTS}`);
    }
    await ctx.retreatFrom(target);
    for (let check = 0; check < SHEEP_HOSTILE_RECHECK_ATTEMPTS; check += 1) {
      if (ctx.interrupted) throw new Error('寻找羊时被新的指令打断');
      await ctx.sleep(750);
      assertSafeSheepSearchConditions(ctx, minFood, minHealth);
      const remainingHostiles = ctx.nearbyHostiles(COMBAT_SEARCH_HOSTILE_RADIUS);
      if (!remainingHostiles) {
        throw new Error('附近有敌对生物或无法确认安全，停止外出寻找羊');
      }
      if (remainingHostiles.length === 0) return;
    }
  }

  throw new Error('撤离后附近仍有敌对生物，停止外出寻找羊');
}

async function searchForSheep(
  ctx,
  radius,
  color,
  maxSteps,
  excluded = new Set(),
  targetWoolCount = 1,
  minimumSearchSteps = 1,
  safetyRecovery = { attempts: 0 },
) {
  if (typeof ctx.walkOnce !== 'function') return { candidates: [], stepsUsed: 0 };
  const origin = ctx.bot.entity.position;
  const originX = origin.x;
  const originZ = origin.z;
  const searchRadius = Math.min(radius, 96);
  const visited = new Set();
  const discovered = new Map();
  let stepsUsed = 0;
  const stepLimit = Math.min(SHEEP_SEARCH_MAX_STEPS, Math.max(0, maxSteps));
  const randomValue = typeof ctx.random === 'function' ? ctx.random : Math.random;
  const routeHeading = randomValue() * Math.PI * 2;
  for (let step = 0; step < stepLimit; step += 1) {
    await ensureSafeSheepSearch(ctx, safetyRecovery);
    const currentPosition = ctx.bot.entity.position;
    const waypoint = nextSheepSearchWaypoint(
      ctx,
      originX,
      originZ,
      currentPosition.x,
      currentPosition.z,
      searchRadius,
      step,
      stepLimit,
      routeHeading,
      visited,
    );
    if (!waypoint) break;
    stepsUsed += 1;
    if (typeof ctx.log === 'function') {
      ctx.log('剪羊搜索路线', `${step + 1}/${SHEEP_SEARCH_MAX_STEPS}`, `(${waypoint.x}, ${waypoint.y}, ${waypoint.z})`);
    }
    const outcome = await walkSheepSearchWaypoint(ctx, waypoint);
    if (outcome !== 'reached') {
      if (outcome === 'unreachable' || outcome === 'stopped') continue;
      throw new Error(`寻找羊时移动未完成（${outcome || '未知状态'}），停止探索`);
    }
    await ensureSafeSheepSearch(ctx, safetyRecovery);
    const candidates = sheepCandidates(ctx, radius, color, excluded);
    for (const candidate of candidates) {
      const offsetX = candidate.sheep.position.x - originX;
      const offsetZ = candidate.sheep.position.z - originZ;
      if (Math.hypot(offsetX, offsetZ) <= radius) {
        discovered.set(candidate.sheep.id, candidate);
      }
    }
    if (typeof ctx.log === 'function') {
      ctx.log('剪羊搜索观察', `${stepsUsed}/${stepLimit}`, `候选羊 ${discovered.size}`);
    }
    const candidateCounts = new Map();
    for (const candidate of discovered.values()) {
      candidateCounts.set(candidate.color, (candidateCounts.get(candidate.color) || 0) + 1);
    }
    const searchedColors = color ? [color] : SHEEP_COLORS;
    let colorCanMeetTarget = false;
    for (const searchedColor of searchedColors) {
      if (
        ctx.countItem(`${searchedColor}_wool`) +
          Math.min((candidateCounts.get(searchedColor) || 0) * 3, targetWoolCount) >= targetWoolCount
      ) {
        colorCanMeetTarget = true;
        break;
      }
    }
    if (
      colorCanMeetTarget &&
      (stepsUsed >= Math.min(stepLimit, minimumSearchSteps) || discovered.size >= targetWoolCount)
    ) {
      return { candidates: [...discovered.values()], stepsUsed };
    }
  }
  return {
    candidates: [...discovered.values()].sort((left, right) => left.distance - right.distance),
    stepsUsed,
  };
}

function nextSheepSearchWaypoint(
  ctx,
  originX,
  originZ,
  currentX,
  currentZ,
  radius,
  step,
  stepLimit,
  routeHeading,
  visited,
  forwardOnly = false,
  dryFallback = false,
) {
  const bot = ctx.bot;
  if (typeof bot.findBlocks !== 'function' || typeof bot.blockAt !== 'function') return null;
  const minStep = Math.min(10, radius * 0.45);
  const maxStep = Math.min(18, Math.max(minStep, radius * 0.75));
  const hop = Math.min(13, (minStep + maxStep) / 2);
  const firstRadius = Math.min(radius, hop);
  const coverageRadius = Math.min(radius, firstRadius + hop * Math.max(0, stepLimit - 1) * 0.75);
  const radialGrowth = stepLimit > 1
    ? (coverageRadius - firstRadius) / (stepLimit - 1)
    : 0;
  const currentOffsetX = currentX - originX;
  const currentOffsetZ = currentZ - originZ;
  const currentRadius = Math.hypot(currentOffsetX, currentOffsetZ);
  const nextRadius = Math.min(
    radius,
    Math.max(firstRadius, currentRadius) + (step === 0 ? 0 : radialGrowth),
  );
  const currentHeading = currentRadius > 0.001
    ? Math.atan2(currentOffsetZ, currentOffsetX)
    : routeHeading;
  const cosine = currentRadius > 0.001 && nextRadius > 0.001
    ? (currentRadius ** 2 + nextRadius ** 2 - hop ** 2) / (2 * currentRadius * nextRadius)
    : 1;
  const turn = Math.acos(Math.max(-1, Math.min(1, cosine)));
  const target = {
    x: forwardOnly ? currentX + Math.cos(routeHeading) * hop : originX + Math.cos(currentHeading + turn) * nextRadius,
    z: forwardOnly ? currentZ + Math.sin(routeHeading) * hop : originZ + Math.sin(currentHeading + turn) * nextRadius,
  };
  let supports;
  try {
    supports = bot.findBlocks({
      matching: (block) => {
        if (!block || block.boundingBox !== 'block' || isSheepSearchHazard(block.name)) return false;
        const position = block.position;
        if (!position) return true;
        const fromCurrent = Math.hypot(position.x - currentX, position.z - currentZ);
        if (fromCurrent < minStep || fromCurrent > maxStep) return false;
        if (Math.hypot(position.x - originX, position.z - originZ) > radius) return false;
        const key = `${Math.round(position.x)},${Math.round(position.z)}`;
        return !visited.has(key);
      },
      maxDistance: Math.min(radius, maxStep + 4),
      count: 192,
    });
  } catch {
    return null;
  }
  const candidates = [];
  for (const support of supports || []) {
    const position = support?.position || support;
    if (!position) continue;
    const x = position.x;
    const y = position.y + 1;
    const z = position.z;
    const fromCurrent = Math.hypot(x - currentX, z - currentZ);
    if (fromCurrent < minStep || fromCurrent > maxStep) continue;
    if (forwardOnly && (x - currentX) * Math.cos(routeHeading) + (z - currentZ) * Math.sin(routeHeading) < minStep * 0.4) continue;
    if (Math.hypot(x - originX, z - originZ) > radius) continue;
    const key = `${Math.round(x)},${Math.round(z)}`;
    if (visited.has(key)) continue;
    let feet;
    let head;
    try {
      feet = bot.blockAt(sheepBlockPosition(bot.entity.position, x, y, z));
      head = bot.blockAt(sheepBlockPosition(bot.entity.position, x, y + 1, z));
    } catch {
      continue;
    }
    if (!isSheepSearchAir(feet) || !isSheepSearchAir(head)) continue;
    candidates.push({ x, y, z, key });
  }
  if (candidates.length === 0) {
    if (typeof ctx.log === 'function') {
      ctx.log('剪羊搜索没有安全路点', `已加载支撑方块 ${supports?.length || 0}`);
    }
    const sideX = -Math.sin(currentHeading);
    const sideZ = Math.cos(currentHeading);
    const offsets = [
      [0, 0], [2, 0], [-2, 0], [0, 2], [0, -2],
      [3, 1], [-3, -1], [1, -3], [-1, 3],
      [4, 0], [-4, 0], [0, 4], [0, -4],
    ];
    for (const [forward, lateral] of offsets) {
      const x = Math.round(target.x + Math.cos(currentHeading) * forward + sideX * lateral);
      const z = Math.round(target.z + Math.sin(currentHeading) * forward + sideZ * lateral);
      const distance = Math.hypot(x - currentX, z - currentZ);
      if (distance < minStep || distance > maxStep) continue;
      if (forwardOnly && (x - currentX) * Math.cos(routeHeading) + (z - currentZ) * Math.sin(routeHeading) < minStep * 0.4) continue;
      if (Math.hypot(x - originX, z - originZ) > radius) continue;
      const key = `${Math.round(x)},${Math.round(z)}`;
      if (visited.has(key)) continue;
      if (dryFallback) {
        const y = Math.floor(bot.entity.position.y);
        const at = dy => bot.blockAt(sheepBlockPosition(bot.entity.position, x, y + dy, z));
        const floor = at(-1);
        if (floor?.boundingBox !== 'block' || isSheepSearchHazard(floor.name)
            || !isSheepSearchAir(at(0)) || !isSheepSearchAir(at(1))) continue;
      }
      visited.add(key);
      if (typeof ctx.log === 'function') {
        ctx.log('剪羊搜索改用寻路探索点', `(${x}, ${Math.floor(bot.entity.position.y)}, ${z})`);
      }
      return { x, y: Math.floor(bot.entity.position.y), z, key };
    }
    return null;
  }
  candidates.sort((left, right) => {
    const leftDistance = Math.hypot(left.x - target.x, left.z - target.z);
    const rightDistance = Math.hypot(right.x - target.x, right.z - target.z);
    return leftDistance - rightDistance;
  });
  const waypoint = candidates[0];
  visited.add(waypoint.key);
  return waypoint;
}

function sheepBlockPosition(origin, x, y, z) {
  if (typeof origin.offset === 'function') {
    return origin.offset(x - origin.x, y - origin.y, z - origin.z);
  }
  return { x, y, z };
}

function isSheepSearchAir(block) {
  return Boolean(block && block.boundingBox === 'empty' && !isSheepSearchHazard(block.name));
}

function isSheepSearchHazard(name) {
  return /water|bubble_column|lava|fire|cactus|magma_block|sweet_berry_bush|powder_snow|wither_rose|campfire/i.test(String(name || ''));
}

async function walkSheepSearchWaypoint(ctx, waypoint, timeoutMs = SHEEP_SEARCH_STEP_TIMEOUT_MS) {
  const movements = ctx.bot.pathfinder?.movements;
  const previousLiquidCost = movements && Number.isFinite(movements.liquidCost)
    ? movements.liquidCost
    : null;
  const avoidedWater = [];
  const blocksToAvoid = movements?.blocksToAvoid;
  const blocksByName = ctx.registry?.blocksByName || {};
  let startingInWater = false;
  try {
    const feet = ctx.bot.blockAt(ctx.bot.entity.position);
    startingInWater = Boolean(feet && /water/i.test(String(feet.name || '')));
  } catch {
    startingInWater = true;
  }
  if (!startingInWater && blocksToAvoid instanceof Set) {
    for (const name of ['water', 'flowing_water', 'bubble_column']) {
      const id = blocksByName[name]?.id;
      if (id !== undefined && !blocksToAvoid.has(id)) {
        blocksToAvoid.add(id);
        avoidedWater.push(id);
      }
    }
  }
  if (previousLiquidCost !== null) movements.liquidCost = Math.max(previousLiquidCost, 32);
  try {
    return await ctx.walkOnce(
      waypoint.x,
      waypoint.y,
      waypoint.z,
      3,
      timeoutMs,
      true,
    );
  } finally {
    if (previousLiquidCost !== null) movements.liquidCost = previousLiquidCost;
    for (const id of avoidedWater) blocksToAvoid.delete(id);
  }
}

function createCombatSearchState(ctx, heading) {
  const randomValue = typeof ctx.random === 'function' ? ctx.random : Math.random;
  return {
    routeHeading: Number.isFinite(heading) ? heading : randomValue() * Math.PI * 2,
    visited: new Set(),
    steps: 0,
  };
}

function assertCombatSearchSafe(ctx, minHealth, action) {
  assertCombatSearchHealth(ctx, minHealth, action);
  if (typeof ctx.nearbyHostiles !== 'function') {
    throw Object.assign(new Error(`无法确认安全，停止${action}`), {data: {reason: 'combat_safety_unobserved'}});
  }
  const hostiles = ctx.nearbyHostiles(COMBAT_SEARCH_HOSTILE_RADIUS);
  if (!Array.isArray(hostiles)) {
    throw Object.assign(new Error(`无法确认安全，停止${action}`), {data: {reason: 'combat_safety_unobserved'}});
  }
  if (hostiles.length > 0) {
    throw Object.assign(new Error(`附近有敌对生物，停止${action}`), {
      data: {reason: 'nearby_hostiles', hostiles, radius: COMBAT_SEARCH_HOSTILE_RADIUS},
    });
  }
}

function assertCombatSearchHealth(ctx, minHealth, action) {
  throwIfInterrupted(ctx, action);
  const health = Number(ctx.bot.health);
  if (!Number.isFinite(health) || health <= minHealth) {
    throw new Error(`血量不足或未知（${Number.isFinite(health) ? health : '未知'}），停止${action}`);
  }
}

async function moveCombatSearchWaypoint(ctx, state, radius, minHealth, action) {
  if (state.steps >= HUNT_SEARCH_MAX_STEPS || typeof ctx.walkOnce !== 'function') {
    state.steps = HUNT_SEARCH_MAX_STEPS;
    return 'exhausted';
  }
  assertCombatSearchSafe(ctx, minHealth, action);
  const position = ctx.bot.entity.position;
  const waypoint = nextSheepSearchWaypoint(
    ctx,
    position.x,
    position.z,
    position.x,
    position.z,
    Math.min(radius, 96),
    0,
    HUNT_SEARCH_MAX_STEPS,
    state.routeHeading,
    state.visited,
    true,
    true,
  );
  if (!waypoint) {
    state.steps = HUNT_SEARCH_MAX_STEPS;
    return 'exhausted';
  }
  state.steps += 1;
  if (typeof ctx.log === 'function') {
    ctx.log('战斗材料搜索路线', `${state.steps}/${HUNT_SEARCH_MAX_STEPS}`, `(${waypoint.x}, ${waypoint.y}, ${waypoint.z})`);
  }
  const outcome = await walkSheepSearchWaypoint(ctx, waypoint, HUNT_SEARCH_STEP_TIMEOUT_MS);
  throwIfInterrupted(ctx, action);
  if (outcome === 'stopped' || outcome === 'cancelled') {
    throw new Error(`${action}移动被安全控制停止，结束搜索`);
  }
  assertCombatSearchSafe(ctx, minHealth, action);
  if (outcome === 'unreachable') {
    for (let dx = -2; dx <= 2; dx++) {
      for (let dz = -2; dz <= 2; dz++) state.visited.add(`${waypoint.x + dx},${waypoint.z + dz}`);
    }
    state.routeHeading += Math.PI / 3;
    return outcome;
  }
  if (outcome !== 'reached') {
    throw new Error(`${action}移动未完成（${outcome || '未知状态'}），结束搜索`);
  }
  return outcome;
}

function pickSheepColor(ctx, candidates, requestedColor, count) {
  if (requestedColor !== 'auto') return requestedColor;
  const available = SHEEP_COLORS
    .map((color) => ({
      color,
      held: ctx.countItem(`${color}_wool`),
      sheep: candidates.filter((item) => item.color === color).length,
    }))
    .filter((item) => item.held > 0 || item.sheep > 0)
    .sort((left, right) =>
      Number(right.held >= count) - Number(left.held >= count) ||
      Number(right.held + right.sheep >= count) - Number(left.held + left.sheep >= count) ||
      right.held - left.held ||
      right.sheep - left.sheep,
    );
  return available[0]?.color || '';
}

async function shearSheep(args, ctx) {
  const bot = ctx.bot;
  if (!bot || !bot.entity) throw new Error('bot 还没进入世界，没有办法剪羊毛');
  const count = Math.max(1, Math.min(Math.floor(Number(args.count) || 3), 16));
  const radius = Math.max(4, Math.min(Number(args.radius) || 48, 96));
  const requestedColor = String(args.color || 'auto').trim().toLowerCase();
  if (requestedColor !== 'auto' && !SHEEP_COLORS.includes(requestedColor)) {
    throw new Error(`不知道羊毛颜色 ${requestedColor}`);
  }

  if (typeof ctx.log === 'function') {
    const sheepEntities = Object.values(bot.entities || {}).filter((entity) => entity?.name === 'sheep' && entity.position);
    const nearby = sheepEntities
      .map((sheep) => ({ sheep, distance: bot.entity.position.distanceTo(sheep.position) }))
      .filter(({ distance }) => distance <= radius)
      .sort((left, right) => left.distance - right.distance)
      .slice(0, 6)
      .map(({ sheep, distance }) => {
        const state = sheepWoolState(ctx, sheep);
        return `${sheep.id}@${distance.toFixed(1)}(${sheep.position.x.toFixed(0)},${sheep.position.y.toFixed(0)},${sheep.position.z.toFixed(0)}) state=${state ? `${state.color}/${state.sheared ? 'shorn' : 'wool'}/${state.baby ? 'baby' : 'adult'}` : 'unknown'} metadata=${JSON.stringify(sheep.metadata)}`;
      });
    ctx.log('剪羊搜索初始羊实体', `加载 ${sheepEntities.length}，${radius} 格内 ${nearby.length}：${nearby.join(' | ') || '无'}`);
  }

  let initialCandidates = sheepCandidates(
    ctx,
    radius,
    requestedColor === 'auto' ? '' : requestedColor,
    new Set(),
  );
  let color = pickSheepColor(ctx, initialCandidates, requestedColor, count);
  const heldWool = color ? ctx.countItem(`${color}_wool`) : 0;
  const availableForColor = color
    ? heldWool + initialCandidates.filter((candidate) => candidate.color === color).length
    : 0;
  if (color && heldWool >= count) {
    const total = heldWool;
    return {
      detail: `背包里已经有 ${total} 个${ctx.itemLabel(`${color}_wool`)}，够 ${count} 个`,
      status: 'succeeded',
    };
  }
  let searchStepsUsed = 0;
  const safetyRecovery = { attempts: 0 };
  if (availableForColor < count) {
    const explored = await searchForSheep(
      ctx,
      radius,
      requestedColor === 'auto' ? '' : requestedColor,
      SHEEP_SEARCH_MAX_STEPS,
      new Set(),
      count,
      requestedColor === 'auto' ? 4 : 1,
      safetyRecovery,
    );
    searchStepsUsed += explored.stepsUsed;
    const combined = new Map(initialCandidates.map((candidate) => [candidate.sheep.id, candidate]));
    for (const candidate of explored.candidates) combined.set(candidate.sheep.id, candidate);
    initialCandidates = [...combined.values()];
  }
  color = pickSheepColor(ctx, initialCandidates, requestedColor, count);
  if (!color) {
    throw new Error(`附近 ${radius} 格内没有可剪的羊；已尝试有限白天搜索，或羊的颜色状态不可读`);
  }
  const itemName = `${color}_wool`;
  const initial = ctx.countItem(itemName);
  if (initial >= count) {
    return {
      detail: `背包里已经有 ${initial} 个${ctx.itemLabel(itemName)}，够 ${count} 个`,
      status: 'succeeded',
    };
  }
  const shears = bot.inventory.items().find((item) => item.name === 'shears');
  if (!shears) throw new Error('背包里没有剪刀，先合成剪刀再剪羊毛');
  if (typeof bot.activateEntity !== 'function') throw new Error('mineflayer 没有提供实体交互接口');

  const processed = new Set();
  const discoveredCandidates = initialCandidates.filter((candidate) => candidate.color === color);
  const deadline = Date.now() + 180000;
  let shorn = 0;
  while (ctx.countItem(itemName) < count && Date.now() < deadline) {
    if (ctx.interrupted) throw new Error('被新的指令打断');
    if (Number(bot.health ?? 20) <= 8) throw new Error(`血量不足（血量 ${bot.health}），已中止剪羊毛`);
    let candidates = sheepCandidates(ctx, radius, color, processed);
    const nearbyIds = new Set(candidates.map((candidate) => candidate.sheep.id));
    for (const candidate of discoveredCandidates) {
      const sheep = candidate.sheep;
      if (!sheep || sheep.isValid === false || processed.has(sheep.id) || nearbyIds.has(sheep.id)) continue;
      const state = sheepWoolState(ctx, sheep);
      if (!state || state.sheared || state.baby || state.color !== color) continue;
      candidates.push({
        sheep,
        color: state.color,
        distance: bot.entity.position.distanceTo(sheep.position),
      });
    }
    candidates.sort((left, right) => left.distance - right.distance);
    if (candidates.length === 0 && searchStepsUsed < SHEEP_SEARCH_MAX_STEPS) {
      const explored = await searchForSheep(
        ctx,
        radius,
        color,
        SHEEP_SEARCH_MAX_STEPS - searchStepsUsed,
        processed,
        count - ctx.countItem(`${color}_wool`),
      requestedColor === 'auto' ? 4 : 1,
        safetyRecovery,
      );
      searchStepsUsed += explored.stepsUsed;
      candidates = sheepCandidates(ctx, radius, color, processed);
      if (candidates.length === 0 && explored.candidates.length > 0) {
        candidates = explored.candidates
          .filter((candidate) => !processed.has(candidate.sheep.id))
          .sort((left, right) => left.distance - right.distance);
      }
    }
    const target = candidates[0]?.sheep;
    if (!target) {
      if (shorn === 0) throw new Error(`附近 ${radius} 格内没有可剪的${color}羊；安全随机搜索了 ${searchStepsUsed} 段`);
      throw new Error(`羊毛不够，还差 ${count - ctx.countItem(itemName)} 个${ctx.itemLabel(itemName)}，附近已没有可剪的${color}羊；安全随机搜索了 ${searchStepsUsed} 段`);
    }
    await ctx.approach(target);
    if (ctx.interrupted) throw new Error('被新的指令打断');
    if (Number(bot.health ?? 20) <= 8) throw new Error(`血量不足（血量 ${bot.health}），已中止剪羊毛`);
    if (target.isValid === false) continue;
    if (bot.entity.position.distanceTo(target.position) > 3.5) {
      processed.add(target.id);
      continue;
    }
    const before = ctx.countItem(itemName);
    const stateBefore = sheepWoolState(ctx, target);
    processed.add(target.id);
    await bot.equip(shears, 'hand');
    await bot.activateEntity(target);
    await ctx.sleep(600);
    if (typeof ctx.collectDrops === 'function') await ctx.collectDrops(6, itemName);
    if (ctx.interrupted) throw new Error('被新的指令打断');
    if (typeof ctx.syncInventory === 'function') await ctx.syncInventory();
    const gained = ctx.countItem(itemName) - before;
    if (gained <= 0) {
      const stateAfter = sheepWoolState(ctx, target);
      const result = stateBefore && stateAfter?.sheared
        ? '羊已经剪过，但背包没有增加羊毛'
        : '剪刀交互后羊毛数量没有增加';
      throw new Error(`${result}（检查剪刀耐久、背包空间和服务端状态）`);
    }
    shorn += 1;
  }

  const total = ctx.countItem(itemName);
  if (total < count) throw new Error(`剪羊毛超时，还差 ${count - total} 个${ctx.itemLabel(itemName)}`);
  return {
    detail: `剪了 ${shorn} 只羊，获得 ${total - initial} 个${ctx.itemLabel(itemName)}，背包共 ${total} 个`,
    status: 'succeeded',
  };
}

// 末地水晶实体在不同版本里名字可能带前缀。
function isCrystalName(name) {
  const text = String(name || '').toLowerCase();
  return text === 'end_crystal' || text === 'ender_crystal' || text === 'crystal';
}

function findCrystals(ctx, radius) {
  const bot = ctx.bot;
  const origin = bot.entity.position;
  const result = [];
  for (const entity of Object.values(bot.entities || {})) {
    if (!entity || !entity.position) continue;
    if (!isCrystalName(entity.name)) continue;
    const distance = origin.distanceTo(entity.position);
    if (distance > radius) continue;
    result.push({ entity, distance });
  }
  result.sort((left, right) => left.distance - right.distance);
  return result.map((entry) => entry.entity);
}

// 生物的中文名。
function mobLabel(ctx, name) {
  const key = String(name || '').toLowerCase();
  if (MOB_LABELS[key]) return MOB_LABELS[key];
  if (typeof ctx.blockLabel === 'function') return ctx.blockLabel(key);
  return key;
}

// 背包里现有多少块目标肉。
function countMeat(ctx, speciesList) {
  const total = { value: 0, parts: [] };
  for (const species of speciesList) {
    const meat = meatFor(species);
    if (!meat) continue;
    const count = ctx.countItem(meat);
    if (count > 0) {
      total.value += count;
      total.parts.push(`${ctx.itemLabel(meat)} x${count}`);
    }
  }
  return total;
}

// 身上是否在着火：脚下火方块，或实体的 on fire 标志位（0x01）。
function isBurning(ctx) {
  const bot = ctx.bot;
  const position = bot.entity.position;
  try {
    const feet = bot.blockAt(position);
    if (feet && (feet.name === 'fire' || feet.name === 'soul_fire')) return true;
  } catch (error) {
    ctx.log('读脚下方块失败', error.message);
  }
  const flags = bot.entity.metadata && bot.entity.metadata[0];
  if (typeof flags === 'number' && (flags & 0x01) !== 0) return true;
  return false;
}

async function retreatIfGroupOverwhelms(ctx, target, action, evidence = null) {
  const bot = ctx.bot;
  const encounter = assessCombatEncounter({
    entities: bot.entities,
    origin: bot.entity.position,
    registry: bot.registry,
    health: bot.health,
    radius: 16,
    currentTarget: target,
    equipment: combatEquipment(bot),
    behindFloor: entity => witherSkeletonBehindRock(bot, entity) || blazeBehindCover(bot, entity),
  });
  if (!encounter.should_retreat) return false;

  throwIfInterrupted(ctx, action);
  const threat = encounter.urgent?.entity || encounter.primary?.entity || target;
  if (threat?.name === 'wither_skeleton' && encounter.urgent?.distance <= 7 &&
      await defendWitherSkeleton(ctx, threat)) return false;
  let movedAway = false;
  if (evidence) evidence.stop = 'nearby_hostile';
  if (typeof ctx.retreatFrom === 'function') movedAway = Boolean(await ctx.retreatFrom(threat));
  if (evidence && ctx.retreatFrom) evidence.retreat = movedAway ? 'confirmed' : 'unconfirmed';
  throwIfInterrupted(ctx, action);
  const movement = movedAway ? '已拉开距离' : '后撤未确认';
  throw new Error(`还差目标；${encounter.retreat_reason || '周围敌对生物威胁过高'}，${movement}，停止${action}`);
}

// 原版没有末影人抓起玩家的机制；仅兼容服务器插件明确设置的乘载关系。
function isGrabbedByEnderman(ctx, enderman) {
  if (!enderman || enderman.id === undefined) return false;
  if (typeof ctx.isGrabbedByEnderman === 'function') {
    return Boolean(ctx.isGrabbedByEnderman(enderman));
  }
  const entity = ctx.bot.entity;
  const vehicle = entity && entity.vehicle;
  return Boolean(
    vehicle && (vehicle === enderman || vehicle === enderman.id || vehicle.id === enderman.id) ||
    entity && entity.vehicleId === enderman.id
  );
}

// 血量恢复：等自然回血。ctx 没有 waitForHealth，这里自己等。
async function waitHealth(ctx, minHealth, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    throwIfInterrupted(ctx, '等待回血');
    if (Number(ctx.bot.health ?? 20) >= minHealth) return true;
    await ctx.sleep(500);
  }
  throwIfInterrupted(ctx, '等待回血');
  return Number(ctx.bot.health ?? 20) >= minHealth;
}

// 血量低时先吃点东西再等恢复。
async function recoverHealth(ctx, minHealth, timeoutMs) {
  throwIfInterrupted(ctx, '恢复血量');
  if (typeof ctx.eatFood === 'function' && Number(ctx.bot.food ?? 20) < 20) {
    try {
      await ctx.eatFood({ count: 2 });
    } catch (error) {
      throwIfInterrupted(ctx, '恢复血量');
      ctx.log('回血时吃东西失败', error.message);
    }
  }
  throwIfInterrupted(ctx, '恢复血量');
  const recovered = await waitHealth(ctx, minHealth, timeoutMs);
  throwIfInterrupted(ctx, '恢复血量');
  return recovered;
}

// 背包里的盾装到副手；没有盾返回 null。
async function equipShield(ctx) {
  const bot = ctx.bot;
  const offHand = bot.inventory?.slots?.[45];
  if (offHand?.name === 'shield') return offHand;
  const shield = bot.inventory?.items().find((item) => item.name === 'shield');
  if (!shield) return null;
  try {
    if (typeof bot.moveSlotItem === 'function') {
      await bot.moveSlotItem(shield.slot, 45);
    } else {
      await bot.equip(shield, 'hand');
    }
  } catch (error) {
    ctx.log('盾装到副手失败，退回主手', error.message);
    await bot.equip(shield, 'hand');
  }
  if (typeof ctx.syncInventory === 'function') await ctx.syncInventory();
  return shield;
}

// 举起盾牌格挡。
async function raiseShield(ctx, deadline = Infinity) {
  const bot = ctx.bot;
  if (typeof bot.activateItem !== 'function') return false;
  try {
    bot.activateItem(true);
    await ctx.sleep(Math.max(0, Math.min(250, deadline - Date.now())));
    return true;
  } catch (error) {
    ctx.log('举盾失败', error.message);
    return false;
  }
}

// 放下盾牌。
async function lowerShield(ctx) {
  const bot = ctx.bot;
  if (typeof bot.deactivateItem !== 'function') return false;
  try {
    bot.deactivateItem();
    await ctx.sleep(150);
    return true;
  } catch (error) {
    ctx.log('收盾失败', error.message);
    return false;
  }
}

const blazeGuards = new WeakSet();

export function releaseBlazeGuard(bot) {
  if (bot && blazeGuards.delete(bot)) bot.deactivateItem();
}

export function clearShelteredBlazeGuard(bot) {
  if (blazeGuards.has(bot) && !exposedBlaze(bot) && !findIncomingProjectile({bot})) releaseBlazeGuard(bot);
}

export function canEatOutsideBlazeFire(bot) {
  return !['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension) ||
    (!exposedBlaze(bot) && !findIncomingProjectile({bot}));
}

export function exposedBlaze(bot, feet = bot?.entity?.position) {
  if (!feet || !['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)) return null;
  let nearest = null, distance = 48;
  for (const entity of Object.values(bot.entities || {})) {
    if (entity?.name !== 'blaze' || entity.isValid === false || confirmedBlazeDeath(entity) || !entity.position) continue;
    const d = feet.distanceTo(entity.position);
    if (d <= distance && !blazeBehindCover(bot, entity, feet)) { nearest = entity; distance = d; }
  }
  return nearest;
}

async function faceBlazeWithShield(ctx, target, deadline = Infinity) {
  const bot = ctx.bot;
  await bot.lookAt(findIncomingProjectile(ctx)?.position || target.position.offset(0, 1.1, 0), true);
  throwIfInterrupted(ctx, '对准烈焰人');
  if (bot.inventory?.slots?.[45]?.name !== 'shield' || Date.now() >= deadline) return false;
  if (blazeGuards.has(bot) && bot.usingHeldItem) return true;
  blazeGuards.add(bot);
  return raiseShield(ctx, deadline);
}

// 掉落物已在脚下或相邻干地时，保持朝向远处火线，最多横移一格等服务端入包。
async function collectRodWithShield(ctx, drop, shooter, minHealth) {
  const bot = ctx.bot;
  if (bot.inventory?.slots?.[45]?.name !== 'shield' || !bot.entity.onGround ||
      !dryMiningFooting(bot, bot.entity.position) || !dryMiningFooting(bot, drop.position)) return;
  const start = dryFootCell(bot, bot.entity.position), end = dryFootCell(bot, drop.position);
  if (start.y !== end.y || Math.abs(start.x - end.x) + Math.abs(start.z - end.z) > 1) return;
  const health = bot.health;
  const guarded = feet => {
    if (ctx.interrupted || bot.health < health || bot.health <= minHealth ||
        isBurning(ctx) || findIncomingProjectile(ctx)) return null;
    const facing = shooter.position.minus(feet);
    const encounter = assessCombatEncounter({entities: bot.entities, origin: feet, registry: bot.registry,
      radius: 48, behindFloor: e => blazeBehindCover(bot, e, feet)});
    for (const {entity, name, distance} of encounter.threats) {
      if (name !== 'blaze') {
        if (distance <= 10 || rangedEncounterThreats.has(name)) return null;
        continue;
      }
      if (distance < 10) return null;
      const direction = entity.position.minus(feet);
      if (facing.x * direction.x + facing.z * direction.z <
          0.5 * Math.hypot(facing.x, facing.z) * Math.hypot(direction.x, direction.z)) return null;
    }
    return shooter.position.offset(0, 1.1, 0);
  };
  if (!guarded(bot.entity.position) || !guarded(end.offset(0.5, 0, 0.5))) return;
  const before = ctx.countItem('blaze_rod');
  if (!await faceBlazeWithShield(ctx, shooter)) return;
  try {
    if (ctx.countItem('blaze_rod') > before || drop.isValid === false) return;
    if (!start.equals(end) && await walkDryCell(ctx, end, 'the_nether', false, guarded) !== 'reached') return;
    for (let tick = 0; tick < 12 && ctx.countItem('blaze_rod') === before; tick++) {
      if (!guarded(bot.entity.position)) break;
      await ctx.sleep(50);
    }
  } finally {
    if (ctx.interrupted || !exposedBlaze(bot)) releaseBlazeGuard(bot);
  }
}

export async function retreatFromZombifiedPiglin(ctx, attacker) {
  const bot = ctx.bot, origin = bot.entity.position.clone();
  const attackerIsCurrent = () => !ctx.interrupted && attacker.isValid !== false &&
    bot.entities?.[attacker.id] === attacker && Boolean(attacker.position);
  if (!attackerIsCurrent()) return false;

  const initialDistance = origin.distanceTo(attacker.position);
  const {threats} = assessCombatEncounter({entities: bot.entities, origin, registry: bot.registry, radius: 24,
    health: bot.health, currentTarget: attacker, equipment: combatEquipment(bot)});
  threats.push({entity: attacker, name: attacker.name, distance: initialDistance});
  const initialSafety = retreatSafetyScore(origin, threats);
  const {here, points, parents} = await reachableNetherGround(ctx, 140, 10, -Infinity, true);
  if (!attackerIsCurrent()) return false;

  const center = p => p.offset(0.5, 0, 0.5);
  const safeStep = (from, to, startFeet = center(from), currentFeet = startFeet) => {
    const distance = startFeet.distanceTo(attacker.position);
    const heading = center(to).minus(startFeet);
    return shelteredNetherEdge(bot, here, from, to, point => {
      // 距离始终从起步脚位比较，只检查尚未走过的部分。
      const ahead = point.minus(currentFeet).dot(heading) > 0;
      return (ahead && point.distanceTo(attacker.position) < distance) || exposedBlaze(bot, point);
    });
  };
  const safeLanding = (feet, clearance = MELEE_RANGE) => {
    const distance = feet.distanceTo(attacker.position);
    return distance >= clearance && distance > initialDistance + 0.5 &&
      retreatSafetyScore(feet, threats) > initialSafety + 0.5 &&
      !threats.some(({entity}) => entity !== attacker && entity.isValid !== false &&
        feet.distanceTo(entity.position) < clearance) &&
      !exposedBlaze(bot, feet);
  };

  // 相邻干地按步数展开，只有整条退路经过检查才选落点。
  const sheltered = new Set([here.toString()]);
  const destination = points.find(point => {
    const parent = parents.get(point.toString());
    if (!sheltered.has(parent.toString()) || !safeStep(parent, point)) return false;
    sheltered.add(point.toString());
    // 单格步行允许在格心 0.28 格内停下，规划时要给这个误差留余地。
    return !besideDrop(bot, point) && safeLanding(center(point), MELEE_RANGE + 0.28);
  });
  if (!destination) return false;

  const route = [];
  for (let point = destination; !point.equals(here); point = parents.get(point.toString())) route.push(point);
  let from = here;
  for (const point of route.reverse()) {
    const stepStart = bot.entity.position.clone();
    let inCover = false;
    const mayProceed = () => {
      if (!attackerIsCurrent() || !safeStep(from, point, stepStart, bot.entity.position)) return false;
      const covered = !exposedBlaze(bot);
      if (inCover && !covered) return false;
      inCover = covered;
      return true;
    };
    if (!mayProceed() || await walkDryCell(ctx, point, 'the_nether', true, null, mayProceed) !== 'reached' ||
        !mayProceed()) return false;
    from = point;
  }
  const feet = bot.entity.position;
  if (!attackerIsCurrent() || !bot.entity.onGround || !dryFootCell(bot, feet).equals(destination) ||
      feet.distanceTo(origin) <= 0.5 || !dryMiningFooting(bot, feet) ||
      !safeLanding(feet) || findIncomingProjectile(ctx)) return false;
  ctx.log?.('沿相连干地拉开僵尸猪灵距离', attacker.id, feet);
  return true;
}

// 先用盾对准来袭方向，再沿连通干地横移或倒退。实际挡住火线才算撤退成功。
export async function retreatFromBlaze(ctx, target) {
  const bot = ctx.bot;
  await equipShield(ctx);
  throwIfInterrupted(ctx, '烈焰人撤退');
  const guarding = await faceBlazeWithShield(ctx, target);
  try {
    const clear = feet => !exposedBlaze(bot, feet) && !findIncomingProjectile(ctx);
    if (clear(bot.entity.position)) return true;
    const holdCover = async () => {
      // 已经过墙角的火球仍可能命中。面盾等待它过去，每一刻都重查射手和脚下位置。
      for (let tick = 0; tick < 16 && !ctx.interrupted && !exposedBlaze(bot); tick++) {
        const incoming = findIncomingProjectile(ctx);
        if (!incoming) return true;
        if (!guarding) return false;
        if (!bot.usingHeldItem && !await faceBlazeWithShield(ctx, target)) return false;
        await bot.lookAt(incoming.position, true);
        await ctx.sleep(50);
      }
      return !ctx.interrupted && clear(bot.entity.position);
    };
    if (!exposedBlaze(bot)) return await holdCover();
    const threats = assessCombatEncounter({entities: bot.entities, origin: bot.entity.position, registry: bot.registry,
      radius: 24, behindFloor: e => witherSkeletonBehindRock(bot, e)});
    const aim = guarding ? pos => {
      if (bot.usingHeldItem === false) bot.activateItem(true);
      return findIncomingProjectile(ctx)?.position || (exposedBlaze(bot, pos) || target).position.offset(0, 1.1, 0);
    } : null;
    const shooters = () => Object.values(bot.entities || {}).filter(e => e.name === 'blaze' && e.isValid !== false &&
      !confirmedBlazeDeath(e) && e.position?.distanceTo(bot.entity.position) <= 48);
    if (aim && shooters().length >= 2 && await tuckBehindBlazeScreen(ctx, shooters, aim)) return await holdCover();
    for (const [limit, radius] of [[1, 1], [180, 12]]) {
      const {here, points, parents} = await reachableNetherGround(ctx, limit, radius, -Infinity, true);
      const safe = new Set([here.toString()]);
      for (const p of points) {
        const feet = p.offset(0.5, 0, 0.5);
        if (!safe.has(parents.get(p.toString()).toString()) ||
            threats.threats.some(({entity, name}) => entity.position.distanceTo(feet) < (name === 'blaze' ? 2 : 3))) continue;
        safe.add(p.toString());
        if (exposedBlaze(bot, feet)) continue;
        if (await followNetherPath(ctx, parents, p, true, aim) !== 'reached') return false;
        return await holdCover();
      }
    }
    const origin = bot.entity.position.clone(), stand = dryFootCell(bot, origin), health = bot.health;
    const flag = bot.registry?.entitiesByName?.blaze?.metadataKeys?.indexOf('flags');
    const canBuild = () => !ctx.interrupted && guarding && bot.entity.onGround && bot.health >= health && health >= 14 &&
      dryFootCell(bot, bot.entity.position).equals(stand) && !isBurning(ctx) && !findIncomingProjectile(ctx) &&
      target.isValid !== false && target.position.distanceTo(bot.entity.position) >= 8 &&
      flag >= 0 && Number.isInteger(target.metadata?.[flag]) && !(target.metadata[flag] & 1) &&
      threats.threats.every(({name, entity}) => name === 'blaze' || entity.isValid === false ||
        entity.position.distanceTo(bot.entity.position) > 10) &&
      Object.values(bot.entities || {}).every(e => e === target || e.name !== 'blaze' || e.isValid === false ||
        !e.position || e.position.distanceTo(bot.entity.position) > 48 || blazeBehindCover(bot, e));
    if (!bot.placeBlock || !canBuild() || !dryMiningFooting(bot, stand)) return false;
    const masonry = () => bot.inventory.items().filter(i => i.count > 0 &&
      ['cobblestone', 'cobbled_deepslate', 'blackstone', 'netherrack'].includes(i.name));
    const full = b => b?.shapes?.some(s => s.length === 6 && s.every((n, i) => n === (i < 3 ? 0 : 1)));
    // 一根实心柱须同时挡住头部和躯干。只用前方两格以内、脚下有实地的柱位。
    const axis = Math.abs(target.position.x - origin.x) > Math.abs(target.position.z - origin.z) ? 'x' : 'z';
    const side = axis === 'x' ? 'z' : 'x';
    const columnAt = distance => {
      const t = (stand[axis] + 0.5 + Math.sign(target.position[axis] - origin[axis]) * distance - origin[axis]) /
        (target.position[axis] - origin[axis]);
      const cross = origin[side] + t * (target.position[side] - origin[side]);
      const yLow = origin.y + 0.8 + t * (target.position.y + 0.55 - origin.y - 0.8);
      const yHigh = origin.y + 1.62 + t * (target.position.y + 1.5 - origin.y - 1.62);
      if (!(t > 0 && t < 1 && yLow >= stand.y && yHigh < stand.y + 2)) return null;
      const offset = Math.sign(target.position[axis] - origin[axis]) * distance;
      return axis === 'x' ? stand.offset(offset, 0, Math.floor(cross) - stand.z) :
        stand.offset(Math.floor(cross) - stand.x, 0, offset);
    };
    const column = [1, 2].map(columnAt).find(p => p && full(bot.blockAt(p.offset(0,-1,0), false)) &&
      [p, p.offset(0,1,0)].every(q => {
        const b = bot.blockAt(q, false);
        return full(b) || ['air','cave_air','void_air'].includes(b?.name);
      }));
    if (!column) return false;
    const cells = [column, column.offset(0,1,0)];
    if (masonry().reduce((sum, i) => sum + i.count, 0) < cells.filter(p => !full(bot.blockAt(p, false))).length) return false;
    const previous = bot.heldItem;
    try {
      for (const cell of cells) {
        if (full(bot.blockAt(cell, false))) continue;
        const [material] = masonry();
        if (!canBuild() || !material || ![1, 2].some(d => columnAt(d)?.equals(column))) return false;
        const support = bot.blockAt(cell.offset(0,-1,0), false);
        const eye = bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
        const surface = cell.offset(0.5,0,0.5), ray = surface.minus(eye);
        const length = ray.norm();
        if (!full(support) || eye.y <= surface.y || length > 4.5 ||
            !bot.world.raycast(eye, ray.scaled(1 / length), length + 0.03)?.position?.equals(support.position)) return false;
        releaseBlazeGuard(bot);
        await bot.equip(material, 'hand');
        if (!canBuild()) return false;
        await bot.placeBlock(support, cell.minus(support.position));
        if (!full(bot.blockAt(cell, false))) return false;
      }
      const torso = bot.entity.position.offset(0, 0.8, 0);
      if (target.isValid !== false && ![0.55, 1.5].every(height => {
        const ray = target.position.offset(0, height, 0).minus(torso), length = ray.norm();
        return length > 0 && bot.world.raycast(torso, ray.scaled(1 / length), length);
      })) return false;
      ctx.log?.('已实读原地防火柱', {column, feet: stand});
      return await holdCover();
    } catch (error) {
      throwIfInterrupted(ctx, '烈焰人掩体');
      ctx.log?.('防火柱未确认', error.message);
      return false;
    } finally {
      if (!ctx.interrupted && bot.health > 0) {
        if (previous && bot.heldItem?.name !== previous.name) await bot.equip(previous, 'hand');
        if (exposedBlaze(bot) || findIncomingProjectile(ctx)) await faceBlazeWithShield(ctx, target);
      }
    }
  } finally {
    if (ctx.interrupted || (!exposedBlaze(bot) && !findIncomingProjectile(ctx))) releaseBlazeGuard(bot);
  }
}

export async function shieldFromCreeper(ctx, target) {
  const bot = ctx.bot;
  if (!target?.position || bot.entity.position.distanceTo(target.position) > 6 || !await equipShield(ctx) ||
      bot.inventory.slots[45]?.name !== 'shield') return false;
  await bot.lookAt(target.position.offset(0, 0.85, 0), true);
  if (!await raiseShield(ctx)) return false;
  try {
    for (let tick = 0; tick < 28; tick++) {
      throwIfInterrupted(ctx, '举盾挡苦力怕');
      if (target.isValid === false || bot.entity.position.distanceTo(target.position) > 6) return true;
      await bot.lookAt(target.position.offset(0, 0.85, 0), true);
      await ctx.sleep(100);
    }
    return false;
  } finally {
    await lowerShield(ctx);
  }
}

// 单独一只凋灵骷髅接近时，留在当前干地举盾反击，避免追到悬崖或岩浆上。
export async function defendWitherSkeleton(ctx, target) {
  const bot = ctx.bot;
  const weapon = bestMeleeWeapon(bot);
  if (!weapon || !/(iron|diamond|netherite)_sword$/.test(weapon.name) || bot.health < 16 ||
      !dryMiningFooting(bot, bot.entity.position) || !await equipShield(ctx) ||
      bot.inventory.slots[45]?.name !== 'shield') return false;
  const startHealth = bot.health;
  const combat = new CombatSession(ctx, target);
  ctx.log('原地举盾应对凋灵骷髅');
  try {
    if (!await combat.equipWeapon(() => bot.equip(weapon, 'hand'))) return false;
    for (let tick = 0; tick < 16; tick++) {
      throwIfInterrupted(ctx, '防御凋灵骷髅');
      if (combat.record.death_evidence || !combat.present()) return Boolean(combat.record.death_evidence);
      const position = bot.entity.position;
      if (!target.position || position.distanceTo(target.position) > 7 || startHealth - bot.health >= 6 ||
          !dryMiningFooting(bot, position) || isBurning(ctx)) return false;
      const nearby = assessCombatEncounter({entities: bot.entities, origin: position, registry: bot.registry,
        radius: 4, currentTarget: target, behindFloor: entity => witherSkeletonBehindRock(bot, entity)});
      if (nearby.threats.some(entry => entry.entity !== target)) return false;
      if (!await combat.lookAt(target.position.offset(0, 1.45, 0))) return false;
      if (tick === 0 && !await raiseShield(ctx)) return false;
      if (position.distanceTo(target.position) > 2.9 || Math.abs(position.y - target.position.y) > 1.25) {
        await ctx.sleep(200);
        continue;
      }
      // 先收盾才可挥剑。用同一回合重新举盾，等攻击冷却再出手。
      await combat.melee({ shield: true, valid: () => startHealth - bot.health < 6 && dryMiningFooting(bot, bot.entity.position) });
      await ctx.sleep(100);
    }
    return Boolean(combat.record.death_evidence);
  } finally {
    combat.close();
    await lowerShield(ctx);
  }
}

// 找到正在飞向 bot 的投射物。
function findIncomingProjectile(ctx) {
  const bot = ctx.bot;
  const botPos = bot.entity.position;
  const candidates = [];
  for (const entity of Object.values(bot.entities || {})) {
    if (!entity || !entity.position) continue;
    if (!BLAZE_PROJECTILES.includes(entity.name)) continue;
    const distance = botPos.distanceTo(entity.position);
    if (distance > PROJECTILE_ALERT_RANGE) continue;
    const velocity = entity.velocity;
    const speed = velocity ? Math.hypot(Number(velocity.x) || 0, Number(velocity.z) || 0) : 0;
    if (speed > 0.01) {
      const dx = botPos.x - entity.position.x;
      const dz = botPos.z - entity.position.z;
      const norm = Math.hypot(dx, dz) || 1;
      const towards = ((Number(velocity.x) || 0) * dx + (Number(velocity.z) || 0) * dz) / norm;
      if (towards <= 0) continue; // 不是冲 bot 来的
    } else if (distance > 3) {
      continue; // 静止的火球不算来袭
    }
    candidates.push({ name: entity.name, entity, position: entity.position, velocity });
  }
  const picked = pickThreat(candidates, botPos);
  return picked ? picked.entity : null;
}

// 横向躲开投射物：沿垂直于来袭方向的一侧平移。
export async function dodgeProjectile(ctx, projectile) {
  const bot = ctx.bot;
  const dimension = String(bot.game?.dimension).replace(/^minecraft:/, '');
  const from = dryFootCell(bot, bot.entity.position);
  if (!dryMiningFooting(bot, from)) return false;
  const { x, z } = projectile.velocity ?? bot.entity.position.minus(projectile.position);
  const perpendicular = (dx, dz) => Math.abs(x * dz - z * dx) - Math.max(0, dx * x + dz * z) / 4;
  const offsets = [[1, 0], [-1, 0], [0, 1], [0, -1]].sort((a, b) => perpendicular(...b) - perpendicular(...a));
  for (const [dx, dz] of offsets) {
    if (ctx.interrupted) return false;
    const to = from.offset(dx, 0, dz);
    const center = to.offset(0.5, 0, 0.5);
    const safe = () => inspectNavigationEdge(bot, bot.entity.position, center, { policy: 'retreat', maxDrop: 0 }).allowed;
    if (!dryMiningFooting(bot, to) || besideDrop(bot, to) || !safe()) continue;
    const outcome = await walkDryCell(ctx, to, dimension, true, null, safe);
    if (outcome === 'reached') return true;
    if (outcome === 'cancelled' || !dryFootCell(bot, bot.entity.position).equals(from)) return false;
  }
  return false;
}

// 走到某个坐标附近；走不到就留在原地。
async function moveTo(ctx, position, radius) {
  try {
    await ctx.travelTo(position.x, position.y, position.z, radius);
    return true;
  } catch (error) {
    ctx.log('走不过去', error.message);
    return false;
  }
}

// 走到离 fromPos 至少 distance 的位置；走不到就留在原地。
async function moveAwayFrom(ctx, fromPos, distance) {
  const bot = ctx.bot;
  const position = bot.entity.position;
  const dx = position.x - fromPos.x;
  const dz = position.z - fromPos.z;
  const length = Math.hypot(dx, dz) || 1;
  const x = Math.floor(position.x + (dx / length) * distance);
  const z = Math.floor(position.z + (dz / length) * distance);
  return moveTo(ctx, { x, y: position.y, z }, 2);
}

// 在实际剑距内，从眼睛到猎物躯干有一条视线才挥剑。
export function inHuntingReach(bot, target) {
  return Boolean(meleeAim(bot, target));
}

// 追到近战距离；返回 'reached' | 'gone' | 'failed'。
async function chaseTarget(ctx, target, range, deadline, abandonFailedRoute = false) {
  let steps = 0;
  let stalled = 0;
  let lastDistance = Infinity;
  while (steps < 40 && Date.now() < deadline) {
    if (target.isValid === false) return 'gone';
    const distance = ctx.bot.entity.position.distanceTo(target.position);
    if (distance <= range) return 'reached';
    if (distance >= lastDistance - 0.25) stalled += 1;
    else stalled = 0;
    if (stalled >= 3) return 'failed';
    lastDistance = distance;
    const approached = await ctx.approach(target);
    throwIfInterrupted(ctx, '追赶目标');
    if (approached === false && target.isValid !== false) {
      const remaining = ctx.bot.entity.position.distanceTo(target.position);
      if (remaining > range && (abandonFailedRoute || remaining >= distance - 0.25)) return 'failed';
    }
    steps += 1;
    await ctx.sleep(200);
  }
  if (target.isValid === false) return 'gone';
  const distance = ctx.bot.entity.position.distanceTo(target.position);
  return distance <= range ? 'reached' : 'failed';
}

// 等掉落物出现并捡起来；返回这次新增的数量。
async function collectItem(ctx, itemName, range = 6) {
  await ctx.sleep(600);
  let picked = 0;
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const result = await ctx.collectDrops(range, itemName);
    if (result && result.picked && result.picked[itemName]) {
      picked += result.picked[itemName];
      break;
    }
    await ctx.sleep(800);
  }
  return picked;
}

function combatEvidence(targets, inventoryGained = {}) {
  return { observed: { combat: { targets } }, effects: {
    target_deaths: targets.filter(record => record.death_evidence)
      .map(record => ({ entity_id: record.entity_id, evidence: record.death_evidence })),
    inventory_gained: Object.fromEntries(Object.entries(inventoryGained).filter(([, count]) => count > 0)),
  } };
}

function rememberCombatRecords(records, targets) {
  records.push(...targets);
  if (records.length > 32) records.splice(0, records.length - 32);
}

async function huntMaterial(args, ctx) {
  const position = ctx.bot.entity.position;
  const dry = position?.floored && dryMiningFooting(ctx.bot, position);
  if (args.nearby_only === true && !dry) throw new Error('近处采集需要当前位置有干地支撑');
  if (ctx.bot.pathfinder?.movements && dry) {
    return withDryGroundMovement(ctx.bot, () => huntForMaterial(args, ctx), true);
  }
  return huntForMaterial(args, ctx);
}

const woolSurveyChunk = p => `${Math.floor(p.x / 16)},${Math.floor(p.z / 16)}`;

function dryWoolSurveyFooting(bot) {
  return ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension) && bot.entity.onGround === true
    && typeof bot.entity.position?.floored === 'function' && dryMiningFooting(bot, bot.entity.position)
    && surfaceSkyLight(bot, bot.entity.position) >= 12;
}

async function moveToUnsurveyedWoolSite(ctx, surveyed, state, radius, minHealth, deadline) {
  const bot = ctx.bot;
  if (!dryWoolSurveyFooting(bot) || typeof ctx.sleep !== 'function' ||
      typeof bot.setControlState !== 'function' || typeof bot.look !== 'function') return null;
  const check = () => assertCombatSearchSafe(ctx, minHealth, '收集羊毛');
  const walkUntil = Math.min(deadline, Date.now() + HUNT_SEARCH_STEP_TIMEOUT_MS);
  check();
  const origin = bot.entity.position.clone();
  const seen = new Set(surveyed.map(woolSurveyChunk));
  const ground = await reachableDryGround(ctx, 850, Math.min(radius, 18), false, true);
  check();
  if (Date.now() >= walkUntil) return null;
  let target, separation = 8;
  for (const candidate of ground.points) {
    const center = candidate.offset(0.5, 0, 0.5);
    if (seen.has(woolSurveyChunk(center)) || besideDrop(bot, candidate)
        || Math.hypot(origin.x - center.x, origin.z - center.z) < 8) continue;
    const nearest = Math.min(...surveyed.map(site => Math.hypot(site.x - center.x, site.z - center.z)));
    if (nearest > separation) {
      target = candidate;
      separation = nearest;
    }
  }
  if (!target) return null;
  state.steps += 1;
  const mayProceed = () => { check(); return Date.now() < walkUntil; };
  const outcome = await followDryGroundCells(ctx, ground.parents, target, check, null, mayProceed);
  const actual = bot.entity.position;
  if (Math.hypot(actual.x - origin.x, actual.z - origin.z) >= 1) {
    state.routeHeading = Math.atan2(actual.z - origin.z, actual.x - origin.x);
    state.visited.add(`${Math.floor(actual.x)},${Math.floor(actual.z)}`);
  }
  if (outcome === 'reached') ctx.log?.('已沿连通干地到新找羊脚位', {x: actual.x, y: actual.y, z: actual.z});
  return outcome;
}

async function huntForMaterial(args, ctx) {
  throwIfInterrupted(ctx, '收集战斗材料');
  let itemName = String(args.item || '').trim().toLowerCase();
  const wool = itemName === 'wool';
  const surveyed = wool && Array.isArray(args.surveyed_positions) ? args.surveyed_positions.slice(-64) : [];
  if (surveyed.some(position => !position || !['x', 'y', 'z'].every(axis => Number.isFinite(position[axis])))) {
    throw new Error('已搜索脚位必须是有效坐标列表');
  }
  const checked = new Map();
  const sheepMetadata = ctx.registry?.entitiesByName?.sheep?.metadataKeys;
  const canSurveyWool = wool && ctx.bot.entities && Array.isArray(sheepMetadata)
    && sheepMetadata.includes('wool') && sheepMetadata.includes('baby');
  const woolStock = () => Math.max(...SHEEP_COLORS.map(color => ctx.countItem(`${color}_wool`)));
  const startingWool = wool ? woolStock() : 0;
  let sawSheep = false;
  let woolColor = '';
  const species = wool ? 'sheep' : COMBAT_MATERIAL_SOURCES[itemName];
  if (!species) throw new Error(`不支持收集 ${itemName || '未知物品'}；可收集 wool、string 或 feather`);

  const wanted = Math.trunc(clamp(args.count, 1, 32, 1));
  const radius = clamp(args.radius, 4, 64, 48);
  const minHealth = clamp(args.min_health, 4, 20, 10);
  if (wool) {
    const candidates = sheepCandidates(ctx, radius, '', new Set());
    sawSheep = candidates.length > 0;
    woolColor = pickSheepColor(ctx, candidates, 'auto', wanted);
    itemName = woolColor ? `${woolColor}_wool` : 'wool';
  }
  const initial = ctx.countItem(itemName);
  if (initial >= wanted) {
    return { detail: `背包里已经有 ${initial} 个${ctx.itemLabel(itemName)}，够 ${wanted} 个`, status: 'succeeded' };
  }

  const deadline = Date.now() + HUNT_TIMEOUT_MS;
  const combatRecords = [];
  const stockBefore = wool ? Object.fromEntries(SHEEP_COLORS.map(color => [`${color}_wool`, ctx.countItem(`${color}_wool`)])) : { [itemName]: initial };
  const maxKills = Math.max(6, Math.min(40, (wanted - initial) * 8));
  let kills = 0;
  let attempts = 0;
  const searchState = createCombatSearchState(ctx, args.search_heading);
  const unreachable = new Set();
  const surfaceSearch = !wool && ['overworld', 'minecraft:overworld'].includes(ctx.bot.game?.dimension);

  while (Date.now() < deadline && kills < maxKills) {
    assertCombatSearchHealth(ctx, minHealth, `猎取${mobLabel(ctx, species)}`);
    if (!wool && ctx.countItem(itemName) === 0 && ctx.bot.inventory?.emptySlotCount?.() === 0) {
      throw Object.assign(new Error('背包已满，先为掉落物腾出空格'), {data: {reason: 'inventory_full'}});
    }
    if (ctx.actionToken) delete ctx.actionToken.materialTarget;

    let target;
    if (wool) {
      const candidates = sheepCandidates(ctx, radius, '', unreachable);
      sawSheep ||= candidates.length > 0;
      if (canSurveyWool && !sawSheep && dryWoolSurveyFooting(ctx.bot)) {
        const p = ctx.bot.entity.position;
        checked.set(p.floored().toString(), {x: p.x, y: p.y, z: p.z});
      }
      if (!woolColor || (!ctx.countItem(`${woolColor}_wool`) && !candidates.some(candidate => candidate.color === woolColor))) {
        woolColor = pickSheepColor(ctx, candidates, 'auto', wanted);
      }
      itemName = woolColor ? `${woolColor}_wool` : 'wool';
      target = candidates.find(candidate => candidate.color === woolColor)?.sheep;
    } else if (surfaceSearch) {
      const origin = ctx.bot.entity.position;
      target = Object.values(ctx.bot.entities || {}).filter(entity =>
        entity?.name === species && entity.position && entity.isValid !== false && !unreachable.has(entity.id) &&
        Math.abs(entity.position.y - origin.y) <= 4 && origin.distanceTo(entity.position) <= radius &&
        dryMiningFooting(ctx.bot, entity.position),
      ).sort((a, b) => origin.distanceTo(a.position) - origin.distanceTo(b.position))[0];
    } else {
      target = findEntity(ctx, species, radius, unreachable);
    }
    if (!target) {
      if (args.nearby_only === true) break;
      const changedSite = surveyed.length && searchState.steps === 0
        ? await moveToUnsurveyedWoolSite(ctx, surveyed, searchState, radius, minHealth, deadline) : null;
      const moved = changedSite ?? await moveCombatSearchWaypoint(
        ctx,
        searchState,
        radius,
        minHealth,
        '收集战斗材料',
      );
      if (moved === 'reached' || moved === 'unreachable') continue;
      break;
    }
    throwIfInterrupted(ctx, '收集战斗材料');
    if (ctx.actionToken && target.name === 'spider') {
      ctx.actionToken.materialTarget = {id: target.id, minHealth};
    }
    attempts += 1;
    const chased = await chaseTarget(ctx, target, MELEE_RANGE, deadline);
    throwIfInterrupted(ctx, '收集战斗材料');
    if (chased === 'gone') continue;
    if (chased === 'failed') {
      unreachable.add(target.id);
      if (attempts >= maxKills * 2) break;
      continue;
    }

    assertCombatSearchHealth(ctx, minHealth, `获取${mobLabel(ctx, species)}`);
    const outcome = await ctx.attackEntity(target);
    rememberCombatRecords(combatRecords, outcome?.observed?.combat?.targets ?? []);
    throwIfInterrupted(ctx, '收集战斗材料');
    if (outcome?.killed) {
      kills += 1;
      await collectItem(ctx, itemName);
      if (typeof ctx.syncInventory === 'function') await ctx.syncInventory();
      throwIfInterrupted(ctx, '收集战斗材料');
      if (ctx.countItem(itemName) >= wanted) break;
    }

    if (Number(ctx.bot.health) <= minHealth + 2) {
      await ctx.retreatFrom(target);
      const recovered = await recoverHealth(ctx, minHealth + 4, 20000);
      if (!recovered) break;
    }
    if (attempts >= maxKills * 2) break;
  }

  throwIfInterrupted(ctx, '收集战斗材料');
  const total = ctx.countItem(itemName);
  const evidence = combatEvidence(combatRecords, { [itemName]: total - (stockBefore[itemName] ?? 0) });
  if (total >= wanted) {
    return {
      detail: `猎到 ${kills} 只${mobLabel(ctx, species)}，${ctx.itemLabel(itemName)}共 ${total} 个，达到目标 ${wanted} 个`,
      status: 'succeeded',
      ...evidence,
    };
  }
  const error = Object.assign(new Error(`还差 ${wanted - total} 个${ctx.itemLabel(itemName)}，目前 ${total} 个；猎到 ${kills} 只${mobLabel(ctx, species)}`), { data: evidence });
  if (wool && !sawSheep && checked.size && woolStock() === startingWool) {
    error.data.resource_search = {resource: 'wool', no_eligible_sheep: true, inventory_count: startingWool,
      surveyed_positions: [...checked.values()]};
  }
  throw error;
}

// 这些生肉分别对应哪种熟肉，提示下一步要熔炼什么。
function cookedNames(ctx, speciesList) {
  const names = [];
  for (const species of speciesList) {
    const cooked = COOKED_BY_MEAT[meatFor(species)];
    if (cooked && !names.includes(cooked)) names.push(ctx.itemLabel(cooked));
  }
  return names;
}

// 狩猎：追上去挥剑，等掉落物，捡肉。
async function huntAnimal(args, ctx) {
  const nearbyOnly = args.nearby_only === true;
  const walking = args.walk_only === true || nearbyOnly;
  const movements = ctx.bot.pathfinder?.movements;
  if (!movements) {
    if (walking) throw new Error('缺少步行寻路设置，无法低消耗寻食');
    return huntForMeat(args, ctx, HUNT_SEARCH_MAX_STEPS, 8);
  }
  return withDryGroundMovement(ctx.bot, async () => {
    if (!walking) return await huntForMeat(args, ctx, HUNT_SEARCH_MAX_STEPS, 8);
    if (nearbyOnly) {
      const searches = args.short_dry_search === true ? 1 : 0;
      return await huntForMeat({...args, radius: Math.min(Number(args.radius) || 24, 24)}, ctx, searches, 0);
    }
    return await huntForMeat({...args, radius: args.radius ?? 24}, ctx, 4, 0);
  }, walking);
}

async function lookFromNearbyDryGround(ctx, minHealth) {
  const {bot} = ctx;
  const check = () => assertCombatSearchSafe(ctx, minHealth, '短程干地寻食');
  check();
  if (!bot.entity.onGround || typeof bot.setControlState !== 'function' || typeof bot.look !== 'function') return false;
  const start = dryFootCell(bot, bot.entity.position);
  const dry = feet => surfaceSkyLight(bot, feet) >= 12 && dryMiningFooting(bot, feet) && !besideDrop(bot, feet);
  if (!dryMiningFooting(bot, start) || surfaceSkyLight(bot, start) < 12) return false;
  const ground = await reachableDryGround(ctx, 640, 12, false, true, start.y - 1, false, null, true,
    {allowStep: (_, to) => dry(to)});
  const extent = p => Math.hypot(p.x - start.x, p.z - start.z);
  const candidates = ground.points.filter(p => extent(p) >= 4);
  const preferred = candidates.filter(p => extent(p) >= 8);
  const target = (preferred.length ? preferred : candidates)
    .sort((a, b) => b.y - a.y || a.distanceTo(start) - b.distanceTo(start))[0];
  check();
  if (!target) return false;
  const result = await followDryGroundCells(ctx, ground.parents, target, check, null, (_, to) => {
    check();
    return dry(to);
  });
  if (result !== 'reached') return false;
  ctx.log?.('应急寻食：沿干路抵达新观察点', target.toString());
  return true;
}

async function huntForMeat(args, ctx, maxSearchSteps, minFood) {
  const wanted = clamp(args.count, 1, 64, 1);
  const wantedKills = Math.trunc(clamp(args.min_kills, 0, 64, 0));
  const radius = clamp(args.radius, 4, 64, 32);
  const minHealth = clamp(args.min_health, 2, 20, 8);
  const species = String(args.species || '').trim().toLowerCase();
  const excludedSpecies = new Set(
    Array.isArray(args.exclude_species)
      ? args.exclude_species.map((name) => String(name || '').trim().toLowerCase()).filter(Boolean)
      : [],
  );
  let speciesList = HUNTABLE;
  if (species) {
    if (!HUNTABLE.includes(species)) {
      throw new Error(`附近没有能狩猎的 ${species}，能打的是 ${HUNTABLE.join('、')}`);
    }
    speciesList = [species];
  }
  speciesList = speciesList.filter((name) => !excludedSpecies.has(name));
  if (speciesList.length === 0) throw new Error('狩猎目标被排除规则全部过滤');

  const start = countMeat(ctx, speciesList);
  if (wantedKills === 0 && start.value >= wanted) {
    return {
      detail: `背包里已经有 ${start.value} 块生肉（${start.parts.join('、')}），够 ${wanted} 块`,
      status: 'succeeded',
    };
  }

  const lateContact = args.nearby_only === true && args.late_food_contact === true && radius <= 8;
  const deadline = Date.now() + (lateContact ? 16000 : HUNT_TIMEOUT_MS);
  const combatRecords = [];
  const meatBefore = speciesList.map(species => [meatFor(species), ctx.countItem(meatFor(species))]);
  let killed = 0;
  let attempts = 0;
  let found = 0;
  let searchedSince = Date.now();
  let note = '';
  const visited = new Set();
  const unreachable = new Set();
  const randomValue = typeof ctx.random === 'function' ? ctx.random : Math.random;
  const routeHeading = randomValue() * Math.PI * 2;
  const safetyRecovery = { attempts: 0 };
  let searchSteps = 0;

  while (Date.now() < deadline) {
    throwIfInterrupted(ctx, '狩猎动物');
    const daylight = daylightLeft(ctx.bot.time);
    const shortWindow = lateContact && ctx.bot.time?.isDay === true && ctx.bot.time.timeOfDay < 12300;
    if (!shortWindow && daylight !== null && daylight < 2000) {
      note = `，天快黑了（第 ${ctx.bot.time.day ?? '?'} 天），先回去`;
      break;
    }
    const target = findHuntable(ctx, speciesList, radius, args.nearby_only === true, unreachable, args.walk_only ? 5 : Infinity);
    if (args.nearby_only === true) {
      assertCombatSearchSafe(ctx, minHealth, '就近寻食');
      if (!target && args.short_dry_search === true && searchSteps < maxSearchSteps) {
        searchSteps += 1;
        if (await lookFromNearbyDryGround(ctx, minHealth)) continue;
      }
      if (!target || !dryMiningFooting(ctx.bot, ctx.bot.entity.position)) {
        note = '，附近没有可从干地接近的猎物';
        break;
      }
    }
    if (!target) {
      if (searchSteps < maxSearchSteps && typeof ctx.walkOnce === 'function') {
        await ensureSafeSheepSearch(ctx, safetyRecovery, minFood, Math.max(10, minHealth));
        const position = ctx.bot.entity.position;
        const waypoint = nextSheepSearchWaypoint(
          ctx,
          position.x,
          position.z,
          position.x,
          position.z,
          radius,
          0,
          maxSearchSteps,
          routeHeading,
          visited,
          true,
          true,
        );
        if (!waypoint) {
          searchSteps = maxSearchSteps;
        } else {
          searchSteps += 1;
          if (typeof ctx.log === 'function') {
            ctx.log('狩猎搜索路线', `${searchSteps}/${maxSearchSteps}`, `(${waypoint.x}, ${waypoint.y}, ${waypoint.z})`);
          }
          const outcome = await walkSheepSearchWaypoint(
            ctx,
            waypoint,
            HUNT_SEARCH_STEP_TIMEOUT_MS,
          );
          throwIfInterrupted(ctx, '搜索动物');
          if (outcome === 'stopped' || outcome === 'cancelled') {
            throw new Error(`搜索动物时移动已停止（${outcome}），停止搜索`);
          }
          if (outcome !== 'reached' && outcome !== 'unreachable') {
            throw new Error(`搜索动物时移动未完成（${outcome || '未知状态'}），停止搜索`);
          }
          await ensureSafeSheepSearch(ctx, safetyRecovery, minFood, Math.max(10, minHealth));
          if (outcome === 'reached') {
            searchedSince = Date.now();
            continue;
          }
        }
      }
      if (Date.now() - searchedSince > SEARCH_WAIT_MS) {
        note = '有限搜索等待时间已结束';
        break;
      }
      await ctx.sleep(1000);
      continue;
    }
    searchedSince = Date.now();
    found += 1;
    const label = mobLabel(ctx, target.name);
    const meat = meatFor(target.name);

    const chased = await chaseTarget(ctx, target, MELEE_RANGE, deadline, true);
    throwIfInterrupted(ctx, '狩猎动物');
    if (chased === 'gone') continue;
    if (chased === 'failed') {
      unreachable.add(target);
      ctx.log('追不上目标', label, {id: target.id, distance: ctx.bot.entity.position.distanceTo(target.position)});
      await ctx.sleep(500);
      continue;
    }

    const attack = await ctx.attackEntity(target, {emergencyHunt: args.nearby_only === true, contactOnly: true});
    rememberCombatRecords(combatRecords, attack?.observed?.combat?.targets ?? []);
    if (attack?.lostContact && !attack.swings) {
      unreachable.add(target);
      ctx.log('猎物在挥剑前脱离剑距或被方块挡住', {id: target.id, distance: ctx.bot.entity.position.distanceTo(target.position)});
    }
    attempts += 1;
    const dead = Boolean(attack?.killed);
    if (dead) {
      killed += 1;
      ctx.log('猎到了', label);
      if (meat) await collectItem(ctx, meat);
    }

    if (Number(ctx.bot.health ?? 20) <= minHealth) {
      await ctx.retreatFrom(target);
      const recovered = await recoverHealth(ctx, minHealth + 4, 20000);
      if (!recovered) {
        note = `，血量只剩 ${ctx.bot.health}，先撤退`;
        break;
      }
    }

    const current = countMeat(ctx, speciesList);
    if ((wantedKills > 0 && killed >= wantedKills) || (wantedKills === 0 && current.value >= wanted)) break;
    if (attempts >= MAX_HUNT_ATTACKS) {
      note = '，打了几次都没能打死';
      break;
    }
  }

  const current = countMeat(ctx, speciesList);
  const evidence = combatEvidence(combatRecords, Object.fromEntries(meatBefore.map(([name, before]) => [name, ctx.countItem(name) - before])));
  if ((wantedKills > 0 && killed >= wantedKills) || (wantedKills === 0 && current.value >= wanted)) {
    return {
      detail: `猎到 ${killed} 只动物，生肉一共 ${current.value} 块${current.parts.length ? `（${current.parts.join('、')}）` : ''}；${cookedNames(ctx, speciesList).join('、')}还要另外用 smelt 加工`,
      status: 'succeeded',
      ...evidence,
    };
  }
  if (found === 0) {
    const names = speciesList.map((name) => mobLabel(ctx, name)).join('、');
    const reason = note ? `${note.replace(/^，\s*/, '')}；` : '';
    throw new Error(`${reason}有限安全搜索未能确认附近有可猎的${names}`);
  }
  if (wantedKills > 0) {
    throw Object.assign(new Error(`还差 ${wantedKills - killed} 只动物，只猎到 ${killed} 只${note || ''}`), { data: evidence });
  }
  throw Object.assign(new Error(`还差 ${wanted - current.value} 块生肉，只拿到 ${current.value} 块${note || ''}`), { data: evidence });
}

function observeBlazeRodDrops(bot) {
  const seen = new Map();
  const pickups = new Map();
  const maxEntries = 12;
  const sight = (entity, source) => {
    const position = entity?.position;
    const feet = bot.entity?.position;
    if (seen.size >= maxEntries || entity?.isValid === false || !Number.isInteger(entity?.id) ||
        seen.has(entity.id) || !position || !feet) return;
    const distance = feet.distanceTo(position);
    if (!Number.isFinite(distance) || distance > 24 || droppedItemName(entity) !== 'blaze_rod') return;
    let lineClear = null;
    if (bot.world?.raycast && typeof position.minus === 'function') {
      const eye = feet.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
      const ray = position.minus(eye);
      const length = ray.norm();
      lineClear = length === 0 || !bot.world.raycast(eye, ray.scaled(1 / length), length);
    }
    seen.set(entity.id, {entity_id: entity.id, distance: Math.round(distance * 1000) / 1000,
      position: {x: position.x, y: position.y, z: position.z}, source, line_clear: lineClear});
  };
  const onDrop = entity => sight(entity, 'item_drop');
  const onPickup = (collector, entity) => {
    if (collector !== bot.entity || !Number.isInteger(entity?.id) || pickups.size >= maxEntries ||
        pickups.has(entity.id) || droppedItemName(entity) !== 'blaze_rod') return;
    pickups.set(entity.id, {entity_id: entity.id});
  };
  const scan = source => {
    for (const entity of Object.values(bot.entities || {})) sight(entity, source);
  };
  bot.on?.('itemDrop', onDrop);
  bot.on?.('playerCollect', onPickup);
  return {
    scan,
    receipt: () => ({sightings: [...seen.values()], pickups: [...pickups.values()]}),
    stop() {
      bot.removeListener?.('itemDrop', onDrop);
      bot.removeListener?.('playerCollect', onPickup);
    },
  };
}

// 与烈焰人战斗：保持距离、躲火球、被烧到就后撤。
async function fightBlaze(args, ctx) {
  if (ctx.interrupted) throw new Error('被新的指令打断');
  const wanted = clamp(args.count, 1, 64, 1);
  const feet = () => {
    const position = ctx.bot?.entity?.position;
    if (!position) return null;
    const {x, y, z} = position;
    return {x: Math.floor(x), y: Math.floor(y), z: Math.floor(z)};
  };
  const evidence = {start: feet(), visited: [], swings: 0, shots: 0, confirmed_hits: 0, confirmed_deaths: 0, targets: [],
    hit_target_ids: [], death_target_ids: [],
    retreat: 'not_attempted', stop: null};
  const inventoryBefore = ctx.countItem('blaze_rod');
  const drops = observeBlazeRodDrops(ctx.bot);
  const receipt = () => {
    drops.scan('terminal_entities');
    const end = feet();
    const rods = end ? ctx.countItem('blaze_rod') : null;
    const rodDrops = {...drops.receipt(), inventory_before: inventoryBefore, inventory_after: rods,
      inventory_delta: Number.isFinite(rods) && Number.isFinite(inventoryBefore) ? rods - inventoryBefore : null};
    const blazeCombat = {...evidence, end, rod_drops: rodDrops};
    const combat = combatEvidence([...evidence.targets], {blaze_rod: rodDrops.inventory_delta});
    combat.observed.combat.rod_drops = rodDrops;
    return {blaze_combat: blazeCombat, target: wanted,
      ...(end ? {inventory: {blaze_rod: rods}, missing: Math.max(0, wanted - rods)} : {}),
      ...combat};
  };
  try {
    drops.scan('initial_entities');
    const result = await fightForBlazeRods(args, ctx, wanted, evidence);
    return {...result, data: receipt()};
  } catch (error) {
    if (ctx.interrupted) evidence.stop = 'interrupted';
    error.data = {...error.data, ...receipt()};
    if (!ctx.interrupted && !error.data.reason &&
        ['crossfire', 'no_melee_position', 'unsafe_footing', 'spawner_hold_unsafe'].includes(evidence.stop)) {
      error.data.reason = 'fortress_approach_required';
    }
    if (!ctx.interrupted && ['gallery_wait', 'spawner_hold_complete'].includes(evidence.stop)) {
      error.data.reason = 'fortress_camp_no_rod';
    }
    throw error;
  } finally {
    if (evidence.spawner_hold) {
      if (ctx.interrupted) releaseBlazeGuard(ctx.bot);
      else clearShelteredBlazeGuard(ctx.bot);
    }
    drops.stop();
  }
}

async function fightForBlazeRods(args, ctx, wanted, evidence) {
  const radius = clamp(args.radius, 4, 64, 32);
  const minHealth = clamp(args.min_health, 2, 20, 6);
  const started = Date.now();
  const timeout = clamp(args.timeout_s, 0, BLAZE_TIMEOUT_MS / 1000, BLAZE_TIMEOUT_MS / 1000) * 1000;
  const bot = ctx.bot;
  const nether = ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension);
  const spawner = args.spawner_hold;
  const hold = typeof spawner?.offset === 'function' && nether && !ctx.findRangedWeapon?.()
    ? {foot: dryFootCell(bot, bot.entity.position), health: bot.health, spawner}
    : null;
  const deadline = started + (hold ? Math.min(timeout, 45000) : timeout);
  const galleryDeadline = Math.min(deadline, started + 45000);

  let rods = ctx.countItem('blaze_rod');
  if (rods >= wanted) {
    return { detail: `背包里已经有 ${rods} 根烈焰棒，够 ${wanted} 根`, status: 'succeeded' };
  }
  if (Date.now() >= deadline) {
    evidence.stop = 'deadline';
    throw new Error(`本次战斗时间用尽，仍缺 ${wanted - rods} 根烈焰棒`);
  }
  await equipShield(ctx);
  const weapon = bestMeleeWeapon(ctx.bot);
  if (weapon && ctx.bot.heldItem?.name !== weapon.name && !exposedBlaze(ctx.bot)) await ctx.bot.equip(weapon, 'hand');

  let killed = 0;
  let burned = false;
  let engagements = 0;
  let found = 0;
  let searchedSince = Date.now();
  let note = '';
  const unreachable = new Set();
  const triedDrops = new WeakSet();

  const meleeRoute = {evidence, deadline, hold};
  if (hold) evidence.spawner_hold = {foot: hold.foot, samples: 0};
  while (rods < wanted && Date.now() < deadline) {
    if (ctx.interrupted) throw new Error('被新的指令打断');
    const drop = Object.values(ctx.bot.entities || {}).find(entity => entity?.position && entity.isValid !== false &&
      !triedDrops.has(entity) && ctx.bot.entity.position.distanceTo(entity.position) <= 2 &&
      droppedItemName(entity) === 'blaze_rod');
    if (drop) {
      triedDrops.add(drop);
      const threat = exposedBlaze(ctx.bot);
      if (threat) await collectRodWithShield(ctx, drop, threat, minHealth);
      else if (ctx.collectDrops) await ctx.collectDrops(2, 'blaze_rod');
      throwIfInterrupted(ctx, '收集烈焰棒');
      rods = ctx.countItem('blaze_rod');
      if (rods >= wanted) break;
    }
    // 转角时沿上一段亲眼确认的目标路线走完；下一段仍以实际视线判定能否挥剑。
    const onRoute = meleeRoute.steps?.length && meleeRoute.entity.isValid !== false && !confirmedBlazeDeath(meleeRoute.entity) &&
      meleeRoute.cell.equals(dryFootCell(ctx.bot, ctx.bot.entity.position));
    const guarding = hold && observeSpawnerHold(ctx, hold);
    if (hold && !guarding) {
      evidence.stop = 'spawner_hold_unsafe';
      const threat = exposedBlaze(ctx.bot);
      if (threat && ctx.retreatFrom) evidence.retreat = await ctx.retreatFrom(threat) ? 'confirmed' : 'unconfirmed';
      note = '，伏击点的安全条件发生变化';
      break;
    }
    const blaze = hold ? guarding.swordTarget : findEntity(ctx, 'blaze', radius, unreachable) || (onRoute ? meleeRoute.entity : null);
    if (hold && !blaze) {
      if (!await raiseSpawnerHoldShield(ctx, guarding, deadline)) {
        evidence.stop = 'spawner_hold_unsafe';
        break;
      }
      evidence.spawner_hold.samples++;
      if (Date.now() < deadline) await ctx.sleep(Math.min(250, deadline - Date.now()));
      continue;
    }
    if (!blaze) {
      const threat = exposedBlaze(ctx.bot);
      if (currentBlazeGallery(ctx.bot) && !ctx.findRangedWeapon?.() && ctx.bot.health > minHealth &&
          !isBurning(ctx) && !galleryGhastFireball(ctx.bot)) {
        const position = ctx.bot.entity.position;
        const encounter = assessCombatEncounter({entities: ctx.bot.entities, registry: ctx.bot.registry, origin: position,
          radius: 64, behindFloor: entity => blazeBehindCover(ctx.bot, entity) || witherSkeletonBehindRock(ctx.bot, entity) ||
            skeletonBehindGalleryCover(ctx.bot, entity) || ghastBehindGalleryCover(ctx.bot, entity)});
        const safe = encounter.threats.filter(({name, distance}) => name === 'ghast' || distance <= 48)
          .every(({entity, name, distance}) => name === 'blaze'
          ? threat && distance > 2 && insideBlazeShieldAngle(position, threat.position, entity.position)
          : distance > 10 && !rangedEncounterThreats.has(name));
        if (safe) {
          if (Date.now() < galleryDeadline) {
            if (threat) await faceBlazeWithShield(ctx,threat);
            await ctx.sleep(Math.max(0,Math.min(250,galleryDeadline-Date.now())));
          }
          if (Date.now() >= galleryDeadline) {
            evidence.stop = 'gallery_wait';
            note = '，刷怪平台侧孔本轮等待结束';
            break;
          }
          continue;
        }
      }
      if (threat) {
        found += 1;
        evidence.stop = 'no_melee_position';
        if (ctx.retreatFrom) evidence.retreat = await ctx.retreatFrom(threat) ? 'confirmed' : 'unconfirmed';
        note = '，火线上的目标暂时无法近战，已结束本次拾取';
        break;
      }
      if (found > 0 || Date.now() - searchedSince > SEARCH_WAIT_MS) {
        note = '，附近没有烈焰人';
        break;
      }
      await ctx.sleep(Math.min(1000, Math.max(0, deadline - Date.now())));
      continue;
    }
    searchedSince = Date.now();
    found += 1;

    let outcome;
    try {
      outcome = await engageBlaze(ctx, blaze, minHealth, deadline, meleeRoute);
    } finally {
      if (!blazeGuards.has(ctx.bot) && ctx.bot.usingHeldItem && ctx.bot.inventory?.slots?.[45]?.name === 'shield') await lowerShield(ctx);
    }
    if (ctx.interrupted || outcome.interrupted) throw new Error('被新的指令打断');
    engagements += 1;
    if (outcome.burned) burned = true;
    if (outcome.killed) killed += 1;
    else if (!outcome.hits) unreachable.add(outcome.target.id);
    const nextShooter = outcome.killed && exposedBlaze(ctx.bot);
    if (nextShooter && ctx.bot.inventory?.slots?.[45]?.name === 'shield') {
      await faceBlazeWithShield(ctx, nextShooter, hold ? deadline : Infinity);
    } else if (outcome.killed && !nextShooter && typeof ctx.collectDrops === 'function') {
      await ctx.collectDrops(6, 'blaze_rod');
      if (ctx.interrupted) throw new Error('收集烈焰棒时被新的指令打断');
      if (typeof ctx.syncInventory === 'function') await ctx.syncInventory();
      if (ctx.interrupted) throw new Error('同步烈焰棒背包时被新的指令打断');
    }
    rods = ctx.countItem('blaze_rod');
    if (outcome.retreated || outcome.heldStation) {
      note = outcome.stopReason || `，血量只剩 ${ctx.bot.health}，先停止交战`;
      break;
    }
    if (outcome.advanced) {
      unreachable.delete(blaze.id);
      engagements = 0;
    } else if (!outcome.killed && engagements >= MAX_ENGAGEMENTS) {
      note = '，打了几次都没打死它';
      break;
    }
  }

  if (ctx.interrupted) throw new Error('被新的指令打断');
  rods = ctx.countItem('blaze_rod');
  if (Date.now() >= deadline && rods < wanted && !evidence.stop) {
    evidence.stop = hold ? 'spawner_hold_complete' : 'deadline';
    if (hold) note = '，已在可回撤的脚位完成本轮持盾等待';
  }
  if (rods >= wanted) {
    return {
      detail: `观察到 ${killed} 只烈焰人死亡，烈焰棒一共 ${rods} 根${burned ? '，中途被烧到过' : ''}`,
      status: 'succeeded',
    };
  }
  if (found === 0 && !['gallery_wait', 'spawner_hold_complete', 'spawner_hold_unsafe'].includes(evidence.stop)) {
    if (evidence.stop === 'deadline') throw new Error(`本次战斗时间用尽，仍缺 ${wanted - rods} 根烈焰棒`);
    throw new Error(`附近 ${radius} 格内没有烈焰人`);
  }
  throw new Error(`还差 ${wanted - rods} 根烈焰棒，只拿到 ${rods} 根${note}`);
}

function observeSpawnerHold(ctx, hold) {
  const bot = ctx.bot, feet = bot.entity.position;
  if (ctx.interrupted || !bot.entity.onGround || !hold.foot.equals(dryFootCell(bot, feet)) ||
      bot.health < Math.max(16, hold.health) || !(bot.food >= 14) || isBurning(ctx) ||
      bot.inventory?.slots?.[45]?.name !== 'shield' || !bot.world?.raycast || !dryMiningFooting(bot, feet) ||
      bot.blockAt(hold.spawner, false)?.name !== 'spawner' || feet.distanceTo(hold.spawner.offset(0.5, 0.5, 0.5)) >= 16 ||
      besideDrop(bot, hold.foot) || netherRouteExclusion(bot, {position: hold.foot}) || galleryGhastFireball(bot)) return null;
  const blazes = [], threats = assessCombatEncounter({entities: bot.entities, origin: feet, registry: bot.registry, radius: 64,
    behindFloor: e => blazeBehindCover(bot, e) || witherSkeletonBehindRock(bot, e) ||
      skeletonBehindGalleryCover(bot, e) || ghastBehindGalleryCover(bot, e)}).threats;
  for (const {entity, name, distance} of threats) {
    if (name === 'blaze' && distance <= 48) blazes.push(entity);
    else if (distance <= 10 || name === 'ghast' || (distance <= 48 && rangedEncounterThreats.has(name))) return null;
  }
  // 旁边必须有同层干地。目标和正在站的格子之间仍保有能切断射界的侧退。
  const escape = [[1, 0], [-1, 0], [0, 1], [0, -1]].map(([x, z]) => hold.foot.offset(x, 0, z)).some(p =>
    dryMiningFooting(bot, p) && !besideDrop(bot, p) && !netherRouteExclusion(bot, {position: p}) &&
      blazes.every(entity => blazeBehindCover(bot, entity, p.offset(0.5, 0, 0.5))));
  if (!escape) return null;
  const swordTarget = blazes.find(entity => blazeMeleeAim(bot, entity));
  const aimed = swordTarget ?? blazes[0];
  const projectile = findIncomingProjectile(ctx);
  const direction = projectile?.position ?? aimed?.position;
  if (direction && blazes.some(entity => !insideBlazeShieldAngle(feet, direction, entity.position))) return null;
  return {aim: projectile?.position ?? aimed?.position.offset(0, 1.1, 0), swordTarget};
}

async function raiseSpawnerHoldShield(ctx, guarding, deadline) {
  const bot = ctx.bot;
  if (guarding.aim) await bot.lookAt(guarding.aim, true);
  throwIfInterrupted(ctx, '刷怪笼旁持盾等待');
  if (bot.inventory?.slots?.[45]?.name !== 'shield') return false;
  if (Date.now() >= deadline) return true;
  if (blazeGuards.has(bot) && bot.usingHeldItem) return true;
  blazeGuards.add(bot);
  return raiseShield(ctx, deadline);
}

function recordBlazeTarget(ids, id) {
  if (Number.isSafeInteger(id) && id >= 0 && ids.length < 12 && !ids.includes(id)) ids.push(id);
}

// 一次烈焰人交战。
async function engageBlaze(ctx, blaze, minHealth, deadline, meleeRoute) {
  const evidence = meleeRoute.evidence;
  const combat = new CombatSession(ctx, blaze);
  const outcome = { target: blaze, burned: false, retreated: false, hits: 0, combat,
    get killed() { return Boolean(combat.record.death_evidence); } };
  try {
    return await fightObservedBlaze(ctx, blaze, minHealth, deadline, meleeRoute, outcome);
  } finally {
    for (const [target, record] of combat.records) {
      rememberCombatRecords(evidence.targets, [{...record, lost_contact: record.lost_contact || target.isValid === false}]);
      if (record.death_evidence) {
        rememberBlazeDeath(target);
        evidence.confirmed_deaths++;
        recordBlazeTarget(evidence.death_target_ids, target.id);
      }
      if (record.damage_attributed) {
        evidence.confirmed_hits += record.damage_attributed;
        recordBlazeTarget(evidence.hit_target_ids, target.id);
      }
    }
    combat.close();
  }
}

async function fightObservedBlaze(ctx, blaze, minHealth, deadline, meleeRoute, outcome) {
  const bot = ctx.bot;
  const ranged = ctx.findRangedWeapon();
  const inNether = ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension);
  if (inNether && !ranged && bot.inventory?.slots?.[45]?.name !== 'shield') {
    outcome.retreated = true;
    meleeRoute.evidence.stop = 'missing_equipment';
    meleeRoute.evidence.retreat = await ctx.retreatFrom(blaze) ? 'confirmed' : 'unconfirmed';
    outcome.stopReason = '，缺少弓或副手盾，先撤出火线';
    return outcome;
  }
  if (inNether &&
      bot.inventory?.slots?.[45]?.name === 'shield' &&
      (!ranged || bot.entity.position.distanceTo(blaze.position) <= 13)) {
    if (!dryMiningFooting(bot, bot.entity.position)) {
      outcome.retreated = true;
      const moved = await ctx.retreatFrom(blaze);
      meleeRoute.evidence.stop = 'unsafe_footing';
      meleeRoute.evidence.retreat = moved ? 'confirmed' : 'unconfirmed';
      outcome.stopReason = moved ? '，脚下缺少战斗所需的平稳干地，已换位' : '，脚下缺少战斗所需的平稳干地，停止冲近';
      return outcome;
    }
    return engageBlazeWithShield(ctx, blaze, minHealth, Math.min(deadline, Date.now() + 18000), outcome, meleeRoute);
  }
  let shieldRaised = false;
  let stuck = 0;

  while (Date.now() < deadline && outcome.combat.current && outcome.combat.present() && !outcome.killed) {
    if (ctx.interrupted) {
      outcome.interrupted = true;
      break;
    }
    await retreatIfGroupOverwhelms(ctx, blaze, '打烈焰人', meleeRoute.evidence);
    const incoming = findIncomingProjectile(ctx);
    if (incoming) {
      if (bot.inventory?.slots?.[45]?.name === 'shield') {
        await bot.lookAt(incoming.position, true);
        if (!shieldRaised) shieldRaised = await raiseShield(ctx);
        if (shieldRaised) {
          await ctx.sleep(200);
          continue;
        }
      }
      if (!await dodgeProjectile(ctx, incoming) && !await ctx.retreatFrom(blaze)) await ctx.sleep(100);
      continue;
    }
    if (isBurning(ctx)) {
      outcome.burned = true;
      if (shieldRaised) {
        await lowerShield(ctx);
        shieldRaised = false;
      }
      meleeRoute.evidence.retreat = await ctx.retreatFrom(blaze) ? 'confirmed' : 'unconfirmed';
      await ctx.sleep(1500);
      continue;
    }
    if (Number(bot.health ?? 20) <= minHealth) {
      outcome.retreated = true;
      if (shieldRaised) {
        await lowerShield(ctx);
        shieldRaised = false;
      }
      meleeRoute.evidence.stop = 'low_health';
      meleeRoute.evidence.retreat = await ctx.retreatFrom(blaze) ? 'confirmed' : 'unconfirmed';
      const recovered = await recoverHealth(ctx, minHealth + 6, Math.max(0, Math.min(20000, deadline - Date.now())));
      if (!recovered) break;
      continue;
    }

    const distance = bot.entity.position.distanceTo(blaze.position);
    if (ranged && distance >= BLAZE_RANGED_MIN) {
      if (shieldRaised) {
        await lowerShield(ctx);
        shieldRaised = false;
      }
      if (distance > BLAZE_RANGED_MAX) await ctx.approach(blaze);
      else if (distance < BLAZE_RANGED_MIN) await ctx.retreatFrom(blaze);
      if (ctx.interrupted) {
        outcome.interrupted = true;
        break;
      }
      await retreatIfGroupOverwhelms(ctx, blaze, '打烈焰人', meleeRoute.evidence);
      if (await outcome.combat.ranged()) { outcome.hits += 1; meleeRoute.evidence.shots++; }
      await ctx.sleep(100);
      continue;
    }

    // 近战贴脸：先把盾放下再挥剑。
    if (shieldRaised) {
      await lowerShield(ctx);
      shieldRaised = false;
    }
    if (distance > MELEE_RANGE) await ctx.approach(blaze);
    if (ctx.interrupted) {
      outcome.interrupted = true;
      break;
    }
    await retreatIfGroupOverwhelms(ctx, blaze, '打烈焰人', meleeRoute.evidence);
    const reach = bot.entity.position.distanceTo(blaze.position);
    if (reach <= MELEE_REACH) {
      await retreatIfGroupOverwhelms(ctx, blaze, '打烈焰人', meleeRoute.evidence);
      if (await outcome.combat.melee({ valid: () => bot.health > minHealth && Date.now() < deadline })) {
        outcome.hits += 1;
        meleeRoute.evidence.swings++;
        stuck = 0;
      }
    } else {
      // 够不着（悬得太高或被挡住），试多次还是不行就收手。
      stuck += 1;
      if (stuck >= BLAZE_STUCK_STEPS) break;
    }
    await ctx.sleep(100);
    if (outcome.hits >= MAX_BLAZE_ATTACKS) break;
  }
  if (shieldRaised) await lowerShield(ctx);
  return outcome;
}

async function engageBlazeWithShield(ctx, blaze, minHealth, deadline, outcome, meleeRoute) {
  const bot = ctx.bot;
  const evidence = meleeRoute.evidence;
  const initialSwings = evidence.swings;
  const recordStep = () => {
    const {x, y, z} = dryFootCell(bot, bot.entity.position);
    const previous = evidence.visited.at(-1) || evidence.start;
    if (previous.x === x && previous.y === y && previous.z === z) return;
    if (Math.abs(previous.x - x) + Math.abs(previous.z - z) === 1 && !blazeBehindCover(bot, blaze)) {
      const target = blaze.position;
      const from = Math.hypot(previous.x + 0.5 - target.x, previous.y - target.y, previous.z + 0.5 - target.z);
      const to = Math.hypot(x + 0.5 - target.x, y - target.y, z + 0.5 - target.z);
      if (to < from) evidence.last_approach = {target_id: blaze.id, target: {x: target.x, y: target.y, z: target.z},
        from: previous, to: {x, y, z}, distance_before: from, distance_after: to};
    }
    evidence.visited.push({x, y, z});
    if (evidence.visited.length > 96) evidence.visited.shift();
  };
  const weapon = bestMeleeWeapon(bot);
  const start = bot.entity.position.clone(), initialTarget = blaze.position.clone();
  let routeSteps = 0;
  const meleeDistance = (eye, entity) => {
    const p = entity.position;
    const nearestY = Math.max(p.y, Math.min(eye.y, p.y + entityHeight(entity)));
    const halfWidth = Number(entity.width || 0.6) / 2;
    return Math.hypot(Math.max(0, Math.abs(eye.x - p.x) - halfWidth), eye.y - nearestY,
      Math.max(0, Math.abs(eye.z - p.z) - halfWidth));
  };
  const coveredByShield = (feet, entity) => insideBlazeShieldAngle(feet, blaze.position, entity.position);
  if (!await faceBlazeWithShield(ctx, blaze, meleeRoute.hold ? deadline : Infinity)) return outcome;
  try {
    let screenAttempts = 0;
    const refusedScreens = new Set();
    const shooters = () => Object.values(bot.entities || {}).filter(e => e.name === 'blaze' && e.isValid !== false &&
      !confirmedBlazeDeath(e) && e.position?.distanceTo(bot.entity.position) <= 48);
    const tryDoorOpening = async ({here, peek, opening}, until, canStrike) => {
      const route = [here, peek, opening];
      const health = bot.health;
      const shelter = here.offset(0.5, 0, 0.5), openingFeet = opening.offset(0.5, 0, 0.5);
      const safeFooting = p => dryMiningFooting(bot, p) && !besideDrop(bot, p) && !netherRouteExclusion(bot, {position: p});
      const canStrikeFrom = feet => blaze.isValid !== false && !confirmedBlazeDeath(blaze) &&
        canStrike(feet, blaze) && !blazeBehindCover(bot, blaze, feet);
      const guard = (feet, to) => {
        if (ctx.interrupted || !bot.usingHeldItem || bot.inventory?.slots?.[45]?.name !== 'shield') return null;
        const destination = to.offset(0.5, 0, 0.5);
        const aim = findIncomingProjectile(ctx)?.position || blaze.position.offset(0, 1.1, 0);
        for (const origin of [feet, feet.plus(destination).scaled(0.5), destination]) {
          const {threats} = assessCombatEncounter({entities: bot.entities, origin, registry: bot.registry,
            radius: 48, behindFloor: e => blazeBehindCover(bot, e, origin)});
          if (threats.some(({entity, name, distance}) => name === 'blaze'
            ? !insideBlazeShieldAngle(origin, aim, entity.position) : distance <= 6)) return null;
        }
        return aim;
      };
      const advance = (feet, from, to) => Date.now() < until && bot.health >= health && !isBurning(ctx) &&
        route.every(safeFooting) && blazeBehindCover(bot, blaze, shelter) && canStrikeFrom(openingFeet) &&
        to.offset(0.5, 0, 0.5).distanceTo(blaze.position) >= 1.4 && shelteredBlazeApproach(bot, from, to, shooters())
        ? guard(feet, to) : null;
      if (!bot.entity.onGround || !dryFootCell(bot, bot.entity.position).equals(here) ||
          !advance(bot.entity.position, here, peek) || !advance(peek.offset(0.5, 0, 0.5), peek, opening)) return null;

      // 侧身点够不着时，门洞内只多探一格，每一步都保留通向原掩体的退路。
      for (let i = 1; i < route.length; i++) {
        const from = route[i - 1], to = route[i];
        const aim = feet => advance(feet, from, to);
        if (!dryFootCell(bot, bot.entity.position).equals(from) || !aim(bot.entity.position) ||
            await walkDryCell(ctx, to, 'the_nether', false, aim) !== 'reached') break;
        recordStep();
        if (to.equals(opening) && aim(bot.entity.position) && canStrikeFrom(bot.entity.position)) {
          ctx.log('已持盾走到烈焰人门洞剑距', {opening, target: blaze.id});
          return 'reached';
        }
      }

      const foot = dryFootCell(bot, bot.entity.position);
      const index = route.findIndex(p => p.equals(foot));
      if (index < 0) return 'retreat_required';
      for (const to of route.slice(0, index).reverse()) {
        const aim = feet => safeFooting(to) && guard(feet, to);
        if (await walkDryCell(ctx, to, 'the_nether', true, aim) !== 'reached') return 'retreat_required';
        recordStep();
      }
      return blazeBehindCover(bot, blaze) ? 'sheltered' : 'retreat_required';
    };
    const screenAt = async feet => {
      if (screenAttempts >= 5 || !bot.placeBlock || !bot.entity.onGround || !bot.usingHeldItem) return false;
      const item = bot.inventory.items?.().find(i => i.count > 0 && ['cobblestone','cobbled_deepslate','blackstone','netherrack'].includes(i.name));
      if (!item) return false;
      const stand = bot.entity.position.clone(), health = bot.health;
      const flag = bot.registry?.entitiesByName?.blaze?.metadataKeys?.indexOf('flags');
      const safe = () => !ctx.interrupted && bot.health >= health && !isBurning(ctx) && !findIncomingProjectile(ctx) &&
        bot.entity.onGround && stand.distanceTo(bot.entity.position) < 0.15 && dryMiningFooting(bot, stand) &&
        assessCombatEncounter({entities:bot.entities, origin:stand, registry:bot.registry, radius:48,
          behindFloor:e => blazeBehindCover(bot,e)}).threats.every(({entity,name,distance}) => name === 'blaze'
            ? distance >= 3 && flag >= 0 && Number.isInteger(entity.metadata?.[flag]) && !(entity.metadata[flag] & 1)
            : distance > 10 && !rangedEncounterThreats.has(name));
      if (!safe()) return false;
      const plan = blazeScreen(bot, feet, shooters(), refusedScreens);
      if (!plan) return false;
      screenAttempts++;
      const previous = bot.heldItem, {reference, face} = plan.support;
      const guard = () => faceBlazeWithShield(ctx, exposedBlaze(bot) || blaze);
      try {
        const surface = reference.position.offset(.5,.5,.5).plus(face.scaled(.5));
        await bot.lookAt(surface);
        if (!safe()) return false;
        releaseBlazeGuard(bot);
        await bot.equip(item, 'hand');
        const eye = bot.entity.position.offset(0,bot.entity.eyeHeight ?? 1.62,0), ray = surface.minus(eye), length = ray.norm();
        if (!safe() || !length || length > 4.5 || bot.blockAt(reference.position,false)?.type !== reference.type ||
            !bot.world.raycast(eye,ray.scaled(1/length),length+.03)?.position?.equals(reference.position)) return false;
        refusedScreens.add(plan.cell.toString());
        if (bot._placeBlockWithOptions) {
          // 朝向已对准受力面；发出放置包后马上重新举盾，同时等服务端的方块回执。
          const placed = bot._placeBlockWithOptions(reference, face, {forceLook:'ignore',swingArm:'right'}).then(() => true, () => false);
          await guard();
          if (!await placed) return false;
        } else await bot.placeBlock(reference,face);
        if (bot.blockAt(plan.cell, false)?.name !== item.name || !plan.hidden.every(e => behindBlazeScreen(bot,e,feet))) return false;
        refusedScreens.delete(plan.cell.toString());
        ctx.log?.('已在火线间实放遮挡方块', {block:plan.cell, vantage:feet, hidden:plan.hidden.length});
        return true;
      } catch (error) {
        throwIfInterrupted(ctx, '给要塞走廊加掩体');
        ctx.log?.('走廊遮挡未确认', error.message);
        return false;
      } finally {
        if (!ctx.interrupted && bot.health > 0) {
          if (previous && bot.heldItem?.name !== previous.name) await bot.equip(previous, 'hand');
          await guard();
        }
      }
    };
    let moveAttempts = 0;
    let lastVolleyAt = 0;
    let crossfireUntil = 0;
    let retreatCheck = 0, retreatCell = '';
    let lastShot = 0, doorway = null, usedDoorway = false, waitUntil = 0, lurkUntil = 0;
    let triedDoorOpening = false;
    while (Date.now() < deadline && outcome.combat.current && outcome.combat.present() && !outcome.killed) {
      throwIfInterrupted(ctx, '持盾与烈焰人交战');
      const position = bot.entity.position;
      if (bot.health <= minHealth || isBurning(ctx)) {
        outcome.retreated = true;
        outcome.burned = isBurning(ctx);
        evidence.stop = outcome.burned ? 'burning' : 'low_health';
        evidence.retreat = await ctx.retreatFrom(blaze) ? 'confirmed' : 'unconfirmed';
        break;
      }
      const encounter = assessCombatEncounter({entities: bot.entities, origin: position, registry: bot.registry,
        radius: 20, behindFloor: entity => witherSkeletonBehindRock(bot, entity) || blazeBehindCover(bot, entity)});
      const eye = position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
      const ranged = ctx.findRangedWeapon();
      const canStrike = (feet, entity) => (meleeDistance(feet.offset(0, bot.entity.eyeHeight ?? 1.62, 0), entity) <= 3 &&
        Boolean(blazeMeleeAim(bot,entity,feet))) ||
        Boolean(blazeRangedAim(bot, entity, ranged, feet));
      const reachable = encounter.threats.filter(({entity, name}) => name === 'blaze' &&
        canStrike(position, entity))
        .sort((left, right) => observedMobHealth(bot, left.entity) - observedMobHealth(bot, right.entity));
      if (reachable.length && !reachable.some(entry => entry.entity === blaze)) {
        blaze = reachable[0].entity;
        outcome.target = blaze;
        outcome.combat.watch(blaze);
      }
      const closeMob = encounter.threats.some(({name, distance}) => name !== 'blaze' && distance <= 6);
      const flanked = encounter.threats.some(({entity, name}) => name === 'blaze' && !coveredByShield(position, entity));
      const holdUnsafe = meleeRoute.hold && !observeSpawnerHold(ctx, meleeRoute.hold);
      if (closeMob || flanked || holdUnsafe) {
        const station = currentBlazeGallery(bot);
        if (!meleeRoute.hold && !station && !closeMob && !ranged && await screenAt(position)) {
          blaze = exposedBlaze(bot) || blaze;
          outcome.target = blaze;
          if (blaze !== outcome.combat.target) outcome.combat.watch(blaze);
          meleeRoute.steps = [];
          continue;
        }
        if (!meleeRoute.hold && !station && !closeMob && await turnBlazeCorner(ctx, blaze, () => findIncomingProjectile(ctx)?.position, canStrike)) {
          recordStep();
          continue;
        }
        evidence.stop = closeMob ? 'nearby_hostile' : flanked ? 'crossfire' : 'spawner_hold_unsafe';
        const cell = dryFootCell(bot, bot.entity.position).toString();
        const checkRetreat = closeMob || cell !== retreatCell || Date.now() >= retreatCheck;
        let moved = false;
        if (checkRetreat) {
          retreatCell = cell;
          retreatCheck = Date.now() + 1000;
          moved = await ctx.retreatFrom(blaze);
        }
        evidence.retreat = moved ? 'confirmed' : 'unconfirmed';
        if (!meleeRoute.hold && !moved && !closeMob && bot.health >= 16 && bot.usingHeldItem && dryMiningFooting(bot, position)) {
          if (!crossfireUntil) {
            crossfireUntil = Math.min(deadline - 150, Date.now() + 6500);
            const flag = bot.registry?.entitiesByName?.blaze?.metadataKeys?.indexOf('flags');
            ctx.log?.('夹击下留盾观察火球与墙角', {feet: dryFootCell(bot, position),
              on_ground: bot.entity.onGround, using_shield: Boolean(bot.usingHeldItem), other_mob: closeMob,
              shooters: encounter.threats.filter(e => e.name === 'blaze').map(({entity}) =>
                ({id: entity.id, position: entity.position.floored(), charged: flag >= 0 && (Number(entity.metadata?.[flag]) & 1) !== 0}))});
          }
          if (Date.now() < crossfireUntil) {
            await faceBlazeWithShield(ctx, blaze);
            await ctx.sleep(250);
            continue;
          }
        }
        outcome.retreated = true;
        outcome.stopReason = moved ? '，已撤到掩体附近' : '，战斗位置不再安全，暂停近身交战';
        break;
      }
      const incoming = findIncomingProjectile(ctx);
      const flag = bot.registry?.entitiesByName?.blaze?.metadataKeys?.indexOf('flags');
      const charged = entity => flag >= 0 && (Number(entity.metadata?.[flag]) & 1) !== 0;
      const charging = encounter.threats.find(({entity, name}) => {
        return name === 'blaze' && charged(entity);
      });
      if (incoming?.name === 'small_fireball' && charging?.entity === blaze &&
          encounter.threats.filter(e => e.name === 'blaze').length === 1) lastShot = Date.now();
      if (incoming || charging) {
        lastVolleyAt = Date.now();
        await bot.lookAt(incoming ? incoming.position : charging.entity.position.offset(0, 1.3, 0), true);
      }
      // 连发之间有空档，等最后一发飞过再收盾出剑。
      if (Date.now() - lastVolleyAt < 400) {
        await ctx.sleep(100);
        continue;
      }
      const aimPoint = blaze.position.offset(0, 1.1, 0);
      await bot.lookAt(aimPoint, true);
      if (!ranged && !usedDoorway && !doorway && blazeBehindCover(bot, blaze)) {
        const existing = blazeDoorway(bot, blaze);
        if (existing && !existing.missing.length) { doorway = existing; usedDoorway = true; }
      }
      if (reachable.some(entry => entry.entity === blaze)) {
        if (ranged && meleeDistance(eye, blaze) > 3) {
          bot.deactivateItem();
          if (await outcome.combat.ranged()) { outcome.hits += 1; evidence.shots++; }
        } else {
          if (weapon && bot.heldItem?.name !== weapon.name) await outcome.combat.equipWeapon(() => bot.equip(weapon, 'hand'));
          throwIfInterrupted(ctx, '持盾与烈焰人交战');
          const valid = () => Date.now() < deadline && !findIncomingProjectile(ctx) && bot.health > minHealth &&
            (!meleeRoute.hold || observeSpawnerHold(ctx, meleeRoute.hold));
          if (await outcome.combat.melee({ aim: () => blazeMeleeAim(bot, blaze), valid, shield: true })) {
            outcome.hits += 1;
            evidence.swings++;
          }
        }
        if (!bot.usingHeldItem && outcome.combat.current) bot.activateItem(true);
        for (let tick = 0; tick < 2 && outcome.combat.current && outcome.combat.present() && !outcome.killed && Date.now() < deadline; tick++) {
          throwIfInterrupted(ctx, '持盾与烈焰人交战');
          const projectile = findIncomingProjectile(ctx);
          if (projectile) {
            lastVolleyAt = Date.now();
            await bot.lookAt(projectile.position, true);
          }
          await ctx.sleep(Math.min(100, deadline - Date.now()));
        }
      } else if (meleeRoute.hold) {
        break;
      } else if (!ranged && currentBlazeGallery(bot)) {
        // 侧孔里优先等近处烈焰人再次经过。敌人被击退后不能把远处新目标当成离开营地的理由。
        await ctx.sleep(100);
      } else if (doorway) {
        const safeToPlace = () => {
          if (ctx.interrupted || bot.health <= minHealth || isBurning(ctx) || findIncomingProjectile(ctx)) return false;
          const visible = Object.values(bot.entities || {}).filter(e => e.name === 'blaze' && e.isValid !== false &&
            e.position?.distanceTo(bot.entity.position) <= 48 && !blazeBehindCover(bot, e));
          return !visible.length || (visible.length === 1 && visible[0] === blaze && !charged(blaze) &&
            lastShot > 0 && Date.now() - lastShot < 2800);
        };
        if (doorway.missing.length && !safeToPlace()) {
          if (Date.now() >= waitUntil) break;
          await ctx.sleep(100);
          continue;
        }
        if (!lurkUntil) {
          let built;
          try {
            if (doorway.missing.length) releaseBlazeGuard(bot);
            built = await completeBlazeDoorway(ctx, doorway, safeToPlace);
          } finally {
            if (!ctx.interrupted && blaze.isValid !== false) await faceBlazeWithShield(ctx, blaze);
          }
          if (!built || !blazeBehindCover(bot, blaze)) break;
          ctx.log('在实测两格高门口侧面等待烈焰人', {opening: doorway.opening, placed: doorway.missing.length});
          lurkUntil = Date.now() + 4500;
        }
        const peek = doorway.peek.offset(0.5, 0, 0.5);
        if (canStrike(peek, blaze) && !blazeBehindCover(bot, blaze, peek)) {
          const parents = new Map([[doorway.peek.toString(), doorway.here]]);
          if (await followNetherPath(ctx, parents, doorway.peek, false, () =>
            findIncomingProjectile(ctx)?.position || blaze.position.offset(0, 1.1, 0)) !== 'reached') break;
          recordStep();
          doorway = null;
          continue;
        }
        if (!ranged && !triedDoorOpening) {
          const result = await tryDoorOpening(doorway, Math.min(lurkUntil, deadline), canStrike);
          triedDoorOpening = result !== null;
          if (result === 'reached') {
            doorway = null;
            continue;
          }
          if (result === 'retreat_required') break;
        }
        if (Date.now() >= lurkUntil) break;
        await ctx.sleep(100);
      } else if (moveAttempts < 3) {
        moveAttempts++;
        if (!ranged && bot.world?.raycast && typeof bot.setControlState === 'function') {
          const cell = dryFootCell(bot, position);
          const others = Object.values(bot.entities || {}).filter(e => e?.name === 'blaze' && e !== blaze &&
            e.isValid !== false && e.position?.distanceTo(position) <= 48);
          const facingSafe = feet => others.every(e => coveredByShield(feet, e) || blazeBehindCover(bot, e, feet));
          const visible = !blazeBehindCover(bot, blaze);
          const currentPlan = meleeRoute.entity === blaze && (!visible || meleeRoute.enemy.distanceTo(blaze.position) < 3) &&
            meleeRoute.cell?.equals(cell);
          if (!currentPlan) {
            const route = visible ? await findNetherGroundRoute(ctx, blaze.position, point => {
              const feet = point.offset(0.5, 0, 0.5);
              return canStrike(feet, blaze) && facingSafe(feet) &&
                !blazeBehindCover(bot, blaze, feet);
            }, {limit: 1400, radius: 64, allowStep: (from, next) => {
              if (from.y !== next.y && (besideDrop(bot, from) || besideDrop(bot, next))
                  && !supportedInwardDescent(bot, from, next)) return false;
              const feet = next.offset(0.5, 0, 0.5);
              return feet.distanceTo(blaze.position) >= 1.4 && facingSafe(feet);
            }}) : {target:null};
            const steps = [];
            for (let p = route.target; p && route.parents.has(p.toString()); p = route.parents.get(p.toString())) steps.push(p);
            Object.assign(meleeRoute, {entity: blaze, enemy: blaze.position.clone(), cell, steps});
            if (steps.length) ctx.log('已找到通向烈焰人剑距的干地路线', {steps:steps.length, end:route.target});
          }
          const next = meleeRoute.steps.at(-1);
          if (next) {
            const nextFeet = next.offset(.5,0,.5);
            const sheltered = shelteredBlazeApproach(bot, cell, next, shooters());
            if (!sheltered && await screenAt(nextFeet)) continue;
            const aim = feet => !isBurning(ctx) && blaze.isValid !== false && shooters().every(e => e === blaze ||
                ((coveredByShield(feet,e) || blazeBehindCover(bot,e,feet)) && (coveredByShield(nextFeet,e) || blazeBehindCover(bot,e,nextFeet))))
              ? findIncomingProjectile(ctx)?.position || (visible ? blaze.position : meleeRoute.enemy).offset(0,1.1,0) : null;
            if (sheltered && await walkDryCell(ctx, next, 'the_nether', false, aim) === 'reached') {
              meleeRoute.steps.pop();
              // 保留找不到路线的缓存。走完真实路线后，若下一轮仍够不到，重新从当前脚位搜索。
              meleeRoute.cell = meleeRoute.steps.length ? next : null;
              routeSteps++;
              recordStep();
              moveAttempts = 0;
              continue;
            }
            meleeRoute.steps.length = 0;
            if (shooters().some(e => !coveredByShield(bot.entity.position,e) && !blazeBehindCover(bot,e))) {
              recordStep();
              continue;
            }
          }
        }
        const {here, points, parents} = await reachableNetherGround(ctx, 120, 8);
        const nearbyBlazes = Object.values(bot.entities || {}).filter(entity => entity?.name === 'blaze' &&
          entity.isValid !== false && entity.position?.distanceTo(position) <= 48);
        const cover = new Set([here, ...points].filter(p => nearbyBlazes.every(entity =>
          blazeBehindCover(bot, entity, p.offset(0.5, 0, 0.5)))).map(p => p.toString()));
        const protectedCells = new Map();
        for (const point of points) {
          const parent = parents.get(point.toString());
          const first = parent.equals(here) ? point : protectedCells.get(parent.toString())?.first;
          if (!first || (parent.y !== point.y && (besideDrop(bot, parent) || besideDrop(bot, point))
              && !supportedInwardDescent(bot, parent, point))) continue;
          const feet = point.offset(0.5, 0, 0.5);
          const exposed = nearbyBlazes.filter(entity => !blazeBehindCover(bot, entity, feet));
          const midpoint = parent.offset(0.5, 0, 0.5).plus(feet).scaled(0.5);
          if (exposed.some(entity => entity.position.distanceTo(feet) < 1.4 || !coveredByShield(feet, entity)) ||
              nearbyBlazes.some(entity => !blazeBehindCover(bot, entity, midpoint) && !coveredByShield(midpoint, entity))) continue;
          const enemy = exposed.filter(entity => canStrike(feet, entity))
            .sort((a, b) => observedMobHealth(bot, a) - observedMobHealth(bot, b))[0];
          const hasCover = cover.has(point.toString()) || [[1,0],[-1,0],[0,1],[0,-1]].some(([x,z]) =>
            cover.has(point.offset(x, 0, z).toString()));
          protectedCells.set(point.toString(), {first, hasCover, distance: feet.distanceTo(blaze.position), exposed: exposed.length,
            targetHealth: enemy ? observedMobHealth(bot, enemy) : Infinity});
        }
        const firstStepCover = new Map();
        const safeFirst = ({first}) => {
          if (ranged) return true;
          const key = first.toString();
          if (!firstStepCover.has(key)) firstStepCover.set(key, shelteredBlazeApproach(bot, here, first, nearbyBlazes));
          return firstStepCover.get(key);
        };
        const foot = [...protectedCells.values()].filter(candidate => candidate.hasCover &&
          (Number.isFinite(candidate.targetHealth) || candidate.distance < position.distanceTo(blaze.position) - 0.25))
          .sort((a, b) => (a.exposed > 1) - (b.exposed > 1) ||
            a.targetHealth - b.targetHealth || a.exposed - b.exposed || a.distance - b.distance).find(safeFirst)?.first;
        if (foot) {
          const result = await followNetherPath(ctx, parents, foot, false, feet => {
            if (isBurning(ctx) || nearbyBlazes.some(entity => entity.isValid !== false &&
                !blazeBehindCover(bot, entity, feet) && !coveredByShield(feet, entity))) return null;
            const projectile = findIncomingProjectile(ctx);
            if (projectile) {
              lastVolleyAt = Date.now();
              return projectile.position;
            }
            return blaze.position.offset(0, 1.1, 0);
          });
          if (result === 'reached') { recordStep(); moveAttempts = 0; continue; }
        }
        if (!foot) {
          if (!ranged && nearbyBlazes.length >= 2) {
            if (await screenAt(position)) {
              blaze = exposedBlaze(bot) || blaze;
              outcome.target = blaze;
              moveAttempts = 0;
              continue;
            }
            const nearby = points.filter(p => parents.get(p.toString())?.equals(here) &&
              p.offset(.5,0,.5).distanceTo(blaze.position) < position.distanceTo(blaze.position));
            let built = false;
            for (const p of nearby) {
              if (await screenAt(p.offset(.5,0,.5))) { built = true; break; }
            }
            if (built) continue;
          }
          if (!ranged && screenAttempts && await tuckBehindBlazeScreen(ctx, shooters, p =>
              findIncomingProjectile(ctx)?.position || (exposedBlaze(bot,p) || blaze).position.offset(0,1.1,0)) && !findIncomingProjectile(ctx)) {
            recordStep();
            outcome.retreated = true;
            outcome.stopReason = '，已举盾退到新遮挡后';
            evidence.stop = 'crossfire';
            evidence.retreat = 'confirmed';
            break;
          }
          if (!usedDoorway && typeof ctx.placeBlock === 'function') {
            usedDoorway = true;
            doorway = blazeDoorway(bot, blaze);
            if (doorway) { waitUntil = Date.now() + 6500; continue; }
          }
          break;
        }
        await ctx.sleep(450);
      } else {
        await ctx.sleep(300);
      }
    }
    outcome.advanced = !outcome.retreated && Date.now() >= deadline && (routeSteps > 0 ||
      (start.distanceTo(bot.entity.position) >= 2 && bot.entity.position.distanceTo(initialTarget) <= start.distanceTo(initialTarget) - 1.5));
    if (!outcome.advanced && !outcome.retreated && !outcome.killed && !ctx.interrupted && Date.now() >= deadline &&
        bot.health > minHealth && !isBurning(ctx) && currentBlazeGallery(bot) && !ctx.findRangedWeapon()) {
      outcome.heldStation = true;
      evidence.stop = 'gallery_wait';
      outcome.stopReason = '，本轮在刷怪平台侧孔等待，未确认新的烈焰棒';
    }
    if (!meleeRoute.hold && !outcome.advanced && !outcome.retreated && !outcome.heldStation && !ctx.interrupted &&
        blaze.isValid !== false && !outcome.killed) {
      outcome.retreated = true;
      const sheltered = !exposedBlaze(bot);
      const moved = sheltered || await ctx.retreatFrom(blaze);
      evidence.stop = Date.now() >= meleeRoute.deadline ? 'deadline' : 'no_melee_position';
      evidence.retreat = sheltered ? 'already_sheltered' : moved ? 'confirmed' : 'unconfirmed';
      if (!outcome.hits) deferBlazeMelee(bot, blaze);
      outcome.stopReason = moved ? '，已沿干地回到掩体' : '，没有确认到能回掩体的近战站位';
    }
  } finally {
    if (ctx.interrupted || !exposedBlaze(bot)) releaseBlazeGuard(bot);
    ctx.log('持盾交战回执', {blaze: blaze.id, swings: evidence.swings - initialSwings, confirmedHits: outcome.confirmedHits,
      feet: bot.entity.position.floored(), target: blaze.position.floored(),
      stillPresent: blaze.isValid !== false, confirmedDeath: outcome.killed, health: bot.health});
  }
  return outcome;
}

function hasNearbyEnderPearl(bot) {
  return Object.values(bot.entities || {}).some(entity => entity.isValid !== false &&
    entity.position?.distanceTo(bot.entity.position) <= 6 && entity.getDroppedItem?.()?.name === 'ender_pearl');
}

const endermanSearchHistory = new WeakMap();
const endermanFailedPosition = new WeakMap();

async function moveNetherEndermanSearch(ctx, state) {
  const bot = ctx.bot;
  assertCombatSearchSafe(ctx, ENDERMAN_SEARCH_MIN_HEALTH, '猎末影人');
  if (state.steps >= HUNT_SEARCH_MAX_STEPS) return 'exhausted';
  const {here, points, parents} = await reachableNetherGround(ctx, 140, 8);
  const candidates = points.filter(p => here.distanceTo(p) >= 3 && !state.visited.has(p.toString()))
    .map(point => ({point, warped: bot.blockAt(point, false)?.biome?.name === 'warped_forest'}));
  candidates.sort((a, b) => Number(b.warped) - Number(a.warped) ||
    here.distanceTo(b.point) - here.distanceTo(a.point));
  const target = candidates[0]?.point;
  if (!target) return 'exhausted';
  state.steps++;
  state.visited.add(target.toString());
  // 仅沿已连通的干地走一段，再重新观察活的末影人和出口。
  const outcome = await followNetherPath(ctx, parents, target);
  if (outcome === 'reached') {
    const route = [];
    for (let position = target; !position.equals(here); position = parents.get(position.toString())) route.push(position);
    for (const {x, y, z} of route.reverse()) state.returnTrail.push({x, y, z});
  }
  assertCombatSearchSafe(ctx, ENDERMAN_SEARCH_MIN_HEALTH, '猎末影人');
  if (outcome === 'reached') ctx.log('沿下界干地寻找末影人', {position: bot.entity.position, warped: candidates[0].warped});
  return outcome;
}

// 猎末影人：只用近战；只兼容服务器插件明确记录的乘载状态。
async function huntEnderman(args, ctx) {
  throwIfInterrupted(ctx, '猎末影人');
  const searchState = createCombatSearchState(ctx);
  searchState.returnTrail = [];
  searchState.combat = [];
  const before = ctx.countItem('ender_pearl');
  const data = () => ({
    ...(ctx.bot.entity?.position ? {inventory: {ender_pearl: ctx.countItem('ender_pearl')}} : {}),
    pearl_search: {visited: searchState.returnTrail},
    ...combatEvidence([...searchState.combat], {ender_pearl: ctx.countItem('ender_pearl') - before}),
  });
  try {
    const result = await huntForEnderPearls(args, ctx, searchState);
    return {...result, data: data()};
  } catch (error) {
    error.data = {...error.data, ...data()};
    throw error;
  }
}

async function huntForEnderPearls(args, ctx, searchState) {
  const wanted = clamp(args.count, 1, 64, 1);
  const radius = clamp(args.radius, 4, 64, 48);
  const deadline = Date.now() + ENDERMAN_TIMEOUT_MS;

  let pearls = ctx.countItem('ender_pearl');
  if (pearls >= wanted) {
    return { detail: `背包里已经有 ${pearls} 颗末影珍珠，够 ${wanted} 颗`, status: 'succeeded' };
  }
  const weapon = bestMeleeWeapon(ctx.bot);
  if (weapon) await ctx.bot.equip(weapon, 'hand');

  const bot = ctx.bot;
  const netherSearch = ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension) &&
    typeof bot.look === 'function' && typeof bot.setControlState === 'function';
  if (netherSearch) {
    searchState.visited = endermanSearchHistory.get(bot) || new Set();
    endermanSearchHistory.set(bot, searchState.visited);
    while (searchState.visited.size > 96) searchState.visited.delete(searchState.visited.values().next().value);
  }
  let killed = 0;
  let grabbed = 0;
  let engagements = 0;
  let found = 0;
  let note = '';
  const missed = new Set();

  while (pearls < wanted && Date.now() < deadline) {
    assertCombatSearchHealth(ctx, ENDERMAN_SEARCH_MIN_HEALTH, '猎末影人');
    if (hasNearbyEnderPearl(ctx.bot)) {
      await collectItem(ctx, 'ender_pearl');
      throwIfInterrupted(ctx, '收集末影珍珠');
      pearls = ctx.countItem('ender_pearl');
      if (pearls >= wanted) break;
    }
    const excluded = new Set(missed);
    for (const entity of Object.values(bot.entities || {})) {
      const failure = endermanFailedPosition.get(entity);
      if (failure && entity.position?.distanceTo(failure.target) < 5 &&
          bot.entity.position.distanceTo(failure.player) < 5) excluded.add(entity.id);
    }
    const enderman = findEntity(ctx, 'enderman', radius, excluded);
    if (!enderman) {
      const moved = netherSearch ? await moveNetherEndermanSearch(ctx, searchState) : await moveCombatSearchWaypoint(
        ctx,
        searchState,
        radius,
        ENDERMAN_SEARCH_MIN_HEALTH,
        '猎末影人',
      );
      if (moved === 'reached' || moved === 'unreachable') continue;
      note = '有限安全搜索路线耗尽';
      break;
    }
    found += 1;

    const outcome = await engageEnderman(ctx, enderman, deadline);
    rememberCombatRecords(searchState.combat, [{...outcome.combat.record, lost_contact: !outcome.combat.present()}]);
    throwIfInterrupted(ctx, '猎末影人');
    engagements = outcome.killed ? 0 : engagements + 1;
    if (outcome.grabbed) grabbed += 1;
    if (outcome.killed) {
      killed += 1;
      ctx.log('已收到目标末影人的死亡事件');
    } else {
      if (enderman.position?.clone && bot.entity.position.clone) {
        endermanFailedPosition.set(enderman, {target: enderman.position.clone(), player: bot.entity.position.clone()});
      } else missed.add(enderman.id);
    }
    if (outcome.killed || hasNearbyEnderPearl(ctx.bot)) {
      await collectItem(ctx, 'ender_pearl');
      throwIfInterrupted(ctx, '收集末影珍珠');
    }
    pearls = ctx.countItem('ender_pearl');
    if (!outcome.killed && engagements >= MAX_ENGAGEMENTS) {
      note = '，本轮交战未确认击杀';
      break;
    }
  }

  pearls = ctx.countItem('ender_pearl');
  if (pearls >= wanted) {
    return {
      detail: `猎到 ${killed} 只末影人，末影珍珠一共 ${pearls} 颗${grabbed ? '，服务器曾报告末影人乘载状态' : ''}`,
      status: 'succeeded',
    };
  }
  if (found === 0) {
    const reason = note ? `（${note.replace(/^，\s*/, '')}）` : '';
    throw new Error(`有限安全搜索未能确认附近有末影人${reason}`);
  }
  const extra = grabbed ? '，服务器曾报告末影人乘载状态' : '';
  throw new Error(`还差 ${wanted - pearls} 颗末影珍珠，只拿到 ${pearls} 颗${note}${extra}`);
}

function endermanShelter(bot, feet) {
  const roofed = p => dryMiningFooting(bot, p) && bot.blockAt(p.offset(0, 2, 0), false)?.shapes?.some(
    shape => shape.length === 6 && shape.every((edge, i) => edge === (i < 3 ? 0 : 1)));
  return roofed(feet) && [[1, 0], [-1, 0], [0, 1], [0, -1]]
    .some(([dx, dz]) => roofed(feet.offset(dx, 0, dz)));
}

async function findEndermanShelter(ctx, enderman) {
  const bot = ctx.bot;
  if (typeof bot.entity.position.floored !== 'function' || !bot.world?.raycast) return false;
  const here = dryFootCell(bot, bot.entity.position);
  const sheltered = endermanShelter(bot, here);
  const canEngage = feet => feet.distanceTo(enderman.position) <= MELEE_RANGE
    ? endermanTargetVisible(bot, feet, enderman.position.offset(0, 1.25, 0), 3)
    : endermanEyeContact(bot, feet, enderman);
  if (sheltered && canEngage(bot.entity.position)) return true;
  if (!['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)) return sheltered;
  // 低顶深处能遮身，檐口才能看见怪物的眼睛。选择干地上可达的掩体边缘。
  for (let attempt = 0; attempt < 2 && enderman.isValid !== false; attempt++) {
    const {points, parents} = await reachableNetherGround(ctx, 48, 4);
    const destination = points.find(feet => endermanShelter(bot, feet) && canEngage(feet.offset(0.5, 0, 0.5)));
    if (!destination || await followNetherPath(ctx, parents, destination) !== 'reached') break;
    // 干地导航允许距格心 0.28 格到站，从实际眼位再测，必要时走到下一个檐口。
    if (canEngage(bot.entity.position)) break;
  }
  return endermanShelter(bot, dryFootCell(bot, bot.entity.position));
}

function endermanTargetVisible(bot, feet, aim, reach) {
  const eye = feet.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  const ray = aim.minus(eye);
  const distance = ray.norm();
  return distance > 0 && distance <= reach && !bot.world.raycast(eye, ray.scaled(1 / distance), distance);
}

function endermanEyeContact(bot, feet, enderman) {
  return endermanTargetVisible(bot, feet, enderman.position.offset(0, 2.55, 0), 16);
}

// 一次末影人交战。投射物会被末影人瞬移躲开，因此只用近战。
async function engageEnderman(ctx, enderman, deadline) {
  const combat = new CombatSession(ctx, enderman);
  const outcome = { combat, grabbed: false, hits: 0, get killed() { return Boolean(combat.record.death_evidence); } };
  try {
    await fightEnderman(ctx, enderman, Math.min(deadline, Date.now() + 12000), outcome);
  } finally {
    combat.close();
  }
  return outcome;
}

async function fightEnderman(ctx, enderman, deadline, outcome) {
  const bot = ctx.bot;
  const shelter = await findEndermanShelter(ctx, enderman);
  let stuck = 0;

  while (Date.now() < deadline && outcome.combat.current && outcome.combat.present() && !outcome.killed) {
    assertCombatSearchHealth(ctx, ENDERMAN_SEARCH_MIN_HEALTH, '猎末影人');
    await retreatIfGroupOverwhelms(ctx, enderman, '猎末影人');
    if (isGrabbedByEnderman(ctx, enderman)) {
      outcome.grabbed = true;
      ctx.log('服务器报告末影人乘载状态，先尝试脱离');
      await releaseFromEnderman(ctx, enderman, outcome.combat);
      throwIfInterrupted(ctx, '猎末影人');
      continue;
    }
    const distance = bot.entity.position.distanceTo(enderman.position);

    if (shelter && !endermanShelter(bot, dryFootCell(bot, bot.entity.position))) break;
    if (distance > MELEE_RANGE && shelter) {
      if (!endermanEyeContact(bot, bot.entity.position, enderman)) break;
      await outcome.combat.lookAt(enderman.position.offset(0, 2.55, 0));
      if (++stuck >= 20) break;
      await ctx.sleep(350);
      continue;
    }
    if (distance > MELEE_RANGE && !outcome.hits) {
      await ctx.approach(enderman);
      throwIfInterrupted(ctx, '猎末影人');
      assertCombatSearchHealth(ctx, ENDERMAN_SEARCH_MIN_HEALTH, '猎末影人');
      await retreatIfGroupOverwhelms(ctx, enderman, '猎末影人');
    }
    const reach = bot.entity.position.distanceTo(enderman.position);
    if (reach <= MELEE_REACH) {
      const aim = () => meleeAim(bot, enderman, { point: shelter ? enderman.position.offset(0, 1.25, 0) : undefined });
      if (!aim()) break;
      assertCombatSearchHealth(ctx, ENDERMAN_SEARCH_MIN_HEALTH, '猎末影人');
      await retreatIfGroupOverwhelms(ctx, enderman, '猎末影人');
      if (await outcome.combat.melee({ aim, valid: () => Date.now() < deadline && bot.health > ENDERMAN_SEARCH_MIN_HEALTH &&
          (!shelter || endermanShelter(bot, dryFootCell(bot, bot.entity.position))) })) outcome.hits += 1;
      if (outcome.hits >= MAX_ENDERMAN_ATTACKS) break;
      stuck = 0;
      await ctx.sleep(100);
      throwIfInterrupted(ctx, '猎末影人');
      continue;
    }
    stuck += 1;
    if (stuck >= MAX_STUCK_STEPS) break;
    await ctx.sleep(300);
  }
}

// 被抓住时打它，它会松手。
async function releaseFromEnderman(ctx, enderman, combat) {
  for (let attempt = 0; attempt < 6; attempt += 1) {
    throwIfInterrupted(ctx, '打末影人脱身');
    if (enderman.isValid === false) return true;
    if (!isGrabbedByEnderman(ctx, enderman)) return true;
    await retreatIfGroupOverwhelms(ctx, enderman, '打末影人脱身');
    try {
      await combat.melee({ valid: () => isGrabbedByEnderman(ctx, enderman) });
    } catch (error) {
      throwIfInterrupted(ctx, '打末影人脱身');
      ctx.log('打末影人脱身失败', error.message);
    }
    await ctx.sleep(350);
    throwIfInterrupted(ctx, '打末影人脱身');
  }
  if (combat.current && combat.present()) await ctx.retreatFrom?.(enderman);
  return !isGrabbedByEnderman(ctx, enderman);
}

// 逐个打碎末地水晶：先退到安全距离，射完躲开爆炸，再留安全间隔。
async function breakCrystal(args, ctx) {
  throwIfInterrupted(ctx, '清除末地水晶');
  const rawCount = Number(args.count);
  const limit = Number.isFinite(rawCount) && rawCount > 0 ? Math.min(Math.trunc(rawCount), 64) : 0;
  const radius = clamp(args.radius, 8, 128, 64);
  const safeDistance = clamp(args.safe_distance, 4, 32, 9);
  const interval = clamp(args.interval, 1000, 20000, 4000);
  const deadline = Date.now() + CRYSTAL_TIMEOUT_MS;

  const crystals = findCrystals(ctx, radius);
  if (crystals.length === 0) {
    throw new Error('附近没有末地水晶');
  }
  if (!ctx.findRangedWeapon()) {
    throw new Error('没有弓，不能远程破坏末地水晶');
  }

  const list = limit > 0 ? crystals.slice(0, limit) : crystals;
  const dimension = ctx.bot.game?.dimension;
  if (ctx.bot.world?.raycast) {
    const visible = new Set();
    for (const crystal of list) {
      await ctx.sleep(0);
      throwIfInterrupted(ctx, '选择可见水晶');
      if (visibleCrystalAim(ctx.bot, crystal)) visible.add(crystal);
    }
    list.sort((a,b) => Number(visible.has(b)) - Number(visible.has(a)));
  }
  let broken = 0;
  let hurt = 0;
  const notes = [];

  for (const crystal of list) {
    throwIfInterrupted(ctx, '清除末地水晶');
    if (ctx.bot.game?.dimension !== dimension) throw new Error('清除水晶期间已切换维度');
    if (Date.now() > deadline) {
      notes.push('时间不够');
      break;
    }
    if (crystal.isValid === false) continue;
    const startHealth = Number(ctx.bot.health ?? 20);

    // 太近就先退到安全距离，避免被水晶的爆炸直接炸死。
    const danger = blastDanger(crystal.position, ctx.bot.entity.position);
    if (danger.distance < safeDistance) {
      await moveAwayFrom(ctx, crystal.position, safeDistance + 4);
    }
    throwIfInterrupted(ctx, '清除末地水晶');
    let shot = await shootCrystal(ctx, crystal);
    if (!shot && ctx.walkOnce && ctx.bot.world?.raycast && Date.now() < deadline) {
      if (await reachCrystalVantage(ctx, crystal, deadline)) shot = await shootCrystal(ctx, crystal);
    }
    throwIfInterrupted(ctx, '清除末地水晶');
    if (!shot) {
      notes.push('弓射失败');
      continue;
    }
    const gone = await waitCrystalGone(ctx, crystal, 6000);
    throwIfInterrupted(ctx, '清除末地水晶');
    if (ctx.bot.game?.dimension !== dimension) throw new Error('清除水晶期间已切换维度');
    if (gone) {
      broken += 1;
    } else {
      notes.push('射击后仍能观察到水晶');
    }

    const endHealth = Number(ctx.bot.health ?? 20);
    if (endHealth < startHealth) hurt += startHealth - endHealth;

    // 躲开爆炸，再等一段安全间隔再打下一个。
    if (distance3(crystal.position, ctx.bot.entity.position) < safeDistance) {
      await moveAwayFrom(ctx, crystal.position, safeDistance + 4);
    }
    throwIfInterrupted(ctx, '清除末地水晶');
    if (Number(ctx.bot.health ?? 20) <= 8) {
      await recoverHealth(ctx, 12, 20000);
      throwIfInterrupted(ctx, '清除末地水晶');
    }
    await ctx.sleep(interval);
    throwIfInterrupted(ctx, '清除末地水晶');
  }

  throwIfInterrupted(ctx, '清除末地水晶');
  if (broken <= 0) {
    throw new Error(
      `附近 ${radius} 格内有 ${list.length} 个末地水晶，一个都没打碎${notes.length ? `（${notes.join('、')}）` : ''}`
    );
  }
  const left = list.filter(crystal => crystal.isValid !== false).length;
  if (left > 0) {
    const error = new Error(`还差 ${left} 个末地水晶，只打碎了 ${broken} 个${notes.length ? `（${notes.join('、')}）` : ''}`);
    error.data = { crystal_progress: { broken, remaining_visible: left } };
    throw error;
  }
  return {
    detail: `用弓打碎了 ${broken} 个末地水晶${hurt > 0 ? `，被爆炸炸掉 ${hurt} 点血` : '，没被炸到'}`,
    status: 'succeeded',
  };
}

// 根据 Java 版箭矢逐 tick 的空气阻力和下落量，求满弓时能到达静止水晶的低角度。
export function crystalAimPoint(bot, crystal, target = crystal.position.offset(0, entityHeight(crystal) * 0.5, 0), eye = bot.entity.position) {
  const eyeY = eye.y + (bot.entity.eyeHeight ?? 1.62) - 0.1;
  const horizontal = Math.hypot(target.x - eye.x, target.z - eye.z);
  const rangeAt = ticks => (1 - 0.99 ** ticks) / 0.01;
  const dropAt = ticks => 5 * (ticks - rangeAt(ticks));
  const speedAt = ticks => Math.hypot(horizontal, target.y - eyeY + dropAt(ticks)) / rangeAt(ticks);
  for (let tick = 1; tick <= 100; tick++) {
    if (speedAt(tick) > 3) continue;
    let low = tick - 1, high = tick;
    for (let i = 0; i < 8; i++) {
      const mid = (low + high) / 2;
      if (speedAt(mid) > 3) low = mid;
      else high = mid;
    }
    return crystal.position.offset(target.x - crystal.position.x, target.y - crystal.position.y + dropAt(high) + 0.1, target.z - crystal.position.z);
  }
  return null;
}

// 一次运动与水晶碰撞箱的首次交点，用同一段内的距离比较先碰方块还是实体。
function crystalEntry(position, velocity, center) {
  let enter = 0, leave = 1;
  for (const axis of ['x', 'y', 'z']) {
    const min = center[axis] - (axis === 'y' ? 0 : 0.95);
    const max = center[axis] + (axis === 'y' ? 2 : 0.95);
    if (Math.abs(velocity[axis]) < 1e-9) {
      if (position[axis] < min || position[axis] > max) return null;
      continue;
    }
    const a = (min - position[axis]) / velocity[axis], b = (max - position[axis]) / velocity[axis];
    enter = Math.max(enter, Math.min(a, b));
    leave = Math.min(leave, Math.max(a, b));
    if (enter > leave) return null;
  }
  return enter;
}

export function visibleCrystalAim(bot, crystal, feet = bot.entity.position) {
  if (!bot.world?.raycast) return crystalAimPoint(bot, crystal);
  const eye = feet.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  // 水晶碰撞箱宽 2 格，高 2 格。从中心和上缘选一个能先碰到水晶的角度。
  const edgeX = Math.sign(eye.x - crystal.position.x) * 0.85, edgeZ = Math.sign(eye.z - crystal.position.z) * 0.85;
  for (const [dx, dy, dz] of [[0,1,0], [edgeX,0.25,edgeZ], [edgeX,1.8,edgeZ], [0,1.8,0], [0.7,1.7,0], [-0.7,1.7,0], [0,1.7,0.7], [0,1.7,-0.7]]) {
    const target = crystal.position.offset(dx, dy, dz);
    const aim = crystalAimPoint(bot, crystal, target, feet);
    if (!aim) continue;
    let p = eye.offset(0,-0.1,0), velocity = aim.minus(eye).normalize().scaled(3);
    for (let tick = 0; tick < 100; tick++) {
      const length = velocity.norm(), direction = velocity.scaled(1 / length);
      const entry = crystalEntry(p, velocity, crystal.position);
      const range = (entry ?? 1) * length;
      const blocked = bot.world.raycast(p, direction, range, (block, iterator) => {
        const hit = iterator.intersect(block.shapes, block.position);
        if (!hit) return false;
        const along = hit.pos.minus(p).dot(direction);
        return along >= 0 && along <= range;
      });
      if (blocked) break;
      if (entry !== null) return aim;
      p = p.plus(velocity);
      if (velocity.y < 0 && p.y < target.y - 2) break;
      velocity = velocity.scaled(0.99).offset(0,-0.05,0);
    }
  }
  return null;
}

async function reachCrystalVantage(ctx, crystal, deadline) {
  const bot = ctx.bot, origin = bot.entity.position.floored();
  const columns = [];
  const base = crystal.position.floored();
  const caged = [[2,0],[-2,0],[0,2],[0,-2]].some(([dx,dz]) => bot.blockAt(base.offset(dx,0,dz))?.name === 'iron_bars');
  if (caged) {
    for (const gap of [3,4,5,6,8,10,12]) {
      for (const [dx,dz] of [[1,1],[-1,1],[1,-1],[-1,-1]]) columns.push(base.offset(dx * gap, origin.y - base.y, dz * gap));
    }
  }
  for (const radius of [12,24,36]) {
    for (const [dx,dz] of [[-1,0],[0,-1],[0,1],[1,0],[-0.7,-0.7],[-0.7,0.7],[0.7,-0.7],[0.7,0.7]]) {
      columns.push(origin.offset(Math.round(radius * dx), 0, Math.round(radius * dz)));
    }
  }
  columns.sort((a,b) => a.distanceTo(origin) - b.distanceTo(origin));
  for (const column of columns) {
    await ctx.sleep(0);
    throwIfInterrupted(ctx, '寻找能射到水晶的落脚点');
    if (Date.now() >= deadline) return false;
    if (Math.hypot(column.x, column.z) > 70) continue;
    for (let y = 6; y >= -6; y--) {
      const stand = column.offset(0, y, 0);
      if (bot.blockAt(stand.offset(0, -1, 0))?.name !== 'end_stone' || !dryMiningFooting(bot, stand)) continue;
      const feet = stand.offset(0.5, 0, 0.5);
      if (feet.distanceTo(crystal.position) < 15 || !visibleCrystalAim(bot, crystal, feet)) break;
      await ctx.walkOnce(stand.x, stand.y, stand.z, 0, Math.min(8000, Math.max(1, deadline - Date.now())));
      if (visibleCrystalAim(bot, crystal)) return true;
      break;
    }
  }
  return false;
}

async function shootCrystal(ctx, crystal) {
  throwIfInterrupted(ctx, '射击末地水晶');
  const bot = ctx.bot;
  const ranged = ctx.findRangedWeapon();
  if (!ranged) return false;
  try {
    await bot.equip(ranged.bow, 'hand');
    throwIfInterrupted(ctx, '射击末地水晶');
    const aim = ranged.bow.name === 'bow' ? visibleCrystalAim(bot, crystal) : crystal.position.offset(0, entityHeight(crystal) * 0.5, 0);
    if (!aim) return false;
    await bot.lookAt(aim, true);
    throwIfInterrupted(ctx, '射击末地水晶');
    bot.activateItem();
    try {
      await ctx.sleep(ranged.bow.name === 'crossbow' ? 1250 : 1100);
    } finally {
      bot.deactivateItem();
    }
    throwIfInterrupted(ctx, '射击末地水晶');
    return true;
  } catch (error) {
    throwIfInterrupted(ctx, '射击末地水晶');
    ctx.log('射水晶失败', error.message);
    return false;
  }
}

// 等水晶炸掉（实体被销毁）。
async function waitCrystalGone(ctx, crystal, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    throwIfInterrupted(ctx, '等待水晶爆炸');
    if (crystal.isValid === false) return true;
    await ctx.sleep(200);
  }
  throwIfInterrupted(ctx, '等待水晶爆炸');
  return crystal.isValid === false;
}

// 装备盾牌并进入格挡姿态。
async function equipShieldSkill(args, ctx) {
  const keep = args.keep === false ? false : true;
  const shield = await equipShield(ctx);
  if (!shield) {
    throw new Error('背包里没有盾，先做一面盾再格挡');
  }
  const offHand = ctx.bot.inventory.slots[45];
  const inOffHand = Boolean(offHand && offHand.name === 'shield');
  const inHand = Boolean(ctx.bot.heldItem && ctx.bot.heldItem.name === 'shield');
  if (!inOffHand && !inHand) {
    throw new Error('盾没有装上，背包里也找不到多余的盾');
  }
  const raised = await raiseShield(ctx);
  if (keep && !raised) {
    throw new Error('盾已经装上，但举盾动作没有生效');
  }
  if (!keep) await lowerShield(ctx);
  const where = inOffHand ? '副手' : '主手';
  return {
    detail: `已把盾装到${where}并${keep ? '举起格挡' : '装好备用'}${ctx.bot.usingHeldItem ? '（格挡中）' : ''}`,
    status: 'succeeded',
  };
}

export const skills = {
  shear_sheep: {
    description:
      '用剪刀从成年且未剪过的羊身上剪取同色羊毛；逐只验证背包增量，按需靠近并跳过幼羊和已剪过的羊。',
    parameters: [
      { name: 'count', type: 'number', required: false, default: 3, description: '目标颜色羊毛总数，范围 1-16。' },
      { name: 'radius', type: 'number', required: false, default: 48, minimum: 4, maximum: 96, description: '搜索羊的半径，范围 4-96 格。' },
      { name: 'color', type: 'string', required: false, default: 'auto', description: '羊毛颜色；auto 会优先补齐背包已有颜色，否则选择附近数量最多的颜色。' },
    ],
    handler: shearSheep,
  },
  hunt_animal: {
    description:
      '狩猎牛、猪、羊等被动生物拿生肉：追到近战距离挥剑，等它掉落肉再走过去捡；血量太低会撤退，天快黑会先提醒回去。',
    parameters: [
      { name: 'count', type: 'number', required: false, default: 1, description: '需要多少块生肉。' },
      { name: 'min_kills', type: 'number', required: false, default: 0, description: '至少击杀多少只目标动物；大于 0 时按击杀数收手。' },
      { name: 'walk_only', type: 'boolean', required: false, default: false, description: '缺粮时步行就近搜索，禁用疾跑、跑酷和开挖。' },
      { name: 'nearby_only', type: 'boolean', required: false, default: false, description: '只步行接近附近干地上已感知的猎物，附近无目标时立即返回。' },
      { name: 'short_dry_search', type: 'boolean', required: false, default: false, description: '应急就近寻食无猎物时允许沿已验实的干路短移一次。' },
      { name: 'late_food_contact', type: 'boolean', required: false, default: false, description: '日落前只取八格内已有猎物并限时返回。' },
      { name: 'species', type: 'string', required: false, default: null, description: '指定生物，例如 cow、pig、sheep。' },
      { name: 'exclude_species', type: 'array', required: false, default: [], description: '排除的生物名称，避免猎取羊等保留资源。' },
      { name: 'radius', type: 'number', required: false, default: 32, description: '搜索半径。' },
      { name: 'min_health', type: 'number', required: false, default: 8, description: '血量低于这个值就撤退。' },
    ],
    handler: huntAnimal,
  },
  hunt_material: {
    description:
      '有限猎取成年羊、鸡或蜘蛛来收集同色羊毛、羽毛或线；会移动搜索、拾取并核对背包。',
    parameters: [
      { name: 'item', type: 'string', required: true, enum: ['wool', 'feather', 'string'], description: '目标材料：wool（成年未剪毛羊，同色）、feather（鸡）或 string（蜘蛛）。' },
      { name: 'count', type: 'number', required: false, default: 1, description: '需要的材料数量，范围 1-32。' },
      { name: 'radius', type: 'number', required: false, default: 48, description: '目标生物搜索半径，范围 4-64 格。' },
      { name: 'min_health', type: 'number', required: false, default: 10, description: '血量不高于此值时停止猎取。' },
      { name: 'surveyed_positions', type: 'array', required: false, default: [], description: '本任务已实地检查羊毛来源的脚位，优先走向还未观察的连通干地。',
        items: {type: 'object', properties: {x: {type: 'number'}, y: {type: 'number'}, z: {type: 'number'}}, required: ['x', 'y', 'z'], additionalProperties: false} },
    ],
    handler: huntMaterial,
  },
  fight_blaze: {
    description:
      '与烈焰人战斗：保持距离、来袭火球就横移躲开、被烧到就后撤，优先用弓打，没有弓就贴脸砍并用盾挡。',
    parameters: [
      { name: 'count', type: 'number', required: false, default: 1, description: '需要多少根烈焰棒。' },
      { name: 'radius', type: 'number', required: false, default: 32, description: '搜索半径。' },
      { name: 'min_health', type: 'number', required: false, default: 6, description: '血量低于这个值就撤退。' },
    ],
    handler: fightBlaze,
  },
  hunt_enderman: {
    description:
      '猎取末影人拿末影珍珠：使用近战攻击，逐轮评估周围威胁并在压力过高时撤退；投射物会被末影人瞬移躲开，结束后核验背包数量。',
    parameters: [
      { name: 'count', type: 'number', required: false, default: 1, description: '需要多少颗末影珍珠。' },
      { name: 'radius', type: 'number', required: false, default: 48, description: '搜索半径。' },
    ],
    handler: huntEnderman,
  },
  break_crystal: {
    description:
      '用弓逐个打碎末地水晶：先退到安全距离再射，打碎一个就躲开爆炸并留出安全间隔，避免被连环爆炸。',
    parameters: [
      { name: 'count', type: 'number', required: false, default: 0, description: '最多打碎几个，0 表示全部。' },
      { name: 'radius', type: 'number', required: false, default: 64, description: '搜索半径。' },
      { name: 'safe_distance', type: 'number', required: false, default: 9, description: '射击时与水晶保持的安全距离。' },
      { name: 'interval', type: 'number', required: false, default: 4000, description: '两个水晶之间的安全间隔毫秒数。' },
    ],
    handler: breakCrystal,
  },
  equip_shield: {
    description: '把背包里的盾装到副手并举起格挡；背包里没有盾就直接报错。',
    parameters: [
      { name: 'keep', type: 'boolean', required: false, default: true, description: '是否保持举盾姿态。' },
    ],
    handler: equipShieldSkill,
  },
};
