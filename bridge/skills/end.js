// 末地模块：末影之眼定位、激活末地门、末影龙战斗、返回主世界。
// 契约见 docs/plans/SKILL_MODULE_CONTRACT.md；对应路线图 M8.1-M8.5。
//
// 约束：
// - 只用 ctx 提供的能力，不 import 任何运行时依赖；bot 从 ctx.bot 取。
// - 模块之间不互相 import；需要别的技能时走 ctx 的技能入口，缺了就在结果里说明。
// - 射线求交、框架状态、龙是否停在中央都是纯函数，单独导出，方便脱离游戏单测。
// - 结果只写真实读到的背包数量、实体与坐标，不凭空说「龙已死」「门已开」。
//
// 跨模块战斗通过 ctx.runSkill 共享当前动作的取消与进度回执。

// ------------------------------------------------------------------ 常量

import { besideDrop, dryFootCell, dryMiningFooting, followDryGround, miningRouteExclusion, reachableDryGround, withDryGroundMovement } from '../dry_footing.js';
import { waterLike } from '../water_escape.js';
import { dragonHealth, dragonPhase } from '../world_observation.js';
import { CORRIDOR_SEGMENT_STEPS, exploreStrongholdCorridor, seeStrongholdMasonry, validCorridor } from '../stronghold_corridor.js';
import { findObservedBlocks } from '../loaded_block_scan.js';
import { CombatSession } from '../combat_session.js';
import { stopOwnedWrites } from '../action_ownership.js';

const END_DIMENSION = 'minecraft:the_end';
const OVERWORLD_DIMENSION = 'minecraft:overworld';
const EYE_ITEM = 'ender_eye';
const FRAME_BLOCK = 'end_portal_frame';
const PORTAL_BLOCK = 'end_portal';
const CRYSTAL_ENTITY = 'end_crystal';
const DRAGON_ENTITY = 'ender_dragon';

// 末地门固定 12 个框架。
const PORTAL_FRAME_COUNT = 12;

const DEFAULT_FRAME_RADIUS = 32;
const DEFAULT_EYE_THROWS = 3;
const DEFAULT_DRAGON_RADIUS = 64;

// 投掷记录只保留最近 8 次，避免长跑时越攒越多。
const MAX_THROW_RECORDS = 8;
const S6_DESCENT_SEGMENT_LAYERS = 8;
const S6_MAX_DESCENT_LAYERS = 96;
const S6_MIN_DESCENT_HEALTH = 12;
const S6_FRAME_RADIUS = 64;

// ------------------------------------------------------------------ 纯逻辑

export function isEndDimension(dimension) {
  const text = String(dimension || '').trim().toLowerCase();
  return text === END_DIMENSION || text === 'the_end';
}

export function isOverworldDimension(dimension) {
  const text = String(dimension || '').toLowerCase();
  return text === OVERWORLD_DIMENSION || text === 'overworld';
}

export function dimensionLabel(dimension) {
  if (isEndDimension(dimension)) return '末地';
  if (isOverworldDimension(dimension)) return '主世界';
  if (String(dimension || '').toLowerCase().includes('nether')) return '下界';
  return String(dimension || '未知维度');
}

export function normalizeVector(dx, dz) {
  const x = Number(dx);
  const z = Number(dz);
  const length = Math.hypot(x, z);
  if (!Number.isFinite(length) || length < 1e-6) return null;
  return { dx: x / length, dz: z / length };
}

// 两条二维射线求交：A + t*dA 与 B + u*dB，t/u 都必须是正距离。
// 返回 { x, z, distance, angle }；射线近乎平行或交点在身后时返回 null。
export function rayIntersection(a, b) {
  if (!a || !b) return null;
  const da = normalizeVector(a.dx, a.dz);
  const db = normalizeVector(b.dx, b.dz);
  if (!da || !db) return null;
  const ax = Number(a.x);
  const az = Number(a.z);
  const bx = Number(b.x);
  const bz = Number(b.z);
  if (![ax, az, bx, bz].every(Number.isFinite)) return null;

  const denom = da.dx * db.dz - da.dz * db.dx;
  if (Math.abs(denom) < 0.12) return null;

  const rx = bx - ax;
  const rz = bz - az;
  const t = (rx * db.dz - rz * db.dx) / denom;
  const u = (rx * da.dz - rz * da.dx) / denom;
  if (!Number.isFinite(t) || !Number.isFinite(u)) return null;
  if (t <= 0 || u < -0.5) return null;

  const dot = da.dx * db.dx + da.dz * db.dz;
  const angle = Math.acos(Math.max(-1, Math.min(1, dot)));
  return {
    x: ax + da.dx * t,
    z: az + da.dz * t,
    distance: (t + Math.max(0, u)) / 2,
    angle,
  };
}

// 从多次投掷里挑最接近垂直的一对射线，降低方向误差对交点的影响。
export function estimateStronghold(throws) {
  const list = (Array.isArray(throws) ? throws : [])
    .filter((item) => item && normalizeVector(item.dx, item.dz))
    .slice(-MAX_THROW_RECORDS);
  let best = null;
  for (let i = 0; i < list.length; i += 1) {
    for (let j = i + 1; j < list.length; j += 1) {
      const hit = rayIntersection(list[i], list[j]);
      if (!hit) continue;
      if (!best || Math.abs(hit.angle - Math.PI / 2) < Math.abs(best.angle - Math.PI / 2)) best = hit;
    }
  }
  if (!best) return null;
  return {
    x: Math.round(best.x),
    z: Math.round(best.z),
    distance: Math.round(best.distance),
    angle_deg: Math.round((best.angle * 180) / Math.PI),
    throws: list.length,
  };
}

// prismarine-block 的 eye 属性可能是布尔、字符串或 0/1。
export function frameHasEye(block) {
  if (!block) return false;
  let properties = null;
  try {
    properties = typeof block.getProperties === 'function' ? block.getProperties() : block._properties;
  } catch {
    properties = null;
  }
  if (!properties) return false;
  const value =
    typeof properties.get === 'function' ? properties.get('eye') : properties.eye;
  return value === true || value === 'true' || value === 1 || value === '1';
}

// 末影龙停在中央祭坛附近时才会落下，允许一点垂直误差。
export function isDragonPerched(entity, bot) {
  if (!entity || !entity.position || !bot || !bot.entity || !bot.entity.position) return false;
  const phase = dragonPhase(bot, entity);
  if (Number.isInteger(phase)) return phase >= 5 && phase <= 7;
  const dragon = entity.position;
  const me = bot.entity.position;
  return (
    Math.hypot(dragon.x, dragon.z) <= 18 &&
    Math.abs(dragon.y - me.y) <= 12 &&
    Number(dragon.y) < 90
  );
}

// ------------------------------------------------------------------ 小工具

function botOf(ctx) {
  const bot = ctx && ctx.bot;
  if (!bot || !bot.entity || !bot.entity.position) {
    throw new Error('还没有进入世界，无法在末地行动');
  }
  return bot;
}

function currentDimension(ctx) {
  const bot = ctx && ctx.bot;
  const game = bot && bot.game;
  return String((game && game.dimension) || '').toLowerCase();
}

function isExpectedDimension(ctx, expected) {
  const actual = currentDimension(ctx);
  if (expected === END_DIMENSION) return isEndDimension(actual);
  if (expected === OVERWORLD_DIMENSION) {
    return actual === OVERWORLD_DIMENSION || actual === 'overworld';
  }
  return actual === expected;
}

function sleepMs(ctx, ms) {
  if (typeof ctx.sleep === 'function') return ctx.sleep(ms);
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function log(ctx, ...args) {
  if (typeof ctx.log === 'function') ctx.log(...args);
}

function throwIfInterrupted(ctx, action) {
  if (ctx && ctx.interrupted) throw new Error(`${action}被新的指令打断`);
}

function clampNumber(value, fallback, min, max) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.min(max, Math.max(min, number));
}

function copyPosition(position) {
  return {
    x: Number(position.x),
    y: Number(position.y),
    z: Number(position.z),
  };
}

function entityName(entity) {
  return String((entity && entity.name) || '').toLowerCase();
}

function findEntities(ctx, name, radius) {
  const bot = botOf(ctx);
  const origin = bot.entity.position;
  const found = [];
  for (const entity of Object.values(bot.entities || {})) {
    if (!entity || entity === bot.entity || entity.isValid === false) continue;
    if (entityName(entity) !== name) continue;
    if (!entity.position) continue;
    const distance = origin.distanceTo(entity.position);
    if (distance > radius) continue;
    found.push({ entity, distance });
  }
  found.sort((a, b) => a.distance - b.distance);
  return found.map((item) => item.entity);
}

function findEntity(ctx, name, radius) {
  return findEntities(ctx, name, radius)[0] || null;
}

export function dragonProjectileThreatens(projectile, feet) {
  const displacement = feet.offset(0, 0.8, 0).minus(projectile.position);
  const speed = projectile.velocity?.norm() || 0;
  if (displacement.norm() < 6 || speed < 0.03) return true;
  const ticks = displacement.dot(projectile.velocity) / (speed * speed);
  return ticks > 0 && ticks < 24 && displacement.minus(projectile.velocity.scaled(ticks)).norm() < 5;
}

export function dragonCloudThreatens(cloud, feet, bot, buffer = 1.2) {
  const height = cloud.position.y - feet.y;
  if (height < -1 || height > 2.4) return false;
  const index = bot.registry?.entitiesByName?.area_effect_cloud?.metadataKeys?.indexOf('radius');
  const radius = cloud.metadata?.[index];
  const extent = Number.isFinite(radius) && radius > 0 ? radius : 5;
  return Math.hypot(feet.x - cloud.position.x, feet.z - cloud.position.z) < extent + buffer;
}

export function dragonThreat(ctx) {
  const bot = botOf(ctx), feet = bot.entity.position;
  const cloud = findEntities(ctx, 'area_effect_cloud', 11).find(entity => dragonCloudThreatens(entity, feet, bot));
  if (cloud) return cloud;
  return findEntities(ctx, 'dragon_fireball', 14).find(projectile => dragonProjectileThreatens(projectile, feet));
}

function eyeEntities(ctx) {
  const bot = botOf(ctx);
  return Object.values(bot.entities || {}).filter(
    (entity) => entity && entity !== bot.entity && entityName(entity) === 'eye_of_ender',
  );
}

function findBlockPositions(ctx, name, radius, count = PORTAL_FRAME_COUNT * 2) {
  const bot = botOf(ctx);
  const origin = bot.entity.position;
  const visibleInOverworld = (position) => {
    if (!isOverworldDimension(currentDimension(ctx))) return true;
    const block = bot.blockAt(position);
    return block?.name === name && bot.canSeeBlock?.(block);
  };
  if (typeof bot.findBlocks === 'function') {
    try {
      const positions = bot.findBlocks({
        point: origin,
        matching: (block) => Boolean(block && block.name === name),
        maxDistance: radius,
        count,
      });
      return (positions || []).filter(p => p && visibleInOverworld(p));
    } catch (error) {
      log(ctx, '找方块失败', name, error.message);
    }
  }
  if (typeof bot.findBlock === 'function') {
    try {
      const block = bot.findBlock({
        point: origin,
        matching: (candidate) => Boolean(candidate && candidate.name === name),
        maxDistance: radius,
      });
      if (block && visibleInOverworld(block.position)) return [block.position];
    } catch (error) {
      log(ctx, '找方块失败', name, error.message);
    }
  }
  return [];
}

function findFramesNearby(ctx, radius) {
  return findBlockPositions(ctx, FRAME_BLOCK, radius, 32)
    .map((position) => botOf(ctx).blockAt(position))
    .filter((block) => block && block.name === FRAME_BLOCK);
}

function recheckSeenRing(ctx, visible, seen) {
  if (ctx.goalId !== 'stage:s6' || !truePortalRing(seen) ||
      !visible.some(block => seen.some(p => ['x','y','z'].every(axis => p[axis] === block.position[axis])))) return visible;
  const bot = botOf(ctx), origin = bot.entity.position.floored();
  const frames = seen.map(p => bot.blockAt(origin.offset(p.x-origin.x,p.y-origin.y,p.z-origin.z),false));
  return frames.every(block => block?.name === FRAME_BLOCK) ? frames : visible;
}

function countItemIfKnown(ctx, name) {
  if (typeof ctx.countItem === 'function') {
    try {
      const count = Number(ctx.countItem(name));
      return Number.isFinite(count) && count >= 0 ? Math.floor(count) : null;
    } catch {
      return null;
    }
  }
  const inventory = botOf(ctx).inventory;
  if (!inventory || typeof inventory.items !== 'function') return null;
  const matches = inventory.items().filter((item) => item && item.name === name);
  if (matches.some((item) => !Number.isFinite(Number(item.count)) || Number(item.count) < 0)) return null;
  return matches.reduce((total, item) => total + Number(item.count), 0);
}

