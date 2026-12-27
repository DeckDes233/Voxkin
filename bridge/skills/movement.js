// 移动与避险模块：safe_descend / swim_escape / safe_travel / parkour_safe。
// 契约见 docs/plans/SKILL_MODULE_CONTRACT.md；移动手感见 docs/research/PLAYER_LIKENESS.md。
//
// 反机械感约束（PLAYER_LIKENESS.md 第 8 节）：
// - 转向有速率上限：移动中 ≤150°/s、pitch ≤120°/s，不用 force=true 硬转。
// - 失败后从当前脚位找下一条路，跳跃冷却 700ms。
// - 关掉 pathfinder 的 allowParkour 与 canDig，跳跃由本模块自己控制。
//

import {stopPathfinderAndClearGoal} from '../pathfinder_control.js';
import {coordinateArrival, navigationDimension, navigationPosition, shortestViewTurn, turnView} from '../navigation_session.js';
import {inspectNavigationEdge, navigationStandAt} from '../navigation_risk.js';
import {besideDrop, dryMiningFooting} from '../dry_footing.js';

// ------------------------------------------------------------------ 常量

const LAVA_BLOCKS = new Set(['lava', 'magma_block', 'lava_cauldron']);

const HAZARD_BLOCKS = new Set([
  'fire',
  'soul_fire',
  'campfire',
  'soul_campfire',
  'cactus',
  'sweet_berry_bush',
  'powder_snow',
  'wither_rose',
]);

const BLOCK_LABELS = {
  lava: '岩浆',
  magma_block: '岩浆块',
  lava_cauldron: '岩浆锅',
  fire: '火',
  soul_fire: '灵魂火',
  campfire: '营火',
  soul_campfire: '灵魂营火',
  cactus: '仙人掌',
  sweet_berry_bush: '甜浆果丛',
  powder_snow: '细雪',
  wither_rose: '凋零玫瑰',
  water: '水',
  cobblestone: '圆石',
  dirt: '泥土',
  stone: '石头',
  deepslate: '深板岩',
  oak_planks: '橡木木板',
  sand: '沙子',
  gravel: '沙砾',
  netherrack: '下界岩',
};

// 填埋水坑时优先用背包里已有的方块。
const FILL_BLOCK_ORDER = [
  'cobblestone',
  'cobbled_deepslate',
  'dirt',
  'stone',
  'deepslate',
  'oak_planks',
  'sand',
  'gravel',
  'netherrack',
];

const DESCEND_AHEAD_SCAN = 3;   // 前方扫描几格
const DESCEND_HEAD_SCAN = 2;    // 头顶扫描几格
const DESCEND_SHAFT_SCAN = 3;   // 竖井往下扫描几格
const MAX_YAW_RATE = 150;       // 度/秒，移动中的转向上限
const JUMP_COOLDOWN_MS = 700;   // 跳跃冷却，避免连续跳造成抖动
const REPATH_INTERVAL_MS = 600; // 重寻路最小间隔
const MAX_DROP_DOWN = 2;        // 可以直接走下去的最大落差
const TRAVEL_SEGMENT = 12;      // 分段移动的长度

// 模块级状态：技能模块在桥接里是长驻单例，跳跃冷却与重寻路间隔要跨调用保持。
let lastJumpAt = 0;
let lastPathAt = 0;

// ------------------------------------------------------------------ 纯逻辑

// 岩浆判定：lava / magma_block / lava_* 都是岩浆类方块。
export function isLava(name) {
  if (!name) return false;
  const text = String(name);
  return LAVA_BLOCKS.has(text) || text.startsWith('lava_');
}

// 水判定：与桥接的 blockIsWater 口径一致，方块名里带 water 就是水。
export function isWaterBlock(name) {
  if (!name) return false;
  return String(name).includes('water');
}

// 危险方块判定：岩浆、火、仙人掌这些踩上去会掉血或卡住。
export function isHazardBlock(name) {
  if (!name) return false;
  const text = String(name);
  if (isLava(text)) return true;
  return HAZARD_BLOCKS.has(text);
}

// 落脚点分类：solid 可站、water 是水、lava 是岩浆、open 是空的。
export function classifyFooting(block) {
  if (!block) return 'open';
  const name = block.name;
  if (isLava(name)) return 'lava';
  if (isWaterBlock(name)) return 'water';
  if (block.boundingBox === 'block') return 'solid';
  return 'open';
}

// 下降计划：从 startY 逐层降到 targetY，每层一次。
export function planDescent(startY, targetY, options = {}) {
  const step = Math.max(1, Math.floor(Number(options.step) || 1));
  const from = Math.floor(Number(startY));
  const to = Math.floor(Number(targetY));
  const levels = [];
  if (!Number.isFinite(from) || !Number.isFinite(to)) return levels;
  if (from <= to) return levels;
  let cursor = from;
  while (cursor > to) {
    const next = Math.max(to, cursor - step);
    levels.push({ fromY: cursor, toY: next, drop: cursor - next });
    cursor = next;
  }
  return levels;
}

// 跳跃冷却：默认 700ms，太近了会抖。
export function jumpCooldownOk(lastJump, now = Date.now(), cooldownMs = JUMP_COOLDOWN_MS) {
  if (!Number.isFinite(lastJump) || lastJump <= 0) return true;
  if (!Number.isFinite(now)) return false;
  return now - lastJump >= cooldownMs;
}

// 还要等多久才能跳。
export function jumpCooldownRemaining(lastJump, now = Date.now(), cooldownMs = JUMP_COOLDOWN_MS) {
  if (jumpCooldownOk(lastJump, now, cooldownMs)) return 0;
  return Math.max(0, cooldownMs - (now - lastJump));
}

