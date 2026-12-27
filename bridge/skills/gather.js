// 采集与挖矿模块：mine_collect / strip_mine / deep_mine / find_diamond。
// 模块契约见 docs/plans/SKILL_MODULE_CONTRACT.md。
// 本模块只使用 ctx 提供的能力，不 import mineflayer / pathfinder / 其它运行时依赖。
//
// 待接入（集成阶段补 ctx，或在本模块内已经兜底处理）：
// - 挖矿时没有“看手上工具耐久”的独立能力，这里直接读 ctx.bot.heldItem.durabilityUsed。
// - 填埋岩浆要靠背包里的圆石/泥土，这里用 ctx.countItem + ctx.placeBlock 组合。
// - 火把靠 ctx.countItem('torch') 盘点，缺货时用 ctx.craftItem 补；
//   如果 ctx 没有 craftItem，就只能在返回里说明缺什么。

import { findBlocksWithExploration, resourceCandidates } from '../resource_search.js';
import { besideDrop, dryFootCell, dryMiningFooting, dryNetherRoof, exposedMagmaCube, followDryGround, followDryGroundCells, followNetherPath, miningRouteExclusion, netherRouteExclusion, reachableDryGround, reachableNetherGround, walkDryCell, walkNetherCell, withDryGroundMovement } from '../dry_footing.js';
import { blockInReach } from '../pathfinder_control.js';
import { blazeBehindCover, COMBAT_SEARCH_HOSTILE_RADIUS, MINE_HOSTILE_RADIUS } from '../combat_encounter.js';
import { surfaceSkyLight, waterLike } from '../water_escape.js';
import { ironApproaches, ironFaceInReach, scanIron, supportsMiningFooting } from '../iron_approach.js';
import { scanLoadedBlockStates } from '../loaded_block_scan.js';
import { scanSurfaceLogs } from '../surface_wood_scan.js';
import { crossSurfaceWater, findSurfaceCrossing } from '../surface_crossing.js';
import { forwardCell } from './movement.js';
import { setImmediate as yieldToGame } from 'node:timers/promises';
import { executeHarvest } from '../harvest_task.js';
import { AIR_NAMES, CARDINAL_HEADINGS, PASSAGE_STONE, blockAtPos, findGravelWorksite, isHazardBlock,
  isAirBlock, isLavaBlock, isPassableBlock, isWaterBlock, offsetPos, safeStairOpening, toVec3 } from '../mining_site.js';
import { inspectOverworldMiningStep } from '../overworld_mining_exits.js';

export { findGravelWorksite, isAirBlock, isHazardBlock, isLavaBlock, isPassableBlock, isWaterBlock, offsetPos } from '../mining_site.js';

// 掉落在这一格之外的掉落物就算离得太远，捡不到。
const COLLECT_DROP_RANGE = 6;
const STONE_RESERVE_MISS_LIMIT = 3;
// 挖方块的有效距离：超过这个距离就必须先走过去。
const MINE_REACH = 4.5;
// 挖矿途中血量低于这个值就中止。
const LOW_HEALTH = 8;
const SURFACE_HEIGHT_OFFSETS = [0, 1, -1, 2, -2, 3, -3, 4, -4, 5, -5, 6, -6, 7, -7, 8, -8];
// 火把间隔：每挖多少格放一个。
const TORCH_INTERVAL = 8;
// 钻石矿的两种 id，普通钻石矿在深层是 deepslate_diamond_ore。
const DIAMOND_ORES = ['diamond_ore', 'deepslate_diamond_ore'];
const DIAMOND_PICKAXES = new Set(['iron_pickaxe', 'diamond_pickaxe', 'netherite_pickaxe']);
const PASSAGE_ORE_DROPS = new Map([
  ['iron_ore', 'raw_iron'], ['deepslate_iron_ore', 'raw_iron'],
  ...DIAMOND_ORES.map(name => [name, 'diamond']),
]);
const NEARBY_ORE_REACH = 3;
const NEARBY_ORE_BUDGET = 8;
const NETHER_PASSAGE_STONE = new Set(['netherrack', 'basalt', 'smooth_basalt', 'blackstone', 'soul_sand', 'soul_soil']);
const OVERWORLD_LOGS = ['oak', 'spruce', 'birch', 'jungle', 'acacia', 'dark_oak', 'mangrove', 'cherry'].map(name => `${name}_log`);
// 深层必须躲开的两类洞穴怪。
const DEEP_DANGER_MOBS = new Set(['enderman', 'ghast']);

// 绕行时能选的 8 个朝向：先四个正方向，再四个斜方向。
const ALL_HEADINGS = [
  ...CARDINAL_HEADINGS,
  { x: 1, z: 1, name: 'south-east' },
  { x: -1, z: 1, name: 'south-west' },
  { x: -1, z: -1, name: 'north-west' },
  { x: 1, z: -1, name: 'north-east' },
];

// ---------------------------------------------------------------------------
// 纯逻辑：坐标计算与方块判定，可以脱离游戏单独测试
// ---------------------------------------------------------------------------

// 坐标计算：把实体位置取整成脚下的那一格。
export function floorPos(pos, bot = null) {
  if (bot && typeof pos.floored === 'function') pos = dryFootCell(bot, pos);
  return { x: Math.floor(pos.x), y: Math.floor(pos.y), z: Math.floor(pos.z) };
}

// 坐标计算：两点之间的三维距离。
export function distanceBetween(left, right) {
  return Math.hypot(left.x - right.x, left.y - right.y, left.z - right.z);
}

// 坐标展示：统一写成 (x, y, z)。
export function formatPosition(pos) {
  return `(${pos.x}, ${pos.y}, ${pos.z})`;
}

// 坐标计算：沿朝向排一条巷道的落点。
export function planTunnelPoints(start, direction, length) {
  const points = [];
  const total = Math.max(0, Math.floor(length));
  for (let step = 1; step <= total; step += 1) {
    points.push(offsetPos(start, direction.x * step, 0, direction.z * step));
  }
  return points;
}

// 方块判定：是不是钻石矿（普通矿与深层变体都要认）。
export function isDiamondOre(name) {
  return DIAMOND_ORES.includes(String(name || ''));
}

// 物品 id 换名字。registry.items 是按 id 建的索引。
export function itemNameById(registry, id) {
  const entry = registry?.items?.[id];
  if (entry?.name) return entry.name;
  for (const candidate of Object.values(registry?.itemsByName || {})) {
    if (candidate.id === id) return candidate.name;
  }
  return '';
}

// 方块挖掉之后掉什么。石头掉圆石，钻石矿掉钻石，原木还是原木。
// 掉落物在 minecraft-data 里是物品 id，这里换成物品名。
export function dropItemName(registry, blockEntry, fallback) {
  const dropId = blockEntry?.drops?.[0];
  if (Number.isFinite(dropId)) {
    const name = itemNameById(registry, dropId);
    if (name) return name;
  }
  return fallback;
}

// Mineflayer 的 yaw 0 朝北，正 π/2 朝西。
export function directionFromYaw(yaw) {
  const angle = Number(yaw);
  if (!Number.isFinite(angle)) return null;
  const {dx, dz} = forwardCell(angle);
  return CARDINAL_HEADINGS.find(h => h.x === dx && h.z === dz);
}

// 朝向换算：按名字取朝向。
export function directionFromName(name) {
  const key = String(name || '').toLowerCase();
  return CARDINAL_HEADINGS.find((heading) => heading.name === key) || null;
}

// 安全走廊判定：头顶 2 格与前方 1 格都要能站人/能走。
// 这是继续往前挖的前置条件，不满足就不能挖。
export function isSafeCorridor(bot, pos, direction) {
  const heading = direction || directionFromYaw(bot?.entity?.yaw);
  if (!heading) return false;
  const head = blockAtPos(bot, offsetPos(pos, 0, 1, 0));
  const headTop = blockAtPos(bot, offsetPos(pos, 0, 2, 0));
  const front = blockAtPos(bot, offsetPos(pos, heading.x, 0, heading.z));
  return isPassableBlock(head) && isPassableBlock(headTop) && isPassableBlock(front);
}

// 危险扫描：前方那一列与脚下几格里的岩浆和水。
// ahead 是往前看几格，down 是前方那一列往下看几格，below 是脚下垂直看几格。
export function scanHazards(bot, pos, direction, options = {}) {
  const ahead = options.ahead ?? 1;
  const down = options.down ?? 2;
  const below = options.below ?? 3;
  const heading = direction || { x: 0, z: 0 };
  const lava = [];
  const water = [];
  const push = (list, block, fallback) => {
    list.push(
      block.position
        ? { x: block.position.x, y: block.position.y, z: block.position.z, name: block.name }
        : { ...fallback, name: block.name },
    );
  };
  for (let step = 1; step <= ahead; step += 1) {
    for (let dy = 0; dy >= -down; dy -= 1) {
      const at = offsetPos(pos, heading.x * step, dy, heading.z * step);
      const block = blockAtPos(bot, at);
      if (isLavaBlock(block)) push(lava, block, at);
      else if (isWaterBlock(block)) push(water, block, at);
    }
  }
  for (let depth = 1; depth <= below; depth += 1) {
    const under = offsetPos(pos, 0, -depth, 0);
    const underBlock = blockAtPos(bot, under);
    if (isLavaBlock(underBlock)) push(lava, underBlock, under);
    else if (isWaterBlock(underBlock)) push(water, underBlock, under);
    const aheadUnder = offsetPos(pos, heading.x, -depth, heading.z);
    const aheadBlock = blockAtPos(bot, aheadUnder);
    if (isLavaBlock(aheadBlock)) push(lava, aheadBlock, aheadUnder);
    else if (isWaterBlock(aheadBlock)) push(water, aheadBlock, aheadUnder);
  }
  return { lava, water };
}

// 选一个能走的朝向：优先用 preferred，其次按 8 个方向依次试。
// 头顶是岩浆水、前方有岩浆的朝向一律跳过。
// 前方那一格是石头是可以挖的，所以这里不要求前方已经是空气；
// 严格的“头顶 2 格与前方 1 格是空气”由 isSafeCorridor 在走进那一格之前把关。
export function pickSafeHeading(bot, pos, options = {}) {
  const exclude = new Set(options.exclude || []);
  const tried = new Set();
  const candidates = [];
  if (options.preferred) candidates.push(options.preferred);
  for (const heading of ALL_HEADINGS) candidates.push(heading);
  for (const heading of candidates) {
    if (!heading || tried.has(heading.name)) continue;
    tried.add(heading.name);
    if (exclude.has(heading.name)) continue;
    const head = blockAtPos(bot, offsetPos(pos, 0, 1, 0));
    const headTop = blockAtPos(bot, offsetPos(pos, 0, 2, 0));
    if (isHazardBlock(head) || isHazardBlock(headTop)) continue;
    const hazards = scanHazards(bot, pos, heading, {
      ahead: options.ahead ?? 2,
      down: options.down ?? 1,
      below: options.below ?? 0,
    });
    if (hazards.lava.length > 0) continue;
    return heading;
  }
  return null;
}

// 采集结果描述：把“挖完没掉”的几种原因说清楚。
// hazard: 'lava' | 'water'；distance: 掉落物离多远；reach: 捡拾范围。
export function classifyDropOutcome(state = {}) {
  if (state.hazard === 'lava') return '掉落物掉进岩浆，没有捡到';
  if (state.hazard === 'water') return '掉落物掉进水里，没有捡到';
  if (typeof state.distance === 'number' && typeof state.reach === 'number' && state.distance > state.reach) {
    return `掉落物距离 ${state.distance.toFixed(1)} 格，太远没有捡到`;
  }
  if (typeof state.distance === 'number') return '观察到了掉落物，未能拾取';
  if (state.toolBroken) return '挖掉了但没有掉落物，工具耐久已经耗尽';
  if (state.playerNearby) {
    const who = state.playerName ? `${state.playerName} ` : '';
    return `挖掉了但没有掉落物，可能被附近的${who}捡走了`;
  }
  return '挖掉了但未观察到掉落物';
}

// 数量不足时的中文描述，必须带“还差”或“没有”，方便 Core 侧分类。
export function summarizeShortage(gained, need, label) {
  if (gained <= 0) return `没有拿到${label}`;
  const missing = Math.max(0, need - gained);
  return `只拿到 ${gained} 个${label}，还差 ${missing} 个`;
}

// ---------------------------------------------------------------------------
// 内部辅助
// ---------------------------------------------------------------------------

function clampInt(value, fallback, min, max) {
  if (value === undefined || value === null || value === '') return fallback;
  const number = Math.floor(Number(value));
  if (!Number.isFinite(number)) return fallback;
  return Math.min(Math.max(number, min), max);
}

function requireConnected(ctx) {
  const bot = ctx.bot;
  if (!bot || !bot.entity) throw new Error('与 Minecraft 的连接已断开，采集中止');
  checkInterrupted(ctx);
}

function checkInterrupted(ctx) {
  if (ctx.interrupted) throw new Error('挖矿被取消：收到新的指令或动作超时');
  ctx.actionToken?.assertCurrent?.();
  if (ctx.harvestTask && !ctx.harvestTask.identityCurrent()) throw new Error('采集的世界或会话已经变化');
}

// 低血就停，不继续往危险里走。
function checkHealth(ctx, limit = LOW_HEALTH) {
  const health = Number(ctx.bot?.health);
  if (!Number.isFinite(health)) return;
  if (health <= limit) {
    const error = new Error(`血量不足（血量 ${health}），已中止采集`);
    error.data = {reason: 'low_health', health, minimum_health: limit};
    throw error;
  }
}

function checkNearbyHostiles(ctx, detail, radius = MINE_HOSTILE_RADIUS) {
  if (typeof ctx.nearbyHostiles !== 'function') return;
  const hostiles = ctx.nearbyHostiles(radius);
  if (hostiles.length > 0) {
    const names = hostiles.map((hostile) => hostile.name).join('、');
    const error = new Error(detail || `附近 ${radius} 格内有敌对生物（${names}），停止采矿`);
    error.data = {phase: 'safe_stop', reason: 'nearby_hostiles', hostiles};
    throw error;
  }
}

function blockLabelOf(ctx, name) {
  if (typeof ctx.blockLabel === 'function') return ctx.blockLabel(name);
  return String(name);
}

// 掉落物是物品，用物品名；找不到物品标签就退回方块标签。
function itemLabelOf(ctx, name, fallback) {
  if (typeof ctx.itemLabel === 'function') {
    const label = ctx.itemLabel(name);
    if (label && label !== name) return label;
  }
  if (typeof ctx.blockLabel === 'function') {
    const label = ctx.blockLabel(name);
    if (label && label !== name) return label;
  }
  return fallback || String(name);
}

function registryOf(ctx) {
  return ctx.registry || ctx.bot?.registry || null;
}

function blockProperties(block) {
  if (typeof block?.getProperties === 'function') {
    try {
      return block.getProperties();
    } catch {
      return {};
    }
  }
  return block?._properties || {};
}

function isSourceFluid(block) {
  const level = Number(blockProperties(block).level ?? block?.metadata);
  return Number.isFinite(level) && level === 0;
}

function findFluidSources(ctx, name, range, count = 64, accepts = () => true) {
  const bot = ctx.bot;
  const entry = registryOf(ctx)?.blocksByName?.[name];
  if (!entry || typeof bot.findBlocks !== 'function') return [];
  let positions = [];
  const usable = block => block?.name === name && isSourceFluid(block) && accepts(block.position);
  try {
    positions = bot.findBlocks({matching: entry.id, maxDistance: range, count, useExtraInfo: usable});
  } catch {
    return [];
  }
  return positions.filter(position => usable(blockAtPos(bot, position)));
}

function fluidSearchState() {
  return { steps: 0, heading: Math.random() * Math.PI * 2, scanned: false, excluded: new Set(), visited: new Set() };
}

async function searchFluidSources(ctx, name, range, state = fluidSearchState(), loadedOnly = false) {
  return findBlocksWithExploration(ctx, null, range, 64, (excludedCount) =>
    findFluidSources(ctx, name, range, Math.min(256, 64 + excludedCount),
      position => name !== 'lava' || obsidianHasSolidBase(ctx.bot, position)).filter((position) =>
      !state.excluded.has(`${position.x},${position.y},${position.z}`),
    ),
    state,
    () => loadedOnly,
  );
}

function findInventoryItem(ctx, name) {
  return ctx.bot.inventory?.items?.().find((item) => item.name === name) || null;
}

async function waitForItemChange(ctx, itemName, previousCount, direction, timeoutMs = 1500) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    checkInterrupted(ctx);
    const current = ctx.countItem(itemName);
    if (direction === 'increase' ? current > previousCount : current < previousCount) return current;
    await ctx.sleep(100);
  }
  return ctx.countItem(itemName);
}

async function useBucketOn(ctx, bucketName, block, face = null, aim = null) {
  const bot = ctx.bot;
  const bucket = findInventoryItem(ctx, bucketName);
  if (!bucket) throw new Error(`背包里没有${bucketName === 'bucket' ? '空桶' : '水桶'}`);
  await bot.equip(bucket, 'hand');
  checkInterrupted(ctx);
  if (typeof bot.activateItem === 'function' && typeof bot.lookAt === 'function') {
    // Java 桶使用物品的射线拾取液体源，视线落在指定方块或倾倒面上。
    const hit = aim || block.position.offset(0.5 + (face?.x || 0) * 0.5, 0.5 + (face?.y || 0) * 0.5, 0.5 + (face?.z || 0) * 0.5);
    await bot.lookAt(hit, true);
    checkInterrupted(ctx);
    bot.activateItem();
  } else {
    await bot.activateBlock(block, face || undefined);
  }
  await ctx.sleep(250);
  if (typeof ctx.syncInventory === 'function') await ctx.syncInventory();
}

async function moveNearBlock(ctx, position, action, {
  needsSight = false, acceptsFeet = () => true, guarded = false,
} = {}) {
  const bot = ctx.bot;
  if (guarded && typeof bot.setControlState === 'function' && typeof bot.look === 'function') {
    const holds = feet => dryMiningFooting(bot, feet) && !besideDrop(bot, feet);
    const check = () => {
      checkInterrupted(ctx);
      checkHealth(ctx, 12);
      checkNearbyHostiles(ctx, '', COMBAT_SEARCH_HOSTILE_RADIUS);
    };
    const canWork = feet => {
      const standing = feet.offset(0.5, 0, 0.5);
      if (!acceptsFeet(feet) || !holds(feet) || distanceBetween(standing, position) > MINE_REACH) return false;
      if (!needsSight || !bot.world?.raycast) return true;
      const block = blockAtPos(bot, position);
      return block?.name === 'water' ? Boolean(sourceBucketAim(bot, position, standing)) : blockInReach(bot, block, standing);
    };
    check();
    const from = dryFootCell(bot, bot.entity.position);
    if (bot.entity.onGround === true && canWork(from)) return;
    if (bot.entity.onGround === true && dryMiningFooting(bot, from)) {
      // 哪怕目标很近，也只走经过逐格核对的干路。排除容易被一箭推落的边缘。
      const radius = Math.min(44, Math.abs(from.x - position.x) + Math.abs(from.z - position.z) + 8);
      const route = await reachableDryGround(ctx, 1600, radius, false, false, -Infinity, false, null, true,
        {destination: position, accept: canWork, allowStep: (_, to) => holds(to)});
      if (route.target && await followDryGroundCells(ctx, route.parents, route.target, check, null, (_, to) => {
        check();
        return holds(to);
      }) === 'reached' && bot.entity.onGround === true && canWork(dryFootCell(bot, bot.entity.position))) return;
    }
    throw new Error(`没有连通且远离落差的干地可以接近${action}`);
  }
  if (bot.pathfinder?.movements && typeof ctx.walkOnce === 'function') {
    const origin = bot.entity.position;
    const usable = () => acceptsFeet(bot.entity.position.floored()) && dryMiningFooting(bot, bot.entity.position) && distanceBetween(bot.entity.position, position) <= MINE_REACH &&
      (!needsSight || !bot.canSeeBlock || bot.canSeeBlock(blockAtPos(bot, position)));
    if (usable()) return;
    const banks = [];
    for (const dir of CARDINAL_HEADINGS) {
      for (const dy of [0, 1, -1]) {
        for (const offset of [1, 2]) {
          const feet = position.offset(dir.x * offset, dy, dir.z * offset);
          if (acceptsFeet(feet) && dryMiningFooting(bot, feet)) banks.push(feet);
        }
      }
    }
    banks.sort((a, b) => a.distanceTo(origin) - b.distanceTo(origin));
    for (const feet of banks.slice(0, needsSight ? 5 : 2)) {
      const outcome = await ctx.walkOnce(feet.x, feet.y, feet.z, 0, 12000);
      checkInterrupted(ctx);
      if (outcome === 'cancelled') throw new Error(`${action}被取消`);
      if (usable()) return;
    }
    throw new Error(`没有可安全接触${action}的干燥岸边`);
  }
  if (distanceBetween(bot.entity.position, position) <= MINE_REACH) return;
  if (typeof ctx.travelToBlock !== 'function') throw new Error(`没有靠近${action}的寻路能力`);
  const outcome = await ctx.travelToBlock(position, 30000);
  checkInterrupted(ctx);
  if (outcome === 'cancelled') throw new Error(`${action}被取消`);
  if (outcome === 'low_health') throw new Error(`血量不足，已停止${action}`);
  if (outcome !== 'reached' || distanceBetween(bot.entity.position, position) > MINE_REACH) {
    throw new Error(`无法安全靠近${action}位置 ${formatPosition(position)}`);
  }
}

async function fillWaterBucket(args, ctx) {
  return withDryMiningMovement(ctx, () => fillWaterFromBank(args, ctx));
}

const castingWater = new WeakMap();

function sourceBucketAim(bot, position, feet = bot.entity.position) {
  const eye = feet.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  const inset = offset => Math.max(0.1, Math.min(0.9, offset));
  const targets = [position.offset(0.5, 0.5, 0.5), position.offset(inset(eye.x - position.x), 0.55, inset(eye.z - position.z))];
  return targets.find(target => {
    const ray = target.minus(eye);
    const reach = ray.norm();
    if (reach > MINE_REACH) return false;
    if (!reach || !bot.world?.raycast || typeof bot.activateItem !== 'function' || typeof bot.lookAt !== 'function') return true;
    const hit = bot.world.raycast(eye, ray.scaled(1 / reach), reach);
    return !hit || hit.position.equals(position);
  });
}

async function reclaimCastingWater(ctx) {
  const bot = ctx.bot;
  const recorded = castingWater.get(bot);
  if (!recorded || recorded.world !== bot.world || recorded.dimension !== bot.game?.dimension) return false;
  const position = recorded.position;
  const observed = () => {
    const block = blockAtPos(bot, position);
    return block?.name === 'water' && isSourceFluid(block) ? block : null;
  };
  if (!observed()) return false;
  requireConnected(ctx);
  checkHealth(ctx);
  checkNearbyHostiles(ctx, '附近有敌对生物，停止取回浇铸水源');
  if (!sourceBucketAim(bot, position) && dryMiningFooting(bot, bot.entity.position)
      && bot.pathfinder?.movements && typeof ctx.walkOnce === 'function') {
    const {here, points, parents} = await reachableDryGround(ctx, 160, 8);
    const bank = points.filter(feet => sourceBucketAim(bot, position, feet.offset(0.5, 0, 0.5)))
      .sort((a, b) => here.distanceTo(a) - here.distanceTo(b))[0];
    if (!bank || await withDryGroundMovement(bot, () => followDryGround(ctx, parents, bank,
      () => checkInterrupted(ctx)), true) !== 'reached') return false;
    if (!dryMiningFooting(bot, bot.entity.position)) return false;
  }
  const source = observed();
  const aim = sourceBucketAim(bot, position);
  if (!source || !aim) return false;
  checkNearbyHostiles(ctx, '换位后发现敌对生物，停止取回浇铸水源');
  const before = ctx.countItem('water_bucket');
  await useBucketOn(ctx, 'bucket', source, null, aim);
  if (await waitForItemChange(ctx, 'water_bucket', before, 'increase') <= before) return false;
  castingWater.delete(bot);
  ctx.log?.('已收回浇铸水源', formatPosition(position));
  return true;
}

async function nearbyShoreSources(ctx, range) {
  const { bot } = ctx;
  if (!bot.pathfinder?.movements) return [];
  const origin = bot.entity.position.floored();
  const found = [];
  // 最近的几百格水可能全在脚下的含水层。按水平环带找同高度的水面，每批让出事件循环。
  const heights = [0, -1, 1, -2, 2, -3, 3, -4, 4, -5, 5, -6, 6, -7, -8];
  for (let radius = 1; radius <= range; radius += 2) {
    checkInterrupted(ctx);
    for (let d = -radius; d <= radius; d += 2) {
      for (const [dx, dz] of [[d, radius], [d, -radius], [radius, d], [-radius, d]]) {
        for (const dy of heights) {
          const pos = origin.offset(dx, dy, dz);
          const water = blockAtPos(bot, pos);
          if (water?.name !== 'water' || !isSourceFluid(water) || !isAirBlock(blockAtPos(bot, pos.offset(0, 1, 0)))) continue;
          if (CARDINAL_HEADINGS.some(({ x, z }) => [0, 1, -1].some(h => dryMiningFooting(bot, pos.offset(x, h, z))))) found.push(pos);
          break;
        }
      }
      if ((d + radius) % 16 === 0) await yieldToGame();
    }
    if (found.length >= 4) break;
  }
  return found;
}