function finitePosition(position) {
  return Boolean(position) && ['x', 'y', 'z'].every((axis) => Number.isFinite(Number(position[axis])));
}

function scanFramesFresh(ctx, radius = S6_FRAME_RADIUS) {
  const dimensionBefore = currentDimension(ctx);
  if (!isOverworldDimension(dimensionBefore)) {
    return { fresh: false, stable: false, dimension: dimensionBefore, radius, frames: [] };
  }
  const bot = botOf(ctx);
  if (typeof bot.blockAt !== 'function' || (typeof bot.findBlocks !== 'function' && typeof bot.findBlock !== 'function')) {
    return { fresh: false, stable: true, dimension: dimensionBefore, radius, frames: [] };
  }
  let positions = [];
  try {
    if (bot.registry?.blocksByName?.[FRAME_BLOCK] && bot.world?.getColumn) {
      positions = findObservedBlocks(bot,[bot.registry.blocksByName[FRAME_BLOCK]],radius,32);
    } else if (typeof bot.findBlocks === 'function') {
      positions = bot.findBlocks({
        point: bot.entity.position,
        matching: (block) => Boolean(block && block.name === FRAME_BLOCK),
        maxDistance: radius,
        count: 32,
      }) || [];
    } else {
      const frame = bot.findBlock({
        point: bot.entity.position,
        matching: (block) => Boolean(block && block.name === FRAME_BLOCK),
        maxDistance: radius,
      });
      positions = frame ? [frame.position] : [];
    }
  } catch (error) {
    log(ctx, 'fresh frame scan 失败', error.message);
    const dimensionAfter = currentDimension(ctx);
    return {
      fresh: false,
      stable: dimensionBefore === dimensionAfter && isOverworldDimension(dimensionAfter),
      dimension: dimensionAfter,
      radius,
      frames: [],
    };
  }
  let fresh = true;
  const frames = [];
  for (const position of positions) {
    if (!finitePosition(position)) {
      fresh = false;
      continue;
    }
    const block = bot.blockAt(position);
    if (!block) {
      fresh = false;
      continue;
    }
    if (block.name !== FRAME_BLOCK || !bot.canSeeBlock?.(block)) continue;
    const actualPosition = block.position || position;
    if (!finitePosition(actualPosition)) {
      fresh = false;
      continue;
    }
    frames.push(copyPosition(actualPosition));
  }
  const dimensionAfter = currentDimension(ctx);
  return {
    fresh,
    line_of_sight: true,
    stable: dimensionBefore === dimensionAfter && isOverworldDimension(dimensionAfter),
    dimension: dimensionAfter,
    radius,
    frames,
  };
}

function truePortalRing(positions) {
  if (!Array.isArray(positions) || positions.length !== PORTAL_FRAME_COUNT ||
      !positions.every(p => p && ['x','y','z'].every(axis => Number.isSafeInteger(p[axis])))) return false;
  const x = Math.min(...positions.map(p => p.x)), z = Math.min(...positions.map(p => p.z));
  const cells = new Set(positions.map(p => [p.x,p.y,p.z].join(',')));
  const y = positions[0].y;
  for (let i = 1; i <= 3; i++) {
    if (!cells.has([x+i,y,z].join(',')) || !cells.has([x+i,y,z+4].join(',')) ||
        !cells.has([x,y,z+i].join(',')) || !cells.has([x+4,y,z+i].join(','))) return false;
  }
  return true;
}

function recordPortalViews(sightings, scan, stand) {
  if (!scan.fresh || !scan.stable || !scan.line_of_sight) return scan;
  for (const frame of scan.frames) {
    if (sightings.length >= PORTAL_FRAME_COUNT || sightings.some(view =>
      ['x','y','z'].every(axis => view.frame[axis] === frame[axis]))) continue;
    sightings.push({frame,stand});
  }
  const ring = sightings.map(({frame}) => frame);
  return {...scan, frames:truePortalRing(ring) ? ring : [], source:'corridor_views'};
}

function eyeAccounting(ctx, throwsCompleted, inventoryBefore) {
  const inventoryAfter = countItemIfKnown(ctx, EYE_ITEM);
  return {
    throws_completed: throwsCompleted,
    inventory_before: inventoryBefore,
    inventory_after: inventoryAfter,
    inventory_net_change:
      inventoryBefore !== null && inventoryAfter !== null
        ? inventoryAfter - inventoryBefore
        : null,
  };
}

function makeStrongholdSearch(ctx, {
  phase,
  estimate,
  throwsCompleted,
  inventoryBefore,
  evidence,
  layersCompleted = 0,
  scan,
  stopReason = '',
  searchId = null,
}) {
  const search = {
    schema_version: 1,
    search_id: searchId,
    phase,
    evidence,
    estimate: estimate ? { ...estimate } : null,
    eye_accounting: eyeAccounting(ctx, throwsCompleted, inventoryBefore),
    position: copyPosition(botOf(ctx).entity.position),
    descent: {
      layers_completed: layersCompleted,
      max_layers: S6_MAX_DESCENT_LAYERS,
      segment_layers: S6_DESCENT_SEGMENT_LAYERS,
    },
    scan,
  };
  if (stopReason) search.stop_reason = String(stopReason).slice(0, 240);
  return search;
}

function searchReceipt(status, detail, search) {
  return { status, detail, data: { stronghold_search: search } };
}

function safeSearchContext(raw) {
  if (!raw || typeof raw !== 'object' || raw.schema_version !== 1) return null;
  if (typeof raw.search_id !== 'string' || !raw.search_id.trim()) return null;
  if (!['descend', 'blocked', 'frames_found'].includes(raw.phase)) return null;
  if (!finitePosition(raw.position)) return null;
  const evidence = raw.evidence;
  if (!evidence || typeof evidence !== 'object' || evidence.kind !== 'eye_overhead') return null;
  if (!finitePosition(evidence.throw_origin) || !finitePosition(evidence.eye_position)) return null;
  if (Number(evidence.eye_position.y) > Number(evidence.throw_origin.y) + 0.25) return null;
  const horizontalDistance = Number(evidence.horizontal_distance);
  if (!Number.isFinite(horizontalDistance) || horizontalDistance < 0 || horizontalDistance >= 20) return null;
  const accounting = raw.eye_accounting;
  const throws = Number(accounting && accounting.throws_completed);
  const layers = Number(raw.descent && raw.descent.layers_completed);
  if (!Number.isInteger(throws) || throws < 1) return null;
  if (!Number.isInteger(layers) || layers < 0 || layers > S6_MAX_DESCENT_LAYERS) return null;
  if (raw.estimate !== null && raw.estimate !== undefined) {
    if (!Number.isFinite(Number(raw.estimate.x)) || !Number.isFinite(Number(raw.estimate.z))) return null;
  }
  return raw;
}

function blockedSearchReceipt(search, reason, allowExplicitResume = false) {
  const layers = Number(search && search.descent && search.descent.layers_completed);
  const maximum = Number(search && search.descent && search.descent.max_layers);
  const resumeAllowed = Boolean(
    allowExplicitResume &&
    search &&
    search.phase === 'descend' &&
    search.evidence &&
    search.evidence.kind === 'eye_overhead' &&
    finitePosition(search.position) &&
    Number.isInteger(layers) &&
    Number.isInteger(maximum) &&
    layers >= 0 &&
    (layers < maximum || validCorridor(search.corridor)) &&
    maximum <= S6_MAX_DESCENT_LAYERS
  );
  return searchReceipt('partial', `要塞下探已停止：${reason}`, {
    ...search,
    phase: 'blocked',
    resume_allowed: resumeAllowed,
    stop_reason: String(reason).slice(0, 240),
  });
}

function freshFrameSearch(search, scan, ctx) {
  return {
    ...search,
    phase: scan.fresh && scan.stable && scan.frames.length > 0 ? 'frames_found' : search.phase,
    position: copyPosition(botOf(ctx).entity.position),
    scan,
  };
}

function shaftCells(bot, feet) {
  return [[0, -1, 0], [0, -2, 0], [1, -1, 0], [-1, -1, 0], [0, -1, 1], [0, -1, -1]]
    .map(([x, y, z]) => bot.blockAt(feet.offset(x, y, z), false));
}

async function bypassWetStrongholdShaft(ctx, search, before) {
  const bot = botOf(ctx);
  if (!bot.pathfinder?.movements || !bot.entity.onGround || !isOverworldDimension(currentDimension(ctx))
      || Number(bot.health) <= S6_MIN_DESCENT_HEALTH || ctx.findHostile(12)) return null;
  const here = dryFootCell(bot, bot.entity.position);
  const previous = search.descent.shaft_detours || [];
  if (!Array.isArray(previous) || previous.length >= 6 || previous.some(p => !finitePosition(p))
      || !['x', 'y', 'z'].every(axis => here[axis] === Math.floor(before[axis]))
      || !dryMiningFooting(bot, here) || !shaftCells(bot, here).some(waterLike)) return null;

  const {points, parents} = await reachableDryGround(ctx, 160, 8);
  const anchor = search.evidence.throw_origin;
  const target = points.filter(p => {
    if (p.y !== here.y || p.distanceTo(here) < 3 || Math.hypot(p.x - anchor.x, p.z - anchor.z) > 20
        || previous.some(old => Math.hypot(p.x - old.x, p.z - old.z) < 3)) return false;
    const cells = shaftCells(bot, p);
    return cells.every(block => block && !waterLike(block) && block.name !== 'lava')
      && cells[0].boundingBox === 'block' && cells[1].boundingBox === 'block'
      && !miningRouteExclusion(bot, {position: p.offset(0, -1, 0)});
  }).sort((a, b) => a.distanceTo(here) - b.distanceTo(here))[0];
  if (!target) return null;
  const outcome = await withDryGroundMovement(bot, () => followDryGround(ctx, parents, target,
    () => throwIfInterrupted(ctx, '避开要塞竖井水层')), true);
  if (outcome !== 'reached' || !bot.entity.onGround || !isOverworldDimension(currentDimension(ctx))
      || !dryFootCell(bot, bot.entity.position).equals(target) || !dryMiningFooting(bot, target)) return null;
  const scan = scanFramesFresh(ctx, S6_FRAME_RADIUS);
  const updated = {...freshFrameSearch(search, scan, ctx),
    descent: {...search.descent, shaft_detours: [...previous, copyPosition(here)]}};
  if (!scan.fresh || !scan.stable) return blockedSearchReceipt(updated, '避开水层后未取得稳定的主世界门框扫描', true);
  if (scan.frames.length) {
    return searchReceipt('succeeded', `避开水层后发现 ${scan.frames.length} 个可见门框`, {...updated, phase: 'frames_found'});
  }
  return searchReceipt('partial', '沿连通干地避开竖井水层，下一回合从实到位置继续下探', updated);
}