// 角度归一到 [-π, π]。
export function normalizeAngle(angle) {
  if (!Number.isFinite(angle)) return 0;
  let value = angle % (Math.PI * 2);
  if (value > Math.PI) value -= Math.PI * 2;
  if (value < -Math.PI) value += Math.PI * 2;
  return value;
}

// 单次转向的步长上限：按速率上限算，50ms 一次最多转 7.5°。
export function clampYawStep(currentYaw, targetYaw, maxRateDeg = MAX_YAW_RATE, dtMs = 50) {
  const delta = normalizeAngle(targetYaw - currentYaw);
  // 速率上限是度/秒，delta 是弧度，换算一下再比。
  const limit = ((Math.max(0, maxRateDeg) * Math.max(0, dtMs)) / 1000) * (Math.PI / 180);
  if (Math.abs(delta) <= limit) return delta;
  return Math.sign(delta) * limit;
}

// 朝向前方向量，yaw 是 mineflayer 的约定：前方 = (-sin, -cos)。
export function forwardVector(yaw) {
  return { dx: -Math.sin(yaw), dz: -Math.cos(yaw) };
}

// 前方第 step 格落在哪个格子（取主轴，避免斜着走）。
export function forwardCell(yaw, step = 1) {
  const vector = forwardVector(yaw);
  if (Math.abs(vector.dx) >= Math.abs(vector.dz)) {
    return { dx: Math.sign(vector.dx) * step, dz: 0 };
  }
  return { dx: 0, dz: Math.sign(vector.dz) * step };
}

// 长距离移动的分段计划：每段不超过 segmentLength 格。
export function planTravelSegments(from, to, segmentLength = TRAVEL_SEGMENT) {
  const segments = [];
  const start = { x: Number(from.x), y: Number(from.y), z: Number(from.z) };
  const end = { x: Number(to.x), y: Number(to.y), z: Number(to.z) };
  const dx = end.x - start.x;
  const dz = end.z - start.z;
  const total = Math.hypot(dx, dz);
  if (!Number.isFinite(total) || total <= 0.0001) return segments;
  const length = Math.max(1, Number(segmentLength) || TRAVEL_SEGMENT);
  const count = Math.max(1, Math.ceil(total / length));
  for (let index = 1; index <= count; index += 1) {
    const ratio = index / count;
    segments.push({
      x: Math.round(start.x + dx * ratio),
      y: Math.round(start.y + (end.y - start.y) * ratio),
      z: Math.round(start.z + dz * ratio),
      distance: total * ratio,
    });
  }
  return segments;
}

// 受控跳跃的决策：只在前方 1 格被挡或 1 格沟时跳，落差能走就走。
export function planParkour(front) {
  const { blocked = false, gap = false, drop = 0, hazard = false, pit = false, tooTall = false } = front || {};
  if (hazard) return { action: 'stop', reason: '前方有危险方块' };
  if (tooTall) return { action: 'stop', reason: '前方挡了 2 格，跳不上去' };
  if (pit) return { action: 'stop', reason: '前方是深坑' };
  if (drop > 0) {
    if (gap) return { action: 'jump', reason: '前方是 1 格沟' };
    if (drop <= MAX_DROP_DOWN) return { action: 'walk', reason: `前方落差 ${drop} 格，直接走下去` };
    return { action: 'stop', reason: `前方落差 ${drop} 格，太深了` };
  }
  if (blocked) return { action: 'jump', reason: '前方 1 格被挡住' };
  return { action: 'walk', reason: '前方没有障碍' };
}

// ------------------------------------------------------------------ ctx 适配

function botOf(ctx) {
  const bot = ctx && ctx.bot;
  if (!bot || !bot.entity || !bot.entity.position) {
    throw new Error('还没有进入世界，不能移动');
  }
  return bot;
}

function sleepMs(ctx, ms) {
  if (typeof ctx.sleep === 'function') return ctx.sleep(ms);
  return new Promise((resolve) => setTimeout(resolve, ms));
}

function log(ctx, ...args) {
  if (typeof ctx.log === 'function') ctx.log(...args);
}

// 方块中文名：先用本模块的表，再退到 ctx.blockLabel。
function label(ctx, name) {
  if (!name) return '未知方块';
  if (BLOCK_LABELS[name]) return BLOCK_LABELS[name];
  if (typeof ctx.blockLabel === 'function') {
    try {
      const text = ctx.blockLabel(String(name));
      if (text) return String(text);
    } catch {
      // 拿不到标签就用方块 id
    }
  }
  return String(name);
}

// 造一个 Vec3：不能 import vec3，就借 bot 自己的位置对象。
function makeVec(ctx, x, y, z) {
  const base = botOf(ctx).entity.position;
  const VecClass = base && base.constructor;
  if (typeof VecClass === 'function') {
    try {
      return new VecClass(Number(x), Number(y), Number(z));
    } catch {
      // 退回 offset 方案
    }
  }
  return base.offset(Number(x) - base.x, Number(y) - base.y, Number(z) - base.z);
}

// 读方块：区块没加载时返回 null。
function blockAt(ctx, x, y, z) {
  try {
    const block = botOf(ctx).blockAt(makeVec(ctx, Math.floor(x), Math.floor(y), Math.floor(z)));
    return block || null;
  } catch {
    return null;
  }
}

// 水判定优先用 ctx.blockIsWater，保证和桥接其它地方口径一致。
function waterLike(ctx, block) {
  if (!block) return false;
  if (typeof ctx.blockIsWater === 'function') {
    try {
      return Boolean(ctx.blockIsWater(block));
    } catch {
      // 落回本地判定
    }
  }
  return isWaterBlock(block.name);
}