async function fillWaterFromBank(args, ctx) {
  requireConnected(ctx);
  if (ctx.countItem('water_bucket') > 0) {
    return { detail: `背包已有水桶 ${ctx.countItem('water_bucket')} 个`, status: 'succeeded' };
  }
  if (ctx.countItem('bucket') < 1) throw new Error('需要一个空桶才能装水');
  if (await reclaimCastingWater(ctx)) {
    return {detail: '用空桶收回先前放下的浇铸水源', status: 'succeeded'};
  }
  const range = clampInt(args.range, 32, 4, 64);
  const searchState = fluidSearchState();
  const failures = [];
  let shores = await nearbyShoreSources(ctx, range);
  while (true) {
    const sources = shores.length ? shores : await searchFluidSources(ctx, 'water', range, searchState);
    shores = [];
    if (!sources.length) break;
    for (const [index, position] of sources.entries()) {
      const key = `${position.x},${position.y},${position.z}`;
      if (searchState.excluded.has(key)) continue;
      searchState.excluded.add(key);
      if (index % 8 === 7) await ctx.sleep(1);
      requireConnected(ctx);
      checkHealth(ctx);
      if (ctx.bot.pathfinder?.movements && !isAirBlock(blockAtPos(ctx.bot, position.offset(0, 1, 0)))) continue;
      try {
        await moveNearBlock(ctx, position, '取水', {needsSight: true, guarded: args.guarded === true});
        const block = blockAtPos(ctx.bot, position);
        if (block?.name !== 'water' || !isSourceFluid(block)) {
          failures.push(`${formatPosition(position)} 已不是静止水源`);
          continue;
        }
        const before = ctx.countItem('water_bucket');
        await useBucketOn(ctx, 'bucket', block);
        const after = await waitForItemChange(ctx, 'water_bucket', before, 'increase');
        if (after > before) {
          return { detail: `从水源 ${formatPosition(position)} 装满水桶`, status: 'succeeded' };
        }
        failures.push(`${formatPosition(position)} 交互后背包没有水桶`);
      } catch (error) {
        checkInterrupted(ctx);
        if (error.data?.reason === 'nearby_hostiles' || error.data?.reason === 'low_health') throw error;
        failures.push(`${formatPosition(position)} ${error.message}`);
      }
    }
  }
  if (!failures.length) throw new Error(`附近 ${range} 格内没有已加载的静止水源`);
  throw new Error(`没有装到水：${failures.slice(-4).join('；')}`);
}

function castingFace(bot, lava) {
  const above = lava.offset(0, 1, 0);
  if (!isAirBlock(blockAtPos(bot, above))) return null;
  const supports = [[above.offset(0, 1, 0), above]];
  for (const { x, z } of CARDINAL_HEADINGS) {
    supports.push([above.offset(x, 0, z), above]);
    supports.push([lava.offset(x, 0, z), above.offset(x, 0, z)]);
  }
  const feet = bot.entity.position.floored();
  const eye = bot.entity.position.offset(0, 1.62, 0);
  for (const [position, water] of supports) {
    const block = blockAtPos(bot, position);
    if (block?.boundingBox !== 'block' || !isAirBlock(blockAtPos(bot, water)) || water.equals(feet)) continue;
    const face = water.minus(position);
    const hit = position.offset(0.5 + face.x / 2, 0.5 + face.y / 2, 0.5 + face.z / 2);
    const ray = hit.minus(eye);
    const reach = ray.norm();
    if (reach > MINE_REACH || ray.dot(face) >= 0) continue;
    if (bot.world?.raycast && !bot.world.raycast(eye, ray.scaled(1 / reach), reach + 0.02)?.position.equals(position)) continue;
    return { block, face, water };
  }
  return null;
}

function obsidianHasSolidBase(bot, position) {
  const base = blockAtPos(bot, position.offset(0, -1, 0));
  return base?.boundingBox === 'block' && !isHazardBlock(base);
}

function obsidianOpeningIsDry(bot, position) {
  return obsidianHasSolidBase(bot, position) &&
    [position.offset(0, 1, 0), ...CARDINAL_HEADINGS.map(({x, z}) => position.offset(x, 0, z))]
      .every(point => {
        const block = blockAtPos(bot, point);
        return block && !isHazardBlock(block);
      });
}

function castingTrace(bot, eye, aim, {ignore = [], sources = false} = {}) {
  const ray = aim.minus(eye);
  const reach = ray.norm();
  if (!reach || reach > MINE_REACH) return null;
  return bot.world.raycast(eye, ray.scaled(1 / reach), reach + 0.01, (block, iterator) => {
    if (ignore.some(position => position.equals(block.position))) return false;
    if (sources && isHazardBlock(block) && isSourceFluid(block)) {
      return !!iterator.intersect([[0, 0, 0, 1, 0.875, 1]], block.position);
    }
    return !!iterator.intersect(block.shapes, block.position);
  });
}

function enclosedCastingMold(bot, water, cast) {
  const solid = position => {
    const block = blockAtPos(bot, position);
    return block?.boundingBox === 'block' &&
      (PASSAGE_STONE.has(block.name) || ['bedrock', 'obsidian'].includes(block.name));
  };
  return [water, cast].every(p => solid(p.offset(0, -1, 0)) &&
    [1, 2].every(y => AIR_NAMES.has(blockAtPos(bot, p.offset(0, y, 0))?.name)) &&
    CARDINAL_HEADINGS.every(({x, z}) => {
      const neighbor = p.offset(x, 0, z);
      return neighbor.equals(water) || neighbor.equals(cast) || solid(neighbor);
    }));
}

export function findObsidianMold(bot, feet = bot.entity.position, required = null) {
  const ground = feet.floored().offset(0, -1, 0);
  const eye = feet.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  const stone = position => PASSAGE_STONE.has(blockAtPos(bot, position)?.name);
  const candidates = [];
  // 用掉两格围岩的凹槽，四边与底下仍是实心。人在原来的干地操作。
  for (let x = -3; x <= 3; x++) for (let z = -3; z <= 3; z++) {
    const water = ground.offset(x, 0, z);
    for (const {x: dx, z: dz} of CARDINAL_HEADINGS) {
      const cast = water.offset(dx, 0, dz);
      if (required && (!required.water.equals(water) || !required.cast.equals(cast))) continue;
      const cells = [water, cast];
      if (cells.some(p => p.equals(ground) || (!stone(p) && !AIR_NAMES.has(blockAtPos(bot, p)?.name))) ||
          !enclosedCastingMold(bot, water, cast)) continue;
      if (!cells.every(p => {
        if (stone(p) && !castingTrace(bot, eye, p.offset(0.5, 1, 0.5))?.position.equals(p)) return false;
        const floor = castingTrace(bot, eye, p.offset(0.5, 0, 0.5), {ignore: cells});
        return floor?.position.equals(p.offset(0, -1, 0));
      })) continue;
      candidates.push({water, cast});
    }
  }
  return candidates.sort((a, b) => ground.distanceTo(a.water) + ground.distanceTo(a.cast) -
    ground.distanceTo(b.water) - ground.distanceTo(b.cast))[0];
}

function lavaSourceAim(bot, position, feet = bot.entity.position) {
  const block = blockAtPos(bot, position);
  if (block?.name !== 'lava' || !isSourceFluid(block)) return null;
  const eye = feet.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  return [position.offset(0.5, 0.75, 0.5), position.offset(
    Math.max(0.1, Math.min(0.9, eye.x - position.x)), 0.8,
    Math.max(0.1, Math.min(0.9, eye.z - position.z)),
  )].find(aim => castingTrace(bot, eye, aim, {sources: true})?.position.equals(position));
}

function checkTransportFooting(ctx) {
  requireConnected(ctx);
  checkInterrupted(ctx);
  checkHealth(ctx, LOW_HEALTH + 2);
  checkNearbyHostiles(ctx, '附近有敌对生物，停止搬运岩浆');
  if (!dryMiningFooting(ctx.bot, ctx.bot.entity.position)) throw new Error('搬运浇铸失去干地站位');
}

async function finishTransportedObsidian(ctx, work) {
  const {bot} = ctx;
  const {position: water, cast} = work;
  checkTransportFooting(ctx);
  const cell = blockAtPos(bot, cast);
  const source = blockAtPos(bot, water);
  if (!enclosedCastingMold(bot, water, cast) || source?.name !== 'water' || !isSourceFluid(source) ||
      !(AIR_NAMES.has(cell?.name) || cell?.name === 'water' && !isSourceFluid(cell))) {
    throw new Error('围挡、备用水源或待浇铸格已变化');
  }
  const solid = blockAtPos(bot, cast.offset(0, -1, 0));
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  if (!castingTrace(bot, eye, cast.offset(0.5, 0, 0.5))?.position.equals(solid.position)) {
    throw new Error('浇铸格底面已无法安全瞄准');
  }
  const beforePour = ctx.countItem('bucket');
  const beforeLava = ctx.countItem('lava_bucket');
  await useBucketOn(ctx, 'lava_bucket', solid, cast.minus(solid.position));
  if (await waitForItemChange(ctx, 'bucket', beforePour, 'increase') <= beforePour ||
      ctx.countItem('lava_bucket') >= beforeLava || blockAtPos(bot, cast)?.name !== 'obsidian') {
    throw new Error('搬运浇铸未同时确认黑曜石和空桶');
  }
  if (!await reclaimCastingWater(ctx)) {
    const error = new Error(`没有成功收回围挡内的水源 ${formatPosition(water)}`);
    error.data = {reason: 'casting_water_not_reclaimed', source: {x: water.x, y: water.y, z: water.z}};
    throw error;
  }
  // 取回水后等槽内余水消退，交给已有干地采集并以背包验收。
  for (let tick = 0; tick < 12; tick++) {
    checkTransportFooting(ctx);
    if (obsidianOpeningIsDry(bot, cast)) return cast;
    await ctx.sleep(200);
  }
  throw new Error('已搬运浇铸黑曜石，围挡内余水还未退去');
}

async function resumeTransportedObsidian(ctx) {
  const {bot} = ctx;
  const work = castingWater.get(bot);
  if (!work?.cast || work.world !== bot.world || work.dimension !== bot.game?.dimension ||
      ctx.countItem('lava_bucket') <= work.lavaBefore) return;
  checkTransportFooting(ctx);
  if (!bot.entity.position.floored().equals(work.station)) {
    const {parents} = await reachableDryGround(ctx, 400, 24);
    if (!parents.has(work.station.toString()) || await followDryGround(ctx, parents, work.station,
      () => checkTransportFooting(ctx)) !== 'reached') throw new Error('仍携带装好的岩浆，但回不到原围挡');
  }
  await finishTransportedObsidian(ctx, work);
}

async function castTransportedObsidian(ctx, range) {
  const {bot} = ctx;
  if (!bot.world?.raycast || typeof bot.activateItem !== 'function' || typeof bot.lookAt !== 'function') return null;
  const validate = () => checkTransportFooting(ctx);
  const sources = findFluidSources(ctx, 'lava', range, 64, p => isLavaBlock(blockAtPos(bot, p.offset(0, -1, 0))));
  if (!sources.length || !dryMiningFooting(bot, bot.entity.position)) return null;
  const canWalk = bot.pathfinder?.movements && typeof ctx.walkOnce === 'function';
  const stationary = bot.entity.position.floored();
  const centered = point => point.offset(0.5, 0, 0.5);
  const routeFrom = position => reachableDryGround(ctx, 400, 32, false, false, -Infinity, false, position);
  const routeHas = (route, point) => route.here.equals(point) || route.parents.has(point.toString());
  const walk = async (route, point) => {
    if (await followDryGround(ctx, route.parents, point, validate) !== 'reached') {
      validate();
      throw new Error('岩浆源和浇铸坑之间的干地路线中断');
    }
    validate();
  };
  const approach = canWalk ? await routeFrom(stationary) : {here: stationary, points: [], parents: new Map()};
  let work;
  let visibleBanks = 0;
  for (const bank of [approach.here, ...approach.points]) {
    const source = sources.find(point => lavaSourceAim(bot, point, centered(bank)));
    if (!source) continue;
    visibleBanks += 1;
    const fromBank = bank.equals(approach.here) ? approach : await routeFrom(bank);
    // 浇铸坑可以在同一条干地回程上，不要求取桶时能同时看见坑底。
    for (const [index, station] of [bank, ...fromBank.points].slice(0, 40).entries()) {
      if (index % 12 === 0) {
        await yieldToGame();
        validate();
      }
      if (!routeHas(approach, station)) continue;
      const mold = findObsidianMold(bot, centered(station));
      if (!mold) continue;
      // 先证明回程不把要挖掉的两格用作支撑。
      let step = station;
      while (step && ![mold.water, mold.cast].some(cell => step.equals(cell.offset(0, 1, 0)))) {
        if (step.equals(bank)) {
          work = {source, bank, station, ...mold};
          break;
        }
        step = fromBank.parents.get(step.toString());
      }
      if (work) break;
    }
    if (work || visibleBanks >= 8) break;
  }
  if (!work) {
    const error = new Error(`已观察到 ${sources.length} 个深层静止岩浆源；检查了 ${visibleBanks} 个可装桶的干地站位，没有找到可沿干路返回的有底围挡`);
    error.data = {reason: 'deep_lava_no_safe_mold', sources: sources.length, accessible_banks: visibleBanks};
    throw error;
  }
  const {source, bank, station, water, cast} = work;
  if (!station.equals(stationary)) await walk(approach, station);
  validate();
  if (!findObsidianMold(bot, bot.entity.position, work)) return null;
  for (const position of [water, cast]) {
    const block = blockAtPos(bot, position);
    if (isAirBlock(block)) continue;
    const result = await digAt(ctx, position, {passage: true, expectName: block.name});
    validate();
    if (!result.ok || !isAirBlock(blockAtPos(bot, position))) return null;
  }
  if (!findObsidianMold(bot, bot.entity.position, work)) return null;
  const toBank = bank.equals(station) ? null : await routeFrom(station);
  const toStation = toBank ? await routeFrom(bank) : null;
  if (toBank && (!routeHas(toBank, bank) || !routeHas(toStation, station))) return null;
  const up = water.offset(0, 1, 0).minus(water);
  const emptyBefore = ctx.countItem('bucket');
  const waterBefore = ctx.countItem('water_bucket');
  const lavaBefore = ctx.countItem('lava_bucket');
  const recorded = {position: water, cast, station, lavaBefore, world: bot.world, dimension: bot.game?.dimension};
  castingWater.set(bot, recorded);
  await useBucketOn(ctx, 'water_bucket', blockAtPos(bot, water.offset(0, -1, 0)), up);
  if (await waitForItemChange(ctx, 'bucket', emptyBefore, 'increase') <= emptyBefore ||
      ctx.countItem('water_bucket') >= waterBefore || blockAtPos(bot, water)?.name !== 'water' ||
      !isSourceFluid(blockAtPos(bot, water))) throw new Error('围挡内放水未收到水源及桶的回执');
  try {
    validate();
    if (toBank) await walk(toBank, bank);
    const aim = lavaSourceAim(bot, source);
    if (!aim) throw new Error('取岩浆前静止源已变化或被挡住');
    await useBucketOn(ctx, 'bucket', blockAtPos(bot, source), null, aim);
    if (await waitForItemChange(ctx, 'lava_bucket', lavaBefore, 'increase') <= lavaBefore ||
        blockAtPos(bot, source)?.name === 'lava' && isSourceFluid(blockAtPos(bot, source))) {
      throw new Error('取岩浆未收到源消失及岩浆桶的回执');
    }
    validate();
    if (toStation) await walk(toStation, station);
    return await finishTransportedObsidian(ctx, recorded);
  } catch (error) {
    if (!ctx.interrupted && ctx.countItem('lava_bucket') <= lavaBefore && ctx.countItem('bucket') > 0 &&
        castingWater.get(bot) === recorded && error.data?.reason !== 'casting_water_not_reclaimed') {
      await reclaimCastingWater(ctx);
    }
    throw error;
  }
}

async function castOneObsidian(ctx, range, visited, searchState, loadedOnly) {
  if (ctx.countItem('water_bucket') < 1) throw new Error('没有水桶，无法把静止岩浆浇成黑曜石');
  while (true) {
    requireConnected(ctx);
    checkHealth(ctx, LOW_HEALTH + 2);
    checkNearbyHostiles(ctx, '附近有敌对生物，停止靠近岩浆浇铸');
    const lavaPositions = await searchFluidSources(ctx, 'lava', range, searchState, loadedOnly);
    if (!lavaPositions.length) return null;
    for (const position of lavaPositions) {
      const key = `${position.x},${position.y},${position.z}`;
      if (visited.has(key)) continue;
      visited.add(key);
      requireConnected(ctx);
      checkHealth(ctx, LOW_HEALTH + 2);
      checkNearbyHostiles(ctx, '附近有敌对生物，停止靠近岩浆浇铸');
      const bot = ctx.bot;
      // 两层岩浆池的上层即使浇成黑曜石，下层也会烧掉挖出的物品。
      if (!obsidianHasSolidBase(bot, position)) continue;
      try {
        await moveNearBlock(ctx, position, '岩浆源', {guarded: true});
      } catch (error) {
        requireConnected(ctx);
        if (error.data?.reason === 'nearby_hostiles' || error.data?.reason === 'low_health') throw error;
        checkHealth(ctx, LOW_HEALTH + 2);
        checkNearbyHostiles(ctx, '寻路后发现敌对生物，停止浇铸');
        if (/被取消|取消|血量不足|低血|断开/.test(error.message)) throw error;
        continue;
      }
      requireConnected(ctx);
      checkHealth(ctx, LOW_HEALTH + 2);
      checkNearbyHostiles(ctx, '靠近岩浆后发现敌对生物，停止浇铸');
      const lava = blockAtPos(bot, position);
      if (lava?.name !== 'lava' || !isSourceFluid(lava)) continue;
      let placement = castingFace(bot, position);
      if (!placement && loadedOnly && dryMiningFooting(bot, bot.entity.position)) {
        // 只打开可见的岩顶，保留岩浆同层的隔挡和脚下支撑。
        const roof = bot.blockAt(position.offset(0, 1, 0));
        const feet = bot.entity.position.floored();
        if (PASSAGE_STONE.has(roof?.name) && !feet.equals(roof.position.offset(0, 1, 0)) && bot.canSeeBlock?.(roof)) {
          const dug = await digAt(ctx, roof.position, {passage: true});
          if (dug.ok) {
            requireConnected(ctx);
            checkHealth(ctx, LOW_HEALTH + 2);
            checkNearbyHostiles(ctx, '靠近岩浆后发现敌对生物，停止浇铸');
            placement = castingFace(bot, position);
          }
        }
      }
      if (!placement) continue;
      const waterPosition = placement.water;

      const beforeWaterBuckets = ctx.countItem('water_bucket');
      const beforeBuckets = ctx.countItem('bucket');
      castingWater.set(bot, {position: waterPosition, world: bot.world, dimension: bot.game?.dimension});
      await useBucketOn(ctx, 'water_bucket', placement.block, placement.face);
      const deadline = Date.now() + 2500;
      let obsidian = null;
      while (Date.now() < deadline) {
        checkInterrupted(ctx);
        obsidian = blockAtPos(bot, position);
        const flowingWater = blockAtPos(bot, waterPosition);
        if (obsidian?.name === 'obsidian' && flowingWater?.name === 'water' && isSourceFluid(flowingWater)) break;
        await ctx.sleep(100);
      }
      const flowingWater = blockAtPos(bot, waterPosition);
      if (obsidian?.name !== 'obsidian' || flowingWater?.name !== 'water' || !isSourceFluid(flowingWater)) {
        throw new Error(`水流未能在 ${formatPosition(position)} 生成黑曜石并保留可回收水源`);
      }
      const emptyBuckets = await waitForItemChange(ctx, 'bucket', beforeBuckets, 'increase');
      if (emptyBuckets <= beforeBuckets || ctx.countItem('water_bucket') >= beforeWaterBuckets) {
        throw new Error(`已生成黑曜石 ${formatPosition(position)}，但背包水桶状态未确认`);
      }
      // 池边的第一格会先凝固。保留水源数次流动更新，让水覆盖邻近的岩浆。
      for (let tick = 0; tick < 16; tick++) {
        if (!dryMiningFooting(bot, bot.entity.position) || !sourceBucketAim(bot, waterPosition)) break;
        const molten = CARDINAL_HEADINGS.some(({ x, z }) => [1, 2].some(d =>
          blockAtPos(bot, position.offset(x * d, 0, z * d))?.name === 'lava'));
        if (!molten) break;
        checkInterrupted(ctx);
        checkHealth(ctx, LOW_HEALTH + 2);
        await ctx.sleep(250);
      }

      if (!await reclaimCastingWater(ctx)) {
        const error = new Error(`黑曜石已生成，但没有成功收回水源 ${formatPosition(waterPosition)}`);
        error.data = {reason: 'casting_water_not_reclaimed', source: {x: waterPosition.x, y: waterPosition.y, z: waterPosition.z}};
        throw error;
      }
      return position;
    }
  }
}

async function collectObsidian(args, ctx) {
  return withDryMiningMovement(ctx, () => collectObsidianOnLand(args, ctx));
}

async function collectObsidianOnLand(args, ctx) {
  requireConnected(ctx);
  const bot = ctx.bot;
  const dimension = String(bot.game?.dimension || '').toLowerCase();
  if (dimension !== 'overworld' && !dimension.includes('overworld')) {
    throw new Error('水桶浇铸黑曜石只在主世界执行');
  }
  const want = clampInt(args.count, 10, 1, 10);
  ctx.harvestTask?.require(['obsidian'], want);
  const range = clampInt(args.range, 32, 8, 64);
  if (args.water_only === true) return fillWaterFromBank({range, guarded: true}, ctx);
  if (ctx.countItem('obsidian') >= want) {
    return { detail: `背包已有 ${ctx.countItem('obsidian')} 个黑曜石`, status: 'succeeded' };
  }
  if (ctx.countItem('diamond_pickaxe') < 1 && ctx.countItem('netherite_pickaxe') < 1) {
    throw new Error('挖黑曜石需要钻石镐或下界合金镐');
  }
  await resumeTransportedObsidian(ctx);
  if (ctx.countItem('water_bucket') < 1 && ctx.countItem('bucket') > 0) await reclaimCastingWater(ctx);
  const lavaSearchState = fluidSearchState();
  const visited = lavaSearchState.excluded;
  let existingMiningFailure = '';
  try {
    return await mineCollect({ block: 'obsidian', count: want, range }, ctx, true);
  } catch (error) {
    existingMiningFailure = error.message;
    requireConnected(ctx);
    if (ctx.countItem('obsidian') >= want) {
      return { detail: `获得 ${ctx.countItem('obsidian')} 个黑曜石`, status: 'succeeded' };
    }
    if (error.data?.reason === 'nearby_hostiles') throw error;
  }
  if (ctx.countItem('water_bucket') < 1 && ctx.countItem('bucket') > 0) {
    await fillWaterFromBank({range, guarded: true}, ctx);
  }
  if (ctx.countItem('water_bucket') < 1) throw new Error('需要一个空桶和附近的静水源才能浇铸黑曜石');
  while (ctx.countItem('obsidian') < want) {
    requireConnected(ctx);
    checkHealth(ctx, LOW_HEALTH + 2);
    const produced = await castOneObsidian(ctx, range, visited, lavaSearchState, args.loaded_lava_only === true)
      || await castTransportedObsidian(ctx, range);
    if (!produced) {
      const missing = want - ctx.countItem('obsidian');
      throw new Error(
        `静止岩浆源耗尽或均不可安全到达，还差 ${missing} 个黑曜石` +
          (existingMiningFailure ? `；直接采集结果：${existingMiningFailure}` : ''),
      );
    }
    try {
      const result = await mineCollect({ block: 'obsidian', count: want, range }, ctx, true);
      return { detail: `${result.detail}；黑曜石由安全浇铸后采集`, status: 'succeeded' };
    } catch (error) {
      existingMiningFailure = error.message;
      requireConnected(ctx);
      if (ctx.countItem('obsidian') >= want) {
        return { detail: `获得 ${ctx.countItem('obsidian')} 个黑曜石`, status: 'succeeded' };
      }
      if (error.data?.reason === 'nearby_hostiles') throw error;
    }
  }
  return { detail: `获得 ${ctx.countItem('obsidian')} 个黑曜石`, status: 'succeeded' };
}

// 手上的工具是不是已经坏了。
function toolIsBroken(bot) {
  const held = bot?.heldItem;
  if (!held) return false;
  try {
    const max = Number(held.maxDurability);
    const used = Number(held.durabilityUsed);
    if (!Number.isFinite(max) || max <= 0) return false;
    if (!Number.isFinite(used)) return false;
    return used >= max;
  } catch {
    return false;
  }
}

function remainingPickUses(tool) {
  return tool?.maxDurability - tool?.durabilityUsed;
}

// 为钻石矿保留能采钻的镐。短钻矿通道也可用木镐清除普通围岩。
function passagePick(bot, block, diamondApproach = false) {
  if (!block?.canHarvest || !bot.inventory?.items ||
      (!PASSAGE_STONE.has(block.name) && !(diamondApproach && block.name === 'dirt'))) return null;
  const items = bot.inventory.items();
  const reserve = items.filter(item => DIAMOND_PICKAXES.has(item.name));
  if (!diamondApproach && reserve.length !== 1) return null;
  const usable = item => block.canHarvest(item.type) && (!diamondApproach || remainingPickUses(item) > 0);
  const stone = items.find(item => item.name === 'stone_pickaxe' && usable(item));
  if (stone) return stone;
  if (diamondApproach || remainingPickUses(reserve[0]) <= 24) {
    return items.find(item => item.name === 'wooden_pickaxe' && usable(item));
  }
  return null;
}