async function continueStrongholdSearch(raw, ctx) {
  let search = safeSearchContext(raw);
  if (!search) {
    return searchReceipt('partial', '保存的要塞搜索上下文无效；不会重新投掷末影之眼', {
      schema_version: 1,
      search_id: raw && typeof raw.search_id === 'string' ? raw.search_id : null,
      phase: 'blocked',
      evidence: raw && raw.evidence ? raw.evidence : null,
      estimate: raw && raw.estimate ? raw.estimate : null,
      eye_accounting: raw && raw.eye_accounting ? raw.eye_accounting : null,
      position: copyPosition(botOf(ctx).entity.position),
      descent: { layers_completed: 0, max_layers: S6_MAX_DESCENT_LAYERS, segment_layers: S6_DESCENT_SEGMENT_LAYERS },
      scan: null,
      stop_reason: 'invalid_search_context',
    });
  }
  if (search.phase === 'blocked' && search.resume_allowed === true) {
    search = { ...search, phase: 'descend', resume_allowed: false };
  }
  if (search.phase !== 'descend') {
    return blockedSearchReceipt(search, search.stop_reason || `当前阶段 ${search.phase} 不允许继续下探`);
  }
  if (!isOverworldDimension(currentDimension(ctx))) {
    return blockedSearchReceipt(search, '角色当前不在主世界');
  }
  if (!search.scan || !isOverworldDimension(search.scan.dimension)) {
    return blockedSearchReceipt(search, '保存的搜索维度未确认主世界；不会跨维度复用 eye-overhead 证据');
  }

  const bot = botOf(ctx);
  if (search.corridor) {
    if (!validCorridor(search.corridor)) return blockedSearchReceipt(search, 'invalid_corridor_checkpoint');
    // 每次派发只附上这次真实到达的落脚点，避免把上一次实际走过的步数重复入账。
    search = {...search, corridor_trail: [search.corridor.path.at(-1)]};
  }
  const savedPosition = search.position;
  const currentPosition = copyPosition(bot.entity.position);
  if (
    Math.floor(savedPosition.x) !== Math.floor(currentPosition.x) ||
    Math.floor(savedPosition.y) !== Math.floor(currentPosition.y) ||
    Math.floor(savedPosition.z) !== Math.floor(currentPosition.z)
  ) {
    return blockedSearchReceipt({ ...search, position: currentPosition }, '角色位置已变化；不会在未核对的地点继续下探');
  }
  const health = Number(bot.health);
  if (!Number.isFinite(health) || health <= S6_MIN_DESCENT_HEALTH) {
    return blockedSearchReceipt(search, `生命值不足或未确认（需高于 ${S6_MIN_DESCENT_HEALTH}）`, true);
  }
  if (typeof ctx.findHostile !== 'function') {
    return blockedSearchReceipt(search, '缺少附近敌对生物检查能力', true);
  }
  const hostile = ctx.findHostile(12);
  if (hostile) {
    return blockedSearchReceipt(search, `附近有敌对生物 ${String(hostile.name || '未知')}，停止下探`, true);
  }
  if (typeof ctx.runSkill !== 'function') {
    return blockedSearchReceipt(search, '缺少 safe_descend 技能入口', true);
  }

  let scan = scanFramesFresh(ctx, S6_FRAME_RADIUS);
  if (!scan.fresh || !scan.stable) {
    return blockedSearchReceipt({ ...search, scan, position: currentPosition }, 'fresh frame scan 未取得可重查的门框区块与稳定主世界维度', true);
  }
  if (scan.frames.length > 0 && !search.corridor && !seeStrongholdMasonry(bot)) {
    return searchReceipt('succeeded', `fresh scan 在 ${scan.radius} 格内观察到 ${scan.frames.length} 个末地门框架`, {
      ...freshFrameSearch(search, scan, ctx),
      phase: 'frames_found',
    });
  }

  const descent = search.descent || {};
  const layersBefore = Number(descent.layers_completed);
  const maximum = Math.min(S6_MAX_DESCENT_LAYERS, Number(descent.max_layers));

  let layersCompleted = layersBefore;
  const portalViews = Array.isArray(search.portal_sightings) && search.portal_sightings.length <= PORTAL_FRAME_COUNT
    ? search.portal_sightings.filter(view => finitePosition(view?.frame) && finitePosition(view?.stand)) : [];
  const segmentLimit = Math.min(S6_DESCENT_SEGMENT_LAYERS, Number(descent.segment_layers), maximum - layersBefore);
  for (let index = 0; index <= segmentLimit; index += 1) {
    throwIfInterrupted(ctx, '继续搜索要塞');
    if (!isOverworldDimension(currentDimension(ctx))) {
      return blockedSearchReceipt({ ...search, descent: { ...descent, layers_completed: layersCompleted } }, '下探过程中维度发生变化');
    }
    const currentHealth = Number(bot.health);
    if (!Number.isFinite(currentHealth) || currentHealth <= S6_MIN_DESCENT_HEALTH) {
      return blockedSearchReceipt({ ...search, descent: { ...descent, layers_completed: layersCompleted } }, `生命值降到安全阈值 ${S6_MIN_DESCENT_HEALTH} 或未确认`, true);
    }
    const nearbyHostile = ctx.findHostile(12);
    if (nearbyHostile) {
      return blockedSearchReceipt({ ...search, descent: { ...descent, layers_completed: layersCompleted } }, `出现敌对生物 ${String(nearbyHostile.name || '未知')}，停止下探`, true);
    }
    let lastFooting = null;
    const trail = [];
    const interior = await exploreStrongholdCorridor(ctx, search.corridor, corridor => {
      trail.push({...corridor.path.at(-1)});
      lastFooting = {
        ...search, corridor: {...corridor, path: [...corridor.path], visited: [...corridor.visited],
          parents: [...corridor.parents], deferred: [...corridor.deferred]},
        corridor_trail: [...trail], position: copyPosition(bot.entity.position),
        portal_sightings: [...portalViews],
        descent: {...descent, layers_completed: layersCompleted},
      };
      ctx.reportProgress?.('corridor_observed', '已确认要塞内的实际落脚点', (trail.length - 1) / CORRIDOR_SEGMENT_STEPS,
        {stronghold_search: lastFooting});
    }, corridor => recordPortalViews(portalViews, scanFramesFresh(ctx,12), corridor.path.at(-1)));
    if (interior) {
      const result = lastFooting || search;
      if (interior.stop) {
        return blockedSearchReceipt(result, interior.stop, !['invalid_corridor_checkpoint', 'corridor_step_limit', 'corridor_exhausted'].includes(interior.stop));
      }
      const fresh = interior.scan || recordPortalViews(portalViews, scanFramesFresh(ctx,12), interior.state.path.at(-1));
      const updated = freshFrameSearch(result, fresh, ctx);
      if (!fresh.fresh || !fresh.stable) return blockedSearchReceipt(updated, '要塞走廊现场门框观察未确认', true);
      if (fresh.frames.length) return searchReceipt('succeeded', `沿已观察要塞通路亲眼发现 ${fresh.frames.length} 个末地门框`, updated);
      return searchReceipt('partial', `本段已走到要塞内新落脚点，累计确认 ${interior.state.steps} 步`, updated);
    }
    if (layersCompleted >= maximum) return blockedSearchReceipt(search, `已达到 ${maximum} 层下探预算`);
    if (index === segmentLimit) break;
    const before = copyPosition(bot.entity.position);
    const beforeY = Math.floor(before.y);
    if (beforeY <= -64) {
      return blockedSearchReceipt({ ...search, descent: { ...descent, layers_completed: layersCompleted } }, '已到世界底部 Y=-64');
    }
    try {
      await ctx.runSkill('safe_descend', {
        targetY: Math.max(-64, beforeY - 1),
        maxLayers: 1,
        fill: false,
        detour: false,
      });
      throwIfInterrupted(ctx, '继续搜索要塞');
    } catch (error) {
      throwIfInterrupted(ctx, '继续搜索要塞');
      const detail = String((error && error.message) || error);
      if (/竖井连通水层|脚下.*格是水/.test(detail)) {
        const bypass = await bypassWetStrongholdShaft(ctx, {...search, descent: {...descent, layers_completed: layersCompleted}}, before);
        if (bypass) return bypass;
      }
      return blockedSearchReceipt({
        ...search,
        position: copyPosition(bot.entity.position),
        scan: {
          fresh: false,
          stable: false,
          dimension: currentDimension(ctx),
          radius: S6_FRAME_RADIUS,
          frames: [],
        },
        descent: { ...descent, layers_completed: layersCompleted },
      }, `safe_descend 停止：${detail}`);
    }
    const after = copyPosition(bot.entity.position);
    const afterY = Math.floor(after.y);
    const layers = beforeY - afterY;
    const masonryLanding = layers === 2 && after.y >= before.y - 2 && seeStrongholdMasonry(bot);
    if (
      (layers !== 1 && !masonryLanding) || layersCompleted + layers > maximum ||
      Math.floor(after.x) !== Math.floor(before.x) ||
      Math.floor(after.z) !== Math.floor(before.z)
    ) {
      return blockedSearchReceipt({
        ...search,
        position: after,
        scan: {
          fresh: false,
          stable: false,
          dimension: currentDimension(ctx),
          radius: S6_FRAME_RADIUS,
          frames: [],
        },
        descent: { ...descent, layers_completed: layersCompleted },
      }, '下降后未确认只向下移动一层且水平位置未变');
    }
    layersCompleted += layers;
    scan = scanFramesFresh(ctx, S6_FRAME_RADIUS);
    const updated = {
      ...search,
      position: after,
      descent: { ...descent, layers_completed: layersCompleted },
      scan,
    };
    if (!scan.fresh || !scan.stable) {
      return blockedSearchReceipt(updated, 'fresh frame scan 未取得可重查的门框区块与稳定主世界维度', true);
    }
    if (scan.frames.length > 0 && !seeStrongholdMasonry(bot)) {
      return searchReceipt('succeeded', `下探 ${layersCompleted} 层后在 ${scan.radius} 格内观察到 ${scan.frames.length} 个末地门框架`, {
        ...updated,
        phase: 'frames_found',
      });
    }
    search = updated;
  }

  return searchReceipt('partial', `已安全下探 ${layersCompleted} 层，fresh scan 尚未观察到末地门框架`, {
    ...search,
    phase: 'descend',
    position: copyPosition(bot.entity.position),
    descent: { ...descent, layers_completed: layersCompleted },
    scan,
  });
}

function findItem(ctx, name) {
  const bot = botOf(ctx);
  if (!bot.inventory || typeof bot.inventory.items !== 'function') return null;
  return bot.inventory.items().find((item) => item && item.name === name) || null;
}

function labelOf(ctx, name) {
  if (typeof ctx.itemLabel === 'function') {
    const label = ctx.itemLabel(name);
    if (label && label !== name) return label;
  }
  return String(name);
}

function distanceToBot(ctx, entity) {
  const bot = botOf(ctx);
  if (!entity || !entity.position) return Infinity;
  return bot.entity.position.distanceTo(entity.position);
}

function entityGone(ctx, entity) {
  if (!entity || entity.isValid === false) return true;
  const bot = botOf(ctx);
  return !bot.entities || !bot.entities[entity.id];
}

async function waitEntityGone(ctx, entity, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    throwIfInterrupted(ctx, '等待实体状态');
    if (entityGone(ctx, entity)) return true;
    await sleepMs(ctx, 200);
  }
  return entityGone(ctx, entity);
}

async function activateOnce(ctx) {
  throwIfInterrupted(ctx, '使用末影之眼');
  const bot = botOf(ctx);
  await bot.activateItem();
  try {
    await sleepMs(ctx, 120);
  } finally {
    if (typeof bot.deactivateItem === 'function') await bot.deactivateItem();
  }
  throwIfInterrupted(ctx, '使用末影之眼');
}

// 跟踪刚投出的末影之眼，保留最后坐标与实体是否已经消失。
async function trackEye(ctx, knownIds, durationMs) {
  const deadline = Date.now() + durationMs;
  let eye = null;
  let last = null;
  while (Date.now() < deadline) {
    throwIfInterrupted(ctx, '跟踪末影之眼');
    await sleepMs(ctx, 100);
    const candidates = eyeEntities(ctx).filter((entity) => entity && !knownIds.has(entity.id));
    if (candidates.length > 0) eye = candidates[0];
    if (eye && eye.position) last = copyPosition(eye.position);
    if (eye && entityGone(ctx, eye)) break;
  }
  return last ? { position: last, settled: Boolean(eye && entityGone(ctx, eye)) } : null;
}

async function moveToward(ctx, x, z, radius = 3) {
  throwIfInterrupted(ctx, '靠近要塞');
  const bot = botOf(ctx);
  const y = Math.floor(bot.entity.position.y);
  try {
    if (typeof ctx.walkOnce === 'function') {
      const outcome = await ctx.walkOnce(Math.floor(x), y, Math.floor(z), radius, 45000, true);
      throwIfInterrupted(ctx, '靠近要塞');
      return outcome === 'reached' && Math.hypot(bot.entity.position.x - x, bot.entity.position.z - z) <= radius + 1;
    }
    const result = await ctx.travelTo(Math.floor(x), y, Math.floor(z), radius);
    const position = bot.entity.position;
    if (![position.x, position.z].every(Number.isFinite)) return false;
    if (Math.hypot(position.x - x, position.z - z) > radius + 1) return false;
    if (result && Number.isFinite(result.distance) && result.distance > radius + 2) {
      return false;
    }
    return true;
  } catch (error) {
    throwIfInterrupted(ctx, '靠近要塞');
    log(ctx, '朝目标移动失败', error.message);
    return false;
  }
}

// ------------------------------------------------------------------ 技能：投掷末影之眼