function clampNumber(value, fallback, min, max) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.min(max, Math.max(min, number));
}

// 路径失败分类：优先用 ctx.classifyPathFailure，缺省按 error.name 兜底。
function classifyFailure(ctx, error) {
  if (typeof ctx.classifyPathFailure === 'function') {
    try {
      const kind = ctx.classifyPathFailure(error);
      if (kind) return String(kind);
    } catch {
      // 落回本地判定
    }
  }
  const name = String((error && error.name) || '');
  if (name === 'NoPath' || name === 'Timeout' || name === 'CollectTimeout') return 'unreachable';
  if (name === 'GoalChanged' || name === 'PathStopped') return 'stopped';
  return 'unknown';
}

// 分段寻路之间至少隔 600ms，避免每 tick 重建 goal。
async function respectRepathInterval(ctx) {
  const wait = Math.max(0, REPATH_INTERVAL_MS - (Date.now() - lastPathAt));
  if (wait > 0) await sleepMs(ctx, wait);
  lastPathAt = Date.now();
}

// 临时改 pathfinder 参数，只改字段不重建 goal。
function applyMovementSettings(ctx, overrides) {
  const movements = ctx && ctx.bot && ctx.bot.pathfinder && ctx.bot.pathfinder.movements;
  if (!movements) return null;
  const saved = {};
  for (const [key, value] of Object.entries(overrides)) {
    if (!(key in movements)) continue;
    saved[key] = movements[key];
    movements[key] = value;
  }
  return {movements, saved};
}

function restoreMovementSettings(settings) {
  if (!settings) return;
  const {movements, saved} = settings;
  for (const [key, value] of Object.entries(saved)) {
    if (key in movements) movements[key] = value;
  }
}

function stopPathfinder(ctx) {
  try {
    stopPathfinderAndClearGoal(ctx?.bot?.pathfinder);
  } catch {
    // 停止失败不影响后续判断。
  }
}

// ------------------------------------------------------------------ 环境扫描

// 脚下竖井的扫描：返回岩浆、水、危险方块列表。
function scanShaft(ctx, origin, maxDepth = DESCEND_SHAFT_SCAN) {
  const lava = [];
  const water = [];
  const hazards = [];
  for (let depth = 1; depth <= maxDepth; depth += 1) {
    const block = blockAt(ctx, origin.x, origin.y - depth, origin.z);
    if (!block) continue;
    const entry = {
      x: origin.x,
      y: origin.y - depth,
      z: origin.z,
      name: block.name,
      zone: `脚下${depth}格`,
      depth,
    };
    if (isLava(block.name)) lava.push(entry);
    else if (waterLike(ctx, block)) water.push(entry);
    else if (isHazardBlock(block.name)) hazards.push(entry);
  }
  return { lava, water, hazards };
}

// 下降前的整圈扫描：脚下竖井 + 前方 1-3 格 + 头顶 2 格。
function scanDescentArea(ctx) {
  const bot = botOf(ctx);
  const position = bot.entity.position;
  const origin = { x: Math.floor(position.x), y: Math.floor(position.y), z: Math.floor(position.z) };
  const yaw = bot.entity.yaw;
  const cells = [];

  for (let depth = 1; depth <= DESCEND_SHAFT_SCAN; depth += 1) {
    cells.push({ dx: 0, dy: -depth, dz: 0, zone: `脚下${depth}格`, depth });
  }
  for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
    cells.push({ dx, dy: -1, dz, zone: '待挖方块侧面' });
  }
  for (let step = 1; step <= DESCEND_AHEAD_SCAN; step += 1) {
    const cell = forwardCell(yaw, step);
    cells.push({ dx: cell.dx, dy: 0, dz: cell.dz, zone: `前方${step}格` });
    cells.push({ dx: cell.dx, dy: -1, dz: cell.dz, zone: `前方${step}格脚下` });
  }
  for (let up = 1; up <= DESCEND_HEAD_SCAN; up += 1) {
    cells.push({ dx: 0, dy: up, dz: 0, zone: `头顶${up}格` });
  }

  const lava = [];
  const water = [];
  const hazards = [];
  for (const cell of cells) {
    const block = blockAt(ctx, origin.x + cell.dx, origin.y + cell.dy, origin.z + cell.dz);
    if (!block) continue;
    const entry = {
      x: origin.x + cell.dx,
      y: origin.y + cell.dy,
      z: origin.z + cell.dz,
      name: block.name,
      zone: cell.zone,
      depth: cell.depth || null,
    };
    if (isLava(block.name)) lava.push(entry);
    else if (waterLike(ctx, block)) water.push(entry);
    else if (isHazardBlock(block.name)) hazards.push(entry);
  }
  return { origin, lava, water, hazards };
}

// 竖井某一格是不是能站的。
function columnIsSafe(ctx, x, feetY, z, landingY) {
  const floor = blockAt(ctx, x, feetY - 1, z);
  if (classifyFooting(floor) !== 'solid') return false;
  const landing = blockAt(ctx, x, landingY, z);
  if (classifyFooting(landing) !== 'solid') return false;
  const head = blockAt(ctx, x, feetY, z);
  const headTop = blockAt(ctx, x, feetY + 1, z);
  if (head && head.boundingBox === 'block') return false;
  if (headTop && headTop.boundingBox === 'block') return false;
  const shaft = scanShaft(ctx, { x, y: landingY, z }, 2);
  if (shaft.lava.length > 0) return false;
  return true;
}