// 挖一个方块。先按方块换工具，再挖。
// 返回 { ok, reason, message }，失败不抛错，由调用方决定算不算致命。
async function digAt(ctx, position, options = {}) {
  checkInterrupted(ctx);
  const bot = ctx.bot;
  const block = blockAtPos(bot, position);
  if (!block) {
    return { ok: false, reason: 'missing', message: '目标位置的区块没有加载' };
  }
  if (options.expectName && block.name !== options.expectName) {
    return { ok: false, reason: 'changed', message: `目标方块已经变成${blockLabelOf(ctx, block.name)}` };
  }
  if (isHazardBlock(block)) {
    return {
      ok: false,
      reason: 'hazard',
      block,
      message: `目标是${isLavaBlock(block) ? '岩浆' : '水'}`,
    };
  }
  if (options.passage && !safeStairOpening(bot, position)) {
    return {ok: false, reason: 'hazard', position, message: '开挖会暴露流体、落块或未知地形'};
  }
  try {
    const pick = options.tool ?? passagePick(bot, block);
    if (pick) {
      if (bot.heldItem?.slot !== pick.slot || bot.heldItem?.type !== pick.type) await bot.equip(pick, 'hand');
    } else {
      await ctx.equipToolFor(block);
    }
  } catch (error) {
    checkInterrupted(ctx);
    return { ok: false, reason: 'tool', message: `换工具失败：${error.message}` };
  }
  checkInterrupted(ctx);
  if (options.routeCheck && !options.routeCheck()) {
    return {ok: false, reason: 'face_changed', block, message: '顺路采矿的落脚点、工具或背包已变化'};
  }
  const passageStone = options.clearByHand && (PASSAGE_STONE.has(block.name)
    || ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension) && NETHER_PASSAGE_STONE.has(block.name));
  if (!passageStone && typeof block.canHarvest === 'function' && !block.canHarvest(bot.heldItem?.type ?? null)) {
    return { ok: false, reason: 'tool', block, message: '当前工具不能采得该方块的掉落物' };
  }
  if (options.visibleReach && (blockAtPos(bot, position)?.name !== block.name ||
      !safeStairOpening(bot, position) || !ironFaceInReach(bot, toVec3(bot, position), bot.entity.position, options.visibleReach))) {
    return {ok: false, reason: 'face_changed', block, message: '可见的采矿面已变化'};
  }
  if (typeof bot.canDigBlock === 'function' && !bot.canDigBlock(block)) {
    return { ok: false, reason: 'tool', block, message: '工具不对或者离得太远，挖不动' };
  }
  if (options.useTool && !options.useTool(bot.heldItem)) {
    return {ok: false, reason: 'tool_limited', block, message: '保留采钻所需的可用镐或耐久'};
  }
  const registry = registryOf(ctx);
  const items = [dropItemName(registry, registry?.blocksByName?.[block.name], block.name)];
  if (block.name === 'gravel') items.push('flint');
  if (!items.includes(block.name) && bot.heldItem?.enchants?.some(({name}) => String(name).replace(/^minecraft:/, '') === 'silk_touch')) {
    items.push(block.name);
  }
  const attempt = ctx.harvestTask?.beginBlock(block, items);
  try {
    if (block.name === 'obsidian' && typeof bot.digTime === 'function') {
      const duration = bot.digTime(block);
      if (!Number.isFinite(duration) || duration > 25000) return { ok: false, message: '当前站位不能稳定开采黑曜石' };
      ctx.reportProgress?.('mining', `开采黑曜石 ${formatPosition(position)}`, 0, { target: position, dig_time_ms: duration });
      let timer;
      try {
        await Promise.race([bot.dig(block, true, 'raycast'), new Promise((_, reject) => {
          timer = setTimeout(() => {
            if (bot.targetDigBlock?.position.equals(block.position)) bot.stopDigging();
            reject(new Error('黑曜石开采超时'));
          }, duration + 4000);
        })]);
      } finally {
        clearTimeout(timer);
      }
    } else {
      await bot.dig(block);
    }
  } catch (error) {
    checkInterrupted(ctx);
    return { ok: false, reason: 'dig', block, message: `挖不动：${error.message}` };
  }
  if (attempt) {
    const after = blockAtPos(bot, position);
    attempt.observed = Boolean(after && after.name !== block.name);
  }
  ctx.harvestTask?.checkpointInventory();
  checkInterrupted(ctx);
  return { ok: true, block };
}

function hasDropCapacity(bot, names) {
  const bag = bot.inventory;
  if (typeof bag?.emptySlotCount !== 'function' || typeof bag.items !== 'function' || bag.emptySlotCount() > 0) return true;
  return bag.items().some(item => names.includes(item.name) && item.count < (item.stackSize ?? 64) &&
    !item.nbt && !item.components?.length && !item.removedComponents?.length);
}

// 捡掉落物：优先用 ctx.collectDrops（它会真的走过去并核对背包）。
async function collectDrop(ctx, name, options) {
  const before = ctx.countItem(name);
  if (!hasDropCapacity(ctx.bot, [name])) return {gained: 0, missed: [name]};
  let missed = [];
  if (typeof ctx.collectDrops === 'function') {
    const result = await ctx.collectDrops(COLLECT_DROP_RANGE, name, options);
    missed = result?.missed || [];
  } else if (!options && typeof ctx.pickupItems === 'function') {
    try {
      await ctx.pickupItems({ range: COLLECT_DROP_RANGE });
    } catch {
      // 附近没有掉落物，属于正常情况。
    }
  }
  ctx.harvestTask?.checkpointInventory();
  return { gained: ctx.countItem(name) - before, missed };
}

// 附近的掉落物实体。
function findDropEntities(bot, position, range) {
  if (!bot?.entities) return [];
  return Object.values(bot.entities)
    .filter(
      (entity) =>
        entity &&
        entity.position &&
        (entity.name === 'item' || entity.name === 'Item' || entity.name === 'item_stack') &&
        distanceBetween(entity.position, position) <= range,
    )
    .sort(
      (left, right) =>
        distanceBetween(left.position, position) - distanceBetween(right.position, position),
    );
}

function overworldOrePickup(bot) {
  return ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension);
}

function fullDryMiningSupport(block) {
  return Boolean(block && !isHazardBlock(block) && !waterLike(block) && block.shapes?.some(
    ([x0, y0, z0, x1, y1, z1]) => x0 === 0 && y0 === 0 && z0 === 0 && x1 === 1 && y1 === 1 && z1 === 1));
}

function reserveStoneFooting(bot, foot) {
  return dryMiningFooting(bot, foot) && !besideDrop(bot, foot) && fullDryMiningSupport(bot.blockAt(foot.offset(0, -1, 0), false));
}

// Java 的拾取碰撞箱横向扩大一格。给玩家和物品碰撞箱留下少量误差。
function reachesDrop(foot, item) {
  const {x, y, z} = item.position;
  return Math.abs(foot.x + 0.5 - x) <= 1.4 && Math.abs(foot.z + 0.5 - z) <= 1.4 &&
    foot.y - 0.5 <= y && y <= foot.y + 2.25;
}

function dryGroundDropPickup(ctx, position, safeCell, {timeoutMs, opening} = {}) {
  const {bot} = ctx;
  let openedPickupCell = false;
  const accept = item => item?.isValid !== false && item?.position &&
    distanceBetween(item.position, position) <= 2 && (Boolean(opening) || safeCell(dryFootCell(bot, item.position)));
  return {accept, timeoutMs, walkToDrop: async (item, done) => {
    const check = () => {
      checkInterrupted(ctx);
      checkHealth(ctx);
      checkNearbyHostiles(ctx);
    };
    if (done() || !bot.entity.onGround || !safeCell(dryFootCell(bot, bot.entity.position)) || !accept(item)) return 'unreachable';
    const {here, points, parents} = await reachableDryGround(ctx, 100, 6, false, false, -Infinity, false, null, true,
      {allowStep: (_from, to) => safeCell(to)});
    const dropFoot = dryFootCell(bot, item.position);
    const canWalkTo = foot => !done() && accept(item) && safeCell(foot);
    const mayProceed = (_from, to) => canWalkTo(to);
    if (!opening) {
      if (!here.equals(dropFoot) && !parents.has(dropFoot.toString())) return 'unreachable';
      return followDryGroundCells(ctx, parents, dropFoot, check, null, mayProceed);
    }

    let destination = [here, ...points].find(foot => reachesDrop(foot, item));
    if (destination) {
      const outcome = await followDryGroundCells(ctx, parents, destination, check, null, mayProceed);
      if (outcome !== 'reached' || done()) return outcome;
    } else if (!openedPickupCell && bot.entity.onGround &&
        dryFootCell(bot, bot.entity.position).equals(here)) {
      // 物品能停在一格高的空洞。只尝试清掉紧邻脚位的一块普通岩石，保留底座和顶板。
      const canOpen = foot => reachesDrop(foot, item) && PASSAGE_STONE.has(bot.blockAt(foot, false)?.name) &&
        fullDryMiningSupport(bot.blockAt(foot.offset(0, -1, 0), false)) &&
        isPassableBlock(bot.blockAt(foot.offset(0, 1, 0), false)) &&
        safeDryOreOpening(bot, foot) && miningRouteExclusion(bot, {position: foot}) === 0;
      destination = CARDINAL_HEADINGS.map(({x, z}) => here.offset(x, 0, z)).find(canOpen);
      if (!destination || done() || !accept(item)) return 'unreachable';
      check();
      openedPickupCell = true;
      const dug = await digDryOreOpening(ctx, destination, opening, () => !done() && accept(item) &&
        dryFootCell(bot, bot.entity.position).equals(here) && canOpen(destination));
      if (!dug.ok || !safeCell(destination)) return 'unreachable';
    }
    if (done()) return 'reached';
    if (!destination || !reachesDrop(destination, item)) return 'unreachable';
    const arrivalOffset = item.position.minus(destination.offset(0.5, 0, 0.5));
    return walkDryCell(ctx, destination, 'overworld', false, null,
      () => canWalkTo(destination) && reachesDrop(destination, item), {arrivalRadius: 0.2, arrivalOffset});
  }};
}

async function digMiningBlock(ctx, position, clearedOres, options) {
  if (!overworldOrePickup(ctx.bot)) return digAt(ctx, position, options);
  const block = blockAtPos(ctx.bot, position);
  const normalDrop = PASSAGE_ORE_DROPS.get(block?.name);
  if (!normalDrop) return digAt(ctx, position, options);
  const before = ctx.countItem(normalDrop);
  const beforeSilk = ctx.countItem(block.name);
  const result = await digAt(ctx, position, {...options, expectName: block.name});
  if (result.ok) {
    const silkTouch = ctx.bot.heldItem?.enchants?.some(({name}) => String(name).replace(/^minecraft:/, '') === 'silk_touch');
    const item = silkTouch ? block.name : normalDrop;
    const batch = clearedOres.get(item) || {before: silkTouch ? beforeSilk : before, positions: []};
    batch.positions.push(position);
    clearedOres.set(item, batch);
  }
  return result;
}

async function recoverMiningDrops(ctx, state, clearedOres, lowHealth = LOW_HEALTH) {
  if (!clearedOres.size) return;
  const bot = ctx.bot;
  const anchor = dryFootCell(bot, bot.entity.position);
  state.orePickup ??= {picked: {}, missed: []};
  for (const [item, {before, positions}] of clearedOres) {
    checkInterrupted(ctx);
    checkHealth(ctx, lowHealth);
    checkNearbyHostiles(ctx);
    let found = ctx.countItem(item) - before;
    if (typeof ctx.collectDrops === 'function' && dryMiningFooting(bot, anchor)) {
      const accept = ({position}) => {
        const foot = dryFootCell(bot, position);
        return position.distanceTo(anchor.offset(.5, 0, .5)) <= NEARBY_ORE_REACH &&
          Math.abs(foot.y - anchor.y) <= 1 && dryMiningFooting(bot, foot) &&
          positions.some(ore => distanceBetween(position, ore) <= 2);
      };
      const collect = async () => {
        const pending = () => findDropEntities(bot, bot.entity.position, NEARBY_ORE_REACH).some(entity =>
          entity.getDroppedItem?.()?.name === item && accept(entity));
        const deadline = Date.now() + 2500;
        while (Date.now() < deadline && (found < positions.length || pending())) {
          const previous = found;
          await ctx.collectDrops(NEARBY_ORE_REACH, item, {accept, timeoutMs: deadline - Date.now(), exact: true});
          checkInterrupted(ctx);
          found = ctx.countItem(item) - before;
          if (found <= previous) break;
        }
        checkInterrupted(ctx);
        checkHealth(ctx, lowHealth);
        checkNearbyHostiles(ctx);
        if (dryFootCell(bot, bot.entity.position).equals(anchor)) return;
        const returned = await ctx.walkOnce?.(anchor.x, anchor.y, anchor.z, 0, 3500);
        checkInterrupted(ctx);
        if (returned !== 'reached' || !dryFootCell(bot, bot.entity.position).equals(anchor) ||
            !dryMiningFooting(bot, bot.entity.position)) {
          const error = new Error('拾取矿物后无法安全返回巷道，保留当前落点');
          error.data = {phase: 'safe_stop', reason: 'ore_pickup_return_blocked', position: floorPos(bot.entity.position, bot)};
          throw error;
        }
      };
      if (bot.pathfinder?.movements) await withDryGroundMovement(bot, collect, true);
      else await collect();
      found = ctx.countItem(item) - before;
    }
    ctx.harvestTask?.checkpointInventory();
    if (found > 0) state.orePickup.picked[item] = (state.orePickup.picked[item] || 0) + found;
    if (found < positions.length) state.orePickup.missed.push({item, broken: positions.length, picked: Math.max(0, found), positions});
    ctx.log?.('顺路采矿核对', {item, broken: positions.length, picked: Math.max(0, found), positions});
  }
  clearedOres.clear();
}

function routeOreTool(bot, anchor, position, block) {
  // 只采脚边可回收的矿面，避免让掉落物掉到低层、水里或悬崖下。
  if (position.y !== anchor.y || besideDrop(bot, anchor) ||
      !AIR_NAMES.has(bot.blockAt(position.offset(0, 1, 0), false)?.name)) return null;
  const support = bot.blockAt(position.offset(0, -1, 0), false);
  if (!fullDryMiningSupport(support)) return null;
  const item = PASSAGE_ORE_DROPS.get(block?.name);
  if (!item || typeof block.canHarvest !== 'function') return null;
  const inventory = bot.inventory.items();
  const space = inventory.reduce((total, slot) => slot.name === item && !slot.nbt && !slot.components?.length
    ? total + Math.max(0, 64 - slot.count) : total, 0) + 64 * bot.inventory.emptySlotCount();
  const qualifies = tool => {
    if (!block.canHarvest(tool.type) || !(tool.maxDurability - tool.durabilityUsed > 1)) return false;
    const enchants = tool.enchants ?? [];
    if (enchants.some(({name}) => String(name).replace(/^minecraft:/, '') === 'silk_touch')) return false;
    const fortune = enchants.find(({name}) => String(name).replace(/^minecraft:/, '') === 'fortune');
    return space >= 1 + (Number(fortune?.lvl) || 0);
  };
  return (qualifies(bot.heldItem ?? {}) && bot.heldItem) || inventory.find(qualifies) || null;
}

export async function gatherRouteOres(ctx, state) {
  const {bot} = ctx;
  if (!bot?.inventory?.items || !bot.inventory.emptySlotCount || !bot.equip ||
      typeof ctx.collectDrops !== 'function' || typeof ctx.countItem !== 'function') return;
  await executeHarvest(ctx, 'route_ore', scoped => gatherNearbyOres(scoped, state, 10, true));
}

async function gatherNearbyOres(ctx, state, lowHealth = LOW_HEALTH, alongRoute = false) {
  const bot = ctx.bot;
  if (!overworldOrePickup(bot) || bot.entity.onGround === false || !bot.world?.raycast ||
      !bot.findBlocks || !dryMiningFooting(bot, bot.entity.position)) return;
  state.oreAttempts ??= new Set();
  const budget = alongRoute ? 2 : NEARBY_ORE_BUDGET;
  if (state.oreAttempts.size >= budget) return;
  const ores = [...PASSAGE_ORE_DROPS.keys()].map(name => registryOf(ctx)?.blocksByName?.[name]).filter(Boolean);
  if (!ores.length) return;
  const anchor = dryFootCell(bot, bot.entity.position);
  const anchorKey = anchor.toString();
  if (state.lastOreAnchor === anchorKey) return;
  state.lastOreAnchor = anchorKey;
  const support = anchor.offset(0, -1, 0);
  const clearedOres = new Map();
  const radius = NEARBY_ORE_REACH + 2;
  const visible = pos => {
    if (pos.equals(support) || state.oreAttempts.has(pos.toString()) ||
        !ironFaceInReach(bot, pos, bot.entity.position, NEARBY_ORE_REACH) || !safeStairOpening(bot, pos) ||
        dryMiningFooting(bot, pos.offset(0, 1, 0))) return false;
    const block = bot.blockAt(pos);
    const below = bot.blockAt(pos.offset(0, -1, 0));
    if (alongRoute) return Boolean(routeOreTool(bot, anchor, pos, block));
    return below && !isHazardBlock(below) && !waterLike(below) && PASSAGE_ORE_DROPS.has(block?.name) &&
      (typeof block.canHarvest !== 'function' || block.canHarvest(bot.heldItem?.type ?? null) ||
        bot.inventory?.items?.().some(tool => block.canHarvest(tool.type)));
  };
  while (state.oreAttempts.size < budget) {
    let candidate;
    if (bot.world.getColumn && ores.every(ore => Number.isInteger(ore.minStateId) && Number.isInteger(ore.maxStateId))) {
      const scan = scanLoadedBlockStates(bot, ores, radius, 1, -Infinity, Infinity, visible);
      let next = scan.next();
      while (!next.done) {
        await yieldToGame();
        checkInterrupted(ctx);
        next = scan.next();
      }
      [candidate] = next.value;
    } else {
      candidate = bot.findBlocks({matching: ores.map(ore => ore.id), maxDistance: radius, count: 24}).find(visible);
    }
    if (!candidate) break;
    checkHealth(ctx, lowHealth);
    checkNearbyHostiles(ctx);
    const routeCheck = alongRoute ? () => {
      checkHealth(ctx, lowHealth);
      checkNearbyHostiles(ctx);
      return dryFootCell(bot, bot.entity.position).equals(anchor) && dryMiningFooting(bot, anchor) &&
        routeOreTool(bot, anchor, candidate, bot.blockAt(candidate));
    } : null;
    const tool = routeCheck?.();
    if (alongRoute && !tool) break;
    state.oreAttempts.add(candidate.toString());
    const result = await digMiningBlock(ctx, candidate, clearedOres, {passage: true, visibleReach: NEARBY_ORE_REACH,
      ...(alongRoute ? {tool, routeCheck} : {})});
    if (result.ok) state.mined++;
    if (alongRoute) await recoverMiningDrops(ctx, state, clearedOres, lowHealth);
  }
  await recoverMiningDrops(ctx, state, clearedOres, lowHealth);
}

function orePickupReceipt(state) {
  return state.orePickup ? {data: {ore_pickup: state.orePickup}} : {};
}

// 挖完之后判断掉落物到底怎么了：掉进岩浆/水里、离得太远、还是没有掉。
function dropFailureState(ctx, position) {
  const bot = ctx.bot;
  const state = { reach: COLLECT_DROP_RANGE };
  const drops = findDropEntities(bot, position, 8);
  if (drops.length > 0) {
    const nearest = drops[0];
    const block = blockAtPos(bot, {
      x: nearest.position.x,
      y: nearest.position.y,
      z: nearest.position.z,
    });
    if (isLavaBlock(block)) state.hazard = 'lava';
    else if (isWaterBlock(block)) state.hazard = 'water';
    state.distance = distanceBetween(nearest.position, bot.entity.position);
  }
  if (!state.hazard) {
    // 掉落物实体还没生成，但坑边就是岩浆，掉落物八成是被烧掉了。
    const hazards = scanHazards(bot, position, null, { ahead: 0, down: 0, below: 1 });
    if (hazards.lava.length > 0) state.hazard = 'lava';
  }
  state.toolBroken = toolIsBroken(bot);
  if (typeof ctx.nearbyPlayers === 'function') {
    const players = ctx.nearbyPlayers(12) || [];
    state.playerNearby = players.length > 0;
    state.playerName = players[0]?.name || '';
  }
  return state;
}

// 往前走一步。返回 'reached' | 'unreachable' | 'stopped' | 'cancelled'。
async function stepForward(ctx, position, onStair = false) {
  checkInterrupted(ctx);
  if (['the_nether', 'minecraft:the_nether'].includes(ctx.bot.game?.dimension) && ctx.bot.setControlState && ctx.bot.look) {
    return walkNetherCell(ctx, toVec3(ctx.bot, position));
  }
  if (onStair && ['overworld', 'minecraft:overworld'].includes(ctx.bot.game?.dimension) && ctx.bot.setControlState && ctx.bot.look) {
    return walkDryCell(ctx, toVec3(ctx.bot, position), 'overworld');
  }
  if (typeof ctx.walkOnce !== 'function') return 'unreachable';
  const outcome = await ctx.walkOnce(position.x, position.y, position.z, 0, 8000);
  checkInterrupted(ctx);
  if (outcome === 'cancelled') throw new Error('挖矿被取消：收到新的指令或连接断开');
  return outcome;
}

function supportedNetherPassage(bot, position, front) {
  const next = toVec3(bot, front);
  return bot.blockAt(next.offset(0, -1, 0))?.boundingBox === 'block' && !netherRouteExclusion(bot, {position: next})
    && !besideDrop(bot, next) && [position, front].every(base => dryNetherRoof(bot, toVec3(bot, base))
      && [0, 1].every(y => safeStairOpening(bot, offsetPos(base, 0, y, 0))));
}

export function observeNetherPassages(bot) {
  const origin = floorPos(bot.entity.position, bot);
  const lengths = {};
  const cubes = Object.values(bot.entities || {}).filter(e => e?.name === 'magma_cube');
  for (const heading of CARDINAL_HEADINGS) {
    let from = origin;
    for (let step = 1; step <= 4; step++) {
      const next = offsetPos(from, heading.x, 0, heading.z);
      if (!supportedNetherPassage(bot, from, next) || exposedMagmaCube(bot, toVec3(bot, next), cubes)) break;
      lengths[heading.name] = step;
      from = next;
    }
  }
  return {origin, lengths};
}

async function digForward(ctx, position, heading, state, options = {}) {
  const bot = ctx.bot;
  if (!options.coveredOnly) await gatherNearbyOres(ctx, state, options.lowHealth);
  const clearedOres = new Map();
  const front = offsetPos(position, heading.x, 0, heading.z);
  const frontBlock = blockAtPos(bot, front);
  const nether = ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension);
  const preserveRoof = options.keepRoof || options.coveredOnly || nether;
  const lowOverworld = preserveRoof && ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension);
  if (lowOverworld) {
    const {message, ...miningExit} = inspectOverworldMiningStep(bot, toVec3(bot, position), heading,
      {coveredOnly: options.coveredOnly});
    if (!miningExit.feasible) return {ok: false, reason: 'hazard', position: front, message, miningExit};
  } else if (options.coveredOnly && [position, front].some(p => surfaceSkyLight(bot, toVec3(bot, p).offset(0, 2, 0)) !== 0)) {
    return {ok: false, reason: 'hazard', position: front, message: '前方无法确认有遮挡'};
  }
  if (nether) {
    if (!supportedNetherPassage(bot, position, front)) {
      return {ok: false, reason: 'hazard', position: front, message: '下界前方缺少安全支撑或开挖会暴露危险'};
    }
  }
  if (isHazardBlock(frontBlock)) {
    return {
      ok: false,
      reason: 'hazard',
      position: front,
      block: frontBlock,
      message: `遇到${isLavaBlock(frontBlock) ? '岩浆' : '水'}`,
    };
  }
  if (!lowOverworld && (options.keepRoof || options.coveredOnly)) {
    const support = blockAtPos(bot, offsetPos(front, 0, -1, 0));
    if (!frontBlock || !support || support.boundingBox !== 'block' || waterLike(support) ||
        isHazardBlock(support) || !dryMiningFooting(bot, toVec3(bot, position))) {
      return {ok: false, reason: 'hazard', position: front, message: '横移前方缺少安全支撑'};
    }
  }
  // 先清出行走空间。低顶横移保留顶板，其他巷道预留额外一格净空。
  for (const base of [position, front]) {
    for (const dy of preserveRoof ? [1] : [1, 2]) {
      const at = offsetPos(base, 0, dy, 0);
      const block = blockAtPos(bot, at);
      if (isPassableBlock(block)) continue;
      if (isHazardBlock(block)) {
        return {
          ok: false,
          reason: 'hazard',
          position: at,
          block,
          message: `头顶遇到${isLavaBlock(block) ? '岩浆' : '水'}`,
        };
      }
      const dug = await digMiningBlock(ctx, at, clearedOres, {passage: true, clearByHand: nether && options.clearByHand});
      checkInterrupted(ctx);
      if (!dug.ok) {
        return { ok: false, reason: dug.reason, position: at, message: `头顶挖不开：${dug.message}` };
      }
      state.mined += 1;
    }
  }
  if (!isPassableBlock(frontBlock)) {
    const dug = await digMiningBlock(ctx, front, clearedOres, {passage: true, clearByHand: nether && options.clearByHand});
    checkInterrupted(ctx);
    if (!dug.ok) {
      return { ok: false, reason: dug.reason, position: front, message: dug.message };
    }
    state.mined += 1;
  }
  // 等方块更新同步到客户端再寻路。
  await ctx.sleep(250);
  checkInterrupted(ctx);
  if (options.torch) {
    await placeTorch(ctx, front, state, options.notes || []);
  }
  // 确认走廊与支撑仍然安全才踏入下一格。
  const corridorIsSafe = () => preserveRoof
    ? [position, front].every(p => dryMiningFooting(bot, toVec3(bot, p)))
    : isSafeCorridor(bot, position, heading);
  if (!corridorIsSafe()) {
    await ctx.sleep(300);
    if (!corridorIsSafe()) {
      return { ok: false, reason: 'unsafe', position: front, message: '挖开之后走廊还是不通' };
    }
  }
  const walk = await stepForward(ctx, front, options.keepRoof || options.coveredOnly);
  if (walk !== 'reached') {
    return { ok: false, reason: walk, position: front, message: '挖开了但走不过去' };
  }
  if (preserveRoof && (!toVec3(bot, front).equals(dryFootCell(bot, bot.entity.position)) || !dryMiningFooting(bot, bot.entity.position))) {
    return {ok: false, reason: 'unreachable', position: front, message: '横移后没有确认干燥落点'};
  }
  await recoverMiningDrops(ctx, state, clearedOres, options.lowHealth);
  if (!options.coveredOnly && toVec3(bot, front).equals(dryFootCell(bot, bot.entity.position))) {
    await gatherNearbyOres(ctx, state, options.lowHealth);
  }
  if (options.countSteps !== false) state.steps += 1;
  return { ok: true, position: front };
}