async function throwEye(args, ctx) {
  throwIfInterrupted(ctx, '寻找要塞');
  const bearing = args?.resume_search?.phase === 'bearing' ? args.resume_search : null;
  if (!bearing && args && args.resume_search !== undefined) {
    return continueStrongholdSearch(args.resume_search, ctx);
  }
  const bot = botOf(ctx);
  const dimension = currentDimension(ctx);
  if (isEndDimension(dimension)) {
    throw new Error('已经在末地，不需要再投末影之眼');
  }
  if (!isOverworldDimension(dimension)) {
    throw new Error(`当前在${dimensionLabel(dimension)}，末影之眼只用来在主世界找要塞`);
  }

  const maxThrows = clampNumber(args.count, DEFAULT_EYE_THROWS, 1, 12);
  const advance = clampNumber(args.advance, 0, 0, 256);
  const frameRadius = clampNumber(args.frame_radius, 24, 8, 64);
  const timeoutMs = clampNumber(args.timeout_s, 180, 20, 300) * 1000;
  const deadline = Date.now() + timeoutMs;

  let throws = bearing?.eye_accounting?.throws_completed ?? 0;
  let lastDirection = null;
  const throwRecords = [];
  const notes = [];
  let lastBearing = null;
  const inventoryBefore = bearing?.eye_accounting?.inventory_before ?? countItemIfKnown(ctx, EYE_ITEM);
  let overheadEvidence = null;
  let lastFrameScan = null;
  const estimatedPosition = () => estimateStronghold(throwRecords);
  const makeSearch = (phase, scan = lastFrameScan, stopReason = '') => makeStrongholdSearch(ctx, {
    phase,
    searchId: bearing?.search_id ?? null,
    estimate: estimatedPosition(),
    throwsCompleted: throws,
    inventoryBefore,
    evidence: overheadEvidence || {
      kind: estimatedPosition() ? 'direction_estimate_only' : 'direction_insufficient',
      throw_origin: throwRecords.length > 0 ? { x: throwRecords.at(-1).x, y: Math.floor(bot.entity.position.y), z: throwRecords.at(-1).z } : null,
    },
    scan,
    stopReason,
  });

  if (bearing) {
    const old = bearing.evidence;
    if (!bearing.search_id || !isOverworldDimension(bearing.scan?.dimension) || old?.kind !== 'eye_bearing' ||
        !finitePosition(old.throw_origin) || !finitePosition(old.eye_position) || !Number.isInteger(throws) || throws < 1 || throws >= maxThrows) {
      throw new Error('投眼方向或剩余次数无法确认');
    }
    const origin = old.throw_origin;
    const direction = normalizeVector(old.eye_position.x - origin.x, old.eye_position.z - origin.z);
    if (!direction) throw new Error('投眼轨迹没有可用水平方向');
    const scan = scanFramesFresh(ctx, S6_FRAME_RADIUS);
    if (!scan.fresh || !scan.stable) throw new Error('续跑前无法确认当前主世界区块');
    if (scan.frames.length) return searchReceipt('succeeded', '恢复时在附近观察到末地门框', makeSearch('frames_found', scan));
    const movedFromThrow = () => Math.hypot(bot.entity.position.x - origin.x, bot.entity.position.z - origin.z) >= 8;
    if (!movedFromThrow()) {
      for (const side of [0, 1, -1]) {
        const forward = side === 0 ? 32 : 16;
        const x = origin.x + direction.dx * forward - direction.dz * side * 16;
        const z = origin.z + direction.dz * forward + direction.dx * side * 16;
        await moveToward(ctx, x, z);
        if (movedFromThrow()) break;
      }
      if (!movedFromThrow()) return searchReceipt('partial', '恢复时未走到新投眼地点，已保留未用的末影之眼', {
        ...bearing, phase: 'blocked', resume_allowed: false, stop_reason: '直行与两侧改线均未到达新投眼地点',
      });
    }
    if (Array.isArray(old.prior_bearings)) {
      for (const ray of old.prior_bearings.slice(-(MAX_THROW_RECORDS - 1))) {
        const previous = ray && normalizeVector(ray.dx, ray.dz);
        if (previous && Number.isFinite(ray.x) && Number.isFinite(ray.z)) throwRecords.push({x: ray.x, z: ray.z, ...previous});
      }
    }
    throwRecords.push({ x: origin.x, z: origin.z, ...direction });
  }
  while (throws < maxThrows && Date.now() < deadline) {
    throwIfInterrupted(ctx, '寻找要塞');
    const eye = findItem(ctx, EYE_ITEM);
    if (!eye) {
      if (throws === 0) {
        throw new Error(`没有${labelOf(ctx, EYE_ITEM)}，先合成末影之眼再找要塞`);
      }
      notes.push('末影之眼用完了');
      lastBearing = null;
      break;
    }

    const origin = copyPosition(bot.entity.position);
    const yaw = Number(bot.entity.yaw) || 0;
    const knownIds = new Set(eyeEntities(ctx).map((entity) => entity.id));

    await bot.equip(eye, 'hand');
    throwIfInterrupted(ctx, '寻找要塞');
    await bot.look(yaw, 0, true);
    // 发出下一次使用前撤销上一投的检查点，避免中断时按旧库存对账。
    ctx.reportProgress?.('throwing_eye', '正在投掷末影之眼', 0);
    await activateOnce(ctx);
    throws += 1;
    lastBearing = null;

    const observed = await trackEye(ctx, knownIds, 4800);
    throwIfInterrupted(ctx, '寻找要塞');
    let direction = null;
    let eyeDistance = null;
    if (observed) {
      eyeDistance = Math.hypot(observed.position.x - origin.x, observed.position.z - origin.z);
      direction = normalizeVector(observed.position.x - origin.x, observed.position.z - origin.z);
    } else {
      notes.push('未观察到飞行实体，停止按方向移动');
    }

    lastDirection = direction;
    if (direction) throwRecords.push({
      x: origin.x,
      z: origin.z,
      dx: direction.dx,
      dz: direction.dz,
    });
    if (throwRecords.length > MAX_THROW_RECORDS) {
      throwRecords.splice(0, throwRecords.length - MAX_THROW_RECORDS);
    }

    if (observed?.settled && observed.position.y <= origin.y + 0.25 && eyeDistance !== null && eyeDistance < 20) {
      overheadEvidence = {
        kind: 'eye_overhead',
        throw_origin: origin,
        eye_position: observed.position,
        horizontal_distance: eyeDistance,
      };
    }

    lastFrameScan = scanFramesFresh(ctx, frameRadius);
    if ((direction || overheadEvidence) && lastFrameScan.fresh && lastFrameScan.stable) {
      const checkpoint = makeSearch(overheadEvidence ? 'descend' : throws < maxThrows ? 'bearing' : 'blocked', lastFrameScan);
      checkpoint.throw_limit = maxThrows;
      if (!overheadEvidence) {
        checkpoint.evidence = {kind: 'eye_bearing', throw_origin: origin, eye_position: observed.position,
          prior_bearings: throwRecords.slice(0, -1)};
        checkpoint.stop_reason = '沿已观察的投眼方向移动时中断';
        if (checkpoint.phase === 'bearing') lastBearing = checkpoint;
      }
      ctx.reportProgress?.('eye_observed', '已记录末影之眼轨迹与实际库存', 0, { stronghold_search: checkpoint });
    }
    if (!lastFrameScan.fresh || !lastFrameScan.stable) {
      return searchReceipt('partial', '投眼后 fresh frame scan 无法重查门框区块或未确认稳定主世界；已保留搜索账本',
        makeSearch('blocked', lastFrameScan, 'frame_scan_dimension_unverified'));
    }
    if (lastFrameScan.frames.length > 0) {
      return {
        detail:
          `第 ${throws} 次投掷后，在 ${frameRadius} 格内发现 ${lastFrameScan.frames.length} 个末地门框架，可以开始激活末地门`,
        status: 'succeeded',
        data: { stronghold_search: { ...makeSearch('frames_found', lastFrameScan), phase: 'frames_found' } },
      };
    }

    // 只有实体已消失且最后观测点接近投掷起点，才把它记作 overhead 证据。
    const droppedNearby = Boolean(overheadEvidence);
    if (droppedNearby) {
      lastFrameScan = scanFramesFresh(ctx, Math.min(frameRadius * 2, S6_FRAME_RADIUS));
        if (!lastFrameScan.fresh || !lastFrameScan.stable) {
          return searchReceipt('partial', '末影之眼在附近消失，但 fresh frame scan 无法重查门框区块或未确认稳定主世界；已保留搜索账本',
          makeSearch('blocked', lastFrameScan, 'wide_frame_scan_dimension_unverified'));
      }
      if (lastFrameScan.frames.length > 0) {
        return {
          detail:
            `第 ${throws} 次投掷后，末影之眼在 ${Math.round(eyeDistance)} 格内消失，` +
            `在 ${lastFrameScan.radius} 格内发现 ${lastFrameScan.frames.length} 个末地门框架`,
          status: 'succeeded',
          data: { stronghold_search: { ...makeSearch('frames_found', lastFrameScan), phase: 'frames_found' } },
        };
      }
      notes.push('末影之眼在附近消失，但附近没有找到框架；可以从当前位置安全分段下探');
      break;
    }

    const estimate = estimatedPosition();
    if (!direction) break;
    if (advance > 0 && estimate && Math.hypot(estimate.x - origin.x, estimate.z - origin.z) <= advance + frameRadius) {
      const moved = await moveToward(ctx, estimate.x, estimate.z, 4);
      throwIfInterrupted(ctx, '寻找要塞');
      if (moved) {
        lastFrameScan = scanFramesFresh(ctx, Math.min(frameRadius * 2, S6_FRAME_RADIUS));
          if (!lastFrameScan.fresh || !lastFrameScan.stable) {
            return searchReceipt('partial', '到达估算点后 fresh frame scan 无法重查门框区块或未确认稳定主世界；已保留搜索账本',
            makeSearch('blocked', lastFrameScan, 'estimate_frame_scan_dimension_unverified'));
        }
        if (lastFrameScan.frames.length > 0) {
          return {
            detail:
              `根据 ${estimate.throws} 次投掷收敛到要塞估算点 (${estimate.x}, ${estimate.z})，` +
              `在附近发现 ${lastFrameScan.frames.length} 个末地门框架`,
            status: 'succeeded',
            data: { stronghold_search: { ...makeSearch('frames_found', lastFrameScan), phase: 'frames_found' } },
          };
        }
        notes.push(`已到达要塞估算点 (${estimate.x}, ${estimate.z})，附近尚未发现门框`);
      } else {
        notes.push(`无法到达要塞估算点 (${estimate.x}, ${estimate.z})`);
      }
    } else if (advance > 0 && Date.now() < deadline) {
      const opposite = throwRecords.slice(0, -1).filter(record => {
        const dx = record.x - origin.x, dz = record.z - origin.z;
        return record.dx * direction.dx + record.dz * direction.dz < -0.8
          && dx * direction.dx + dz * direction.dz > 0 && dx * record.dx + dz * record.dz < 0;
      }).sort((a, b) => Math.hypot(a.x - origin.x, a.z - origin.z) - Math.hypot(b.x - origin.x, b.z - origin.z))[0];
      const targetX = opposite ? (origin.x + opposite.x) / 2 : origin.x + direction.dx * advance;
      const targetZ = opposite ? (origin.z + opposite.z) / 2 : origin.z + direction.dz * advance;
      const moved = await moveToward(ctx, targetX, targetZ, 4);
      throwIfInterrupted(ctx, '寻找要塞');
      if (!moved) notes.push('未走到实测投眼方向上的新地点');
    }
    if (advance > 0 && Math.hypot(bot.entity.position.x - origin.x, bot.entity.position.z - origin.z) < 8) {
      notes.push('仍在上次投眼点附近，先改路线再投');
      break;
    }
  }

  const estimate = estimateStronghold(throwRecords);
  if (throws === 0) {
    throw new Error('一次末影之眼都没有投出去，先确认背包里有末影之眼');
  }
  const head =
    `投了 ${throws} 次末影之眼，最后一次朝向 ` +
    (lastDirection
      ? `(${lastDirection.dx.toFixed(2)}, ${lastDirection.dz.toFixed(2)})`
      : '未知');
  const guess = estimate
    ? `；两次投掷推算要塞大约在 (${estimate.x}, ${estimate.z})`
    : '；投掷方向太接近，还推算不出要塞坐标，换个位置再投';
  const tail = notes.length ? `；${notes.join('，')}` : '';
  if (advance > 0 && lastBearing) {
    return searchReceipt('partial', `${head}${guess}${tail}`, {
      ...lastBearing, position: copyPosition(bot.entity.position), stop_reason: '沿实测投眼方向从新地点续跑',
    });
  }
  const phase = overheadEvidence ? 'descend' : 'blocked';
  const reason = overheadEvidence
    ? ''
    : estimate
      ? '没有 eye-overhead 证据；保留估算供人工或上层重新规划'
      : '方向数据不足且没有 eye-overhead 证据；不会自动重投';
  return searchReceipt('partial', `${head}${guess}${tail}`, makeSearch(phase, lastFrameScan, reason));
}

// ------------------------------------------------------------------ 技能：激活末地门

function visibleFrame(bot, feet, frame) {
  const eye = feet.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  const ray = frame.position.offset(0.5, 0.45, 0.5).minus(eye);
  const reach = ray.norm();
  return reach > 0 && reach <= 4.5 && bot.world.raycast(eye, ray.scaled(1 / reach), reach + 0.1)?.position.equals(frame.position);
}