// 往旁边绕一格：找一根没有水的竖井挪过去。
async function detourColumn(ctx, origin, landingY) {
  if (typeof ctx.walkOnce !== 'function') return false;
  for (let radius = 1; radius <= 2; radius += 1) {
    for (let step = 0; step < 8; step += 1) {
      const angle = (Math.PI * 2 * step) / 8;
      const nx = origin.x + Math.round(Math.cos(angle) * radius);
      const nz = origin.z + Math.round(Math.sin(angle) * radius);
      if (!columnIsSafe(ctx, nx, origin.y, nz, landingY)) continue;
      await respectRepathInterval(ctx);
      const outcome = await ctx.walkOnce(nx, origin.y, nz, 0, 8000);
      if (outcome !== 'reached') continue;
      const position = botOf(ctx).entity.position;
      if (Math.floor(position.x) !== nx || Math.floor(position.z) !== nz) continue;
      return true;
    }
  }
  return false;
}

// 背包里能用来填埋的方块。
function pickFillBlock(ctx) {
  if (typeof ctx.countItem !== 'function') return 'cobblestone';
  for (const name of FILL_BLOCK_ORDER) {
    try {
      if (ctx.countItem(name) > 0) return name;
    } catch {
      // 单个物品统计失败就跳过
    }
  }
  return null;
}

// 往指定格子放一块方块（填水或垫脚）。
async function placeBlockAt(ctx, x, y, z) {
  if (typeof ctx.placeBlock !== 'function') return false;
  const name = pickFillBlock(ctx);
  if (!name) return false;
  try {
    await ctx.placeBlock({ block: name, x, y, z });
  } catch (error) {
    log(ctx, '放方块失败', String((error && error.message) || error));
    return false;
  }
  const block = blockAt(ctx, x, y, z);
  return Boolean(block && block.boundingBox === 'block');
}

// 等 bot 落到目标高度。
async function waitForDescent(ctx, targetY, timeoutMs = 1500) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    if (ctx.interrupted) return false;
    const { position, onGround } = botOf(ctx).entity;
    if (onGround && position.y <= targetY + 0.001) return true;
    await sleepMs(ctx, 50);
  }
  return false;
}

// ------------------------------------------------------------------ 技能