// 火把：先盘点背包，没有就用 ctx 的合成能力补。
// 没有合成能力时只在 notes 里说明缺什么，不影响挖矿。
async function ensureTorches(ctx, wanted, notes) {
  checkInterrupted(ctx);
  const have = ctx.countItem('torch');
  if (have >= wanted) return { ok: true, have };
  const need = Math.max(1, wanted - have);
  if (typeof ctx.craftItem !== 'function') {
    notes.push(`背包里只有 ${have} 个火把，桥接没有提供合成能力（craftItem），缺 ${need} 个火把`);
    return { ok: false, have };
  }
  try {
    await ctx.craftItem({ item: 'torch', count: need });
  } catch (error) {
    checkInterrupted(ctx);
    notes.push(`火把没合成出来（${error.message}），背包里只有 ${have} 个`);
    return { ok: false, have };
  }
  checkInterrupted(ctx);
  const after = ctx.countItem('torch');
  if (after <= have) {
    notes.push(`火把没合成出来，背包里只有 ${after} 个`);
    return { ok: false, have: after };
  }
  return { ok: true, have: after };
}

// 放火把：放在刚挖开的那一格的地面上，bot 还站在上一格，不会被自己挡住。
async function placeTorch(ctx, cell, state, notes) {
  checkInterrupted(ctx);
  if (ctx.countItem('torch') <= 0) {
    notes.push('火把用完了，巷道后半段没有放火把');
    return false;
  }
  const bot = ctx.bot;
  const spot = offsetPos(cell, 0, 0, 0);
  const floor = blockAtPos(bot, offsetPos(spot, 0, -1, 0));
  if (!floor || floor.boundingBox !== 'block') {
    notes.push('脚下没有能放火把的地面');
    return false;
  }
  const existing = blockAtPos(bot, spot);
  if (existing && existing.name !== 'air') return false;
  try {
    if (typeof ctx.placeBlock === 'function') {
      await ctx.placeBlock({ block: 'torch', x: spot.x, y: spot.y, z: spot.z });
    } else if (typeof ctx.placeInventoryBlock === 'function') {
      await ctx.placeInventoryBlock('torch', '火把');
    } else {
      notes.push('桥接没有提供放置方块的能力，巷道里没放成火把');
      return false;
    }
  } catch (error) {
    checkInterrupted(ctx);
    notes.push(`火把没放下去：${error.message}`);
    return false;
  }
  checkInterrupted(ctx);
  const placed = blockAtPos(bot, spot);
  if (placed && (placed.name === 'torch' || placed.name === 'redstone_torch' || placed.name === 'soul_torch')) {
    state.torches += 1;
    return true;
  }
  notes.push('火把没出现在那一格');
  return false;
}