async function reachFrameFromOutside(ctx, frame, frames) {
  const bot = botOf(ctx), feet = bot.entity.position;
  if (dryMiningFooting(bot, feet) && visibleFrame(bot, feet, frame)) return true;
  const floor = frame.position.y;
  const minX = Math.min(...frames.map(f => f.position.x)), minZ = Math.min(...frames.map(f => f.position.z));
  const inside = p => p.x >= minX && p.x <= minX + 4 && p.z >= minZ && p.z <= minZ + 4;
  const stands = [];
  for (let x = -4; x <= 4; x++) for (let z = -4; z <= 4; z++) for (let y = -3; y <= 2; y++) {
    const stand = frame.position.offset(x, y, z);
    if (!inside(stand) && dryMiningFooting(bot, stand) && visibleFrame(bot, stand.offset(0.5, 0, 0.5), frame)) stands.push(stand);
  }
  const movements = bot.pathfinder.movements;
  const previous = { exclusionAreasStep: movements.exclusionAreasStep, exclusionAreasBreak: movements.exclusionAreasBreak,
    canDig: movements.canDig, allowParkour: movements.allowParkour, maxDropDown: movements.maxDropDown };
  Object.assign(movements, { canDig: false, allowParkour: false, maxDropDown: 1,
    exclusionAreasStep: [...(previous.exclusionAreasStep || []), b => !b?.position || (inside(b.position) && b.position.y <= floor + 1) ? 100 : miningRouteExclusion(bot, b)],
    exclusionAreasBreak: [...(previous.exclusionAreasBreak || []), b => !b?.position || (inside(b.position) && b.position.y <= floor) ? 100 : 0] });
  try {
    stands.sort((a, b) => a.distanceTo(feet) - b.distanceTo(feet));
    for (const stand of stands.slice(0, 4)) {
      throwIfInterrupted(ctx, '在门框外侧移动');
      await ctx.walkOnce(stand.x, stand.y, stand.z, 0, 6000);
      if (dryMiningFooting(bot, bot.entity.position) && visibleFrame(bot, bot.entity.position, frame)) return true;
    }
    return false;
  } finally {
    Object.assign(movements, previous);
  }
}

async function insertEye(ctx, frame, frames) {
  throwIfInterrupted(ctx, '激活末地门');
  const bot = botOf(ctx);
  const verifiedApproach = bot.pathfinder?.movements && bot.world?.raycast && ctx.walkOnce;
  if (verifiedApproach) {
    if (!await reachFrameFromOutside(ctx, frame, frames)) return false;
  } else {
    try {
      await ctx.travelTo(frame.position.x, frame.position.y, frame.position.z, 2);
    } catch (error) {
      throwIfInterrupted(ctx, '激活末地门');
      log(ctx, '没走到末地门框架', error.message);
    }
  }
  const eye = findItem(ctx, EYE_ITEM);
  if (!eye) return false;
  await bot.equip(eye, 'hand');
  const fresh = bot.blockAt(frame.position) || frame;
  if (!verifiedApproach && !bot.canSeeBlock?.(fresh)) return false;
  await bot.lookAt(fresh.position.offset(0.5, 0.5, 0.5), true);

  const before = frameHasEye(fresh);
  if (before) return true;

  throwIfInterrupted(ctx, '激活末地门');
  try {
    if (typeof bot.activateBlock === 'function') {
      await bot.activateBlock(fresh);
    } else {
      await activateOnce(ctx);
    }
  } catch (error) {
    log(ctx, '放末影之眼失败', error.message);
  }
  await sleepMs(ctx, 400);
  throwIfInterrupted(ctx, '激活末地门');

  let after = bot.blockAt(fresh.position);
  if (frameHasEye(after)) return true;

  // 第一次没成，换成交互键再试一次。
  try {
    await bot.lookAt(fresh.position.offset(0.5, 0.5, 0.5), true);
    await activateOnce(ctx);
    await sleepMs(ctx, 400);
    after = bot.blockAt(fresh.position);
  } catch (error) {
    throwIfInterrupted(ctx, '激活末地门');
    log(ctx, '第二次放末影之眼失败', error.message);
  }
  throwIfInterrupted(ctx, '激活末地门');
  return frameHasEye(after);
}

async function crossPortalSurface(ctx, center, y, expected) {
  const bot = botOf(ctx), here = bot.entity.position;
  const horizontal = Math.hypot(here.x - center.x, here.z - center.z);
  if (here.y < y + 0.7 || here.y > y + 2 || horizontal > 5) return false;
  const steps = Math.max(1, Math.ceil(horizontal * 3));
  for (let i = 1; i <= steps; i++) {
    const tile = here.offset((center.x - here.x) * i / steps, y - here.y, (center.z - here.z) * i / steps).floored();
    const floor = bot.blockAt(tile);
    if (!floor || !(floor.name === PORTAL_BLOCK || floor.name === FRAME_BLOCK || floor.boundingBox === 'block')) return false;
    if (bot.blockAt(tile.offset(0, 1, 0))?.boundingBox !== 'empty' || bot.blockAt(tile.offset(0, 2, 0))?.boundingBox !== 'empty') return false;
  }
  await bot.lookAt(center.offset(0, here.y - center.y + 1.4, 0), true);
  bot.setControlState('forward', true);
  try {
    for (let tick = 0; tick < 35; tick++) {
      if (isExpectedDimension(ctx, expected)) return true;
      throwIfInterrupted(ctx, '跨过已激活的门面');
      if (bot.entity.position.y < y - 0.3) break;
      await sleepMs(ctx, 50);
    }
    return isExpectedDimension(ctx, expected);
  } finally {
    bot.setControlState('forward', false);
  }
}

async function enterEndPortal(ctx, portal, expectedDimension, timeoutMs, seenFrames = null) {
  throwIfInterrupted(ctx, '进入末地');
  const bot = botOf(ctx);
  const x = Math.floor(portal.x);
  const y = Math.floor(portal.y);
  const z = Math.floor(portal.z);
  if (expectedDimension === END_DIMENSION && bot.world?.raycast && bot.pathfinder?.movements && ctx.walkOnce) {
    const frames = recheckSeenRing(ctx, findFramesNearby(ctx,16), seenFrames);
    let tiles = findBlockPositions(ctx, PORTAL_BLOCK, 16, 9);
    if (tiles.length && seenFrames && frames.length === PORTAL_FRAME_COUNT) {
      const minX = Math.min(...frames.map(frame => frame.position.x));
      const minZ = Math.min(...frames.map(frame => frame.position.z));
      const ringY = frames[0].position.y;
      const interior = [];
      for (let dx = 1; dx < 4; dx++) for (let dz = 1; dz < 4; dz++) {
        const tile = frames[0].position.offset(minX+dx-frames[0].position.x,0,minZ+dz-frames[0].position.z);
        if (bot.blockAt(tile,false)?.name === PORTAL_BLOCK) interior.push(tile);
      }
      if (y === ringY && interior.some(tile => tile.x === x && tile.z === z)) tiles = interior;
    }
    if (frames.length !== PORTAL_FRAME_COUNT || tiles.length !== 9) return false;
    const center = tiles.reduce((p, tile) => p.plus(tile), tiles[0].scaled(0)).scaled(1 / tiles.length).offset(0.5, 0, 0.5);
    if (await crossPortalSurface(ctx, center, y, expectedDimension)) return true;
    const movements = bot.pathfinder.movements;
    const previous = { canDig: movements.canDig, allowParkour: movements.allowParkour, maxDropDown: movements.maxDropDown,
      exclusionAreasStep: movements.exclusionAreasStep };
    const belowPortal = p => Math.abs(p.x + 0.5 - center.x) <= 2 && Math.abs(p.z + 0.5 - center.z) <= 2 && p.y < y;
    Object.assign(movements, { canDig: false, allowParkour: false, maxDropDown: 1,
      exclusionAreasStep: [...(previous.exclusionAreasStep || []), b => !b?.position || belowPortal(b.position) ? 100 : miningRouteExclusion(bot, b)] });
    const deadline = Date.now() + timeoutMs;
    try {
      frames.sort((a, b) => a.position.distanceTo(bot.entity.position) - b.position.distanceTo(bot.entity.position));
      for (const frame of frames) {
        if (Date.now() >= deadline) break;
        if (isExpectedDimension(ctx, expectedDimension)) return true;
        throwIfInterrupted(ctx, '从门框上沿进入末地');
        const p = frame.position;
        await ctx.walkOnce(p.x, y + 1, p.z, 0, Math.min(5000, deadline - Date.now()));
        if (isExpectedDimension(ctx, expectedDimension)) return true;
        const here = bot.entity.position;
        if (here.y < y + 0.7 || here.y > y + 2 || Math.hypot(here.x - p.x - 0.5, here.z - p.z - 0.5) > 1.2) continue;
        if (await crossPortalSurface(ctx, center, y, expectedDimension)) return true;
      }
      return isExpectedDimension(ctx, expectedDimension);
    } finally {
      Object.assign(movements, previous);
    }
  }
  try {
    await ctx.travelTo(x, y, z, 1);
  } catch (error) {
    throwIfInterrupted(ctx, '进入末地');
    log(ctx, '没走到末地门', error.message);
  }

  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    throwIfInterrupted(ctx, '进入末地');
    if (isExpectedDimension(ctx, expectedDimension)) return true;
    try {
      if (typeof ctx.walkOnce === 'function') {
        await ctx.walkOnce(x, y, z, 1, 4000);
      } else {
        bot.setControlState('forward', true);
        await sleepMs(ctx, 1200);
      }
    } catch (error) {
      log(ctx, '走进末地门失败', error.message);
    } finally {
      if (typeof bot.setControlState === 'function') bot.setControlState('forward', false);
    }
    await sleepMs(ctx, 400);
  }
  return isExpectedDimension(ctx, expectedDimension);
}

async function activateEndPortal(args, ctx) {
  throwIfInterrupted(ctx, '激活末地门');
  const dimension = currentDimension(ctx);
  if (isEndDimension(dimension)) {
    return { detail: '已经在末地，不需要再激活末地门', status: 'succeeded' };
  }
  if (!isOverworldDimension(dimension)) {
    throw new Error(`当前在${dimensionLabel(dimension)}，末地门只在主世界的要塞里`);
  }

  const radius = clampNumber(args.radius, DEFAULT_FRAME_RADIUS, 8, 64);
  const timeoutMs = clampNumber(args.timeout_s, 120, 20, 300) * 1000;
  const deadline = Date.now() + timeoutMs;

  let frames = findFramesNearby(ctx, radius);
  if (frames.length < PORTAL_FRAME_COUNT && radius < 64) {
    frames = findFramesNearby(ctx, Math.min(radius * 2, 64));
  }
  frames = recheckSeenRing(ctx, frames, args.observed_frames);
  if (frames.length === 0) {
    throw new Error(`附近 ${radius} 格内没有末地门框架，先用 throw_eye 找到要塞`);
  }
  if (frames.length < PORTAL_FRAME_COUNT) {
    return { status: 'partial', detail: `观察到 ${frames.length} 个末地门框架，需走近房间后再插眼`,
      data: { portal_phase: 'before_insertion', frames: frames.map(frame => copyPosition(frame.position)) } };
  }

  const filledBefore = frames.filter(frameHasEye).length;
  const need = Math.max(0, PORTAL_FRAME_COUNT - filledBefore);
  const eyes = ctx.countItem(EYE_ITEM);
  if (need > 0 && eyes < need) {
    throw new Error(`还差 ${need - eyes} 个末影之眼，填满 ${PORTAL_FRAME_COUNT} 个框架需要 ${need} 个`);
  }

  let inserted = 0;
  const failures = [];
  if (need > 0) {
    const unfilled = frames
      .filter((frame) => !frameHasEye(frame))
      .sort((a, b) => {
        const bot = botOf(ctx);
        const da = bot.entity.position.distanceTo(a.position);
        const db = bot.entity.position.distanceTo(b.position);
        return da - db;
      })
      .slice(0, need);
    for (const frame of unfilled) {
      throwIfInterrupted(ctx, '激活末地门');
      if (Date.now() > deadline) break;
      const ok = await insertEye(ctx, frame, frames);
      throwIfInterrupted(ctx, '激活末地门');
      if (ok) {
        inserted += 1;
        ctx.reportProgress?.('inserting_eyes', `已确认 ${filledBefore + inserted}/12 个门框有眼`, (filledBefore + inserted) / 12,
          { portal_phase: 'inserting', filled: filledBefore + inserted });
      }
      else failures.push(`${frame.position.x}, ${frame.position.y}, ${frame.position.z}`);
      await sleepMs(ctx, 250);
    }
  }

  frames = recheckSeenRing(ctx, findFramesNearby(ctx, Math.min(radius * 2, 64)), args.observed_frames);
  const filledAfter = frames.filter(frameHasEye).length;
  if (filledAfter < PORTAL_FRAME_COUNT) {
    throw new Error(
      `还差 ${PORTAL_FRAME_COUNT - filledAfter} 个末地门框架没有眼，` +
        `已填入 ${inserted} 个${failures.length ? `，失败位置 ${failures.join('；')}` : ''}`,
    );
  }

  let portals = findBlockPositions(ctx, PORTAL_BLOCK, 24, 8);
  if (portals.length === 0) {
    await sleepMs(ctx, 1200);
    portals = findBlockPositions(ctx, PORTAL_BLOCK, 32, 8);
  }
  if (portals.length === 0) {
    throw new Error(`${PORTAL_FRAME_COUNT} 个框架都填满了，但没有出现末地门`);
  }
  const portal = portals[0];
  const entered = await enterEndPortal(
    ctx,
    portal,
    END_DIMENSION,
    Math.max(5000, deadline - Date.now()),
    args.observed_frames,
  );
  if (!entered) {
    throw new Error('末地门已激活，但走进门后没有切到末地');
  }
  const position = botOf(ctx).entity.position;
  return {
    detail:
      `填了 ${inserted} 个末地门框架（原有 ${filledBefore} 个），` +
      `从 (${Math.floor(portal.x)}, ${Math.floor(portal.y)}, ${Math.floor(portal.z)}) 进入末地，` +
      `现在在 (${Math.floor(position.x)}, ${Math.floor(position.y)}, ${Math.floor(position.z)})`,
    status: 'succeeded',
  };
}