export const skills = {
  // 逐层安全下降：每层先扫描脚下竖井、前方 1-3 格、头顶 2 格，
  // 遇岩浆立刻停并上报坐标，遇水先填埋、填不了就绕行。
  safe_descend: {
    description: '安全下降到指定的 y 坐标：逐层下降，每层先扫描岩浆与水，保证每层都有落脚方块。',
    parameters: [
      {
        name: 'targetY',
        type: 'number',
        required: true,
        default: null,
        description: '要下降到的 y 坐标，深层矿道常用 -54 到 -59。',
      },
      {
        name: 'maxLayers',
        type: 'number',
        required: false,
        default: 12,
        description: '最多下降几层，防止一路挖到底。',
      },
      {
        name: 'fill',
        type: 'boolean',
        required: false,
        default: true,
        description: '遇到水是否用背包里的方块填埋。',
      },
      {
        name: 'detour',
        type: 'boolean',
        required: false,
        default: true,
        description: '水填不了时是否绕到旁边没有水的竖井。',
      },
      {
        name: 'require_exit_bank',
        type: 'boolean',
        required: false,
        default: false,
        description: '先确认目标高度有相邻的干燥落脚点，再从当前竖井下降。',
      },
    ],
    handler: async (args, ctx) => {
      const bot = botOf(ctx);
      const targetY = Math.floor(Number(args.targetY));
      if (!Number.isFinite(targetY)) {
        throw new Error('需要目标 y 坐标');
      }
      const maxLayers = clampNumber(args.maxLayers, 12, 1, 64);
      const allowFill = args.fill !== false;
      const allowDetour = args.detour !== false;
      const startY = Math.floor(bot.entity.position.y);
      const levels = planDescent(startY, targetY, { step: 1 });
      if (levels.length === 0) {
        return { detail: `已经在 y=${startY}，不需要下降`, status: 'succeeded' };
      }
      if (args.require_exit_bank === true) {
        const x = Math.floor(bot.entity.position.x), z = Math.floor(bot.entity.position.z);
        const dryBank = [[1, 0], [-1, 0], [0, 1], [0, -1]].some(([dx, dz]) => {
          const floor = blockAt(ctx, x + dx, targetY - 1, z + dz);
          return classifyFooting(floor) === 'solid' && !isHazardBlock(floor.name) &&
            [targetY, targetY + 1].every(y => {
              const space = blockAt(ctx, x + dx, y, z + dz);
              return space?.boundingBox === 'empty' && !waterLike(ctx, space) && !isHazardBlock(space.name);
            });
        });
        if (!dryBank) throw Object.assign(new Error('下层未见能走出竖井的干地，保留脚下方块'),
          {data: {reason: 'no_exit_bank'}});
      }

      const settings = applyMovementSettings(ctx, {
        allowSprinting: false,
        allowParkour: false,
        canDig: false,
        maxDropDown: 1,
      });
      let dug = 0;
      let filled = 0;
      let detoured = 0;
      try {
        for (const level of levels) {
          if (dug >= maxLayers) break;
          const scan = scanDescentArea(ctx);
          const origin = scan.origin;
          const inlet = scan.water.find(cell => cell.zone === '待挖方块侧面' || cell.depth === 1);
          if (inlet) throw new Error(`下方竖井连通水层 (${inlet.x}, ${inlet.y}, ${inlet.z})，保留隔水方块，需换位下探`);

          // 岩浆：立刻停。竖井第 3 格只提醒，上面两层会挡住。
          const blockingLava = scan.lava.find((cell) => cell.depth !== 3);
          if (blockingLava) {
            throw new Error(
              `危险：${blockingLava.zone}有岩浆（${blockingLava.x}, ${blockingLava.y}, ${blockingLava.z}），没有安全的落脚点，已停在 (${origin.x}, ${origin.y}, ${origin.z})`
            );
          }
          if (scan.lava.length > 0) {
            const deep = scan.lava[0];
            log(ctx, '竖井深处有岩浆，先垫一层', `${deep.x}, ${deep.y}, ${deep.z}`);
          }
          if (scan.hazards.length > 0) {
            const first = scan.hazards[0];
            log(ctx, '附近有危险方块', `${label(ctx, first.name)} @ ${first.x}, ${first.y}, ${first.z}`);
          }

          const floorY = origin.y - 1;   // 要挖掉的脚下方块
          const landingY = origin.y - 2; // 挖完以后踩的方块
          const landing = classifyFooting(blockAt(ctx, origin.x, landingY, origin.z));

          if (landing === 'water') {
            let done = false;
            if (allowFill) {
              done = await placeBlockAt(ctx, origin.x, landingY, origin.z);
              if (done) filled += 1;
            }
            if (!done && allowDetour) {
              done = await detourColumn(ctx, origin, landingY);
              if (done) {
                detoured += 1;
                log(ctx, '绕到旁边的竖井', `目标 y=${targetY}`);
                continue; // 位置变了，下一轮重新扫描
              }
            }
            if (!done) {
              throw new Error(
                `危险：脚下 ${landingY} 格是水，没有能填埋的方块，也没有可以绕行的落脚点，已停在 (${origin.x}, ${origin.y}, ${origin.z})`
              );
            }
          } else if (landing === 'open') {
            if (['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)) {
              if (!blockAt(ctx, origin.x, landingY, origin.z)) throw new Error('下层方块尚未加载，保留脚下方块');
              let bed = null;
              for (let depth = 1; depth <= 20; depth++) {
                const block = blockAt(ctx, origin.x, landingY - depth, origin.z);
                if (!block || !['air', 'cave_air', 'void_air'].includes(block.name)) { bed = block; break; }
              }
              if (classifyFooting(bed) !== 'solid' || ['magma_block', 'campfire', 'soul_campfire', 'gravel', 'sand'].includes(bed.name)) {
                throw new Error('玄武岩台地下方没有已观察到的安全实地，保留脚下方块');
              }
            }
            // 没有落脚方块：先垫一块再挖。
            let done = false;
            if (allowFill) {
              done = await placeBlockAt(ctx, origin.x, landingY, origin.z);
              if (done) filled += 1;
            }
            if (!done) {
              const below = classifyFooting(blockAt(ctx, origin.x, landingY - 1, origin.z));
              if (below === 'lava') {
                throw new Error(
                  `危险：脚下 ${landingY - 1} 格是岩浆（${origin.x}, ${landingY - 1}, ${origin.z}），没有安全的落脚点，已停在 (${origin.x}, ${origin.y}, ${origin.z})`
                );
              }
              if (below === 'solid') {
                log(ctx, '没有方块可垫，直接下 2 格', `y=${landingY}`);
              } else {
                throw new Error(
                  `脚下 ${landingY} 格没有落脚方块，也没有能垫的方块，安全下降到 y=${origin.y - 1} 就停了`
                );
              }
            }
          }

          // 挖掉脚下的方块。
          const floorBlock = blockAt(ctx, origin.x, floorY, origin.z);
          if (!floorBlock || floorBlock.boundingBox !== 'block') {
            throw new Error(`脚下没有可以挖的方块，安全下降到 y=${origin.y - 1} 就停了`);
          }
          if (typeof ctx.breakBlock !== 'function') {
            throw new Error('没有挖掘能力，无法安全下降');
          }
          stopPathfinder(ctx);
          try {
            await ctx.breakBlock({ x: origin.x, y: floorY, z: origin.z });
          } catch (error) {
            const message = String((error && error.message) || error);
            if (message.includes('不能挖') || message.includes('镐')) {
              throw new Error(
                `还差一把能挖${label(ctx, floorBlock.name)}的镐，安全下降到 y=${floorY} 就停了：${message}`
              );
            }
            if (message.includes('没有')) throw error;
            throw new Error(`没有挖开脚下的${label(ctx, floorBlock.name)}，安全下降到 y=${floorY} 就停了：${message}`);
          }
          dug += 1;

          const landed = await waitForDescent(ctx, floorY);
          if (!landed) {
            throw new Error(`没有落到下一层，安全下降停在 y=${Math.floor(bot.entity.position.y)}`);
          }
          const afterY = Math.floor(bot.entity.position.y);
          const standing = blockAt(
            ctx,
            Math.floor(bot.entity.position.x),
            afterY - 1,
            Math.floor(bot.entity.position.z)
          );
          if (standing && isLava(standing.name)) {
            throw new Error(
              `危险：落下后踩到岩浆（${standing.position.x}, ${standing.position.y}, ${standing.position.z}），没有安全的落脚点`
            );
          }
        }
      } finally {
        restoreMovementSettings(settings);
      }

      const nowY = Math.floor(bot.entity.position.y);
      if (nowY > targetY) {
        throw new Error(`还差 ${nowY - targetY} 格才到 y=${targetY}，安全下降停在 y=${nowY}`);
      }
      const parts = [`安全下降到 y=${nowY}，挖了 ${dug} 层`];
      if (filled) parts.push(`填埋 ${filled} 处`);
      if (detoured) parts.push(`绕行 ${detoured} 次`);
      return { detail: parts.join('，'), status: 'succeeded' };
    },
  },

  // 落水脱困：确认脚下和身体是水，朝最近岸边游过去，上岸后回报。
  // skill_id 用 swim_escape，避开 survival.js 里的 swim_out。
  swim_escape: {
    description: '落水自救：先恢复呼吸，再寻找并确认安全干地。',
    parameters: [
      {
        name: 'radius',
        type: 'number',
        required: false,
        default: 12,
        description: '局部出口搜索半径，最多搜索 8 格。',
      },
      {
        name: 'timeout_s',
        type: 'number',
        required: false,
        default: 25,
        description: '脱困的最长等待时间。',
      },
    ],
    handler: async (args, ctx) => {
      if (typeof ctx.swimToShore !== 'function') throw new Error('水中自救不可用');
      const timeoutMs = clampNumber(args.timeout_s, 25, 5, 120) * 1000;
      if (!await ctx.swimToShore('主动水中自救', timeoutMs, clampNumber(args.radius, 12, 3, 32))) {
        throw new Error('水中自救超时，未确认抵达安全岸边');
      }
      return { detail: '已确认抵达安全岸边', status: 'succeeded' };
    },
  },

  // 带避障的长距离移动：分段走，遇到危险方块绕行，失败重试并带上原因。
  safe_travel: {
    description: '带避障的长距离移动：分段走向目标坐标，遇到岩浆、火、仙人掌、深坑绕行，路径失败会重试并说明原因。',
    parameters: [
      { name: 'x', type: 'number', required: true, default: null, description: '目标 x 坐标。' },
      { name: 'y', type: 'number', required: true, default: null, description: '目标 y 坐标。' },
      { name: 'z', type: 'number', required: true, default: null, description: '目标 z 坐标。' },
      {
        name: 'maxDistance',
        type: 'number',
        required: false,
        default: 128,
        description: '最多走多少格，超过就不走。',
      },
      {
        name: 'radius',
        type: 'number',
        required: false,
        default: 2,
        description: '到目标附近多少格算到达。',
      },
      {
        name: 'timeout_s',
        type: 'number',
        required: false,
        default: 60,
        description: '整个移动的最长用时。',
      },
    ],
    handler: async (args, ctx) => {
      const bot = botOf(ctx);
      const target = { x: Number(args.x), y: Number(args.y), z: Number(args.z) };
      if (![target.x, target.y, target.z].every(Number.isFinite)) {
        throw new Error('需要目标坐标 x、y、z');
      }
      const maxDistance = clampNumber(args.maxDistance, 128, 1, 512);
      const radius = clampNumber(args.radius, 2, 1, 8);
      const deadline = Date.now() + clampNumber(args.timeout_s, 60, 5, 300) * 1000;

      const start = navigationPosition(bot);
      const {entity, world} = bot;
      const sameWorld = () => bot.entity === entity && bot.world === world && navigationDimension(bot) === start.dimension &&
        (ctx.sameWorldSession?.() ?? true);
      const distance = Math.hypot(target.x - start.x, target.y - start.y, target.z - start.z);
      if (distance > maxDistance) {
        throw new Error(`目标距离 ${distance.toFixed(0)} 格，超过了限距 ${maxDistance} 格，没有走`);
      }

      const settings = applyMovementSettings(ctx, {
        allowParkour: false,
        allow1by1towers: false,
        canDig: false,
        maxDropDown: MAX_DROP_DOWN,
      });
      let reason = 'arrival_unverified';
      let lastEdge = null;
      const arrived = () => sameWorld() && entity.onGround === true && !entity.isInWater && !entity.isInLava &&
        Math.abs(entity.position.y - target.y) <= 0.95 && coordinateArrival(entity.position, target, radius);
      try {
        // 仅按最新脚位确定接下来要走的段。中间路点指定水平进度，终点必须通过三维验收。
        let failedFrom = null;
        let advanced = 0;
        while (!arrived() && Date.now() < deadline && advanced <= Math.ceil(maxDistance / 3) + 2) {
          if (ctx.interrupted) { reason = 'navigation_cancelled'; break; }
          if (!sameWorld()) { reason = 'navigation_world_changed'; break; }
          const from = navigationPosition(bot);
          const horizontal = Math.hypot(target.x - from.x, target.z - from.z);
          const final = horizontal <= TRAVEL_SEGMENT;
          const bearing = Math.atan2(target.z - from.z, target.x - from.x);
          const retry = failedFrom && Math.hypot(from.x - failedFrom.x, from.z - failedFrom.z) <= 0.5;
          const step = retry ? Math.min(6, horizontal * 0.6) : TRAVEL_SEGMENT;
          const detour = retry && horizontal > Math.max(3, radius);
          if (retry && !detour) break;
          const heading = bearing + (detour ? Math.PI / 3 : 0);
          const waypoint = final && !detour ? target : {
            x: Math.floor(from.x + Math.cos(heading) * step),
            y: from.y,
            z: Math.floor(from.z + Math.sin(heading) * step),
          };
          const horizontalOnly = waypoint !== target;
          lastEdge = {from, to: waypoint};
          const outcome = await travelSegment(ctx, waypoint, horizontalOnly ? 1 : radius, deadline, horizontalOnly);
          if (outcome.kind === 'cancelled' || ctx.interrupted) { reason = 'navigation_cancelled'; break; }
          if (!sameWorld() || outcome.kind === 'navigation_world_changed') { reason = 'navigation_world_changed'; break; }
          const actual = navigationPosition(bot);
          if (arrived()) break;
          const verified = outcome.ok && horizontalOnly && coordinateArrival(actual,
            {...waypoint, x: waypoint.x + 0.5, z: waypoint.z + 0.5}, 1.55, true);
          if (verified) {
            failedFrom = null;
            advanced++;
            continue;
          }
          reason = outcome.ok ? 'arrival_unverified' : outcome.kind;
          if (retry) break;
          failedFrom = actual;
        }
      } finally {
        restoreMovementSettings(settings);
      }
      if (!sameWorld() || reason === 'navigation_world_changed') {
        return {status: 'unknown', reason: 'navigation_world_changed',
          detail: '移动期间世界或角色发生变化，需要重新确认位置', observed: {target}};
      }
      const position = navigationPosition(bot);
      const remaining = Math.hypot(target.x - position.x, target.y - position.y, target.z - position.z);
      const moved = Math.hypot(start.x - position.x, start.y - position.y, start.z - position.z) > 0.5;
      const status = ctx.interrupted || reason === 'navigation_cancelled' ? 'cancelled'
        : arrived() ? 'succeeded' : moved ? 'partial' : 'blocked';
      if (['partial', 'blocked'].includes(status) && Date.now() >= deadline) reason = 'navigation_timeout';
      return {status, reason: status === 'succeeded' ? 'arrival_verified' : reason,
        detail: `实际位于 (${position.x.toFixed(1)}, ${position.y.toFixed(1)}, ${position.z.toFixed(1)})，离目标 ${remaining.toFixed(1)} 格`,
        observed: {position, target, remaining_distance: remaining},
        continuation: status === 'succeeded' ? undefined : {position, edge: lastEdge}};
    },
  },

  // 受控跳跃：只在前方 1 格被挡或 1 格沟时跳，带冷却，能走就不跳。
  parkour_safe: {
    description: '受控跳跃：只在前方 1 格被挡或有 1 格沟时起跳，带跳跃冷却，落差能直接走就走。',
    parameters: [
      {
        name: 'count',
        type: 'number',
        required: false,
        default: 1,
        description: '连续做几步。',
      },
      {
        name: 'yaw',
        type: 'number',
        required: false,
        default: null,
        description: '跳跃方向，缺省用当前朝向。',
      },
    ],
    handler: async (args, ctx) => {
      const bot = botOf(ctx);
      const count = clampNumber(args.count, 1, 1, 8);
      const yaw = args.yaw != null && Number.isFinite(Number(args.yaw)) ? Number(args.yaw) : bot.entity.yaw;

      const settings = applyMovementSettings(ctx, {
        allowSprinting: false,
        allowParkour: false,
        canDig: false,
        maxDropDown: MAX_DROP_DOWN,
      });
      const events = [];
      let jumps = 0;
      let walks = 0;
      try {
        for (let index = 0; index < count; index += 1) {
          const requested = parkourRoute(ctx, yaw);
          if (!requested) throw new Error('无法确认前方身体净空和落脚点');
          if (requested.jump) {
            const wait = jumpCooldownRemaining(lastJumpAt, Date.now());
            if (wait > 0) await sleepMs(ctx, wait);
          }
          const result = await performJump(ctx, yaw, requested);
          if (!result) throw new Error('未确认完成安全步伐，停止移动');
          if (result.jump) jumps++;
          else walks++;
          events.push(`第${index + 1}步${result.jump ? '跳过去' : '走过去'}`);
        }
      } finally {
        restoreMovementSettings(settings);
      }

      const position = bot.entity.position;
      return {
        detail:
          `受控移动 ${count} 步，跳了 ${jumps} 次，走了 ${walks} 步，` +
          `结束在 (${position.x.toFixed(1)}, ${position.y.toFixed(1)}, ${position.z.toFixed(1)})：${events.join('；')}`,
        status: 'succeeded',
      };
    },
  },
};

// 终点由调用方独立核对。路径库报告的 reached 只说明自身目标结束。
async function travelSegment(ctx, waypoint, radius, deadline, horizontalOnly) {
  const remaining = deadline - Date.now();
  if (remaining <= 0) return {ok: false, kind: 'navigation_timeout'};
  try {
    if (typeof ctx.walkOnce === 'function') {
      const outcome = await ctx.walkOnce(waypoint.x, waypoint.y, waypoint.z, radius, remaining, horizontalOnly);
      return {ok: outcome === 'reached', kind: outcome};
    }
    await ctx.travelTo(waypoint.x, waypoint.y, waypoint.z, radius, {allowHorizontalArrival: horizontalOnly});
    return {ok: true, kind: 'reached'};
  } catch (error) {
    if (ctx.interrupted || error.code === 'STALE_ACTION_OWNER' || error.name === 'AbortError') return {ok: false, kind: 'cancelled'};
    return {ok: false, kind: error.code ?? classifyFailure(ctx, error)};
  }
}

// 脚中心不在方块上时，只允许沿玩家仍压着的整块支撑走回同一高度。
function supportedStep(bot, cell) {
  const body = bot.entity, p = body.position;
  if (body.onGround !== true || body.isInWater || body.isInLava || Math.abs(p.y - cell.y) > 0.01 ||
      !['overworld', 'minecraft:overworld'].includes(bot.game?.dimension) ||
      Math.abs(p.x - cell.x - 0.5) >= 0.79 || Math.abs(p.z - cell.z - 0.5) >= 0.79 ||
      !dryMiningFooting(bot, cell) || besideDrop(bot, cell)) return false;
  const support = bot.blockAt(cell.offset(0, -1, 0), false);
  if (!support?.shapes?.some(shape => shape.length === 6 && shape.every((v, i) => v === (i < 3 ? 0 : 1)))) return false;
  const current = p.floored();
  // 重心下方最多一级，拒绝空洞、未加载以及水火。
  if (!dryMiningFooting(bot, current) && !dryMiningFooting(bot, current.offset(0, -1, 0))) return false;
  return inspectNavigationEdge(bot, p, cell.offset(0.5, 0, 0.5), {maxDrop: 1}).allowed;
}

export function observedSupportStep(bot) {
  const pos = bot?.entity?.position;
  if (!pos?.floored || !bot.blockAt || !bot.entity.onGround || dryMiningFooting(bot, pos)) return null;
  const base = pos.floored();
  for (const dx of [-1, 0, 1]) for (const dz of [-1, 0, 1]) {
    if (!dx && !dz) continue;
    const cell = base.offset(dx, 0, dz), aim = cell.offset(0.5, 0, 0.5);
    if (!supportedStep(bot, cell)) continue;
    const route = parkourRoute({bot}, Math.atan2(pos.x - aim.x, pos.z - aim.z));
    if (route && !route.jump && route.landing.floored().equals(cell) && route.landing.distanceTo(aim) <= 0.2) {
      return {x: cell.x, y: cell.y, z: cell.z};
    }
  }
  return null;
}

export async function returnToSupport(ctx, expected, available) {
  const {bot} = ctx, {entity, world, health} = bot;
  const step = observedSupportStep(bot);
  if (!step || !['x', 'y', 'z'].every(axis => step[axis] === expected?.[axis])) return false;
  const pos = entity.position, p = pos.floored();
  const cell = p.offset(step.x - p.x, step.y - p.y, step.z - p.z);
  const safe = () => !ctx.interrupted && ctx.sameWorldSession?.() !== false &&
    ctx.actionToken?.isCurrent?.() !== false && bot.world === world && bot.entity === entity &&
    bot.health >= health && supportedStep(bot, cell) && available();
  if (!safe()) return false;
  const landing = cell.offset(0.5, 0, 0.5);
  const yaw = Math.atan2(pos.x - landing.x, pos.z - landing.z);
  const movement = {bot, sleep: ctx.sleep, get interrupted() { return !safe(); }};
  const route = await performJump(movement, yaw, {landing, jump: false});
  return Boolean(route && !route.jump && safe() && entity.position.floored().equals(cell) &&
    dryMiningFooting(bot, entity.position));
}

function parkourRoute(ctx, yaw) {
  const bot = botOf(ctx), from = bot.entity.position;
  if (bot.entity.onGround === false) return null;
  const {dx, dz} = forwardVector(yaw);
  const near = navigationStandAt(bot, from.offset(dx, 0, dz));
  if (near && inspectNavigationEdge(bot, from, near, {jump: near.y - from.y > 0.6}).allowed) {
    return {landing: near, jump: near.y - from.y > 0.6};
  }
  const far = navigationStandAt(bot, from.offset(dx * 1.8, 0, dz * 1.8), {rise: 0.05, drop: 0.05});
  if (!far || !inspectNavigationEdge(bot, from, far, {jump: true}).allowed) return null;
  return {landing: far, jump: true};
}

export async function performJump(ctx, yaw, requested = parkourRoute(ctx, yaw)) {
  const bot = botOf(ctx);
  if (!requested || ctx.interrupted) return null;
  if (bot.pathfinder?.goal) stopPathfinder(ctx);
  const aligned = await turnView(bot, yaw, 0, {source: 'parkour', check: () => !ctx.interrupted});
  const actualYaw = bot.entity.yaw;
  if (!aligned || ctx.interrupted || Math.abs(shortestViewTurn(actualYaw, yaw)) > 0.035) return null;
  // 准备转身时检查过的落点可能已变，真正践踏或起跳前按当前朝向再检查一遍。
  const route = parkourRoute(ctx, actualYaw);
  if (!route || route.jump !== requested.jump || route.landing.distanceTo(requested.landing) > 0.25) return null;
  const before = bot.entity.position.clone();
  const deadline = Date.now() + 1450;
  const {dx, dz} = forwardVector(actualYaw);
  const horizontal = Math.hypot(route.landing.x - before.x, route.landing.z - before.z);
  let leftGround = false;
  try {
    bot.setControlState('forward', true);
    if (route.jump) {
      bot.setControlState('jump', true);
      lastJumpAt = Date.now();
    }
    for (let tick = 0; tick < 29 && Date.now() < deadline; tick++) {
      await sleepMs(ctx, 50);
      if (ctx.interrupted) return null;
      const position = bot.entity.position;
      const along = (position.x - before.x) * dx + (position.z - before.z) * dz;
      if (bot.entity.onGround === false) leftGround = true;
      if (route.jump && (leftGround || tick >= 1)) bot.setControlState('jump', false);
      if (along >= horizontal - 0.24) bot.setControlState('forward', false);
      if (bot.entity.onGround && (!route.jump || leftGround) && along >= horizontal - 0.4 &&
          position.distanceTo(route.landing) <= 0.65) return route;
      if (along > horizontal + 0.65 || Math.abs(shortestViewTurn(bot.entity.yaw, actualYaw)) > 0.06) break;
      if (!navigationStandAt(bot, route.landing, {rise: 0.03, drop: 0.03})) break;
    }
    return null;
  } finally {
    bot.setControlState('jump', false);
    bot.setControlState('forward', false);
  }
}