// 沿有支撑的阶梯下降；不跨空腔、流体或未加载区块。
async function digShaftDown(ctx, depth, state, lowHealth = LOW_HEALTH, targetY = null, returnable = false, heading = null,
  knownUnsupportedLandings = null) {
  const bot = ctx.bot;
  let preferred = heading || directionFromYaw(bot.entity.yaw) || CARDINAL_HEADINGS[0];
  const triedStairs = new Set();
  const returnFootings = [];
  const returnSupports = new Set();
  const rememberFooting = position => {
    returnFootings.push(position);
    returnSupports.add(formatPosition(offsetPos(position, 0, -1, 0)));
  };
  const checkReturnStair = () => {
    const last = returnFootings.at(-1);
    if (!last) return;
    const actual = floorPos(bot.entity.position, bot);
    if (actual.x !== last.x || actual.y !== last.y || actual.z !== last.z) {
      const error = new Error(`未留在已核实的阶梯脚位，停止下探（实际 ${formatPosition(actual)}）`);
      error.data = {phase: 'safe_stop', reason: 'stair_landing_unconfirmed', position: actual, return_footing: last};
      throw error;
    }
    const unsafe = returnFootings.find((position, index) => {
      if (!dryMiningFooting(bot, toVec3(bot, position))) return true;
      if (index === 0) return false;
      const clearance = blockAtPos(bot, offsetPos(position, 0, 2, 0));
      return !isPassableBlock(clearance) || waterLike(clearance);
    });
    if (unsafe) {
      const error = new Error(`已走过的返程阶梯失去干燥支撑或净空（${formatPosition(unsafe)}），停止下探`);
      error.data = {phase: 'safe_stop', reason: 'return_route_changed', position: actual, return_footing: unsafe};
      throw error;
    }
  };
  for (let step = 0; step < depth; step += 1) {
    requireConnected(ctx);
    checkHealth(ctx, lowHealth);
    checkNearbyHostiles(ctx);
    checkReturnStair();
    await gatherNearbyOres(ctx, state, lowHealth);
    const clearedOres = new Map();
    const feet = floorPos(bot.entity.position, bot);
    if (returnable && !returnFootings.length && dryMiningFooting(bot, toVec3(bot, feet))) rememberFooting(feet);
    checkReturnStair();
    const headings = [preferred, ...CARDINAL_HEADINGS.filter((item) => item !== preferred)];
    let descended = false;
    const failures = [];
    const candidateEvidence = [];
    for (const heading of headings) {
      const footPosition = offsetPos(feet, heading.x, -1, heading.z);
      const headPosition = offsetPos(feet, heading.x, 0, heading.z);
      const floorPosition = offsetPos(feet, heading.x, -2, heading.z);
      const foot = blockAtPos(bot, footPosition);
      const head = blockAtPos(bot, headPosition);
      const floor = blockAtPos(bot, floorPosition);
      const candidate = {
        direction: heading.name,
        ground_position: { x: floorPosition.x, y: floorPosition.y, z: floorPosition.z },
        loaded: Boolean(foot && head && floor),
        name: floor?.name || null,
        bounding_box: floor?.boundingBox ?? null,
      };
      if (!foot || !head || !floor) {
        failures.push(`${formatPosition(footPosition)} 区块未加载`);
        candidate.reason = 'unknown_terrain';
        candidateEvidence.push(candidate);
        continue;
      }
      const hazard = [
        [foot, footPosition],
        [head, headPosition],
        [floor, floorPosition],
      ].find(([block]) => isHazardBlock(block));
      if (hazard) {
        failures.push(`${formatPosition(hazard[1])} 有${isLavaBlock(hazard[0]) ? '岩浆' : '水'}`);
        candidate.reason = 'hazard';
        candidateEvidence.push(candidate);
        continue;
      }
      if (isPassableBlock(floor)) {
        failures.push(`${formatPosition(floorPosition)} 没有实心支撑`);
        candidate.reason = 'unsupported';
        candidateEvidence.push(candidate);
        continue;
      }
      const opening = [headPosition, footPosition];
      if (returnable) {
        const clearance = offsetPos(headPosition, 0, 1, 0);
        opening.unshift(clearance);
        // 还没走出一层可返台阶时保留可能的既有出口。此后保护亲自走过的支撑块。
        if (opening.some(position => returnSupports.has(formatPosition(position))) ||
            (returnFootings.length < 2 && dryMiningFooting(bot, toVec3(bot, clearance)))) {
          candidate.reason = 'up_stair_support';
          candidateEvidence.push(candidate);
          continue;
        }
      }
      if (opening.some(p => {
        const block = blockAtPos(bot, p);
        return !block || waterLike(block) || isHazardBlock(block) || (!isPassableBlock(block) && !safeStairOpening(bot, p));
      })) {
        failures.push(`${formatPosition(footPosition)} 开口可能引入流体或落沙`);
        candidate.reason = 'unstable_opening';
        candidateEvidence.push(candidate);
        continue;
      }
      if (step + 1 < depth && (targetY === null || footPosition.y > targetY) &&
          knownUnsupportedLandings?.has(formatPosition(footPosition)) && CARDINAL_HEADINGS.every(({x, z}) => {
            const support = blockAtPos(bot, offsetPos(footPosition, x, -2, z));
            return support?.boundingBox === 'empty' && isPassableBlock(support) && !waterLike(support);
          })) {
        // 从不同井口也可能走回同一个井底。只按当前已加载的下一级支撑重验，无支撑时先换候选。
        candidate.reason = 'known_unsupported_landing';
        candidate.landing_position = footPosition;
        candidateEvidence.push(candidate);
        continue;
      }

      for (const position of opening) {
        const block = blockAtPos(bot, position);
        if (isPassableBlock(block)) continue;
        checkReturnStair();
        const dug = await digMiningBlock(ctx, position, clearedOres);
        checkInterrupted(ctx);
        if (!dug.ok) {
          failures.push(`${formatPosition(position)} ${dug.message}`);
          break;
        }
        state.mined += 1;
      }
      checkReturnStair();
      const clearFoot = blockAtPos(bot, footPosition);
      const clearHead = blockAtPos(bot, headPosition);
      if (returnable && !isPassableBlock(blockAtPos(bot, opening[0]))) {
        candidate.reason = 'return_headroom';
        candidateEvidence.push(candidate);
        continue;
      }
      if (!isPassableBlock(clearFoot) || !isPassableBlock(clearHead)) {
        candidate.reason = candidate.reason || 'corridor_not_clear';
        candidateEvidence.push(candidate);
        continue;
      }

      const walk = await stepForward(ctx, footPosition, returnable);
      checkInterrupted(ctx);
      if (walk !== 'reached') {
        const actual = floorPos(bot.entity.position, bot);
        if (returnable && (actual.x !== feet.x || actual.y !== feet.y || actual.z !== feet.z)) {
          const error = new Error(`没有确认阶梯落点，保留实际位置 ${formatPosition(actual)}`);
          error.data = {phase: 'safe_stop', reason: 'stair_landing_unconfirmed', position: actual};
          throw error;
        }
        failures.push(`${formatPosition(footPosition)} 无法安全走到阶梯落点`);
        candidate.reason = 'unreachable';
        candidateEvidence.push(candidate);
        continue;
      }
      requireConnected(ctx);
      const landed = floorPos(bot.entity.position, bot);
      const landedFoot = blockAtPos(bot, landed);
      const landedHead = blockAtPos(bot, offsetPos(landed, 0, 1, 0));
      const support = blockAtPos(bot, offsetPos(landed, 0, -1, 0));
      if (
        landed.y !== feet.y - 1 ||
        (returnable && (landed.x !== footPosition.x || landed.z !== footPosition.z)) ||
        !landedFoot ||
        !landedHead ||
        !support ||
        !isPassableBlock(landedFoot) ||
        !isPassableBlock(landedHead) ||
        isHazardBlock(landedFoot) ||
        isHazardBlock(landedHead) ||
        isPassableBlock(support) ||
        isHazardBlock(support)
      ) {
        throw new Error(`挖阶梯后落点未确认安全（原 ${formatPosition(feet)}，现 ${formatPosition(landed)}），已停止`);
      }
      if (returnFootings.length) rememberFooting(landed);
      checkReturnStair();
      await recoverMiningDrops(ctx, state, clearedOres, lowHealth);
      await gatherNearbyOres(ctx, state, lowHealth);
      checkReturnStair();
      if (targetY !== null && landed.y === targetY) return returnFootings;
      descended = true;
      break;
    }
    if (!descended) {
      if (['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension) && triedStairs.size < 3
          && candidateEvidence.length === 4 && candidateEvidence.every(e => e.reason === 'unsupported')) {
        const {here, points, parents} = await reachableNetherGround(ctx, 200, 16);
        triedStairs.add(here.toString());
        let approach;
        for (const p of points) {
          if (p.y !== here.y || triedStairs.has(p.toString())) continue;
          const heading = CARDINAL_HEADINGS.find(h => [1, 2, 3].every(d => {
            const next = p.offset(h.x * d, -d, h.z * d);
            const ground = bot.blockAt(next.offset(0, -1, 0));
            return ground?.boundingBox === 'block' && !isHazardBlock(ground)
              && !netherRouteExclusion(bot, {position: next}) && !besideDrop(bot, next)
              && safeStairOpening(bot, next) && safeStairOpening(bot, next.offset(0, 1, 0));
          }));
          if (heading) { approach = {p, heading}; break; }
        }
        if (approach && triedStairs.size < 3) {
          triedStairs.add(approach.p.toString());
          if (await followNetherPath(ctx, parents, approach.p) === 'reached') {
            preferred = approach.heading;
            step--;
            continue;
          }
          checkInterrupted(ctx);
        }
      }
      const error = new Error(
        `没有安全的阶梯落点，已停止下探（当前 ${formatPosition(feet)}${failures.length ? `；${failures.join('；')}` : ''}）`,
      );
      error.data = {
        phase: 'safe_stop',
        reason: 'no_safe_stair',
        position: { x: feet.x, y: feet.y, z: feet.z },
        target_y: targetY === null || targetY === undefined || !Number.isFinite(Number(targetY))
          ? null
          : Math.floor(Number(targetY)),
        candidates: candidateEvidence,
      };
      throw error;
    }
  }
  return returnFootings;
}

// 挖一条支巷，然后原路走回主巷。
async function digBranch(ctx, junction, heading, length, state, lowHealth = LOW_HEALTH) {
  const side = pickPerpendicular(ctx, junction, heading);
  if (!side) return { ok: false, moved: false };
  let position = junction;
  let moved = false;
  for (let step = 1; step <= length; step += 1) {
    requireConnected(ctx);
    checkHealth(ctx, lowHealth);
    const minedBefore = state.mined;
    const result = await digForward(ctx, position, side, state, {countSteps: false, lowHealth});
    checkInterrupted(ctx);
    if (!result.ok) return { ok: false, moved: moved || state.mined > minedBefore };
    position = result.position;
    moved = true;
  }
  state.branches += 1;
  // 原路退回主巷。
  for (let step = 0; step < length; step += 1) {
    checkHealth(ctx, lowHealth);
    const back = offsetPos(position, -side.x, 0, -side.z);
    const walk = await stepForward(ctx, back);
    if (walk !== 'reached') return { ok: false, moved: true };
    position = back;
  }
  return { ok: true, moved: false };
}

// 选一个与 heading 垂直、且前方不是岩浆水的地方。
function pickPerpendicular(ctx, position, heading) {
  const bot = ctx.bot;
  const options = [
    { x: -heading.z, z: heading.x, name: `${heading.name}-left` },
    { x: heading.z, z: -heading.x, name: `${heading.name}-right` },
  ];
  for (const option of options) {
    const front = blockAtPos(bot, offsetPos(position, option.x, 0, option.z));
    if (isHazardBlock(front)) continue;
    return option;
  }
  return null;
}

// 顺路找矿，记录坐标。
function scanOre(ctx, name, radius = 8) {
  const bot = ctx.bot;
  const registry = registryOf(ctx);
  const entry = registry?.blocksByName?.[name];
  if (!entry) return [];
  try {
    return bot.findBlocks({ matching: entry.id, maxDistance: radius, count: 8 });
  } catch {
    return [];
  }
}

// ---------------------------------------------------------------------------
// 技能：mine_collect
// ---------------------------------------------------------------------------

// 挖指定方块：换工具 → 挖 → 等掉落物 → 走过去真的捡起来 → 核对背包数量。
// 三类失败都会说清楚：挖完没掉、掉落物掉进岩浆或水里、距离太远。
function surfaceFooting(bot, column) {
  for (const dy of SURFACE_HEIGHT_OFFSETS) {
    const feet = column.offset(0, dy, 0);
    if (dryMiningFooting(bot, feet) && surfaceSkyLight(bot, feet) > 0) return feet;
  }
  return null;
}

// 为远处的树找连通的干地。每六格取一个落脚点，并检查中间列，实际走步仍由寻路器验收。
export async function surfaceWoodRoute(ctx, trunks) {
  const bot = ctx.bot;
  const start = bot.entity.position.floored();
  if (!trunks.length || trunks.some(p => start.distanceTo(p) <= 24)) return null;
  const queue = [{point: start, parent: null}];
  const visited = new Set([`${start.x},${start.z}`]);
  for (let i = 0; i < queue.length && i < 1800; i++) {
    if (i % 16 === 0) {
      await yieldToGame();
      checkInterrupted(ctx);
    }
    const node = queue[i];
    const target = trunks.find(p => node.point.distanceTo(p) <= 7);
    if (target) {
      const path = [];
      for (let n = node; n.parent; n = n.parent) path.push(n.point);
      return { target, path: path.reverse() };
    }
    for (const {x, z} of CARDINAL_HEADINGS) {
      const end = node.point.offset(x * 6, 0, z * 6);
      const key = `${end.x},${end.z}`;
      if (visited.has(key) || Math.hypot(end.x - start.x, end.z - start.z) > 140) continue;
      const middle = surfaceFooting(bot, node.point.offset(x * 3, 0, z * 3));
      if (!middle || Math.abs(middle.y - node.point.y) > 3) continue;
      const next = surfaceFooting(bot, middle.offset(x * 3, 0, z * 3));
      if (!next || Math.abs(next.y - middle.y) > 3) continue;
      visited.add(key);
      queue.push({ point: next, parent: node });
    }
  }
  return null;
}

async function selectSurfaceTrunk(ctx, positions, paths) {
  const bot = ctx.bot;
  const base = bot.entity.position.floored();
  const trunks = new Map();
  const samples = new Map();
  for (const p of positions) {
    const key = `${p.x},${p.z}`;
    if (!trunks.has(key) || trunks.get(key).y > p.y) trunks.set(key, p);
  }
  const route = await surfaceWoodRoute(ctx, [...trunks.values()]);
  if (route) {
    paths.set(route.target, route.path);
    return route.target;
  }
  let best;
  let bestCost = Infinity;
  for (const trunk of trunks.values()) {
    await yieldToGame();
    checkInterrupted(ctx);
    const dx = trunk.x - base.x, dz = trunk.z - base.z;
    const distance = Math.hypot(dx, dz);
    let cost = base.distanceTo(trunk);
    // 每十二格采样一次已加载地形。同一批候选共用采样，优先选择干路较连续的树。
    for (let step = 12; step < distance && cost < bestCost; step += 12) {
      const ratio = step / distance;
      const column = base.offset(Math.round(dx * ratio), Math.round((trunk.y - base.y) * ratio), Math.round(dz * ratio));
      const key = `${column.x},${column.y},${column.z}`;
      if (!samples.has(key)) samples.set(key, Boolean(surfaceFooting(bot, column)));
      if (!samples.get(key)) cost += 24;
    }
    if (cost < bestCost) {
      best = trunk;
      bestCost = cost;
    }
  }
  return best;
}

function woodReach(bot, position) {
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  return eye.distanceTo(position.offset(0.5, 0.5, 0.5));
}

function reachableWood(bot, position) {
  if (woodReach(bot, position) > MINE_REACH) return false;
  const block = bot.blockAt(position);
  return block && (!bot.canSeeBlock || bot.canSeeBlock(block));
}

function verticalLogSpan(bot, position) {
  const at = toVec3(bot, position), name = bot.blockAt(at, false)?.name;
  const upright = p => {
    const block = bot.blockAt(p, false);
    return block?.name === name && (!block.getProperties || block.getProperties().axis === 'y');
  };
  if (!name || !upright(at)) return {bottom: at.y, top: at.y};
  let bottom = at.y, top = at.y;
  const lowest = bot.game?.minY ?? -64, highest = lowest + (bot.game?.height ?? 384) - 1;
  while (bottom > lowest && upright(at.offset(0, bottom - at.y - 1, 0))) bottom--;
  while (top < highest && upright(at.offset(0, top - at.y + 1, 0))) top++;
  return {bottom, top};
}

function availableLogFace(bot, block, feet) {
  return Boolean(bot.world?.raycast && block?.shapes && blockInReach(bot, block, feet));
}

async function approachWoodOnDryGround(ctx, target, {sunlitOnly = true} = {}) {
  const {bot} = ctx;
  target = toVec3(bot, target);
  const block = blockAtPos(bot, target);
  if (availableLogFace(bot, block)) return 'reached';
  const feet = dryFootCell(bot, bot.entity.position);
  const radius = Math.abs(feet.x - target.x) + Math.abs(feet.z - target.z) + 12;
  if (radius > 72 || !dryMiningFooting(bot, feet) || (sunlitOnly && !(surfaceSkyLight(bot, feet) > 0))) return null;
  const route = await reachableDryGround(ctx, 1800, radius, false, false, -Infinity, false, null, true,
    {destination: target, accept: p => !p.offset(0, -1, 0).equals(target) && availableLogFace(bot, block, p.offset(0.5, 0, 0.5))});
  if (!route.target) return null;
  const check = () => {
    requireConnected(ctx);
    checkInterrupted(ctx);
    checkHealth(ctx);
    checkNearbyHostiles(ctx);
  };
  ctx.log?.('沿连通干地靠近树干', formatPosition(target), '落脚', formatPosition(route.target));
  const outcome = await followDryGroundCells(ctx, route.parents, route.target, check);
  if (outcome !== 'reached') return outcome;
  const current = blockAtPos(bot, target);
  return current?.name === block?.name && availableLogFace(bot, current) ? 'reached' : 'unreachable';
}

async function walkToSurfaceLog(target, ctx) {
  const { bot } = ctx;
  const horizontal = p => Math.hypot(target.x - p.x, target.z - p.z);
  // 长距离整段寻路经常在规划中超时。沿朝向分段找日照干地，每段核对实际位移。
  for (let segment = 0; segment < 10 && horizontal(bot.entity.position) > 24; segment++) {
    const origin = bot.entity.position.clone();
    const distance = horizontal(origin);
    const heading = Math.atan2(target.z - origin.z, target.x - origin.x);
    let advanced = false;
    for (const angle of [heading, heading + Math.PI / 5, heading - Math.PI / 5]) {
      checkInterrupted(ctx);
      checkHealth(ctx);
      checkNearbyHostiles(ctx);
      const column = origin.floored().offset(Math.round(16 * Math.cos(angle)), 0, Math.round(16 * Math.sin(angle)));
      const waypoint = surfaceFooting(bot, column);
      if (!waypoint) continue;
      const outcome = await ctx.walkOnce(waypoint.x, waypoint.y, waypoint.z, 2, 12000);
      if (outcome === 'cancelled' || outcome === 'stopped') return outcome;
      if (horizontal(bot.entity.position) <= distance - 4) {
        advanced = true;
        break;
      }
    }
    if (!advanced) {
      const ground = await reachableDryGround(ctx, 1800, 28);
      let closest, remaining = horizontal(bot.entity.position) - 4;
      for (const point of ground.points) {
        const d = horizontal(point);
        if (d < remaining && surfaceSkyLight(bot, point) > 0) {
          closest = point;
          remaining = d;
        }
      }
      const check = () => {
        checkInterrupted(ctx);
        checkHealth(ctx);
        checkNearbyHostiles(ctx);
      };
      if (closest) {
        const outcome = await followDryGround(ctx, ground.parents, closest, check);
        if (outcome === 'cancelled' || outcome === 'stopped') return outcome;
        if (horizontal(bot.entity.position) <= distance - 4) continue;
      }
      const bankGround = ground.here.equals(bot.entity.position.floored()) ? ground : await reachableDryGround(ctx, 1800, 28);
      const crossing = await findSurfaceCrossing(ctx, bankGround, target, 4, []);
      if (!crossing || !await crossSurfaceWater(ctx, bankGround, crossing, check)) return 'unreachable';
    }
  }
  checkInterrupted(ctx);
  checkHealth(ctx);
  checkNearbyHostiles(ctx);
  if (reachableWood(bot, target)) return 'reached';
  if (horizontal(bot.entity.position) > 24) return 'unreachable';
  // 高处树干需要能看见且够得着的干地站位。复用近木搜索，允许沿干地绕开地势落差。
  if (bot.world?.raycast && target.y >= bot.entity.position.y + 3 && horizontal(bot.entity.position) <= 16) {
    return await approachWoodOnDryGround(ctx, target, {sunlitOnly: false}) ?? 'unreachable';
  }
  const outcome = await ctx.travelToBlock(target, 30000);
  if (outcome === 'unreachable' && reachableWood(bot, target)) return 'reached';
  return outcome;
}

async function approachSurfaceLog(target, ctx, path) {
  ctx.reportProgress?.('searching', '前往地表原木', 0, { surface_trunk: { x: target.x, y: target.y, z: target.z } });
  return withDryMiningMovement(ctx, async () => {
    for (const point of path || []) {
      checkInterrupted(ctx);
      checkHealth(ctx);
      checkNearbyHostiles(ctx);
      const outcome = await ctx.walkOnce(point.x, point.y, point.z, 1, 12000);
      if (outcome === 'cancelled' || outcome === 'stopped') return outcome;
      if (outcome !== 'reached') break;
    }
    return walkToSurfaceLog(target, ctx);
  }, { surfaceOnly: true });
}

function canMineOreFromDryGround(bot, block) {
  return bot.entity.onGround === true && dryMiningFooting(bot, bot.entity.position) &&
    block?.shapes?.length && !supportsMiningFooting(bot, block.position) && blockInReach(bot, block);
}

function safeDryOreOpening(bot, position) {
  const under = bot.blockAt(position.offset(0, -1, 0), false);
  return under && !waterLike(under) && !isHazardBlock(under) && safeStairOpening(bot, position);
}

async function digDryOreOpening(ctx, position, opening, stillAllowed) {
  const {bot} = ctx;
  const block = bot.blockAt(position, false);
  if (!block) return {ok: false, reason: 'missing'};
  const tool = opening.pick(block);
  if (!tool) return {ok: false, reason: 'tool_limited'};
  return digAt(ctx, position, {
    expectName: block.name, tool,
    useTool: opening.useTool ? held => opening.useTool(held, block) : undefined,
    routeCheck: () => {
      const current = bot.blockAt(position, false);
      return (!stillAllowed || stillAllowed()) && current?.name === block.name &&
        canMineOreFromDryGround(bot, current) && safeDryOreOpening(bot, position);
    },
  });
}

// 近处矿脉从可见的岩面逐格开短通道。仅清普通岩石，保留脚下支撑和挡水顶板。
async function approachNearbyOre(ctx, target, opening = null) {
  const bot = ctx.bot;
  let opened = 0;
  let blocked = 'unreachable';
  const ordinary = new Set(['stone', 'deepslate', 'diorite', 'granite', 'andesite', 'tuff', 'dirt', 'cobblestone', 'cobbled_deepslate']);
  const safe = p => {
    const block = bot.blockAt(p);
    return block && !waterLike(block) && !isHazardBlock(block) &&
      (isPassableBlock(block) || ordinary.has(block.name) && safeStairOpening(bot, p));
  };
  const open = async p => {
    if (opening && opened >= 4) return false;
    const result = opening ? await digDryOreOpening(ctx, p, opening) : await digAt(ctx, p);
    if (result.ok) opened++;
    else if (result.reason === 'tool_limited') blocked = result.reason;
    else if (opening && ['dig', 'tool'].includes(result.reason)) blocked = 'mining_unconfirmed';
    return result.ok;
  };
  const center = target.offset(0.5, 0.5, 0.5);
  for (let step = 0; step < 18; step++) {
    checkInterrupted(ctx);
    checkHealth(ctx);
    checkNearbyHostiles(ctx);
    const actual = bot.entity.position, feet = actual.floored();
    const eye = actual.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
    const ray = center.minus(eye), length = ray.norm();
    if (length <= MINE_REACH) {
      const face = bot.world.raycast(eye, ray.scaled(1 / length), length + 0.1);
      if (face?.position.equals(target)) return !opening || canMineOreFromDryGround(bot, face) ? 'reached' : 'unreachable';
      if (face && !face.position.equals(feet.offset(0, -1, 0)) && ordinary.has(face.name) && safe(face.position)) {
        if (!await open(face.position)) return blocked;
        continue;
      }
    }
    const options = [];
    for (const heading of CARDINAL_HEADINGS) {
      for (const rise of [0, 1, -1]) {
        const next = feet.offset(heading.x, rise, heading.z);
        const distance = next.offset(0.5, 1.5, 0.5).distanceTo(center);
        if (distance >= feet.offset(0.5, 1.5, 0.5).distanceTo(center)) continue;
        const floor = bot.blockAt(next.offset(0, -1, 0));
        if (floor?.boundingBox !== 'block' || waterLike(floor) || /magma|campfire|cactus/.test(floor.name)) continue;
        const cells = [next.offset(0, 1, 0), next];
        if (rise > 0) cells.unshift(feet.offset(0, 2, 0));
        if (rise < 0) cells.unshift(next.offset(0, 2, 0));
        if (cells.every(safe)) options.push({next, cells, distance});
      }
    }
    const route = options.sort((a, b) => a.distance - b.distance)[0];
    if (!route) return 'unreachable';
    for (const p of route.cells) {
      if (!safe(p)) return 'unreachable';
      if (!isPassableBlock(bot.blockAt(p)) && !await open(p)) return blocked;
    }
    if (!dryMiningFooting(bot, route.next) || await stepForward(ctx, route.next, true) !== 'reached'
      || !bot.entity.position.floored().equals(route.next)) return 'unreachable';
  }
  return 'unreachable';
}

function orePickHarvests(item, diamond, block) {
  const suitable = diamond ? DIAMOND_PICKAXES.has(item?.name) : item?.name?.endsWith('_pickaxe');
  return suitable && !item.enchants?.some(({name}) => /^(?:minecraft:)?silk_touch$/.test(name)) &&
    (!block?.canHarvest || block.canHarvest(item.type));
}

function dryOrePick(bot, diamond, block = null, keepDurability = 0, usesLeft = remainingPickUses) {
  return bot.inventory.items().find(item => {
    if (!orePickHarvests(item, diamond, block)) return false;
    const durability = usesLeft(item);
    return Number.isFinite(durability) ? durability > keepDurability : !diamond && keepDurability === 0;
  });
}

function observedOreCluster(bot, target, names) {
  const positions = [target], seen = new Set([target.toString()]);
  const neighbors = [[1, 0, 0], [-1, 0, 0], [0, 1, 0], [0, -1, 0], [0, 0, 1], [0, 0, -1]];
  for (let i = 0; i < positions.length && positions.length < 64; i++) {
    for (const delta of neighbors) {
      if (positions.length >= 64) break;
      const p = positions[i].offset(...delta);
      const key = p.toString();
      if (seen.has(key) || !names.has(bot.blockAt(p, false)?.name)) continue;
      positions.push(p);
      seen.add(key);
    }
  }
  return seen;
}

async function walkOreApproach(ctx, path, oreFace = null) {
  for (const stand of path) {
    checkInterrupted(ctx);
    checkHealth(ctx);
    checkNearbyHostiles(ctx);
    if (!dryMiningFooting(ctx.bot, stand)) return 'unreachable';
    // 站在矿块旁边时多走到格内，防止身体仍跨着矿块的边缘。
    const settle = oreFace && stand === path.at(-1) && stand.y === oreFace.y + 1 &&
      stand.distanceTo(oreFace) <= 2 && ctx.bot.setControlState && ctx.bot.look;
    const walked = settle ? await walkDryCell(ctx, stand, 'overworld', false, null, null, {arrivalRadius: 0.18})
      : await stepForward(ctx, stand, true);
    if (walked !== 'reached') return walked;
  }
  return 'reached';
}

async function withDryMiningMovement(ctx, action, { surfaceOnly = false, noScaffolding = false } = {}) {
  const movements = ctx.bot.pathfinder?.movements;
  if (!movements) return action();
  const previous = {
    canDig: movements.canDig,
    exclusionAreasStep: movements.exclusionAreasStep,
    allow1by1towers: movements.allow1by1towers,
    allowParkour: movements.allowParkour,
    maxDropDown: movements.maxDropDown,
    infiniteLiquidDropdownDistance: movements.infiniteLiquidDropdownDistance,
  };
  const pathfinder = ctx.bot.pathfinder;
  const tickTimeout = pathfinder.tickTimeout;
  if (Number.isFinite(tickTimeout)) pathfinder.tickTimeout = Math.min(tickTimeout, 10);
  movements.allow1by1towers = false;
  movements.allowParkour = false;
  movements.maxDropDown = Math.min(previous.maxDropDown ?? 2, 2);
  movements.infiniteLiquidDropdownDistance = false;
  if (surfaceOnly) movements.canDig = false;
  if (noScaffolding) {
    previous.scafoldingBlocks = movements.scafoldingBlocks;
    movements.scafoldingBlocks = [];
  }
  movements.exclusionAreasStep = [...(previous.exclusionAreasStep || []), block => miningRouteExclusion(ctx.bot, block)];
  try {
    return await action();
  } finally {
    pathfinder.tickTimeout = tickTimeout;
    Object.assign(movements, previous);
  }
}

async function mineCollect(args, ctx, knownBlocksOnly = false) {
  const bot = ctx.bot;
  requireConnected(ctx);
  const registry = registryOf(ctx);
  const blockName = String(args.block || 'stone').trim();
  const netherForaging = ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension) &&
    ['red_mushroom', 'brown_mushroom', 'crimson_stem', 'warped_stem'].includes(blockName);
  const requested = Number(args.count ?? 1);
  if (!Number.isInteger(requested) || requested < 1 || requested > 2304) throw new Error('count 必须是 1-2304 的整数');
  const minimumRequested = args.minimum_count == null ? requested : Number(args.minimum_count);
  if (!Number.isInteger(minimumRequested) || minimumRequested < 1 || minimumRequested > requested) {
    throw new Error('minimum_count 必须是 1 到 count 的整数');
  }
  const avoided = Array.isArray(args.avoid_positions) ? args.avoid_positions : [];
  if (avoided.some(p => !p || !['x', 'y', 'z'].every(axis => Number.isFinite(p[axis])))) throw new Error('avoid_positions 必须是有效坐标列表');
  const localVein = args.local_vein === true;
  if (localVein && !/(?:coal|iron|diamond)_ore$/.test(blockName)) throw new Error('近矿短通道只支持煤、铁和钻石矿');
  const range = localVein ? clampInt(args.range, 12, 8, 16) : clampInt(args.range, 32, 8, blockName === 'wood_log' ? 128 : 64);
  const oreBase = blockName.replace(/^deepslate_/, '');
  if (ctx.harvestTask) ctx.harvestTask.policy = JSON.stringify({
    blockName, localVein, noTravel: args.within_reach === true, dryOre: args.dry_ore_approach === true,
  });
  const dryDiamond = !knownBlocksOnly && oreBase === 'diamond_ore' && args.dry_ore_approach === true && overworldOrePickup(bot);
  const ironRoutes = oreBase === 'iron_ore' && bot.world?.raycast && typeof ctx.walkOnce === 'function' &&
    String(bot.game?.dimension).replace(/^minecraft:/,'') === 'overworld' ? ironApproaches(ctx, range) : null;
  const canUseDryOre = typeof bot.world?.raycast === 'function' && typeof ctx.walkOnce === 'function' &&
    typeof bot.inventory?.items === 'function' && typeof bot.equip === 'function';
  const dryOreRoutes = (dryDiamond || (oreBase === 'coal_ore' && overworldOrePickup(bot))) && canUseDryOre
    ? ironApproaches(ctx, range) : null;
  const failedIron = [];
  const failedDryOre = [];
  const failedDiamondStands = new Map();
  const visibleOrePaths = new WeakMap();
  const family = blockName === 'wood_log' ? OVERWORLD_LOGS
    : ['iron_ore', 'coal_ore', 'diamond_ore'].includes(oreBase) ? [oreBase, `deepslate_${oreBase}`]
    : [blockName];
  const targetBlockNames = family.filter(name => registry?.blocksByName?.[name]);
  const targetEntries = targetBlockNames
    .map((name) => registry?.blocksByName?.[name])
    .filter(Boolean);
  if (targetEntries.length === 0) throw new Error(`未知方块 ${blockName}`);
  const entry = targetEntries[0];
  const blockLabel = isDiamondOre(blockName) ? '钻石矿' : blockLabelOf(ctx, blockName);
  // 挖石头拿到的是圆石，挖钻石矿拿到的是钻石，数量按掉落物算。
  const itemName = dropItemName(registry, entry, blockName);
  const itemNames = [...new Set(targetEntries.map(candidate => dropItemName(registry, candidate, candidate.name || blockName)))];
  const countOwned = () => itemNames.reduce((total, name) => total + ctx.countItem(name), 0);
  const label = itemLabelOf(ctx, itemName, blockLabel);
  const owned = countOwned();
  const additional = args.additional === true;
  const inventoryBase = additional ? owned : 0;
  const want = inventoryBase + requested;
  const minimum = inventoryBase + minimumRequested;
  ctx.harvestTask?.require(itemNames, requested, additional ? 'additional' : 'inventory_total');
  const need = want - owned;
  if (need <= 0) {
    return { detail: `背包里已经有 ${owned} 个${label}，不需要再挖`, status: 'succeeded' };
  }
  const matching = targetEntries.map((candidate) => candidate.id);
  const acceptedBlockNames = new Set(targetBlockNames);
  let mined = 0;
  let tried = 0;
  let collected = 0;
  let stoneReserveMisses = 0;
  let lastMinedPosition = null;
  const failures = [];
  const ids = matching.length === 1 ? matching[0] : matching;
  // 满足硬需求后只取手边的储备，把远程寻路的时间留给下一步。
  const reserveOnly = () => minimum < want && countOwned() >= minimum;
  const withinReach = () => args.within_reach === true || reserveOnly();
  const stoneReserve = () => blockName === 'stone' && overworldOrePickup(bot) && reserveOnly();
  const wood = blockName === 'wood_log' || OVERWORLD_LOGS.includes(blockName);
  const surfaceWood = args.surface_wood === true && wood;
  const ordinaryWood = wood && !surfaceWood;
  const canWalkToWood = ordinaryWood && ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension)
    && bot.world?.raycast && bot.setControlState && bot.look;
  const {x, y: startY, z} = bot.entity.position;
  const searchOrigin = {x, y: startY, z};
  const oreLabel = dryDiamond ? '钻石' : '煤炭';
  let unspentDiamondUses = Infinity;
  const unspentByPick = new WeakMap();
  const diamondUsesLeft = item => Math.min(remainingPickUses(item), unspentByPick.get(item) ?? Infinity);
  const availableDiamondUses = () => Math.min(unspentDiamondUses, bot.inventory.items().reduce((total, item) => {
    const uses = diamondUsesLeft(item);
    return total + (orePickHarvests(item, true) && Number.isFinite(uses) && uses > 0 ? uses : 0);
  }, 0));
  const orePick = (block, keepDurability) => dryDiamond && availableDiamondUses() <= 0 ? null
    : dryOrePick(bot, dryDiamond, block, keepDurability, dryDiamond ? diamondUsesLeft : remainingPickUses);
  const roomForOpening = () => availableDiamondUses() > Math.max(1, minimum - countOwned());
  const openingToolState = () => {
    const tools = bot.inventory.items();
    return [roomForOpening(), ...['stone_pickaxe', 'wooden_pickaxe'].map(name =>
      tools.some(item => item.name === name && remainingPickUses(item) > 0))].join(',');
  };
  const useDiamondPick = (tool, block) => {
    const uses = diamondUsesLeft(tool), total = availableDiamondUses();
    if (!orePickHarvests(tool, true, block) || !Number.isFinite(uses) || uses <= 0 || total <= 0) return false;
    // 本地挖掘可能先于槽位同步。一次开挖同时扣除动作总量和当时实际持有的库存对象。
    unspentDiamondUses = total - 1;
    unspentByPick.set(tool, uses - 1);
    return true;
  };
  const shortOpening = dryDiamond ? {
    pick: cover => passagePick(bot, cover, true) ?? (roomForOpening() ? orePick(cover) : null),
    useTool: (tool, cover) => ['stone_pickaxe', 'wooden_pickaxe'].includes(tool?.name)
      ? remainingPickUses(tool) > 0 && cover.canHarvest?.(tool.type)
      : roomForOpening() && useDiamondPick(tool, cover),
  } : {pick: cover => orePick(cover, 1)};
  const oreStop = (reason, detail) => {
    const error = new Error(detail);
    error.data = {phase: 'safe_stop', reason, collected: countOwned() - owned, inventory_count: countOwned()};
    return error;
  };
  const missingOrePick = () => oreStop(dryDiamond ? 'diamond_pickaxe_missing' : 'coal_pickaxe_missing',
    `没有能产出${oreLabel}的可用镐，停止寻找矿面`);
  const hasDryFooting = () => bot.entity.onGround === true && dryMiningFooting(bot, bot.entity.position);
  if (dryDiamond && (!dryOreRoutes || typeof bot.setControlState !== 'function' || typeof bot.look !== 'function' ||
      typeof bot.blockAt !== 'function' || typeof bot.findBlocks !== 'function' || typeof bot.dig !== 'function' ||
      typeof ctx.collectDrops !== 'function')) throw oreStop('ore_route_unavailable', '当前桥接无法核对钻矿路线');
  if (dryDiamond && !hasDryFooting()) throw oreStop('ore_route_footing_unconfirmed', '当前没有已确认的干燥落脚点');
  if (dryOreRoutes && !orePick() && !reserveOnly()) throw missingOrePick();
  let localDiamondRoutesExhausted = false;
  let diamondMiningUnconfirmed = false;
  const failedTrunks = new Set();
  const blockedLogSpans = new Map();
  let failedApproaches = [];
  let lastFailedAt = null;
  let reportedStall = false;
  let surfaceBatch = null;
  let miningBatch = null;
  const surfacePaths = new WeakMap();
  // 只在地表补木时筛选；在区块扫描阶段就排除深处构件，避免它们占满最近候选。
  const surfaceLog = (position) => position.y >= startY - 16 && position.y <= startY + 32 &&
    !failedTrunks.has(`${position.x},${position.z}`) &&
    CARDINAL_HEADINGS.some(({ x, z }) =>
      surfaceSkyLight(bot, position.offset(x, 0, z)) > 0);
  const allowedSite = p => !avoided.some(danger => Math.hypot(p.x - danger.x, p.z - danger.z) < 8) &&
    !ctx.harvestTask?.blockedSite(p);
  const seeOre = p => canMineOreFromDryGround(bot, blockAtPos(bot, p));
  const allowedLog = p => {
    const approaches = blockedLogSpans.get(`${p.x},${p.z}`);
    const sameApproach = approaches?.some(({bottom, top, feet}) => p.y >= bottom && p.y <= top &&
      distanceBetween(bot.entity.position, feet) < 8);
    return !sameApproach || availableLogFace(bot, blockAtPos(bot, p));
  };
  const scan = async (excludedCount, excluded) => {
    const nearby = withinReach();
    const tools = dryDiamond ? openingToolState() : null;
    const allowedDryOre = p => {
      const here = bot.entity.position;
      const sameApproach = failedDryOre.some(({anchor, cluster, failedForTools}) =>
        (!failedForTools || failedForTools === tools) && cluster.has(p.toString()) &&
        Math.abs(here.y - anchor.y) <= 1 && Math.hypot(here.x - anchor.x, here.z - anchor.z) <= 2);
      return !sameApproach || seeOre(p);
    };
    for (const failure of failedDryOre) {
      const alreadyReconsidered = failure.reconsidered && (!failure.failedForTools || failure.reconsideredWithTools === tools);
      if (alreadyReconsidered || !allowedDryOre(failure.position)) continue;
      const {x, y, z} = failure.position;
      excluded.delete(`${x},${y},${z}`);
      failure.reconsidered = true;
      failure.reconsideredWithTools = tools;
    }
    // 同一立足点只扫描一批树干。地形可能发生变化，使用前仍检查实际方块和天空光。
    const origin = bot.entity.position;
    const batchOrigin = surfaceWood && !nearby ? origin.floored() : null;
    if (batchOrigin && surfaceBatch?.origin.equals(batchOrigin)) {
      const remaining = surfaceBatch.positions.filter(p => !excluded.has(`${p.x},${p.y},${p.z}`) && surfaceLog(p));
      if (remaining.length) return remaining;
    }
    const reuseMiningBatch = !surfaceWood && !nearby;
    if (reuseMiningBatch && miningBatch && distanceBetween(origin, miningBatch.origin) < 4) {
      const remaining = miningBatch.positions.filter(p =>
        !excluded.has(`${p.x},${p.y},${p.z}`) && distanceBetween(origin, p) <= range && allowedLog(p) && allowedDryOre(p) &&
        acceptedBlockNames.has(blockAtPos(bot, p)?.name));
      if (remaining.length) return remaining;
    }
    const count = avoided.length ? 512 : Math.max(need * 4, surfaceWood && !nearby ? 128 : 8) + excludedCount;
    const matches = surfaceWood && !nearby && bot.world?.getColumn
      ? await scanSurfaceLogs(bot, targetEntries, range, count, startY, p => allowedSite(p) && surfaceLog(p), () => checkInterrupted(ctx))
      : ironRoutes && bot.world.getColumn && targetEntries.every(b => Number.isInteger(b.minStateId) && Number.isInteger(b.maxStateId))
      ? await scanIron(ctx, targetEntries, nearby ? Math.ceil(MINE_REACH) : range, Math.max(need * 4, 8),
        p => !excluded.has(`${p.x},${p.y},${p.z}`) && allowedSite(p))
      : bot.findBlocks({ matching: ids, maxDistance: nearby ? Math.ceil(MINE_REACH) : range, count,
        ...(surfaceWood ? { useExtraInfo: block => allowedSite(block.position) && surfaceLog(block.position) }
          : blockedLogSpans.size ? { useExtraInfo: block => allowedLog(block.position) }
            : dryDiamond || failedDryOre.length ? { useExtraInfo: block => allowedSite(block.position) && allowedDryOre(block.position) } : {}) });
    const positions = matches
      .filter(p => !nearby || (dryOreRoutes ? seeOre(p) : (surfaceWood ? woodReach(bot, p) : distanceBetween(bot.entity.position, p)) <= MINE_REACH))
      .filter(p => allowedSite(p) && allowedLog(p) && allowedDryOre(p));
    if (blockName.endsWith('_log') || blockName.endsWith('_stem')) {
      positions.sort((a, b) => Math.hypot(a.x - origin.x, a.z - origin.z) - Math.hypot(b.x - origin.x, b.z - origin.z) || a.y - b.y);
    }
    if (batchOrigin) surfaceBatch = {origin: batchOrigin, positions};
    if (reuseMiningBatch) miningBatch = {origin: origin.clone(), positions};
    if (dryDiamond && !nearby) {
      // 只有扫描确认没有候选才记录耗尽。动作次数上限、取消和失去工具分别回报。
      localDiamondRoutesExhausted = !positions.some(({x, y, z}) => !excluded.has(`${x},${y},${z}`));
    }
    return positions;
  };
  const chooseCandidate = async (positions) => {
    if (dryOreRoutes && !withinReach()) {
      const visible = await dryOreRoutes.visiblePath(positions);
      if (visible) {
        visibleOrePaths.set(visible.position, visible.path);
        return visible.position;
      }
    }
    if (surfaceWood) {
      const visible = positions.find(p => reachableWood(bot, p));
      if (visible) return visible;
    }
    if (surfaceWood && !lastMinedPosition) return selectSurfaceTrunk(ctx, positions, surfacePaths);
    const origin = lastMinedPosition || bot.entity.position;
    const ordered = positions.sort((a, b) => {
      const aAdjacent = lastMinedPosition && Math.abs(a.x - lastMinedPosition.x) + Math.abs(a.y - lastMinedPosition.y) + Math.abs(a.z - lastMinedPosition.z) === 1;
      const bAdjacent = lastMinedPosition && Math.abs(b.x - lastMinedPosition.x) + Math.abs(b.y - lastMinedPosition.y) + Math.abs(b.z - lastMinedPosition.z) === 1;
      if (aAdjacent !== bAdjacent) return aAdjacent ? -1 : 1;
      return distanceBetween(origin, a) - distanceBetween(origin, b);
    });
    if (!surfaceWood && bot.canSeeBlock) {
      const visible = ordered.find(p => {
        if (distanceBetween(bot.entity.position, p) > MINE_REACH) return false;
        const block = blockAtPos(bot, p);
        return block && bot.canSeeBlock(block);
      });
      if (visible) return visible;
    }
    const first = ordered[0];
    if (!canWalkToWood || distanceBetween(bot.entity.position, first) <= MINE_REACH) return first;
    const {bottom} = verticalLogSpan(bot, first);
    return ordered.reduce((best, p) => p.x === first.x && p.z === first.z && p.y >= bottom && p.y < best.y ? p : best, first);
  };
  // 地表补木由阶段规划扩大搜索半径并核对换区。空扫描时保留原点，让下一轮复用已加载地形。
  for await (const position of resourceCandidates(ctx, ids, range, Math.max(need * 4, 8), scan, chooseCandidate,
    () => dryDiamond || localVein || knownBlocksOnly || netherForaging || surfaceWood || withinReach() || (ironRoutes && failedIron.length > 0))) {
    if (countOwned() - owned >= need || (dryOreRoutes && tried >= 512)) break;
    requireConnected(ctx);
    checkHealth(ctx, netherForaging ? 2 : LOW_HEALTH);
    checkNearbyHostiles(ctx);
    if (dryOreRoutes && !orePick()) {
      if (reserveOnly()) break;
      throw missingOrePick();
    }
    tried += 1;
    const block = blockAtPos(bot, position);
    if (!block || !acceptedBlockNames.has(block.name)) {
      failures.push(`${formatPosition(position)} 的${blockLabel}已经不见了`);
      continue;
    }
    if (blockName === 'obsidian' && knownBlocksOnly && bot.pathfinder?.movements) {
      if (!obsidianOpeningIsDry(bot, position)) {
        failures.push(`${formatPosition(position)} 挖开后缺少安全落脚点或会引入岩浆`);
        continue;
      }
      try {
        await moveNearBlock(ctx, position, '开采黑曜石', {needsSight: true, guarded: true,
          acceptsFeet: feet => !feet.equals(position.offset(0, 1, 0))});
      } catch (error) {
        requireConnected(ctx);
        checkInterrupted(ctx);
        if (error.data?.reason === 'nearby_hostiles' || error.data?.reason === 'low_health') throw error;
        failures.push(error.message);
        continue;
      }
      if (!obsidianOpeningIsDry(bot, position) || bot.entity.position.floored().equals(position.offset(0, 1, 0))) {
        failures.push(`${formatPosition(position)} 在靠近后失去安全开采条件`);
        continue;
      }
    }
    const distance = surfaceWood ? woodReach(bot, position) : distanceBetween(bot.entity.position, position);
    const dryWoodApproach = canWalkToWood && !availableLogFace(bot, block);
    const outOfReach = dryOreRoutes ? !seeOre(position) : distance > MINE_REACH;
    const shortMine = (localVein || /(?:iron|diamond)_ore$/.test(block.name)) && distance <= 16 && !withinReach()
      && bot.world?.raycast && typeof ctx.walkOnce === 'function' && dryMiningFooting(bot, bot.entity.position);
    if (localVein && !shortMine && !withinReach()) continue;
    if (shortMine || outOfReach || dryWoodApproach) {
      if (withinReach()) continue;
      let outcome;
      let failedForTools = null;
      if (dryOreRoutes) {
        const oreKey = dryDiamond ? position.toString() : null;
        const triedStands = oreKey ? failedDiamondStands.get(oreKey) : null;
        const tools = triedStands ? openingToolState() : null;
        const failedStands = triedStands && new Set([...triedStands]
          .filter(([, failure]) => failure === null || failure === tools).map(([stand]) => stand));
        // 近处矿面被挡时，从已站稳的当前位置开短口，避免走到几何距离更近却被隔住的一侧。
        const shortFromHere = dryDiamond && distance <= MINE_REACH && !supportsMiningFooting(bot, position) &&
          !failedStands?.has(dryFootCell(bot, bot.entity.position).toString());
        const path = visibleOrePaths.get(position) ??
          (shortFromHere ? [] : await dryOreRoutes.pathTo(position, {keepSupport: true, failedStands}));
        outcome = 'unreachable';
        if (path) {
          ctx.log?.(`沿已检查的干地靠近${blockLabel}`, formatPosition(position), '脚位', formatPosition(path.at(-1) || bot.entity.position));
          outcome = await withDryMiningMovement(ctx, async () => {
            const walked = await walkOreApproach(ctx, path, position);
            if (walked !== 'reached') return walked;
            if (seeOre(position)) return 'reached';
            const stand = dryDiamond && hasDryFooting() ? dryFootCell(bot, bot.entity.position).toString() : null;
            const result = await approachNearbyOre(ctx, position, shortOpening);
            if (dryDiamond && result === 'tool_limited') failedForTools = openingToolState();
            if (stand && (result === 'unreachable' || failedForTools)) {
              // 同一开口缺工具时保留实测站位。补到可用工具后允许重试，露出的矿面照常检查。
              const attempts = triedStands ?? new Map();
              attempts.set(stand, failedForTools);
              failedDiamondStands.set(oreKey, attempts);
            }
            return result;
          }, {surfaceOnly: true});
          dryOreRoutes.terrainChanged();
        } else if (triedStands && [...triedStands.values()].includes(tools)) {
          failedForTools = tools;
        }
      } else if (ironRoutes && !localVein) {
        const path = ironFaceInReach(bot,position) ? [] : await ironRoutes.pathTo(position);
        outcome = 'unreachable';
        if (path) {
          outcome = await withDryMiningMovement(ctx, async () => {
            const walked = await walkOreApproach(ctx, path);
            if (walked !== 'reached') return walked;
            const approach = await approachNearbyOre(ctx, position);
            if (approach === 'unreachable') ironRoutes.blockedFace(position);
            return approach;
          }, {surfaceOnly: true});
        }
      } else if (shortMine) {
        outcome = await withDryMiningMovement(ctx, () => approachNearbyOre(ctx, position), {surfaceOnly: true});
      } else if (surfaceWood) {
        outcome = await approachSurfaceLog(position, ctx, surfacePaths.get(position));
      } else if (dryWoodApproach) {
        outcome = await approachWoodOnDryGround(ctx, position) ?? await ctx.travelToBlock(position, 30000);
      } else if (netherForaging && bot.pathfinder?.movements) {
        const blazes = Object.values(bot.entities || {}).filter(entity => entity?.name === 'blaze' &&
          entity.isValid !== false && entity.position);
        outcome = await withDryGroundMovement(bot, () => {
          const movements = bot.pathfinder.movements;
          movements.exclusionAreasStep.push(block => {
            if (!block?.position) return 1000;
            const feet = block.position.offset(0.5, 0, 0.5);
            return blazes.some(entity => entity.isValid !== false && entity.position.distanceTo(feet) <= 12 &&
              !blazeBehindCover(bot, entity, feet)) ? 1000 : 0;
          });
          return ctx.travelToBlock(position, 15000);
        }, true);
      } else {
        outcome = await ctx.travelToBlock(position, 30000);
      }
      checkInterrupted(ctx);
      if (outcome === 'cancelled' || outcome === 'stopped') throw new Error('采集被取消：收到新的指令或连接断开');
      if (outcome === 'low_health') throw new Error(`血量不足，撤退中止采集（血量 ${bot.health}）`);
      if (outcome !== 'reached') {
        ctx.harvestTask?.failedSite(position, outcome || 'unreachable');
        failures.push(`${formatPosition(position)} 距离 ${distance.toFixed(1)} 格，太远走不过去`);
        if (ironRoutes) failedIron.push({x:position.x,y:position.y,z:position.z});
        if (dryOreRoutes) {
          const anchor = bot.entity.position.clone();
          const cluster = observedOreCluster(bot, position, acceptedBlockNames);
          failedDryOre.push({anchor, cluster, position, failedForTools});
          if (dryDiamond && outcome === 'mining_unconfirmed') diamondMiningUnconfirmed = true;
          ctx.log?.(`当前站位${blockLabel}路线未验实，继续查找其他候选`,
            {target: floorPos(position), position: anchor, known_ore_blocks: cluster.size});
        }
        if (ordinaryWood) {
          const key = `${position.x},${position.z}`;
          const approaches = blockedLogSpans.get(key) ?? [];
          approaches.push({...verticalLogSpan(bot, position), feet: bot.entity.position.clone()});
          blockedLogSpans.set(key, approaches);
        }
        if (surfaceWood) {
          failedTrunks.add(`${position.x},${position.z}`);
          failedApproaches.push({x: position.x, y: position.y, z: position.z});
          const feet = bot.entity.position;
          if (!reportedStall && range <= 64 && failedApproaches.length === 2 && feet.distanceTo(lastFailedAt) <= 4) {
            reportedStall = true;
            ctx.reportProgress?.('search_stalled', '此处连续两棵树无法抵达', 0, {resource: blockName, failed_targets: 2});
          }
          lastFailedAt = feet.clone();
          if (failedApproaches.length >= 3) break;
        }
        continue;
      }
    }
    checkHealth(ctx, netherForaging ? 2 : LOW_HEALTH);
    checkNearbyHostiles(ctx);
    const feet = floorPos(bot.entity.position);
    const reserveAnchor = stoneReserve() ? dryFootCell(bot, bot.entity.position) : null;
    if (reserveAnchor) {
      // 最低圆石已入包，只补同层、下有完整干支撑的石料，保留深洞和水体的顶板。
      if (bot.entity.onGround !== true || !reserveStoneFooting(bot, reserveAnchor)) break;
      if (position.y !== reserveAnchor.y || !fullDryMiningSupport(blockAtPos(bot, offsetPos(position, 0, -1, 0)))) continue;
    }
    if ((localVein || PASSAGE_STONE.has(block.name) || /(?:iron|diamond)_ore$/.test(block.name)) && !safeStairOpening(bot, position)) {
      failures.push(`${formatPosition(position)} 邻接流体、未知空间或不稳定顶板，保留矿壁`);
      continue;
    }
    if (ironRoutes && withinReach() && !ironFaceInReach(bot,position)) {
      failures.push(`${formatPosition(position)} 的矿面被遮挡`);
      continue;
    }
    if (feet.x === position.x && feet.z === position.z && feet.y - 1 === position.y) {
      const below = blockAtPos(bot, offsetPos(position, 0, -1, 0));
      if (!below || below.boundingBox !== 'block' || isHazardBlock(below)) {
        failures.push(`${formatPosition(position)} 是脚下支撑，下面没有安全落脚点`);
        continue;
      }
    }
    const tool = dryOreRoutes ? orePick(block) : undefined;
    if (dryOreRoutes && !tool) {
      if (reserveOnly()) break;
      throw missingOrePick();
    }
    const blockDrop = dropItemName(registry, registry.blocksByName[block.name], block.name);
    if (!hasDropCapacity(bot, [blockDrop, block.name])) {
      if (reserveOnly()) break;
      const error = new Error(`背包没有空间存放${label}`);
      error.status = countOwned() > owned ? 'partial' : 'blocked';
      error.data = {reason: 'harvest_inventory_full', inventory_count: countOwned()};
      throw error;
    }
    const beforeDig = countOwned();
    const dug = await digAt(ctx, position, {expectName: block.name, tool,
      useTool: dryDiamond ? held => useDiamondPick(held, block) : undefined, routeCheck: dryOreRoutes
      ? () => blockAtPos(bot, position)?.name === block.name && seeOre(position) &&
        (dryDiamond ? safeDryOreOpening(bot, position) : safeStairOpening(bot, position))
      : undefined});
    checkInterrupted(ctx);
    if (!dug.ok) {
      failures.push(`${formatPosition(position)} ${dug.message}`);
      if (dryDiamond && ['dig', 'tool', 'tool_limited'].includes(dug.reason)) diamondMiningUnconfirmed = true;
      if (dug.reason === 'tool' && isDiamondOre(block.name)) break;
      continue;
    }
    mined += 1;
    const drop = blockDrop;
    const batch = [position];
    const batchAnchor = (ironRoutes || dryOreRoutes) && !dryDiamond && bot.entity.onGround === true &&
      want - countOwned() > 2 && bot.inventory?.emptySlotCount?.() > 0 ? dryFootCell(bot, bot.entity.position) : null;
    if (batchAnchor && dryMiningFooting(bot, batchAnchor) && !besideDrop(bot, batchAnchor)) {
      const candidates = bot.findBlocks({ matching: ids, maxDistance: NEARBY_ORE_REACH, count: 8 });
      for (const candidate of candidates) {
        if (batch.length >= 3 || want - countOwned() <= batch.length || !dryFootCell(bot, bot.entity.position).equals(batchAnchor)) break;
        if (distanceBetween(candidate, position) === 0 || !allowedSite(candidate) ||
            !ironFaceInReach(bot, candidate, bot.entity.position, NEARBY_ORE_REACH) ||
            supportsMiningFooting(bot, candidate) || !safeStairOpening(bot, candidate) ||
            !fullDryMiningSupport(bot.blockAt(candidate.offset(0, -1, 0), false))) continue;
        const face = blockAtPos(bot, candidate);
        if (!acceptedBlockNames.has(face?.name) || dropItemName(registry, registry.blocksByName[face.name], face.name) !== drop) continue;
        checkHealth(ctx);
        checkNearbyHostiles(ctx);
        const batchTool = dryOreRoutes ? orePick(face) : undefined;
        if (dryOreRoutes && !batchTool) break;
        const next = await digAt(ctx, candidate, {expectName: face.name, tool: batchTool, passage: true,
          visibleReach: NEARBY_ORE_REACH, routeCheck: () => dryMiningFooting(bot, batchAnchor)});
        if (!next.ok) break;
        batch.push(candidate);
        mined += 1;
      }
    }
    ironRoutes?.terrainChanged();
    dryOreRoutes?.terrainChanged();
    lastMinedPosition = floorPos(batch.at(-1));
    const pickup = reserveAnchor
      ? dryGroundDropPickup(ctx, position, foot => foot.y === reserveAnchor.y && reserveStoneFooting(bot, foot), {timeoutMs: 3000})
      : dryDiamond ? dryGroundDropPickup(ctx, position, foot => dryMiningFooting(bot, foot), {opening: shortOpening})
      : batch.length > 1 ? { accept: item => batch.some(at => distanceBetween(item.position, at) <= 2) &&
        dryMiningFooting(bot, item.position) && !besideDrop(bot, item.position), timeoutMs: 2500 } : undefined;
    const collect = async () => {
      let gained = countOwned() - beforeDig;
      let missed = [];
      for (let step = 0; step < batch.length && countOwned() < want; step += 1) {
        checkHealth(ctx, netherForaging ? 2 : LOW_HEALTH);
        checkNearbyHostiles(ctx);
        const result = await collectDrop(ctx, drop, pickup);
        missed = result.missed;
        gained += Math.max(0, result.gained);
        if (result.gained <= 0) break;
      }
      return {gained, missed};
    };
    const dropped = dryOreRoutes || surfaceWood || batch.length > 1
      ? await withDryMiningMovement(ctx, collect, {surfaceOnly: true, noScaffolding: surfaceWood})
      : await collect();
    checkInterrupted(ctx);
    const previouslyCollected = collected;
    collected = countOwned() - owned;
    ctx.reportProgress?.('running', `已采集 ${collected}/${need} ${label}`, Math.min(1, collected / need), {
      item: itemName, collected, target: need,
    });
    if (collected >= need) break;
    if (reserveAnchor && collected + owned >= minimum) {
      // 用整轮背包变化计算，已在挖掘或等候间隙入包的圆石也能清零。
      stoneReserveMisses = collected > previouslyCollected ? 0 : stoneReserveMisses + 1;
      if (stoneReserveMisses >= STONE_RESERVE_MISS_LIMIT) {
        ctx.log?.('停止补采圆石', `连续 ${stoneReserveMisses} 次未增加，背包 ${collected + owned} 个`);
        break;
      }
    } else {
      stoneReserveMisses = 0;
    }
    if (dropped.gained > 0) {
      failedApproaches = [];
      lastFailedAt = null;
      continue;
    }
    const state = dropFailureState(ctx, position);
    failures.push(`${formatPosition(position)} ${classifyDropOutcome(state)}`);
    if (surfaceWood) failedTrunks.add(`${position.x},${position.z}`);
  }
  if (dryDiamond && countOwned() < minimum) {
    requireConnected(ctx);
    checkHealth(ctx);
    checkNearbyHostiles(ctx);
    if (!orePick()) throw missingOrePick();
    const tools = openingToolState();
    if (failedDryOre.some(failure => failure.failedForTools === tools)) {
      throw oreStop('diamond_pickaxe_needs_durability', '可用镐的耐久不足以安全打开短钻矿通道');
    }
    if (!hasDryFooting()) throw oreStop('ore_route_footing_unconfirmed', '无法确认最后到达的钻矿落脚点');
    if (diamondMiningUnconfirmed) localDiamondRoutesExhausted = false;
  }
  const searchFailure = (reason, detail) => {
    const error = new Error(detail);
    if (failedIron.length || failedDryOre.length || (dryDiamond && localDiamondRoutesExhausted)) {
      const failedPositions = ironRoutes ? failedIron : failedDryOre.map(site => floorPos(site.position));
      error.data = {reason: failedPositions.length ? 'ore_route_stalled' : reason, collected: countOwned() - owned,
        resource_search: {resource: dryDiamond ? oreBase : blockName, origin: searchOrigin, range, attempted: tried,
          route_scans: (ironRoutes || dryOreRoutes).scans, failed_positions: failedPositions.slice(0, 32), inventory_count: countOwned(),
          ...(dryDiamond && localDiamondRoutesExhausted ? {local_routes_exhausted: true} : {})}};
    }
    if (surfaceWood) {
      error.data = {reason, resource_search: {resource: blockName, origin: searchOrigin,
        range: withinReach() ? MINE_REACH : range, attempted: tried, failed_positions: failedApproaches,
        inventory_count: countOwned()}};
      if (failedApproaches.length) error.data.surface_trunk = failedApproaches.at(-1);
    }
    return error;
  };
  if (tried === 0 && !reserveOnly()) {
    const error = searchFailure('resource_not_found', dryDiamond ? '当前已加载地形内没有可尝试的钻矿候选'
      : `附近 ${withinReach() ? MINE_REACH : range} 格内没有${blockLabel}，一个都没有找到`);
    // 采集范围之外的区块只能用来选下一段路。仍从服务端已加载、具备天光的方块中取线索。
    if (surfaceWood && !withinReach() && range === 128 && !avoided.length && bot.time?.isDay
        && bot.world?.getColumn && bot.entity.position.distanceTo(searchOrigin) <= 1) {
      const origin = bot.entity.position.floored();
      const [trunk] = await scanSurfaceLogs(bot, targetEntries, 160, 1, startY,
        p => p.distanceSquared(origin) > range ** 2 && surfaceLog(p), () => checkInterrupted(ctx));
      checkInterrupted(ctx);
      checkNearbyHostiles(ctx);
      if (trunk) {
        error.data.resource_search.frontier_trunk = {x: trunk.x, y: trunk.y, z: trunk.z};
        error.message += '；更远的已加载区块观察到一棵树，可沿干地靠近再搜索';
      }
    }
    throw error;
  }
  const gained = countOwned() - owned;
  if (gained <= 0 && !reserveOnly()) {
    throw searchFailure(failedApproaches.length ? 'surface_route_stalled' : 'resource_uncollected',
      `试了 ${tried} 个目标，没有拿到${label}${failures.length ? `：${failures.join('；')}` : ''}`,
    );
  }
  if (gained < need) {
    if (countOwned() >= minimum) {
      return {
        detail: `已采到最低需求 ${minimum} 个${label}，背包共 ${countOwned()} 个；储备目标 ${want} 未采满，继续后续任务`,
        status: 'succeeded',
        data: { minimum_met: true, reserve_met: false, inventory_count: countOwned(), reserve_target: want },
      };
    }
    throw searchFailure(failedApproaches.length ? 'surface_route_stalled' : 'resource_uncollected',
      `${summarizeShortage(gained, need, label)}（挖了 ${mined} 个，失败 ${failures.length} 次：${failures.join('；')}）`,
    );
  }
  return {
    detail: `挖了 ${mined} 个${blockLabel}，获得 ${gained} 个${label}，背包共 ${countOwned()} 个`,
    status: 'succeeded',
  };
}