// ------------------------------------------------------------------ 技能：末影龙

async function clearCrystals(ctx, radius, deadline) {
  const broken = new Set();
  const notes = [];
  let failed = 0;
  let guard = 0;

  const initialCrystals = findEntities(ctx, CRYSTAL_ENTITY, radius);
  if (initialCrystals.length === 0) {
    return { broken: 0, failed: 0, left: 0, notes };
  }
  if (typeof ctx.runSkill === 'function') {
    throwIfInterrupted(ctx, '清除末地水晶');
    await ctx.runSkill('break_crystal', {
      count: 0,
      radius,
      safe_distance: 12,
      interval: 1200,
    });
    throwIfInterrupted(ctx, '清除末地水晶');
    const left = findEntities(ctx, CRYSTAL_ENTITY, radius).length;
    return { broken: Math.max(0, initialCrystals.length - left), failed: 0, left, notes };
  }
  if (typeof ctx.findRangedWeapon !== 'function' || !ctx.findRangedWeapon() || typeof ctx.shootAt !== 'function') {
    throw new Error('附近有末地水晶，但没有可用弓和箭；拒绝靠近水晶进行近战');
  }

  while (Date.now() < deadline && guard < 40) {
    throwIfInterrupted(ctx, '清除末地水晶');
    guard += 1;
    const crystals = findEntities(ctx, CRYSTAL_ENTITY, radius);
    if (crystals.length === 0) break;
    const crystal = crystals[0];
    const distance = distanceToBot(ctx, crystal);

    try {
      if (distance < 12) {
        await ctx.retreatFrom(crystal);
      }
      const ranged =
        typeof ctx.findRangedWeapon === 'function' ? ctx.findRangedWeapon() : null;
      if (ranged && typeof ctx.shootAt === 'function') {
        const shot = await ctx.shootAt(crystal);
        if (!shot) notes.push('弓没有射出去');
      } else if (typeof ctx.approach === 'function') {
        await ctx.approach(crystal);
        botOf(ctx).attack(crystal);
      }
    } catch (error) {
      throwIfInterrupted(ctx, '清除末地水晶');
      notes.push(`打水晶失败：${error.message}`);
    }

    const gone = await waitEntityGone(ctx, crystal, 5000);
    throwIfInterrupted(ctx, '清除末地水晶');
    if (gone) broken.add(crystal.id);
    else failed += 1;

    const bot = botOf(ctx);
    if (Number(bot.health) <= 8 && typeof ctx.findFoodForEating === 'function') {
      const food = ctx.findFoodForEating();
      if (food && typeof ctx.eatFood === 'function') {
        try {
          await ctx.eatFood({ item: food.name, count: 1 });
        } catch (error) {
          notes.push(`进食失败：${error.message}`);
        }
      }
    }
    await sleepMs(ctx, 1200);
  }

  const left = findEntities(ctx, CRYSTAL_ENTITY, radius).length;
  return { broken: broken.size, failed, left, notes };
}

async function moveToDragonStagingPosition(ctx, turn = 0) {
  const bot = botOf(ctx);
  const position = bot.entity.position;
  const distance = Math.hypot(position.x, position.z);
  if (!turn && distance >= 11 && distance <= 14) return;
  try {
    const angle = Math.atan2(position.z, position.x) + turn;
    const x = 13 * Math.cos(angle), z = 13 * Math.sin(angle);
    if (!ctx.walkOnce || !position.floored) return;
    const level = position.offset(x - position.x, 0, z - position.z).floored();
    const clouds = findEntities(ctx, 'area_effect_cloud', 22);
    const stand = [0, -1, 1, -2, 2, -3, 3].map(dy => level.offset(0, dy, 0))
      .find(candidate => dryMiningFooting(bot, candidate) && clouds.every(cloud => candidate.distanceTo(cloud.position) >= 6));
    if (stand) await withDryGroundMovement(bot, () => ctx.walkOnce(stand.x, stand.y, stand.z, 1, 2100));
  } catch (error) {
    log(ctx, '回中央祭坛失败', error.message);
  }
}

async function recoverSpentArrow(ctx, attempted) {
  const bot = botOf(ctx);
  const before = countItemIfKnown(ctx, 'arrow');
  if (before == null || before >= 12 || !ctx.walkOnce || !bot.pathfinder?.movements) return false;
  const clouds = findEntities(ctx, 'area_effect_cloud', 22);
  for (const arrow of findEntities(ctx, 'arrow', 15)) {
    if (attempted.has(arrow.id) || !arrow.position.floored || Math.hypot(arrow.position.x, arrow.position.z) < 13) continue;
    const cell = arrow.position.floored();
    const stand = [0, 1, -1].map(dy => cell.offset(0, dy, 0)).find(p =>
      dryMiningFooting(bot, p) && !besideDrop(bot, p) && clouds.every(cloud => p.distanceTo(cloud.position) >= 7));
    if (!stand) continue;
    const position = arrow.position.clone();
    await sleepMs(ctx, 150);
    throwIfInterrupted(ctx, '回收射落的箭');
    if (arrow.isValid === false || arrow.position.distanceTo(position) > 0.05) continue;
    attempted.add(arrow.id);
    await withDryGroundMovement(bot, () => {
      bot.pathfinder.movements.exclusionAreasStep.push(block =>
        !block?.position || Math.hypot(block.position.x, block.position.z) < 12 ? 1000 : 0);
      return ctx.walkOnce(stand.x, stand.y, stand.z, 0, 2400);
    });
    throwIfInterrupted(ctx, '回收射落的箭');
    await sleepMs(ctx, 200);
    if ((countItemIfKnown(ctx, 'arrow') ?? before) > before) log(ctx, '在外圈回收了射落的箭');
    return true;
  }
  return false;
}

async function reachEndIsland(ctx, deadline) {
  const bot = botOf(ctx);
  const origin = bot.entity.position;
  const arenaRadius = 24;
  if (Math.hypot(origin.x, origin.z) <= arenaRadius) return;
  const movements = bot.pathfinder?.movements;
  if (!movements || !ctx.walkOnce) return;
  const previous = { canDig: movements.canDig, allowParkour: movements.allowParkour, maxDropDown: movements.maxDropDown };
  Object.assign(movements, { canDig: false, allowParkour: false, maxDropDown: 1 });
  try {
    for (let step = 0; step < 96 && Date.now() < deadline; step++) {
      throwIfInterrupted(ctx, '从出生平台走上末地主岛');
      const here = bot.entity.position.floored();
      if (Math.hypot(here.x, here.z) <= arenaRadius) return;
      const dx = Math.abs(here.x) >= Math.abs(here.z) ? -Math.sign(here.x) : 0;
      const dz = dx ? 0 : -Math.sign(here.z);
      // 岛面上按短程路点移动，错开黑曜石柱。虚空上的每一块桥面仍逐格确认。
      if (bot.blockAt(here.offset(0, -1, 0))?.name === 'end_stone') {
        let advanced = false;
        for (const lateral of [0, 6, -6]) {
          const ahead = here.offset(dx * 18 + dz * lateral, 0, dz * 18 - dx * lateral);
          let surface = null;
          for (let h = 9; h >= -5; h--) {
            const p = ahead.offset(0, h, 0);
            if (bot.blockAt(p.offset(0, -1, 0))?.name === 'end_stone' && dryMiningFooting(bot, p)) {
              surface = p;
              break;
            }
          }
          if (!surface) continue;
          await ctx.walkOnce(surface.x, surface.y, surface.z, 1, Math.min(12000, Math.max(1, deadline - Date.now())));
          if (Math.hypot(bot.entity.position.x, bot.entity.position.z) < Math.hypot(here.x, here.z) - 2) {
            advanced = true;
            break;
          }
        }
        if (advanced) continue;
      }
      const next = here.offset(dx, 0, dz);
      const foot = bot.blockAt(next), floor = bot.blockAt(next.offset(0, -1, 0));
      if (!foot || !floor) break;
      let targetY = here.y;
      if (foot.boundingBox === 'block') {
        targetY++;
      } else if (floor.boundingBox === 'empty') {
        if (!dryMiningFooting(bot, here)) break;
        const material = ['cobblestone', 'cobbled_deepslate', 'granite', 'andesite', 'end_stone'].find(name => ctx.countItem(name) > 0);
        if (!material) break;
        await ctx.placeBlock({ block: material, x: next.x, y: here.y - 1, z: next.z });
      }
      let stand = next.offset(0, targetY - here.y, 0);
      if (!dryMiningFooting(bot, stand)) {
        // 岸壁超过一级时，仅向前方已观察到的岛面寻路。
        stand = null;
        for (let up = 2; up <= 16; up++) {
          const p = next.offset(0, up, 0);
          if (bot.blockAt(p.offset(0, -1, 0))?.name === 'end_stone' && dryMiningFooting(bot, p)) {
            stand = p;
            break;
          }
        }
        if (!stand) break;
      }
      const outcome = await ctx.walkOnce(stand.x, stand.y, stand.z, 0, Math.min(14000, Math.max(1, deadline - Date.now())));
      if (outcome !== 'reached' && here.distanceTo(bot.entity.position.floored()) < 2) break;
    }
  } finally {
    Object.assign(movements, previous);
  }
  if (Math.hypot(bot.entity.position.x, bot.entity.position.z) > arenaRadius) {
    throw new Error('从末地出生点向主岛前进时未能确认下一处落脚点');
  }
}

// 天然返回门紧邻 (0, 0) 的基岩柱。只读这四列，未加载时保留未知状态。
function centralPortalState(bot) {
  const origin = bot.entity.position;
  const bottom = bot.game.minY ?? 0;
  const top = bottom + (bot.game.height ?? 256);
  let fullyLoaded = true;
  for (const [x, z] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
    for (let y = bottom; y < top; y++) {
      const block = bot.blockAt(origin.offset(x - origin.x, y - origin.y, z - origin.z), false);
      if (!block) {
        fullyLoaded = false;
        break;
      }
      if (block.name === PORTAL_BLOCK) return true;
    }
  }
  return fullyLoaded ? false : null;
}

function perchedHead(bot, dragon) {
  // Java 1.21.1 的龙头由主实体的姿态重建，服务端在主实体之后首先创建头部。
  const phaseIndex = bot.registry?.entitiesByName?.ender_dragon?.metadataKeys?.indexOf('phase');
  const phase = dragon.metadata?.[phaseIndex];
  if (bot.version !== '1.21.1' || !Number.isInteger(dragon.id) || !Number.isFinite(dragon.yaw) ||
      !Number.isInteger(phase) || phase < 5 || phase > 7) return null;
  const id = dragon.id + 1;
  if (bot.entities?.[id]?.name && bot.entities[id].name !== 'ender_dragon') return null;
  return {id, position: dragon.position.offset(Math.sin(dragon.yaw) * 6.5, -0.5, Math.cos(dragon.yaw) * 6.5)};
}

async function strikePerchedDragon(ctx, dragon, combat, mayApproach = true) {
  const bot = botOf(ctx);
  if (!bot.attack || !ctx.equipWeapon || !ctx.walkOnce) {
    if (ctx.approach) await ctx.approach(dragon);
    return ctx.attackEntity(dragon);
  }
  const head = perchedHead(bot, dragon);
  const target = head || dragon;
  const point = head?.position || dragon.position.offset(0, 0.6, 0);
  const p = point.floored(), feet = bot.entity.position;
  const eyeHeight = bot.entity.eyeHeight ?? 1.62;
  const eye = feet.offset(0, eyeHeight, 0);
  const wingClearance = (standing, aim = point) => {
    if (!head || standing.y + 1.8 < dragon.position.y - 2.1) return Infinity;
    const sideX = (aim.z - dragon.position.z) * 4.5 / 6.5;
    const sideZ = (dragon.position.x - aim.x) * 4.5 / 6.5;
    return Math.min(...[-1, 1].map(sign => Math.max(
      Math.abs(standing.x - dragon.position.x - sign * sideX),
      Math.abs(standing.z - dragon.position.z - sign * sideZ)))) - 6.35;
  };
  const canStrike = (vantage, aim = point) => {
    if (head) {
      const dx = vantage.x - aim.x, dz = vantage.z - aim.z;
      const forwardX = (aim.x - dragon.position.x) / 6.5, forwardZ = (aim.z - dragon.position.z) / 6.5;
      // 龙颈同样能碰撞伤人，宽度比龙头大。站在龙颈的外沿之外。
      const neckClearance = Math.max(Math.abs(dx + forwardX), Math.abs(dz + forwardZ));
      if (neckClearance < 2.65 || forwardX * dx + forwardZ * dz < 1.6 ||
          wingClearance(vantage.offset(0, -eyeHeight, 0), aim) < 0) return false;
    }
    // 射程从眼睛量到龙头碰撞箱边缘。给略有延迟的姿态留一小段余量。
    const edge = head ? aim.offset(...['x', 'y', 'z'].map(axis => Math.max(-0.4, Math.min(0.4, vantage[axis] - aim[axis])))) : aim;
    const ray = edge.minus(vantage), distance = ray.norm();
    return distance > 0 && distance <= 2.9 &&
      (!bot.world?.raycast || !bot.world.raycast(vantage, ray.scaled(1 / distance), distance));
  };
  const hasHeadroom = stand => bot.blockAt(stand.offset(0, 2, 0), false)?.boundingBox === 'empty';
  const mayJump = head && bot.entity.onGround && hasHeadroom(feet.floored()) && canStrike(eye.offset(0, 1, 0));
  if (canStrike(eye) || mayJump) {
    const before = dragonHealth(bot, dragon);
    if (!await combat.equipWeapon()) return;
    if (!await combat.waitForMelee(() => isDragonPerched(dragon, bot) && !dragonThreat(ctx))) return;
    throwIfInterrupted(ctx, '末地战斗');
    let struck = false;
    let jumping = false;
    try {
      if (mayJump && !canStrike(eye)) {
        if (!await combat.lookAt(point) || !isDragonPerched(dragon, bot) || dragonThreat(ctx) ||
            !bot.entity.onGround || !hasHeadroom(bot.entity.position.floored()) ||
            !canStrike(bot.entity.position.offset(0, eyeHeight + 1, 0), perchedHead(bot, dragon)?.position ?? point)) return;
        bot.setControlState('jump', true);
        jumping = true;
      }
      for (let sample = 0; sample < (mayJump ? 7 : 1); sample++) {
        throwIfInterrupted(ctx, '末地战斗');
        if (!isDragonPerched(dragon, bot) || dragonThreat(ctx)) return;
        const actualAim = () => {
          const aim = head ? perchedHead(bot, dragon)?.position : point;
          const actualEye = bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
          return aim && canStrike(actualEye, aim) ? aim : null;
        };
        if (await combat.melee({ aim: actualAim, part: target,
          valid: () => isDragonPerched(dragon, bot) && !dragonThreat(ctx) })) {
          const aim = actualAim();
          log(ctx, '尝试攻击末影龙', {part: head ? target.id : null, weapon: bot.heldItem?.name, aim: copyPosition(aim),
            bot: copyPosition(bot.entity.position)});
          struck = true;
          break;
        }
        await sleepMs(ctx, 50);
      }
    } finally {
      if (jumping) {
        const token = ctx.actionToken;
        const stopJump = () => bot.setControlState('jump', false);
        if (token?.cancelled && token.ownsExecutor?.()) stopOwnedWrites(token, stopJump);
        else if (token?.isCurrent?.() !== false) stopJump();
      }
    }
    if (!struck) return;
    // 龙息可能在挥剑后出现。早点结束等待，让当前战斗立刻绕开。
    for (let tick = 0; tick < 7 && !dragonThreat(ctx); tick++) {
      await sleepMs(ctx, 100);
      throwIfInterrupted(ctx, '末地战斗');
    }
    const after = dragonHealth(bot, dragon);
    if (Number.isFinite(before) && Number.isFinite(after) && after < before) {
      const detail = `${head ? '龙头' : '近战'}命中，末影龙血量 ${before.toFixed(1)} → ${after.toFixed(1)}`;
      log(ctx, detail);
      return detail;
    }
  } else if (mayApproach) {
    // 从龙头外侧靠近。有支撑、无遮挡，且远离龙身和中央基岩柱。
    await combat.equipWeapon();
    throwIfInterrupted(ctx, '末地战斗');
    const stances = [];
    const clouds = findEntities(ctx, 'area_effect_cloud', 18);
    const currentCell = feet.floored();
    for (let dx = -3; dx <= 3; dx++) {
      for (let dz = -3; dz <= 3; dz++) {
        for (let dy = 0; dy >= -5; dy--) {
          const stand = p.offset(dx, dy, dz), center = stand.offset(0.5, 0, 0.5);
          if (stand.x === currentCell.x && stand.y === currentCell.y && stand.z === currentCell.z) continue;
          if (clouds.some(cloud => dragonCloudThreatens(cloud, center, bot)) || !dryMiningFooting(bot, stand)) continue;
          const view = center.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
          if (!canStrike(view) && !(head && hasHeadroom(stand) && canStrike(view.offset(0, 1, 0)))) continue;
          stances.push(stand);
          break;
        }
      }
    }
    stances.sort((left, right) => left.distanceTo(feet) - right.distanceTo(feet));
    if (stances.length) {
      const [stand] = stances;
      const radius = p => Math.hypot(p.x - dragon.position.x, p.z - dragon.position.z);
      const angle = p => Math.atan2(p.z - dragon.position.z, p.x - dragon.position.x);
      const facing = angle(feet), angleDelta = angle(stand) - facing;
      const turn = Math.atan2(Math.sin(angleDelta), Math.cos(angleDelta));
      let waypoint = stand;
      if (Math.abs(turn) > 0.55 && radius(feet) > 9) {
        // 先沿外圈绕到龙头一侧，每小段都重新读朝向，避免寻路横穿双翼。
        const direction = facing + Math.sign(turn) * 0.5;
        const column = feet.offset(dragon.position.x + 12.5 * Math.cos(direction) - feet.x, 0,
          dragon.position.z + 12.5 * Math.sin(direction) - feet.z).floored();
        const arc = [0, 1, -1, 2, -2, 3, -3].map(height => column.offset(0, height, 0)).find(p =>
          dryMiningFooting(bot, p) && !besideDrop(bot, p) && clouds.every(cloud => p.distanceTo(cloud.position) >= 7));
        if (arc) waypoint = arc;
      }
      const minimumRadius = Math.min(8.3, radius(feet));
      const minimumWingClearance = Math.min(0, wingClearance(feet));
      const arrived = await withDryGroundMovement(bot, () => {
        // 站位安全也不能从龙身下面抄近路。已经靠内时允许往外退出。
        bot.pathfinder.movements.exclusionAreasStep.push(block => {
          if (!block?.position) return 1000;
          const center = block.position.offset(0.5, 0, 0.5);
          return radius(center) < minimumRadius - 0.35 || wingClearance(center) < minimumWingClearance - 0.15 ? 1000 : 0;
        });
        return ctx.walkOnce(waypoint.x, waypoint.y, waypoint.z, 0, waypoint === stand ? 2000 : 2400);
      });
      if (arrived === 'reached' && waypoint === stand && isDragonPerched(dragon, bot)) {
        log(ctx, '已走到龙头外侧', {aim: copyPosition(point), bot: copyPosition(bot.entity.position)});
        return strikePerchedDragon(ctx, dragon, combat, false);
      }
    }
  }
}

async function fightDragon(args, ctx) {
  throwIfInterrupted(ctx, '末地战斗');
  const bot = botOf(ctx);
  if (!isEndDimension(currentDimension(ctx))) {
    throw new Error(`当前在${dimensionLabel(currentDimension(ctx))}，末影龙只在末地`);
  }

  const radius = clampNumber(args.radius, DEFAULT_DRAGON_RADIUS, 16, 128);
  // 在外层 300 秒的动作截止前主动结束，留下已验证的龙血量变化。
  const timeoutMs = clampNumber(args.timeout_s, 240, 30, 280) * 1000;
  const deadline = Date.now() + timeoutMs;
  const notes = [];
  // 刚被打飞时，空中的一格不能作为出生平台或主岛的下一处落脚点。
  while (bot.entity.onGround === false && Date.now() < deadline - timeoutMs + 5000) {
    await sleepMs(ctx, 100);
    throwIfInterrupted(ctx, '末地战斗落地检查');
  }
  const pumpkin = findItem(ctx, 'carved_pumpkin');
  if (pumpkin && bot.inventory.slots?.[5]?.name !== 'carved_pumpkin') await bot.equip(pumpkin, 'head');
  const onIsland = bot.entity.position.floored && bot.blockAt?.(bot.entity.position.floored().offset(0, -1, 0))?.name === 'end_stone';
  const canEngage = onIsland && findEntity(ctx, DRAGON_ENTITY, radius);
  if (!canEngage) await reachEndIsland(ctx, deadline);
  const returnPortalPresentAtStart = centralPortalState(bot);

  let dragon = findEntity(ctx, DRAGON_ENTITY, radius);
  if (!dragon && returnPortalPresentAtStart) {
    return {
      detail: '中央返回传送门在本次战斗开始前已经存在，附近也没有末影龙；不报告本次击杀事件',
      status: 'partial',
      data: { evidence: 'return_portal_preexisting_dragon_absent', events: [] },
    };
  }
  if (!dragon) {
    const waitUntil = Math.min(deadline, Date.now() + 8000);
    while (!dragon && Date.now() < waitUntil) {
      throwIfInterrupted(ctx, '末地战斗');
      await sleepMs(ctx, 500);
      dragon = findEntity(ctx, DRAGON_ENTITY, radius);
    }
  }
  if (!dragon) {
    if (centralPortalState(bot)) {
      return {
        detail: '观察到中央返回传送门，但本次战斗没有观察到末影龙；不报告击杀事件',
        status: 'partial',
        data: { events: [], evidence: 'return_portal_present_dragon_absent_before_fight' },
      };
    }
    throw new Error('附近没有末影龙，可能还没生成');
  }

  const crystalResult = await clearCrystals(ctx, Math.max(radius, 96), deadline);
  if (!isEndDimension(currentDimension(ctx))) throw new Error('清除水晶期间离开末地，需要重新观察战场');
  notes.push(...crystalResult.notes);
  if (crystalResult.left > 0) {
    throw new Error(
      `还差 ${crystalResult.left} 个末地水晶没有打碎，末影龙会一直回血` +
        (notes.length ? `（${notes.slice(-3).join('，')}）` : ''),
    );
  }
  ctx.manageDragonCombatHazards?.();
  const combat = new CombatSession(ctx, dragon);
  try {
    return await runDragonFight(ctx, combat, { radius, deadline, timeoutMs, returnPortalPresentAtStart, crystalResult, notes });
  } finally {
    combat.close();
  }
}