// ---------------------------------------------------------------------------
// 技能：strip_mine
// ---------------------------------------------------------------------------

// 挖一条主巷道加若干分支。头顶 2 格与前方 1 格必须通得过，
// 沿途放火把，遇到岩浆或水立刻停下并上报坐标。
export async function leaveCoveredMiningSite(ctx, threat, origin, minimum, attempted, walkOnly = false, threatRadius = 10, preferDry = false) {
  const bot = ctx.bot;
  const danger = threat.position.clone();
  const initialHealth = bot.health;
  const distance = (a, b) => Math.hypot(a.x - b.x, a.z - b.z);
  const escaped = () => distance(bot.entity.position, origin) >= minimum && !ctx.nearbyHostiles(threatRadius).length;
  const walkExistingRoute = async () => {
    if (String(bot.game?.dimension).replace(/^minecraft:/, '') !== 'overworld' || !bot.setControlState || !bot.look) return false;
    const {points, parents} = await reachableDryGround(ctx, 400, minimum + 8);
    const source = ctx.findHostile(threatRadius)?.position || danger;
    const separation = bot.entity.position.distanceTo(source);
    const exits = points.filter(p => distance(origin, p.offset(0.5, 0, 0.5)) >= minimum + 0.5
      && p.distanceTo(source) > Math.max(threatRadius + 1, separation));
    exits.sort((a, b) => a.distanceTo(origin) - b.distanceTo(origin));
    for (const exit of exits) {
      const path = [];
      for (let p = exit; parents.has(p.toString()); p = parents.get(p.toString())) path.push(p);
      if (path.length > minimum * 3 || path.some(p => p.offset(0.5, 0, 0.5).distanceTo(source) < separation - 0.5)) continue;
      attempted.push({x: exit.x, y: exit.y, z: exit.z});
      for (const next of path.reverse()) {
        checkInterrupted(ctx);
        if (bot.health < initialHealth || bot.health <= 10) throw new Error('沿旧矿道撤离时受伤，转入生存恢复');
        const nearest = ctx.findHostile(threatRadius)?.position;
        if (nearest && next.offset(0.5, 0, 0.5).distanceTo(nearest) < Math.max(4, bot.entity.position.distanceTo(nearest) - 0.5)) break;
        if (await walkDryCell(ctx, next, 'overworld') !== 'reached') break;
      }
      break;
    }
    return escaped();
  };
  if ((walkOnly || preferDry) && await walkExistingRoute()) return;
  if (walkOnly) {
    const error = new Error('已观察的干燥矿道未能通到足够远的安全位置');
    error.data = {reason: 'no_dry_retreat'};
    throw error;
  }
  for (let i = 0; i < minimum + 8; i++) {
    checkInterrupted(ctx);
    const actual = bot.entity.position;
    if (escaped()) return;
    const currentThreat = ctx.findHostile(threatRadius);
    const source = currentThreat?.position || danger;
    const feet = actual.floored();
    const candidates = CARDINAL_HEADINGS.map(h => feet.offset(h.x, 0, h.z))
      .filter(p => distance(p, source) > distance(feet, source) && distance(p, origin.floored()) > distance(feet, origin.floored()))
      .sort((a, b) => distance(b, source) - distance(a, source));
    let moved = false;
    for (const next of candidates) {
      const floor = bot.blockAt(next.offset(0, -1, 0));
      const cells = [next.offset(0, 1, 0), next];
      if (floor?.boundingBox !== 'block' || waterLike(floor) || isHazardBlock(floor) || !cells.every(p => safeStairOpening(bot, p))) continue;
      attempted.push({x: next.x, y: next.y, z: next.z});
      for (const p of cells) {
        checkInterrupted(ctx);
        if (bot.health < initialHealth || bot.health <= 10) throw new Error('开撤离通道时受伤，转入生存恢复');
        if (!safeStairOpening(bot, p)) break;
        if (!isPassableBlock(bot.blockAt(p)) && !(await digAt(ctx, p, {clearByHand: true})).ok) break;
      }
      if (!dryMiningFooting(bot, next)) continue;
      if (await stepForward(ctx, next, preferDry) !== 'reached' || !bot.entity.position.floored().equals(next)) continue;
      moved = true;
      break;
    }
    if (!moved) {
      const error = new Error('远离敌怪的方向缺少可安全开挖的通道');
      error.data = {reason: 'no_safe_excavation'};
      throw error;
    }
    if (preferDry && await walkExistingRoute()) return;
  }
}

function stairOpening(feet, landing, rise) {
  const cells = [offsetPos(landing, 0, 1, 0), landing];
  if (rise) cells.unshift(offsetPos(feet, 0, 2, 0));
  return cells;
}

function dryStairOpening(bot, p) {
  const block = blockAtPos(bot, p);
  return isPassableBlock(block) ? !waterLike(block) && !isHazardBlock(block) : safeStairOpening(bot, p);
}

function dryStairSupport(block) {
  return block?.boundingBox === 'block' && !isHazardBlock(block) && !waterLike(block);
}

const MIN_CONNECTED_ASCENT_EXTENT = 8;

async function surfaceAscentExtent(ctx, landing) {
  const position = toVec3(ctx.bot, landing);
  if (!dryMiningFooting(ctx.bot, position)) return 0;
  const ground = await reachableDryGround(ctx, 800, 24, false, true, -Infinity, false, position);
  return ground.points.reduce((extent, cell) => Math.max(extent, Math.hypot(cell.x - landing.x, cell.z - landing.z)), 0);
}

async function connectedSurfaceAscents(ctx, feet, headings, visited) {
  const bot = ctx.bot;
  if (!['overworld', 'minecraft:overworld'].includes(bot.game?.dimension) || !dryMiningFooting(bot, bot.entity.position)) return [];
  const choices = [];
  for (const heading of headings) {
    checkInterrupted(ctx);
    const landing = offsetPos(feet, heading.x, 1, heading.z);
    const support = blockAtPos(bot, offsetPos(landing, 0, -1, 0));
    if (visited.has(formatPosition(landing)) || !dryStairSupport(support)
        || /sand$|gravel|anvil|concrete_powder|dragon_egg/.test(support.name)) continue;
    const opening = stairOpening(feet, landing, 1);
    if (!opening.every(cell => dryStairOpening(bot, cell))) continue;
    const excavated = opening.filter(cell => !isPassableBlock(blockAtPos(bot, cell)));
    if (typeof bot.canDigBlock === 'function' && !excavated.every(cell => bot.canDigBlock(blockAtPos(bot, cell)))) continue;
    const cleared = new Set(excavated.map(cell => formatPosition(cell)));
    // 只预览将开挖的格子。保留原支撑和已观察的其他方块，未知地形仍不能参与规划。
    const blockAt = p => {
      const cell = p.floored();
      if (!cleared.has(formatPosition(cell))) return bot.blockAt(cell, false);
      let above = cell.offset(0, 1, 0);
      while (cleared.has(formatPosition(above))) above = above.offset(0, 1, 0);
      const upper = bot.blockAt(above, false);
      const skyLight = upper?.boundingBox === 'empty' && !waterLike(upper) ? surfaceSkyLight(bot, above) : 0;
      return {position: cell, name: 'air', boundingBox: 'empty', skyLight};
    };
    const preview = {bot: {entity: bot.entity, game: bot.game, registry: bot.registry, world: bot.world, blockAt},
      get interrupted() { return ctx.interrupted; }};
    const extent = await surfaceAscentExtent(preview, landing);
    if (extent >= MIN_CONNECTED_ASCENT_EXTENT) choices.push({heading, rise: 1, extent, excavations: excavated.length});
  }
  return choices.sort((a, b) => a.excavations - b.excavations || b.extent - a.extent);
}

async function findDryStairDetour(ctx, origin, headings, limit, visited, {check, allows = () => true} = {}) {
  const bot = ctx.bot;
  const canOpen = (from, heading, rise) => {
    const landing = offsetPos(from, heading.x, rise, heading.z);
    return !visited.has(formatPosition(landing)) && allows(landing)
      && dryStairSupport(blockAtPos(bot, offsetPos(landing, 0, -1, 0)))
      && stairOpening(from, landing, rise).every(cell => dryStairOpening(bot, cell));
  };
  if (headings.some(heading => canOpen(origin, heading, 1))) return null;
  // 只预读这一小段允许横移的岩层，找得到上一层的方向再开巷。
  const queue = [{feet: origin, steps: 0, first: null}];
  const seen = new Set([formatPosition(origin)]);
  for (let i = 0; i < queue.length; i++) {
    if (i && i % 16 === 0) {
      await new Promise(resolve => setImmediate(resolve));
      if (check) check();
      else {
        checkInterrupted(ctx);
        checkHealth(ctx);
        checkNearbyHostiles(ctx);
      }
    }
    const {feet, steps, first} = queue[i];
    if (first && headings.some(heading => canOpen(feet, heading, 1))) return first;
    if (steps >= limit) continue;
    for (const heading of headings) {
      const next = offsetPos(feet, heading.x, 0, heading.z);
      const key = formatPosition(next);
      if (seen.has(key) || !canOpen(feet, heading, 0)) continue;
      seen.add(key);
      queue.push({feet: next, steps: steps + 1, first: first || heading});
    }
  }
  return null;
}