async function runDragonFight(ctx, combat, { radius, deadline, timeoutMs, returnPortalPresentAtStart, crystalResult, notes }) {
  const bot = ctx.bot;
  let dragon = combat.target;
  let lastDetail = '';
  let lastHealth = dragonHealth(bot, dragon);
  const startingHealth = lastHealth;
  const dragonId = dragon.id;
  let sameDragon = Number.isSafeInteger(dragonId) && dragonId > 0;
  let lastPerched;
  let perchAttackUntil = null;
  let perchHits = 0;
  let unproductivePerches = 0;
  let nextTurn = Math.PI / 3;
  const attemptedArrows = new Set();
  while (combat.current && Date.now() < deadline) {
    throwIfInterrupted(ctx, '末地战斗');
    if (!isEndDimension(currentDimension(ctx))) throw new Error('战斗期间离开末地，需要重新观察战场');
    dragon = findEntity(ctx, DRAGON_ENTITY, radius);
    if (dragon) {
      sameDragon &&= dragon === combat.target && dragon.id === dragonId;
      if (dragon !== combat.target) combat.watch(dragon);
      lastHealth = dragonHealth(bot, dragon);
      if ((Number.isFinite(lastHealth) && lastHealth <= 0) || combat.record.death_evidence) {
        combat.record.death_evidence ??= 'dragon_health_zero';
        const outcome = combat.outcome('target_death_observed', `确认末影龙死亡，打碎 ${crystalResult.broken} 个末地水晶`);
        return {
          ...outcome,
          status: 'succeeded',
          data: { events: ['ender_dragon_killed'], evidence: combat.record.death_evidence },
        };
      }
    }
    const threat = dragonThreat(ctx);
    if (threat) {
      try {
        if (ctx.evadeDragon) await ctx.evadeDragon(threat);
        else await ctx.retreatFrom(threat);
      } catch (error) {
        throwIfInterrupted(ctx, '末地战斗');
        notes.push(`躲龙息失败：${error.message}`);
      }
      await sleepMs(ctx, 250);
      continue;
    }
    if (!dragon) {
      const returnPortalPresentNow = centralPortalState(bot);
      if (combat.record.death_evidence || (returnPortalPresentNow && returnPortalPresentAtStart === false)) {
        combat.record.death_evidence ??= 'return_portal_appeared_dragon_absent';
        const detail = combat.record.death_evidence === 'entity_dead' ? '收到末影龙的死亡事件' :
          '确认中央返回传送门在本次战斗期间出现，末影龙已不在附近';
        return {
          ...combat.outcome('target_death_observed', ''),
          detail:
            `${detail}；打碎 ${crystalResult.broken} 个末地水晶` +
            (notes.length ? `；过程记录：${notes.slice(-3).join('，')}` : ''),
          status: 'succeeded',
          data: {
            events: ['ender_dragon_killed'],
            evidence: combat.record.death_evidence,
          },
        };
      }
      await sleepMs(ctx, 500);
      continue;
    }
    const health = Number(bot.health);
    if (health <= 6) {
      if (typeof ctx.findFoodForEating === 'function' && typeof ctx.eatFood === 'function') {
        const food = ctx.findFoodForEating();
        if (food) {
          try {
            await ctx.eatFood({ item: food.name, count: 1 });
          } catch (error) {
            notes.push(`进食失败：${error.message}`);
          }
        }
      }
      if (Number(bot.health) <= 6) {
        try {
          await ctx.retreatFrom(dragon);
        } catch (error) {
          throwIfInterrupted(ctx, '末地战斗');
          notes.push(`后撤失败：${error.message}`);
        }
        await sleepMs(ctx, 800);
        continue;
      }
    }

    const perched = isDragonPerched(dragon, bot);
    const distance = distanceToBot(ctx, dragon);
    if (perched !== lastPerched) {
      if (lastPerched && perchAttackUntil !== null) {
        unproductivePerches = perchHits > 0 ? 0 : unproductivePerches + 1;
      }
      lastPerched = perched;
      perchAttackUntil = null;
      perchHits = 0;
      log(ctx, perched ? '龙已降落' : '龙在飞行', {health: lastHealth, distance: Math.round(distance),
        dragon: copyPosition(dragon.position), bot: copyPosition(bot.entity.position)});
    }
    try {
      const ranged = ctx.findRangedWeapon?.();
      const canRecover = bot.food >= 18 || Boolean(ctx.findFoodForEating?.());
      if (!perched && distance < 13 && dragon.position.y - bot.entity.position.y < 5.5 && ctx.evadeDragon) {
        await ctx.evadeDragon(dragon);
        await sleepMs(ctx, 250);
        continue;
      }
      if (!perched && bot.food < 18 && distance >= 14) {
        const food = ctx.findFoodForEating?.();
        if (food && ctx.eatFood) await ctx.eatFood({ item: food.name, count: 1 });
      }
      if (bot.health < 18 && (perched || !ranged) && (canRecover || ranged) && ctx.evadeDragon) {
        await ctx.evadeDragon(dragon);
        if (bot.food < 20 && distanceToBot(ctx, dragon) >= 15 && !findEntity(ctx, 'area_effect_cloud', 10)) {
          const food = ctx.findFoodForEating?.();
          if (food && ctx.eatFood) await ctx.eatFood({ item: food.name, count: 1 });
        }
        await sleepMs(ctx, 500);
        continue;
      }
      if (perched) {
        if (await recoverSpentArrow(ctx, attemptedArrows)) {
          continue;
        } else if ((ranged && Number(ranged.arrows?.count) >= 4) || distance > 16 || perchHits >= 3 ||
            (perchAttackUntil !== null && Date.now() >= perchAttackUntil)) {
          await moveToDragonStagingPosition(ctx);
        } else {
          // 给走近和挥剑留几秒。过了这一轮的机会就撤回外圈，等下一次降落。
          perchAttackUntil ??= Date.now() + 12000;
          const detail = await strikePerchedDragon(ctx, dragon, combat);
          if (detail) {
            lastDetail = detail;
            perchHits++;
            perchAttackUntil = Math.min(perchAttackUntil, Date.now() + 4500);
          }
        }
      } else {
        if (ranged && typeof ctx.shootAt === 'function' && distance > 5 && distance <= 34) {
          const shot = await combat.ranged();
          if (!shot) notes.push('本次未确认可用的射击窗口');
        } else {
          if (!ranged) await ctx.equipWeapon?.();
          if (!ranged && unproductivePerches >= 2 && bot.health >= 18 && distance >= 16) {
            // 两次没够到，换到外圈另一侧，下一次降落时再寻找可站的位置。
            await moveToDragonStagingPosition(ctx, nextTurn);
            nextTurn = -nextTurn;
            unproductivePerches = 0;
          } else {
            await moveToDragonStagingPosition(ctx);
          }
        }
      }
    } catch (error) {
      throwIfInterrupted(ctx, '末地战斗');
      notes.push(`攻击失败：${error.message}`);
    }
    if (!dragonThreat(ctx)) await sleepMs(ctx, 350);
  }

  throwIfInterrupted(ctx, '末地战斗终态');
  if (!Number.isFinite(lastHealth)) throw new Error('战斗结束时没有观察到龙的生命值或新出现的返回门');
  const remaining = Math.max(1, Math.ceil(lastHealth));
  const error = new Error(
    `还差 ${remaining} 点血才能击杀末影龙` +
      (lastDetail ? `（${lastDetail}）` : '') +
      (notes.length ? `；${notes.slice(-3).join('，')}` : ''),
  );
  if (Number.isFinite(startingHealth) && lastHealth > 0 && startingHealth - lastHealth >= 1) {
    error.data = { dragon_progress: { started_health: startingHealth, remaining_health: lastHealth } };
  }
  const terminalDragon = findEntity(ctx, DRAGON_ENTITY, radius);
  const terminalHealth = dragonHealth(bot, terminalDragon);
  if (sameDragon && terminalDragon?.id === dragonId && startingHealth > 0 && terminalHealth > 0) {
    error.data = {
      ...error.data,
      dragon_window: {
        outcome: 'combat_window_elapsed', entity_id: dragonId, duration_s: timeoutMs / 1000,
        started_health: startingHealth, remaining_health: terminalHealth,
      },
    };
  }
  error.observed = combat.outcome('combat_budget_exhausted', '').observed;
  throw error;
}

// ------------------------------------------------------------------ 技能：返回主世界

async function leaveThroughFountain(ctx, portals, deadline) {
  const bot = botOf(ctx);
  const edges = [];
  for (const portal of portals) {
    for (const [dx, dz] of [[1,0],[-1,0],[0,1],[0,-1]]) {
      const rim = portal.offset(dx, 0, dz);
      if (bot.blockAt(rim, false)?.name === 'bedrock' && dryMiningFooting(bot, rim.offset(0, 1, 0))) {
        edges.push({rim, portal});
      }
    }
  }
  edges.sort((a, b) => a.rim.distanceTo(bot.entity.position) - b.rim.distanceTo(bot.entity.position));
  for (const {rim, portal} of edges) {
    if (Date.now() >= deadline) break;
    throwIfInterrupted(ctx, '进入返回门');
    const center = portal.offset(0.5, 0, 0.5);
    if (await crossPortalSurface(ctx, center, portal.y, OVERWORLD_DIMENSION)) return portal;
    const walkMs = Math.min(5000, Math.max(1, deadline - Date.now()));
    await withDryGroundMovement(bot, () => ctx.walkOnce(rim.x, rim.y + 1, rim.z, 0, walkMs), true);
    if (isExpectedDimension(ctx, OVERWORLD_DIMENSION)) return portal;
    if (bot.blockAt(portal, false)?.name === PORTAL_BLOCK &&
        await crossPortalSurface(ctx, center, portal.y, OVERWORLD_DIMENSION)) return portal;
  }
  return null;
}

async function returnHome(args, ctx) {
  throwIfInterrupted(ctx, '返回主世界');
  const bot = botOf(ctx);
  const dimension = currentDimension(ctx);
  if (isOverworldDimension(dimension)) {
    const position = bot.entity.position;
    return {
      detail: `已经在主世界 (${Math.floor(position.x)}, ${Math.floor(position.y)}, ${Math.floor(position.z)})`,
      status: 'succeeded',
    };
  }
  if (!isEndDimension(dimension)) {
    throw new Error(`当前在${dimensionLabel(dimension)}，这里没有回主世界的末地门`);
  }

  const timeoutMs = clampNumber(args.timeout_s, 60, 10, 180) * 1000;
  const deadline = Date.now() + timeoutMs;
  const position = bot.entity.position;
  if (Math.hypot(position.x, position.z) > 48) {
    try {
      await ctx.travelTo(0, Math.floor(position.y), 0, 6);
    } catch (error) {
      throwIfInterrupted(ctx, '返回主世界');
      log(ctx, '回中央祭坛失败', error.message);
    }
  }

  let portals = findBlockPositions(ctx, PORTAL_BLOCK, 48, 24);
  if (portals.length === 0) portals = findBlockPositions(ctx, PORTAL_BLOCK, 96, 24);
  // Java 1.21.1 会先播放龙的死亡动画，再生成中央返回门。
  const waitUntil = Math.min(deadline - 1000, Date.now() + 20000);
  while (!portals.length && Date.now() < waitUntil) {
    const dragon = findEntity(ctx, DRAGON_ENTITY, 96);
    if (dragon && dragonHealth(bot, dragon) > 0) break;
    await sleepMs(ctx, 400);
    throwIfInterrupted(ctx, '等待中央返回门');
    if (centralPortalState(bot) === true) portals = findBlockPositions(ctx, PORTAL_BLOCK, 96, 24);
  }
  if (portals.length === 0) {
    throw new Error('附近没有返回传送门，末影龙还活着时不会出现');
  }

  const origin = bot.entity.position;
  portals.sort((a, b) => origin.distanceTo(a) - origin.distanceTo(b));
  let portal;
  if (bot.world?.raycast && bot.pathfinder?.movements && ctx.walkOnce) {
    portal = await leaveThroughFountain(ctx, portals, deadline);
  } else if (await enterEndPortal(ctx, portals[0], OVERWORLD_DIMENSION, Math.max(1000, deadline - Date.now()))) {
    portal = portals[0];
  }
  if (!portal) throw new Error('沿返回门外沿尝试后仍没有回到主世界');
  const now = botOf(ctx).entity.position;
  return {
    detail:
      `从 (${Math.floor(portal.x)}, ${Math.floor(portal.y)}, ${Math.floor(portal.z)}) 的返回传送门回到主世界，` +
      `现在在 (${Math.floor(now.x)}, ${Math.floor(now.y)}, ${Math.floor(now.z)})`,
    status: 'succeeded',
  };
}

// ------------------------------------------------------------------ 导出

export const skills = {
  throw_eye: {
    description:
      '在主世界投掷末影之眼找要塞：只在实际观测到末地门框架时报告找到；眼在附近消失但没有框架时保留单次搜索上下文，可在安全检查后分段下探并逐段新扫描。',
    parameters: [
      { name: 'count', type: 'number', required: false, default: 3, description: '最多投几次，范围 1-12。' },
      { name: 'advance', type: 'number', required: false, default: 0, description: '每次投掷后朝眼飞的方向走多少格，0 表示原地投。' },
      { name: 'frame_radius', type: 'number', required: false, default: 24, description: '发现末地门框架的搜索半径，范围 8-64 格。' },
      { name: 'timeout_s', type: 'number', required: false, default: 180, description: '整个寻找过程的最长用时，范围 20-300 秒。' },
      { name: 'resume_search', type: 'object', required: false, default: null, description: 'Core 按先前回执恢复定位。沿已测方向实际前进后可在剩余预算内再次投眼，下探时沿用已有轨迹。' },
    ],
    handler: throwEye,
  },
  activate_end_portal: {
    description:
      '在要塞里激活末地门：找齐 12 个末地门框架，把背包里的末影之眼逐个放进去，确认末地门出现后走进去；缺眼或框架不齐会报出还差多少。',
    parameters: [
      { name: 'radius', type: 'number', required: false, default: DEFAULT_FRAME_RADIUS, description: '搜索末地门框架的半径，范围 8-64 格。' },
      { name: 'timeout_s', type: 'number', required: false, default: 120, description: '激活并进门的最长用时，范围 20-300 秒。' },
    ],
    handler: activateEndPortal,
  },
  fight_dragon: {
    description:
      '打末影龙：先打碎末地水晶阻止回血，再在龙停到中央祭坛时近战、在空中时用弓射；血量低会进食后撤，躲开龙息与火球，龙死后回报实际剩余血量。',
    parameters: [
      { name: 'radius', type: 'number', required: false, default: DEFAULT_DRAGON_RADIUS, description: '搜索末影龙与水晶的半径，范围 16-128 格。' },
      { name: 'timeout_s', type: 'number', required: false, default: 240, description: '整场战斗的最长用时，范围 30-280 秒。' },
    ],
    handler: fightDragon,
  },
  return_home: {
    description:
      '从末地返回主世界：走到中央祭坛的返回传送门并穿过去，确认维度切回主世界；龙还活着、传送门没出现时会说明原因。',
    parameters: [
      { name: 'timeout_s', type: 'number', required: false, default: 60, description: '走到传送门并完成传送的最长用时，范围 10-180 秒。' },
    ],
    handler: returnHome,
  },
};