async function climbMiningStairs(ctx, count, preferred, fillGaps, clearByHand, preferConnectedSurface = false, emergencyFood = false) {
  const bot = ctx.bot;
  const check = () => {
    requireConnected(ctx);
    checkInterrupted(ctx);
    checkHealth(ctx, emergencyFood ? 2 : LOW_HEALTH);
    checkNearbyHostiles(ctx, '', emergencyFood ? COMBAT_SEARCH_HOSTILE_RADIUS : MINE_HOSTILE_RADIUS);
    if (emergencyFood && (bot.time?.isDay !== true || !dryMiningFooting(bot, bot.entity.position))) {
      throw new Error('应急上行需要白天和实际干燥的脚位');
    }
  };
  const headings = [preferred, ...CARDINAL_HEADINGS.filter(h => h.name !== preferred.name)];
  const visited = new Set();
  const nether = ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension);
  let climbed = 0;
  let lateral = 0;
  let surfaceAscent;
  while (climbed < count) {
    check();
    const feet = floorPos(bot.entity.position, bot);
    visited.add(formatPosition(feet));
    let moved = false;
    const candidates = preferConnectedSurface ? await connectedSurfaceAscents(ctx, feet, headings, visited)
      : headings.map(heading => ({heading, rise: 1}));
    if (clearByHand && !nether && !preferConnectedSurface) {
      // 空手每挖一格都会停很久。先试原矿道里需要清理方块最少的上行台阶。
      const excavation = ({heading, rise}) => stairOpening(feet, offsetPos(feet, heading.x, rise, heading.z), rise)
        .filter(cell => !isPassableBlock(blockAtPos(bot, cell))).length;
      candidates.sort((a, b) => excavation(a) - excavation(b));
    }
    const lateralLimit = emergencyFood ? 2 : 8;
    if (!preferConnectedSurface && lateral < lateralLimit) {
      const screening = emergencyFood ? {check, allows: p => !besideDrop(bot, toVec3(bot, p))} : undefined;
      const preferredSide = !nether &&
        await findDryStairDetour(ctx, feet, headings, lateralLimit - lateral, visited, screening);
      const sides = preferredSide ? [preferredSide, ...headings.filter(heading => heading !== preferredSide)] : headings;
      candidates.push(...sides.map(heading => ({heading, rise: 0})));
    }
    for (const {heading, rise} of candidates) {
      const landing = offsetPos(feet, heading.x, rise, heading.z);
      if (visited.has(formatPosition(landing)) || (emergencyFood && besideDrop(bot, toVec3(bot, landing)))) continue;
      const floorAt = offsetPos(landing, 0, -1, 0);
      const support = blockAtPos(bot, floorAt);
      const solidBelow = ['stone', 'sandstone', 'dirt', 'deepslate', 'cobblestone'].includes(
        blockAtPos(bot, offsetPos(floorAt, 0, -1, 0))?.name);
      const dryNetherGap = nether && isPassableBlock(support) && !isHazardBlock(support) && !waterLike(support)
        && !netherRouteExclusion(bot, {position: toVec3(bot, landing)}) && !besideDrop(bot, toVec3(bot, landing));
      const placeFloor = !rise && fillGaps && (dryNetherGap || !nether && solidBelow && (isPassableBlock(support) || support?.name === 'water'))
        && dryMiningFooting(bot, bot.entity.position) && ctx.countItem('cobblestone') > 0;
      if (!placeFloor && !dryStairSupport(support)) continue;
      const opening = stairOpening(feet, landing, rise);
      // 只挖有支撑的上行台阶。不能从头顶放出沙砾、水或岩浆。
      const safeOpening = p => dryStairOpening(bot, p);
      if (!opening.every(safeOpening)) continue;
      for (const cell of opening) {
        checkInterrupted(ctx);
        if (isPassableBlock(blockAtPos(bot, cell))) continue;
        if (!safeStairOpening(bot, cell)) throw new Error('上行开口旁的方块或流体发生变化');
        if (emergencyFood) check();
        const dug = await digAt(ctx, cell, {clearByHand});
        if (!dug.ok) break;
      }
      if (!opening.every(p => isPassableBlock(blockAtPos(bot, p)) && safeOpening(p))) continue;
      if (placeFloor) {
        try {
          await ctx.placeBlock({block: 'cobblestone', ...floorAt});
        } catch {
          checkInterrupted(ctx);
          continue;
        }
        checkInterrupted(ctx);
        const placedSupport = blockAtPos(bot, floorAt);
        if (placedSupport?.name !== 'cobblestone' || placedSupport.boundingBox !== 'block') continue;
      }
      if (nether && fillGaps && !await widenNetherLanding(ctx, toVec3(bot, landing))) continue;
      const next = toVec3(bot, landing);
      if (emergencyFood) check();
      const outcome = emergencyFood
        ? await walkDryCell(ctx, next, 'overworld', false, null, () => {
          checkNearbyHostiles(ctx, '', COMBAT_SEARCH_HOSTILE_RADIUS);
          return bot.health > 2 && !besideDrop(bot, next);
        })
        : await stepForward(ctx, landing, true);
      const actual = floorPos(bot.entity.position, bot);
      if (actual.x === landing.x && actual.y === landing.y && actual.z === landing.z) {
        if (!dryMiningFooting(bot, bot.entity.position)) throw new Error('上行后无法确认落点仍是干地');
        if (preferConnectedSurface) {
          checkInterrupted(ctx);
          const connected = outcome === 'reached' && bot.entity.onGround === true;
          const extent = connected ? await surfaceAscentExtent(ctx, actual) : 0;
          surfaceAscent = {position: actual, connected_extent: extent};
          if (extent < MIN_CONNECTED_ASCENT_EXTENT) {
            return {status: 'partial', detail: '已移动到上行落点，尚未确认能沿干地继续换区',
              data: {phase: 'safe_stop', reason: 'ascent_surface_not_connected', surface_ascent: surfaceAscent}};
          }
        }
        if (rise) climbed++;
        else lateral++;
        moved = true;
        break;
      }
      if (outcome === 'stopped' || actual.x !== feet.x || actual.z !== feet.z || actual.y !== feet.y) {
        throw new Error('上行中位置变化，停止开挖并重新观察');
      }
    }
    if (!moved) {
      const error = new Error(preferConnectedSurface ? `从 ${formatPosition(feet)} 未确认通往连通干地的安全上行台阶`
        : `从 ${formatPosition(feet)} 未找到有支撑的安全上行台阶（已横移 ${lateral} 格）`);
      error.data = {phase: 'safe_stop', reason: preferConnectedSurface ? 'no_connected_surface_ascent' : 'no_safe_ascent',
        position: feet, progress: climbed, lateral};
      throw error;
    }
  }
  return {status: 'succeeded', detail: `沿干燥台阶实际上升 ${count} 层，现在 Y=${floorPos(bot.entity.position, bot).y}`,
    ...(surfaceAscent ? {data: {surface_ascent: surfaceAscent}} : {})};
}

async function widenNetherLanding(ctx, landing) {
  const bot = ctx.bot;
  if (!besideDrop(bot, landing)) return true;
  if (!dryMiningFooting(bot, landing) || netherRouteExclusion(bot, {position: landing}) ||
      exposedMagmaCube(bot, landing, Object.values(bot.entities || {}))) return false;
  const missing = [];
  for (const {x, z} of CARDINAL_HEADINGS) {
    const side = landing.offset(x, 0, z);
    const column = [0, -1, -2, -3].map(y => bot.blockAt(side.offset(0, y, 0), false));
    if (column.some(block => !block || waterLike(block) || isHazardBlock(block))) return false;
    if (!column.some(block => block.boundingBox === 'block')) missing.push(side.offset(0, -1, 0));
  }
  if (ctx.countItem('cobblestone') < missing.length) return false;
  for (const p of missing) {
    checkInterrupted(ctx);
    checkHealth(ctx);
    checkNearbyHostiles(ctx);
    if (!isPassableBlock(bot.blockAt(p, false))) return false;
    try {
      await ctx.placeBlock({block: 'cobblestone', x: p.x, y: p.y, z: p.z});
    } catch (error) {
      checkInterrupted(ctx);
      ctx.log?.('加宽岩台停止', error.message);
      return false;
    }
    if (bot.blockAt(p, false)?.name !== 'cobblestone') return false;
  }
  return !besideDrop(bot, landing);
}

function turnAwayFromMiningFailure(ctx, position, heading, reason) {
  const task = ctx.harvestTask;
  if (reason !== 'unchanged_conditions') task?.failedEdge(position, heading, reason);
  const exclude = ALL_HEADINGS.filter(direction => direction.name === heading.name ||
    task?.blocked(position, direction)).map(direction => direction.name);
  return pickSafeHeading(ctx.bot, position, {exclude, ahead: 2, below: 0});
}

function miningEdgeExhausted(detail) {
  const error = new Error(detail);
  error.data = {reason: 'tunnel_edges_exhausted'};
  return error;
}

async function stripMine(args, ctx) {
  const bot = ctx.bot;
  requireConnected(ctx);
  const unsupportedLandings = args.known_unsupported_landings ?? [];
  if (!Array.isArray(unsupportedLandings) || unsupportedLandings.length > 12 ||
      unsupportedLandings.some(position => ![position?.x, position?.y, position?.z].every(Number.isSafeInteger))) {
    throw new Error('known_unsupported_landings 必须是最多 12 个整数脚位');
  }
  const knownUnsupportedLandings = unsupportedLandings.length ? new Set(unsupportedLandings.map(formatPosition)) : null;
  if (ctx.harvestTask) ctx.harvestTask.policy = JSON.stringify({
    clearByHand: args.clear_by_hand === true, coveredOnly: args.covered_only === true, keepRoof: args.keep_roof === true,
  });
  const rise = clampInt(args.rise, 0, 0, 8);
  const shaft = clampInt(args.shaft, 0, 0, 64);
  const coveredOnly = args.covered_only === true;
  const fixedDirection = args.fixed_direction === true;
  if (fixedDirection && (!coveredOnly || !directionFromName(args.direction) || rise > 0 || shaft > 0 ||
      args.y != null || !['overworld', 'minecraft:overworld'].includes(bot.game?.dimension))) {
    throw new Error('fixed_direction 只用于指定方向的主世界有顶横巷');
  }
  if (rise > 0) {
    ctx.harvestTask?.require([], rise, 'ascent_levels');
    const heading = directionFromName(args.direction) || directionFromYaw(bot.entity.yaw) || CARDINAL_HEADINGS[0];
    const emergencyFood = args.emergency_food_ascent === true && rise <= 3 && args.clear_by_hand === true &&
      !args.fill_gaps && ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension) &&
      typeof bot.look === 'function' && typeof bot.setControlState === 'function';
    return withDryMiningMovement(ctx, () => climbMiningStairs(ctx, rise, heading, args.fill_gaps === true,
      args.clear_by_hand === true, args.prefer_connected_surface === true, emergencyFood), {surfaceOnly: true});
  }
  const length = clampInt(args.length, 32, 1, 128);
  const branchCount = clampInt(args.branches, 2, 0, 8);
  const branchLength = clampInt(args.branchLength, 8, 1, 32);
  ctx.harvestTask?.require([], shaft > 0 && args.length === 0 ? shaft : length,
    shaft > 0 && args.length === 0 ? 'descent_levels' : 'tunnel_steps');
  const torchInterval = clampInt(args.torchInterval, TORCH_INTERVAL, 0, 64);
  const targetY = args.y === undefined || args.y === null ? null : clampInt(args.y, 0, -64, 320);
  const targetName = args.target ? String(args.target) : '';
  const keepRoof = args.keep_roof === true && ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension);
  const notes = [];
  const state = { mined: 0, torches: 0, branches: 0, steps: 0 };
  const start = floorPos(bot.entity.position, bot);
  if (args.require_exit_bank === true && shaft > 0 && ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)) {
    const target = toVec3(bot, start).offset(0, -shaft, 0);
    const safe = p => dryMiningFooting(bot, p) && !netherRouteExclusion(bot, {position: p});
    let bank = false;
    for (let dx = -4; dx <= 4 && !bank; dx++) {
      for (let dz = -4; dz <= 4 && !bank; dz++) {
        if (Math.abs(dx) + Math.abs(dz) > 4) continue;
        const stand = target.offset(dx, 0, dz);
        bank = safe(stand) && CARDINAL_HEADINGS.filter(h => safe(stand.offset(h.x, 0, h.z))).length >= 2;
      }
    }
    if (!bank) {
      const error = new Error('未观察到下层相连的干地，保留原来的岩台');
      error.data = {phase: 'safe_stop', reason: 'no_exit_bank', position: start};
      throw error;
    }
  }
  if (shaft > 0 && args.length === 0) {
    const preferred = directionFromName(args.direction);
    const route = await withDryMiningMovement(ctx, () => digShaftDown(ctx, shaft, state, LOW_HEALTH, targetY, true, preferred,
      knownUnsupportedLandings), {surfaceOnly: true});
    const end = floorPos(bot.entity.position, bot);
    if (targetY !== null && end.y !== targetY) throw new Error(`下探停在 Y=${end.y}，目标 Y=${targetY}`);
    // 只回报实走且已核验返程净空的台阶，供 Core 区分主动下探和意外坠落。
    const data = orePickupReceipt(state).data ?? {};
    if (route?.length === start.y - end.y + 1) {
      data.stair_route = route.map(({x, y, z}) => ({x, y, z}));
    }
    return {status: 'succeeded', detail: `已下行 ${start.y - end.y} 层并留出返程净空，落点 ${formatPosition(end)}`, data};
  }

  // 火把：先用 ctx 的合成能力补货，没有就记下来继续挖。
  const torchPlan = torchInterval > 0 ? Math.floor(length / torchInterval) + 1 : 0;
  await ensureTorches(ctx, torchPlan, notes);
  checkInterrupted(ctx);

  // 先挖竖井到目标高度。
  if (shaft > 0) {
    await digShaftDown(ctx, shaft, state, LOW_HEALTH, targetY, false, null, knownUnsupportedLandings);
  } else if (targetY !== null && start.y > targetY) {
    await digShaftDown(ctx, start.y - targetY, state, LOW_HEALTH, targetY, false, null, knownUnsupportedLandings);
  }

  let heading = args.direction ? directionFromName(args.direction) : directionFromYaw(bot.entity.yaw);
  if (!heading) heading = CARDINAL_HEADINGS[0];
  let position = floorPos(bot.entity.position, bot);
  if (targetY !== null && position.y !== targetY) {
    throw new Error(`无法到达目标 Y=${targetY}，当前在 Y=${position.y}，已停止挖矿`);
  }
  const branchEvery = branchCount > 0 ? Math.max(2, Math.floor(length / (branchCount + 1))) : 0;
  const ores = [];
  const seenOre = new Set();
  let completedSteps = 0;
  let attempts = 0;

  while (completedSteps < length && attempts < length * 4) {
    attempts += 1;
    const step = completedSteps + 1;
    requireConnected(ctx);
    checkHealth(ctx);
    if (keepRoof) checkNearbyHostiles(ctx);
    if (ctx.harvestTask?.blocked(position, heading)) {
      if (fixedDirection) throw miningEdgeExhausted(`${heading.name}方向巷道仍受阻`);
      if (args.direction && ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)) {
        throw miningEdgeExhausted(`下界巷道沿${heading.name}方向仍受阻`);
      }
      const alternative = turnAwayFromMiningFailure(ctx, position, heading, 'unchanged_conditions');
      if (!alternative) throw miningEdgeExhausted('本站位的候选矿道仍受阻，需换区');
      heading = alternative;
    }
    const wantTorch = torchInterval > 0 && step % torchInterval === 0;
    const forward = () => digForward(ctx, position, heading, state,
      {torch: wantTorch, notes, keepRoof, coveredOnly, clearByHand: args.clear_by_hand === true});
    const result = keepRoof || coveredOnly ? await withDryMiningMovement(ctx, forward, {surfaceOnly: true}) : await forward();
    if (!result.ok) {
      ctx.harvestTask?.failedEdge(position, heading, result.reason);
      if (args.direction && ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)) {
        const error = new Error(`下界巷道沿${heading.name}方向在第 ${step} 格受阻：${result.message || result.reason}（已挖 ${state.steps} 格长度的巷道）`);
        error.data = {reason: result.reason, nether_passages: observeNetherPassages(bot)};
        throw error;
      }
      if (result.reason === 'hazard') {
        const error = new Error(
          `${result.message}，已停止挖矿：坐标 ${formatPosition(result.position)}（已挖 ${state.steps} 格长度的巷道）`,
        );
        error.data = {phase: 'safe_stop', reason: 'hazard', position: result.position, progress: state.steps,
          ...(result.miningExit ? {mining_exit: result.miningExit} : {})};
        throw error;
      }
      if (result.reason === 'unreachable' || result.reason === 'stopped') {
        throw new Error(`第 ${step} 格挖开后位置未确认，已停止挖矿`);
      }
      if (fixedDirection) {
        const error = new Error(`${heading.name}方向巷道在第 ${step} 格受阻：${result.message || result.reason}`);
        error.data = {phase: 'safe_stop', reason: result.reason, position: result.position, progress: state.steps};
        throw error;
      }
      // 走不动就换一个朝向继续。
      const alternative = turnAwayFromMiningFailure(ctx, position, heading, result.reason);
      if (!alternative) {
        throw new Error(`挖到第 ${step} 格走不动了，已停止挖矿（已挖 ${state.steps} 格长度的巷道）`);
      }
      heading = alternative;
      notes.push(`第 ${step} 格改向${heading.name}`);
      continue;
    }
    position = result.position;
    completedSteps += 1;
    if (ctx.harvestTask) ctx.harvestTask.stepCount = completedSteps;
    if (targetName) {
      for (const ore of scanOre(ctx, targetName, 8)) {
        const key = `${ore.x},${ore.y},${ore.z}`;
        if (seenOre.has(key)) continue;
        seenOre.add(key);
        ores.push(ore);
      }
    }
    if (!coveredOnly && branchEvery > 0 && step % branchEvery === 0 && state.branches < branchCount) {
      const done = await digBranch(ctx, position, heading, branchLength, state);
      if (!done.ok && done.moved) {
        throw new Error(`第 ${step} 格的支巷没能返回主巷，已停止挖矿以避免位置失配`);
      }
      if (!done.ok) notes.push(`第 ${step} 格的支巷没挖成`);
    }
  }
  if (completedSteps < length) {
    throw new Error(`只挖成 ${completedSteps}/${length} 格巷道，已停止挖矿`);
  }
  const end = floorPos(bot.entity.position, bot);
  const parts = [
    `挖了 ${state.steps} 格长度的巷道（清掉 ${state.mined} 个方块），巷道终点 ${formatPosition(end)}`,
    `分支 ${state.branches} 条`,
    `火把 ${state.torches} 个`,
  ];
  if (ores.length > 0) {
    parts.push(`${targetName}：${ores.map((ore) => formatPosition(ore)).join('、')}`);
  }
  if (notes.length > 0) parts.push(notes.join('；'));
  return { detail: parts.join('，'), status: 'succeeded', ...orePickupReceipt(state) };
}

// ---------------------------------------------------------------------------
// 技能：deep_mine
// ---------------------------------------------------------------------------

// 深层矿道：目标 y=-54~-59。扫前方与脚下 3 格避岩浆，
// 水和岩浆能填埋就填埋，不能填就绕行；末影人与恶魂直接撤退中止。
async function deepMine(args, ctx) {
  const bot = ctx.bot;
  requireConnected(ctx);
  const targetY = clampInt(args.y ?? args.targetY, -56, -64, 0);
  const length = clampInt(args.length, 20, 1, 64);
  ctx.harvestTask?.require([], length, 'tunnel_steps');
  const branchCount = clampInt(args.branches, 2, 0, 6);
  const branchLength = clampInt(args.branchLength, 6, 1, 24);
  const lowHealth = clampInt(args.lowHealth, LOW_HEALTH, 1, 20);
  const notes = [];
  const state = { mined: 0, torches: 0, branches: 0, steps: 0, filled: 0, detours: 0 };
  const start = floorPos(bot.entity.position);

  // 下降到目标高度，竖井里同样要躲岩浆。
  if (start.y > targetY) {
    await digShaftDown(ctx, start.y - targetY, state, lowHealth, targetY);
  } else if (start.y < targetY) {
    notes.push(`现在在 Y=${start.y}，已经比目标 ${targetY} 更深，就在这里挖`);
  }

  let heading = args.direction ? directionFromName(args.direction) : directionFromYaw(bot.entity.yaw);
  if (!heading) heading = CARDINAL_HEADINGS[0];
  let position = floorPos(bot.entity.position);
  const branchEvery = branchCount > 0 ? Math.max(2, Math.floor(length / (branchCount + 1))) : 0;
  let completedSteps = 0;
  let attempts = 0;

  while (completedSteps < length && attempts < length * 4) {
    attempts += 1;
    const step = completedSteps + 1;
    requireConnected(ctx);
    checkHealth(ctx, lowHealth);

    // 洞穴怪：末影人与恶魂直接撤退并中止。
    const danger = findDangerMob(ctx, 16);
    if (danger) {
      if (typeof ctx.retreatFrom === 'function') {
        await ctx.retreatFrom(danger);
      }
      throw new Error(
        `遇到${blockLabelOf(ctx, danger.name)}，已撤退并中止挖矿（坐标 ${formatPosition(floorPos(danger.position))}）`,
      );
    }

    if (ctx.harvestTask?.blocked(position, heading)) {
      const alternative = turnAwayFromMiningFailure(ctx, position, heading, 'unchanged_conditions');
      if (!alternative) throw miningEdgeExhausted('本站位的候选矿道仍受阻，需换区');
      heading = alternative;
    }
    // 前方与脚下 3 格的危险。
    const hazards = scanHazards(ctx.bot, position, heading, { ahead: 1, down: 2, below: 3 });
    if (hazards.lava.length > 0) {
      const plugged = await plugLava(ctx, hazards.lava[0], state, notes);
      if (!plugged) {
        const alternative = turnAwayFromMiningFailure(ctx, position, heading, 'lava');
        if (!alternative) {
          throw new Error(
            `遇到岩浆，填埋不了也没有安全的绕行方向，已中止挖矿：岩浆在 ${formatPosition(hazards.lava[0])}`,
          );
        }
        heading = alternative;
        state.detours += 1;
        notes.push(`岩浆在 ${formatPosition(hazards.lava[0])}，改向${heading.name}绕行`);
        continue;
      }
    }
    if (hazards.water.length > 0) {
      const plugged = await plugLava(ctx, hazards.water[0], state, notes);
      if (!plugged) {
        const alternative = turnAwayFromMiningFailure(ctx, position, heading, 'water');
        if (!alternative) {
          throw new Error(
            `遇到水，填埋不了也没有安全的绕行方向，已中止挖矿：水在 ${formatPosition(hazards.water[0])}`,
          );
        }
        heading = alternative;
        state.detours += 1;
        notes.push(`水在 ${formatPosition(hazards.water[0])}，改向${heading.name}绕行`);
        continue;
      }
    }

    const result = await digForward(ctx, position, heading, state, {lowHealth});
    if (!result.ok) {
      ctx.harvestTask?.failedEdge(position, heading, result.reason);
      if (result.reason === 'hazard') {
        const alternative = turnAwayFromMiningFailure(ctx, position, heading, result.reason);
        if (!alternative) {
          throw new Error(
            `${result.message}，已中止挖矿：坐标 ${formatPosition(result.position)}（已挖 ${state.steps} 格长度的巷道）`,
          );
        }
        heading = alternative;
        state.detours += 1;
        notes.push(`${result.message}在 ${formatPosition(result.position)}，改向${heading.name}绕行`);
        continue;
      }
      if (result.reason === 'unreachable' || result.reason === 'stopped') {
        throw new Error(`深层第 ${step} 格挖开后位置未确认，已中止挖矿`);
      }
      const alternative = turnAwayFromMiningFailure(ctx, position, heading, result.reason);
      if (!alternative) {
        throw new Error(`挖到第 ${step} 格走不动了，已中止挖矿（已挖 ${state.steps} 格长度的巷道）`);
      }
      heading = alternative;
      state.detours += 1;
      notes.push(`第 ${step} 格改向${heading.name}`);
      continue;
    }
    position = result.position;
    completedSteps += 1;
    if (ctx.harvestTask) ctx.harvestTask.stepCount = completedSteps;
    if (branchEvery > 0 && step % branchEvery === 0 && state.branches < branchCount) {
      const done = await digBranch(ctx, position, heading, branchLength, state, lowHealth);
      if (!done.ok && done.moved) {
        throw new Error(`第 ${step} 格的支巷没能返回主巷，已中止深层挖矿以避免位置失配`);
      }
      if (!done.ok) notes.push(`第 ${step} 格的支巷没挖成`);
    }
  }
  if (completedSteps < length) {
    throw new Error(`深层矿道只挖成 ${completedSteps}/${length} 格，已中止`);
  }
  const end = floorPos(bot.entity.position);
  const parts = [
    `在 Y=${end.y} 挖了 ${state.steps} 格长度的巷道（清掉 ${state.mined} 个方块），巷道终点 ${formatPosition(end)}`,
    `分支 ${state.branches} 条`,
    `填埋 ${state.filled} 处`,
    `绕行 ${state.detours} 次`,
  ];
  if (notes.length > 0) parts.push(notes.join('；'));
  return { detail: parts.join('，'), status: 'succeeded', ...orePickupReceipt(state) };
}

// 找必须躲开的洞穴怪（末影人、恶魂）。找不到返回 null。
function findDangerMob(ctx, radius) {
  if (typeof ctx.findHostile !== 'function') return null;
  const entity = ctx.findHostile(radius);
  if (!entity) return null;
  if (!DEEP_DANGER_MOBS.has(String(entity.name || ''))) return null;
  return entity;
}

// 填埋岩浆或水：背包里有圆石/泥土就把它盖住。没有材料或够不到就返回 false。
async function plugLava(ctx, hazard, state, notes) {
  const bot = ctx.bot;
  const materials = ['cobblestone', 'dirt', 'stone', 'deepslate', 'gravel'];
  let material = '';
  for (const name of materials) {
    if (ctx.countItem(name) > 0) {
      material = name;
      break;
    }
  }
  if (!material) {
    notes.push('背包里没有圆石或泥土，填埋不了岩浆');
    return false;
  }
  const distance = distanceBetween(bot.entity.position, hazard);
  if (distance > MINE_REACH) {
    notes.push(`岩浆在 ${formatPosition(hazard)}，离得太远填埋不了`);
    return false;
  }
  const targets = [hazard, { x: hazard.x, y: hazard.y + 1, z: hazard.z }];
  for (const target of targets) {
    const existing = blockAtPos(bot, target);
    if (existing && !isHazardBlock(existing)) continue;
    try {
      if (typeof ctx.placeBlock !== 'function') {
        notes.push('桥接没有提供放置方块的能力，填埋不了');
        return false;
      }
      await ctx.placeBlock({ block: material, x: target.x, y: target.y, z: target.z });
      checkInterrupted(ctx);
      const placed = blockAtPos(bot, target);
      if (placed && !isHazardBlock(placed)) {
        state.filled += 1;
        notes.push(`用${blockLabelOf(ctx, material)}填住了 ${formatPosition(hazard)}`);
        return true;
      }
    } catch (error) {
      checkInterrupted(ctx);
      notes.push(`填埋失败：${error.message}`);
      return false;
    }
  }
  return false;
}

// 只采露出水面的砂砾，破坏后原格仍有实心支撑，水也进不来。
function dryRiverbankGravel(bot, position) {
  const cap = position.offset(0, 1, 0);
  const support = bot.blockAt(position.offset(0, -1, 0), false);
  if (bot.blockAt(position, false)?.name !== 'gravel' || support?.boundingBox !== 'block' ||
      !isAirBlock(bot.blockAt(cap, false)) || !(surfaceSkyLight(bot, cap) >= 12) ||
      miningRouteExclusion(bot, {position}) || !safeStairOpening(bot, position)) return false;
  return CARDINAL_HEADINGS.some(({x, z}) => [1, 2].some(distance => [-1, -2].some(dy =>
    bot.blockAt(position.offset(x * distance, dy, z * distance), false)?.name === 'water')));
}

async function collectRiverbankGravel(ctx, {target, range, before, avoided, carryBroken, worksite, settleDrop}) {
  const bot = ctx.bot;
  const checked = new Set(avoided);
  const failedStands = new Set();
  const blockedPositions = [];
  let examined = 0, broken = carryBroken;
  const check = () => {
    requireConnected(ctx);
    checkHealth(ctx);
    checkNearbyHostiles(ctx);
  };
  const bankFooting = feet => surfaceSkyLight(bot, feet) >= 12 && dryMiningFooting(bot, feet)
    && !miningRouteExclusion(bot, {position: feet});
  const blocked = position => {
    if (blockedPositions.length < 8) blockedPositions.push(floorPos(position));
  };
  const siteAt = stand => {
    if (failedStands.has(stand.toString())) return null;
    const feet = stand.offset(.5, 0, .5);
    for (const {x, z} of CARDINAL_HEADINGS) {
      for (const dy of [0, -1, 1]) {
        const position = stand.offset(x, dy, z);
        if (!checked.has(`${position.x},${position.y},${position.z}`) && dryRiverbankGravel(bot, position) &&
            ironFaceInReach(bot, position, feet)) return {stand, position};
      }
    }
    return null;
  };
  const maxAttempts = Math.min(48, (target - before) * 24);
  for (let i = 0; i < maxAttempts && failedStands.size < 4 && ctx.countItem('flint') < target; i++) {
    check();
    const here = dryFootCell(bot, bot.entity.position);
    if (!bot.world?.raycast || bot.entity.onGround === false || !bankFooting(here)) break;
    let site = siteAt(here);
    let parents;
    if (!site) {
      const ground = await reachableDryGround(ctx, 1600, range, false, true);
      parents = ground.parents;
      for (const stand of ground.points) {
        site = siteAt(stand);
        if (site) break;
      }
    }
    if (!site) break;
    examined++;
    const {stand, position} = site;
    if (!here.equals(stand)) {
      ctx.reportProgress?.('searching', `沿干岸接近砂砾 ${formatPosition(position)}`, 0, {riverbank_target: floorPos(position)});
      const move = () => followDryGround(ctx, parents, stand, check);
      const outcome = bot.pathfinder?.movements ? await withDryGroundMovement(bot, move, true) : await move();
      check();
      if (outcome === 'cancelled' || outcome === 'stopped') throw new Error('河岸采集时移动被取消');
      if (outcome !== 'reached' || !dryFootCell(bot, bot.entity.position).equals(stand)) {
        failedStands.add(stand.toString());
        blocked(position);
        continue;
      }
    }
    checked.add(`${position.x},${position.y},${position.z}`);
    if (!bankFooting(dryFootCell(bot, bot.entity.position)) || !dryRiverbankGravel(bot, position)) {
      blocked(position);
      continue;
    }
    const flintBefore = ctx.countItem('flint'), gravelBefore = ctx.countItem('gravel');
    const dig = await digAt(ctx, position, {expectName: 'gravel', visibleReach: MINE_REACH});
    if (!dig.ok) {
      blocked(position);
      continue;
    }
    broken++;
    await settleDrop(gravelBefore, flintBefore);
    if (ctx.countItem('flint') > flintBefore || ctx.countItem('gravel') > gravelBefore || !ctx.collectDrops) continue;
    const accept = entity => {
      const foot = dryFootCell(bot, entity.position);
      return Math.abs(foot.x - stand.x) + Math.abs(foot.z - stand.z) <= 1 && Math.abs(foot.y - stand.y) <= 1
        && entity.position.distanceTo(position.offset(.5, .5, .5)) <= 1.25 && bankFooting(foot);
    };
    const drop = findDropEntities(bot, position, 2).filter(accept)
      .map(entity => entity.getDroppedItem?.()?.name).find(name => name === 'flint' || name === 'gravel');
    if (drop) {
      check();
      const collect = () => ctx.collectDrops(2, drop, {accept, exact: true, timeoutMs: 2500});
      if (bot.pathfinder?.movements) await withDryGroundMovement(bot, collect, true);
      else await collect();
      check();
    }
  }
  const gained = ctx.countItem('flint') - before;
  const gravel_search = {examined, unreachable: failedStands.size, broken, worksite, blocked_positions: blockedPositions};
  if (ctx.countItem('flint') < target) {
    const error = new Error(`干岸已挖 ${broken - carryBroken} 块砂砾，背包新增 ${gained} 个燧石，还差 ${target - before - gained} 个`);
    error.data = {reason: broken === carryBroken ? 'gravel_no_reachable_bank' : 'gravel_bank_exhausted', gravel_search};
    throw error;
  }
  return {status: 'succeeded', detail: `沿干岸采集，背包新增 ${gained} 个燧石`, data: {gravel_search}};
}

// 在有限数量的砂砾里寻找燧石，成功条件是燧石进入背包。
async function collectFlint(args, ctx) {
  requireConnected(ctx);
  const target = clampInt(args.count, 1, 1, 16);
  const range = clampInt(args.range, 32, 8, 64);
  const before = ctx.countItem('flint');
  ctx.harvestTask?.require(['flint'], target);
  if (before >= target) {
    return { detail: `背包里已经有 ${before} 个燧石，不需要继续挖砂砾`, status: 'succeeded' };
  }
  const gravel = registryOf(ctx)?.blocksByName?.gravel;
  if (!gravel) throw new Error('当前 Minecraft 数据里没有 gravel 方块定义');
  const bot = ctx.bot;
  const nearbyOnly = args.nearby_only === true;
  const riverbankOnly = args.riverbank_only === true;
  const avoided = new Set((Array.isArray(args.avoid_positions) ? args.avoid_positions : []).slice(0, 64)
    .filter(p => [p?.x, p?.y, p?.z].every(Number.isInteger)).map(p => `${p.x},${p.y},${p.z}`));
  const blockedPositions = [];
  const recordBlocked = position => {
    if (blockedPositions.length < 8) blockedPositions.push(floorPos(position));
  };
  const faceVisible = position => !bot.world?.raycast || ironFaceInReach(bot, toVec3(bot, position));
  const settleDrop = async (gravelBefore, flintBefore) => {
    for (let tick = 0; tick < 8 && ctx.countItem('flint') === flintBefore && ctx.countItem('gravel') <= gravelBefore; tick++) {
      await ctx.sleep(100);
      checkInterrupted(ctx);
    }
  };
  let broken = 0, worksite = null;
  if (typeof ctx.placeBlock === 'function' && (!riverbankOnly || surfaceSkyLight(bot, bot.entity.position) >= 12)) {
    const failedPatches = new Set();
    const attempts = Math.min(128, (target - before) * 16);
    // 上一段上阶刚收手时，角色还可能在空中。等物理落地再判断此处能否工作。
    for (let tick = 0; ctx.countItem('gravel') > 0 && tick < 12 &&
        (bot.entity.onGround === false || !dryMiningFooting(bot, bot.entity.position)); tick++) {
      checkInterrupted(ctx);
      checkHealth(ctx);
      checkNearbyHostiles(ctx);
      await ctx.sleep(50);
    }
    for (let i = 0; i < attempts && ctx.countItem('gravel') > 0 && ctx.countItem('flint') < target; i++) {
      requireConnected(ctx);
      checkHealth(ctx);
      checkNearbyHostiles(ctx);
      const site = findGravelWorksite(bot, failedPatches);
      if (!site) break;
      const patch = site.position;
      if (site.kind === 'sidewall') {
        const wall = bot.blockAt(patch);
        const opened = await digAt(ctx, patch, {expectName: wall.name, passage: true});
        checkInterrupted(ctx);
        checkHealth(ctx);
        checkNearbyHostiles(ctx);
        const next = findGravelWorksite(bot, failedPatches);
        if (!opened.ok || next?.kind !== 'shelf' || !next.position.equals(patch)) {
          failedPatches.add(patch.toString());
          continue;
        }
      }
      const carried = ctx.countItem('gravel'), flint = ctx.countItem('flint');
      try { await ctx.placeBlock({block: 'gravel', x: patch.x, y: patch.y, z: patch.z}); }
      catch (error) {
        checkInterrupted(ctx);
        failedPatches.add(patch.toString());
        ctx.log?.('砂砾放置点不可用', error.message);
        continue;
      }
      const dig = await digAt(ctx, patch, {expectName: 'gravel'});
      if (!dig.ok) break;
      if (worksite?.position.toString() !== patch.toString()) worksite = site;
      broken++;
      // 新掉落物有拾取延时；先站在原处等近身拾取，避免为墙里的石屑寻路。
      await settleDrop(carried - 1, flint);
      if (nearbyOnly || riverbankOnly || ctx.countItem('flint') > flint || ctx.countItem('gravel') >= carried) continue;
      const drop = findDropEntities(bot, patch, 2).map(entity => entity.getDroppedItem?.()?.name)
        .find(name => name === 'flint' || name === 'gravel');
      if (drop) {
        const collect = () => collectDrop(ctx, drop);
        if (bot.pathfinder?.movements) await withDryGroundMovement(bot, collect, true);
        else await collect();
      }
    }
  }
  if (ctx.countItem('flint') >= target) {
    return {detail: `就地处理随身砂砾，背包已核对 ${ctx.countItem('flint')} 个燧石`, status: 'succeeded',
      data: {gravel_search: {broken, worksite}}};
  }
  if (riverbankOnly) return collectRiverbankGravel(ctx, {target, range, before, avoided, carryBroken: broken, worksite, settleDrop});
  if (!nearbyOnly && broken === 0 && ctx.countItem('gravel') > 0 && typeof ctx.placeBlock === 'function') {
    const error = new Error('背包有砂砾，附近没有可用的干燥放置点，燧石还差 ' + (target - before) + ' 个');
    error.data = {reason: 'gravel_no_dry_worksite', gravel_search: {broken: 0}};
    throw error;
  }
  const scanRange = nearbyOnly ? 8 : range;
  const scanCount = Math.min(256, Math.max(64, (target - before) * 24));
  const scan = avoided.size ? excluded => bot.findBlocks({matching: gravel.id, maxDistance: scanRange,
    count: scanCount + excluded + avoided.size}).filter(p => !avoided.has(`${p.x},${p.y},${p.z}`)) : null;
  const positions = resourceCandidates(ctx, gravel.id, scanRange, scanCount, scan, null, () => nearbyOnly);
  const failures = [];
  let unreachable = 0, examined = 0;
  for await (const position of positions) {
    requireConnected(ctx);
    checkHealth(ctx);
    checkNearbyHostiles(ctx);
    if (ctx.countItem('flint') >= target) break;
    if (++examined > Math.max(80, target * 16) || (broken === 0 && unreachable >= 8)) break;
    const block = blockAtPos(ctx.bot, position);
    if (!block || block.name !== 'gravel') continue;
    const targetPos = toVec3(bot, position);
    if (!safeStairOpening(bot, position) || dryFootCell(bot, bot.entity.position).offset(0, -1, 0).equals(targetPos)) {
      recordBlocked(position);
      continue;
    }
    if (nearbyOnly) {
      const feet = bot.entity.position;
      const support = bot.blockAt(targetPos.offset(0, -1, 0));
      if (!bot.world?.raycast || bot.entity.onGround === false || !dryMiningFooting(bot, feet) || !faceVisible(position) ||
          !support || support.boundingBox !== 'block' || waterLike(support) || isHazardBlock(support) ||
          Math.hypot(position.x + .5 - feet.x, position.z + .5 - feet.z) > 1.5 || Math.abs(position.y - feet.y) > 1) {
        recordBlocked(position);
        continue;
      }
    } else if (distanceBetween(bot.entity.position, position) > MINE_REACH || !faceVisible(position)) {
      const travel = () => ctx.travelToBlock(position, 15000);
      const outcome = bot.pathfinder?.movements ? await withDryGroundMovement(bot, travel, true) : await travel();
      checkInterrupted(ctx);
      if (outcome === 'cancelled' || outcome === 'stopped') throw new Error('寻找燧石时移动被取消');
      if (outcome === 'low_health') throw new Error(`血量不足（血量 ${ctx.bot.health}），停止寻找燧石`);
      if (outcome !== 'reached') {
        unreachable++;
        recordBlocked(position);
        failures.push(`${formatPosition(position)} 走不到`);
        continue;
      }
    }
    const flint = ctx.countItem('flint'), gravelBefore = ctx.countItem('gravel');
    const dig = await digAt(ctx, position, {expectName: 'gravel', visibleReach: bot.world?.raycast ? MINE_REACH : null});
    checkInterrupted(ctx);
    if (!dig.ok) {
      if (dig.reason === 'face_changed') unreachable++;
      recordBlocked(position);
      failures.push(`${formatPosition(position)} ${dig.message}`);
      continue;
    }
    broken += 1;
    if (nearbyOnly) {
      await settleDrop(gravelBefore, flint);
      continue;
    }
    const drop = findDropEntities(bot, position, 2).map(entity => entity.getDroppedItem?.()?.name)
      .find(name => name === 'flint' || name === 'gravel');
    await collectDrop(ctx, drop || 'flint');
    checkInterrupted(ctx);
    if (ctx.countItem('flint') >= target) break;
  }
  const gained = ctx.countItem('flint') - before;
  if (gained < target - before) {
    const error = new Error(`已挖 ${broken} 块砂砾，只获得 ${gained} 个燧石，还差 ${target - before - gained} 个` +
      (failures.length ? `；${failures.slice(0, 5).join('；')}` : ''));
    error.data = {gravel_search: {examined, unreachable, broken, worksite, blocked_positions: blockedPositions},
      ...(broken === 0 ? {reason: 'gravel_no_reachable_face'} : {})};
    throw error;
  }
  return {detail: `挖了 ${broken} 块砂砾，获得 ${gained} 个燧石，背包共 ${ctx.countItem('flint')} 个`, status: 'succeeded',
    data: {gravel_search: {examined, unreachable, broken, worksite, blocked_positions: blockedPositions}}};
}

// ---------------------------------------------------------------------------
// 技能：find_diamond
// ---------------------------------------------------------------------------

// 找钻石矿。普通钻石矿与深层变体都认，可以在指定 Y 区间里搜。
async function findDiamond(args, ctx) {
  const bot = ctx.bot;
  requireConnected(ctx);
  const registry = registryOf(ctx);
  const yMin = clampInt(args.yMin, -59, -64, 320);
  const yMax = clampInt(args.yMax, 15, -64, 320);
  if (yMax < yMin) throw new Error(`Y 区间不对：下界 ${yMin} 比上界 ${yMax} 还大`);
  const radius = clampInt(args.radius, 48, 4, 96);
  const want = clampInt(args.count, 8, 1, 64);
  const ids = [];
  for (const name of DIAMOND_ORES) {
    const entry = registry?.blocksByName?.[name];
    if (entry) ids.push(entry.id);
  }
  if (ids.length === 0) throw new Error('当前游戏版本里没有钻石矿');
  const positions = bot.findBlocks({
    matching: ids,
    maxDistance: radius,
    count: Math.max(want * 4, 16),
  });
  const hits = positions
    .filter((position) => position.y >= yMin && position.y <= yMax)
    .filter((position) => {
      const block = blockAtPos(bot, position);
      return Boolean(block && isDiamondOre(block.name));
    })
    .slice(0, want);
  if (hits.length === 0) {
    throw new Error(`在 Y ${yMin} 到 ${yMax} 的区间内没有找到钻石矿（搜了 ${radius} 格）`);
  }
  const detail = hits.map((position) => {
    const block = blockAtPos(bot, position);
    return `${block.name} ${formatPosition(position)}`;
  });
  const deep = hits.filter((position) => {
    const block = blockAtPos(bot, position);
    return Boolean(block && block.name === 'deepslate_diamond_ore');
  }).length;
  return {
    detail: `找到 ${hits.length} 处钻石矿（深层 ${deep} 处）：${detail.join('、')}`,
    status: 'succeeded',
  };
}

// ---------------------------------------------------------------------------
// 技能清单
// ---------------------------------------------------------------------------

export const skills = {
  fill_water_bucket: {
    description: '用空桶装取附近的静止水源，并确认背包实际获得水桶。',
    parameters: [
      { name: 'range', type: 'number', required: false, default: 32, description: '静止水源搜索范围，4-64 格。' },
    ],
    handler: fillWaterBucket,
  },
  collect_obsidian: {
    description: '优先采集现有黑曜石；不足时在主世界将可安全接近的静止岩浆源逐个浇成黑曜石，回收水源后用钻石镐采集并按背包验收。',
    parameters: [
      { name: 'count', type: 'number', required: false, default: 10, description: '目标黑曜石数量，最多 10 个。' },
      { name: 'range', type: 'number', required: false, default: 32, description: '搜索范围，8-64 格。' },
      { name: 'loaded_lava_only', type: 'boolean', required: false, default: false, description: '只搜索已加载的岩浆源，空扫描后由上层选择下一条矿道。' },
      { name: 'water_only', type: 'boolean', required: false, default: false, description: '只补充水桶，核验背包后结束。' },
    ],
    handler: (args, ctx) => executeHarvest(ctx, 'obsidian', scoped => collectObsidian(args, scoped)),
  },
  collect_flint: {
    description: '有限挖掘砂砾并实际收集燧石；按背包燧石数量停下，不把砂砾当作任务产物。',
    parameters: [
      { name: 'count', type: 'number', required: false, default: 1, description: '需要的燧石数量，范围 1-16。' },
      { name: 'range', type: 'number', required: false, default: 32, description: '砂砾搜索范围，范围 8-64 格。' },
      { name: 'nearby_only', type: 'boolean', required: false, default: false, description: '在当前干地处理携带砂砾或采近身可见的砂砾，原地等待拾取。' },
      { name: 'riverbank_only', type: 'boolean', required: false, default: false, description: '只沿相连干地采露在水面以上的岸边砂砾。' },
      { name: 'avoid_positions', type: 'array', required: false, default: [], description: '跳过已经确认受阻的天然砂砾方块。',
        items: { type: 'object', properties: { x: { type: 'number' }, y: { type: 'number' }, z: { type: 'number' } }, required: ['x', 'y', 'z'], additionalProperties: false } },
    ],
    handler: (args, ctx) => executeHarvest(ctx, 'flint', scoped => collectFlint(args, scoped)),
  },
  mine_collect: {
    description:
      '挖指定方块：按目标换工具，挖掉之后等掉落物，走过去真的捡起来，最后核对背包数量。',
    parameters: [
      { name: 'block', type: 'string', required: true, default: null, description: '目标方块 ID；wood_log 搜索任意主世界原木，铁矿、煤矿、钻石矿同时搜索深层变体。' },
      { name: 'count', type: 'number', required: true, default: 1, description: '背包掉落物总目标，范围 1-2304，可跨多堆；已有数量算在内。' },
      { name: 'additional', type: 'boolean', required: false, default: false, description: '按动作开始时的背包库存额外收集 count 个，minimum_count 也按新增数量计算。' },
      { name: 'minimum_count', type: 'number', required: false, default: null, description: '可选最低背包总量。达到后只采触手可及的方块以补足 count，按实际库存回报。' },
      { name: 'within_reach', type: 'boolean', required: false, default: false, description: '只采挖掘距离内的方块，候选耗尽即回报。' },
      { name: 'local_vein', type: 'boolean', required: false, default: false, description: '只沿干燥、有支撑的短通道接近已加载的煤、铁或钻石矿，最远 16 格。' },
      { name: 'dry_ore_approach', type: 'boolean', required: false, default: false, description: '主世界钻矿仅用已经确认的干地和短通道，局部耗尽时回报真实库存。' },
      { name: 'surface_wood', type: 'boolean', required: false, default: false, description: '地表补木时仅搜索接近出发高度且相邻空间有天空光的主世界原木。' },
      { name: 'avoid_positions', type: 'array', required: false, default: [], description: '已确认的危险坐标；跳过其水平八格范围内的矿点，换区后也不返回危险点。',
        items: { type: 'object', properties: { x: { type: 'number' }, y: { type: 'number' }, z: { type: 'number' } }, required: ['x', 'y', 'z'], additionalProperties: false } },
      { name: 'range', type: 'number', required: false, default: 32, description: '搜索已加载方块的半径，8-64 格；wood_log 可扩大到 128 格。' },
    ],
    handler: (args, ctx) => executeHarvest(ctx, 'mine_collect', scoped => String(args.block || '').endsWith('_ore')
      ? withDryMiningMovement(scoped, () => mineCollect(args, scoped))
      : mineCollect(args, scoped)),
  },
  strip_mine: {
    description:
      '挖一条主巷道加若干分支，头顶 2 格与前方 1 格必须通得过，沿途放火把，遇岩浆或水停下并上报坐标。',
    parameters: [
      { name: 'length', type: 'number', required: false, default: 32, description: '主巷道长度（格）。有 shaft 时传 0 表示只挖可原路返回的台阶。' },
      { name: 'branches', type: 'number', required: false, default: 2, description: '支巷数量。' },
      { name: 'branchLength', type: 'number', required: false, default: 8, description: '每条支巷的长度（格）。' },
      { name: 'shaft', type: 'number', required: false, default: 0, description: '开始前先沿可返程台阶下探的层数。' },
      { name: 'known_unsupported_landings', type: 'array', required: false, default: [],
        description: '同一世界中已确认四向缺支撑的井底脚位，最多 12 个。继续下探前重新读取支撑。',
        items: { type: 'object', properties: { x: { type: 'integer' }, y: { type: 'integer' }, z: { type: 'integer' } },
          required: ['x', 'y', 'z'], additionalProperties: false } },
      { name: 'require_exit_bank', type: 'boolean', required: false, default: false, description: '下界下探前先确认目标高度有相连的干地。' },
      { name: 'rise', type: 'number', required: false, default: 0, description: '只沿有支撑的干地向上开挖台阶，最多 8 层。' },
      { name: 'prefer_connected_surface', type: 'boolean', required: false, default: false, description: '主世界上行时选可连通至少 8 格干地且少开挖的方向，并核对实际落点。' },
      { name: 'fill_gaps', type: 'boolean', required: false, default: false, description: '上行时用圆石补齐已观察的干地落脚格或狭窄岩台侧边。' },
      { name: 'keep_roof', type: 'boolean', required: false, default: false, description: '在主世界低顶矿道仅开挖脚和头两格，保留上方顶板。' },
      { name: 'covered_only', type: 'boolean', required: false, default: false, description: '横向矿道保留顶板，只沿实测有遮挡的通道推进。' },
      { name: 'fixed_direction', type: 'boolean', required: false, default: false, description: '主世界有顶横巷只沿指定方向推进，遇阻即停。' },
      { name: 'clear_by_hand', type: 'boolean', required: false, default: false, description: '缺镐时允许徒手清除上行通道中的普通岩石。' },
      { name: 'y', type: 'number', required: false, default: null, description: '目标 Y 高度，缺省就在当前高度挖。' },
      { name: 'direction', type: 'string', required: false, default: null, description: '主巷道方向：north / south / east / west，缺省按当前朝向。' },
      { name: 'torchInterval', type: 'number', required: false, default: 8, description: '每多少格放一个火把，0 表示不放。' },
      { name: 'target', type: 'string', required: false, default: null, description: '顺路要找的矿物 ID，例如 iron_ore，会在结果里给出坐标。' },
    ],
    handler: (args, ctx) => executeHarvest(ctx, 'strip_mine', scoped => stripMine(args, scoped)),
  },
  deep_mine: {
    description:
      '挖深层矿道（目标 y=-54~-59），扫描前方与脚下 3 格躲岩浆，水和岩浆能填埋就填埋、不能就绕行，遇到末影人或恶魂立刻撤退中止。',
    parameters: [
      { name: 'y', type: 'number', required: false, default: -56, description: '目标 Y 高度，M6 的目标是 -54 到 -59。' },
      { name: 'length', type: 'number', required: false, default: 20, description: '主巷道长度（格）。' },
      { name: 'branches', type: 'number', required: false, default: 2, description: '支巷数量。' },
      { name: 'branchLength', type: 'number', required: false, default: 6, description: '每条支巷的长度（格）。' },
      { name: 'direction', type: 'string', required: false, default: null, description: '主巷道方向：north / south / east / west，缺省按当前朝向。' },
      { name: 'lowHealth', type: 'number', required: false, default: 8, description: '血量低于这个值就中止挖矿。' },
    ],
    handler: (args, ctx) => executeHarvest(ctx, 'deep_mine', scoped => deepMine(args, scoped)),
  },
  find_diamond: {
    description:
      '在指定 Y 区间里找钻石矿，diamond_ore 与 deepslate_diamond_ore 都认，返回坐标列表。',
    parameters: [
      { name: 'yMin', type: 'number', required: false, default: -59, description: '搜索区间的最低 Y。' },
      { name: 'yMax', type: 'number', required: false, default: 15, description: '搜索区间的最高 Y。' },
      { name: 'radius', type: 'number', required: false, default: 48, description: '搜索半径，4-96 格。' },
      { name: 'count', type: 'number', required: false, default: 8, description: '最多返回多少处坐标。' },
    ],
    handler: findDiamond,
  },
};

export default skills;
