import {dryFootCell, dryMiningFooting} from './dry_footing.js';

import {waterLike} from './water_escape.js';

// 空气的三种 id。
export const AIR_NAMES = new Set(['air', 'cave_air', 'void_air']);

// 流体在 minecraft-data 里的 boundingBox 也是 empty，但不能当成通路。
const FLUID_NAMES = new Set(['water', 'lava', 'flowing_water', 'flowing_lava', 'bubble_column']);

// 这些方块在游戏里不挡路，但 boundingBox 不一定是 empty。
// 走廊判定时按“可以走”处理，主要是我们自己放下去的火把。
const PASSABLE_NAMES = new Set([
  'torch', 'redstone_torch', 'soul_torch', 'wall_torch', 'glow_lichen',
  'rail', 'lever', 'tripwire_hook', 'vine', 'ladder', 'sugar_cane',
  'tall_grass', 'short_grass', 'dead_bush', 'oak_sign', 'poppy', 'dandelion',
]);

// 方块判定：是不是空气。区块没加载时返回 false，判定宁可保守也不要误判。
// 注意水和岩浆的 boundingBox 也是 empty，但它们不是空气。
export function isAirBlock(block) {
  if (!block) return false;
  if (AIR_NAMES.has(block.name)) return true;
  if (FLUID_NAMES.has(block.name)) return false;
  return block.boundingBox === 'empty';
}

// 方块判定：能不能站人或者走过去（空气加上不挡路的装饰方块）。
export function isPassableBlock(block) {
  if (!block) return false;
  if (isAirBlock(block)) return true;
  if (FLUID_NAMES.has(block.name)) return false;
  return PASSABLE_NAMES.has(block.name);
}

export const PASSAGE_STONE = new Set(['stone', 'cobblestone', 'andesite', 'diorite', 'granite', 'tuff', 'deepslate', 'cobbled_deepslate']);

// 候选路线按南、西、北、东枚举。
export const CARDINAL_HEADINGS = [
  { x: 0, z: 1, name: 'south' },
  { x: -1, z: 0, name: 'west' },
  { x: 0, z: -1, name: 'north' },
  { x: 1, z: 0, name: 'east' },
];

// 坐标计算：把位置按格取整再加偏移，返回普通对象而不是 Vec3。
export function offsetPos(pos, dx = 0, dy = 0, dz = 0) {
  return {
    x: Math.floor(pos.x) + dx,
    y: Math.floor(pos.y) + dy,
    z: Math.floor(pos.z) + dz,
  };
}

// 方块判定：是不是岩浆。
export function isLavaBlock(block) {
  if (!block) return false;
  return block.name === 'lava' || block.name === 'flowing_lava';
}

// 方块判定：是不是水。
export function isWaterBlock(block) {
  if (!block) return false;
  return block.name.includes('water');
}

// 方块判定：是不是必须停下来的危险方块。
export function isHazardBlock(block) {
  return isLavaBlock(block) || isWaterBlock(block);
}

// bot.blockAt 需要 Vec3；普通 {x, y, z} 在区块已加载时会调用 pos.floored() 崩掉。
export function toVec3(bot, pos) {
  const base = bot?.entity?.position;
  if (!base) return pos;
  const VecClass = base.constructor;
  if (typeof VecClass === 'function') {
    try {
      return new VecClass(Number(pos.x), Number(pos.y), Number(pos.z));
    } catch {
      // 构造失败就退回 offset，它一定返回 Vec3。
    }
  }
  return base.offset(Number(pos.x) - base.x, Number(pos.y) - base.y, Number(pos.z) - base.z);
}

export function blockAtPos(bot, pos) {
  return bot.blockAt(toVec3(bot, pos));
}

export function safeStairOpening(bot, position) {
  const above = offsetPos(position, 0, 1, 0);
  const upper = blockAtPos(bot, above);
  if (!upper || (upper.name !== 'soul_sand' && /(?:sand|gravel|anvil|concrete_powder)$/.test(upper.name))) return false;
  const adjacent = CARDINAL_HEADINGS.map(h => offsetPos(position, h.x, 0, h.z));
  return [position, above, ...adjacent].every(at => {
    const block = blockAtPos(bot, at);
    return block && !isHazardBlock(block) && !waterLike(block);
  });
}

function gravelCellOccupied(bot, p) {
  return [bot.entity, ...Object.values(bot.entities || {})].some(entity => {
    if (entity?.isValid === false || !entity?.position ||
        (entity !== bot.entity && !entity.username && !['mob', 'animal', 'player', 'hostile', 'passive'].includes(entity.type))) return false;
    const {x, y, z} = entity.position, half = (entity.width || 0.6) / 2;
    return x + half > p.x && x - half < p.x + 1 && z + half > p.z && z - half < p.z + 1 &&
      y < p.y + 1 && y + (entity.height || 1.8) > p.y;
  });
}

// 与 placeBlock 的首选支撑面一致：从眼睛看向下方方块顶面的中心。
function gravelFaceVisible(bot, p, carve) {
  if (!bot.world?.raycast) return true;
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0);
  const ray = p.offset(0.5, carve ? 0.5 : 0, 0.5).minus(eye);
  const reach = ray.norm();
  const hit = bot.world.raycast(eye, ray.scaled(1 / reach), reach + 0.05);
  return !!hit?.position.equals(carve ? p : p.offset(0, -1, 0)) && (carve || hit.face === 1);
}

// 临时占用一格空地后，原本相连的出口仍须能沿四周绕行；也认天然地表的一级起伏。
function canWalkAroundGravel(bot, current, patch) {
  if (!dryMiningFooting(bot, patch)) return false;
  const ring = [[0,-1],[1,-1],[1,0],[1,1],[0,1],[-1,1],[-1,0],[-1,-1]].map(([x, z]) => {
    const column = patch.offset(x, 0, z);
    return [column, column.offset(0, 1, 0), column.offset(0, -1, 0)].find(p => dryMiningFooting(bot, p));
  });
  const connected = (a, b) => {
    if (!a || !b || Math.abs(a.y - b.y) > 1) return false;
    return a.y === b.y || AIR_NAMES.has(bot.blockAt((a.y < b.y ? a : b).offset(0, 2, 0), false)?.name);
  };
  const start = ring.findIndex(p => p?.equals(current));
  if (start < 0) return false;
  const reachable = new Set([start]);
  for (const step of [-1, 1]) {
    let i = start;
    for (let j = 1; j < ring.length; j++) {
      const next = (i + step + ring.length) % ring.length;
      if (!connected(ring[i], ring[next])) break;
      reachable.add(next);
      i = next;
    }
  }
  return reachable.size > 1 && ring.every((p, i) => i % 2 || !connected(patch, p) || reachable.has(i));
}

export function findGravelWorksite(bot, failedPatches = new Set()) {
  if (!bot.entity?.position?.floored || bot.entity.onGround === false || typeof bot.blockAt !== 'function' ||
      !dryMiningFooting(bot, bot.entity.position)) return null;
  const feet = dryFootCell(bot, bot.entity.position);
  const rockAt = p => {
    const name = bot.blockAt(p, false)?.name;
    return PASSAGE_STONE.has(name) || name?.endsWith('_ore');
  };
  let sidewall = null, openGround = null;
  for (const {x, z} of CARDINAL_HEADINGS) {
    const floor = feet.offset(x, 0, z), shelf = floor.offset(0, 1, 0);
    // 石架上下及背后均为实心围岩。这样放砂砾不会堵楼梯，取下后也不会暴露未知空间。
    if (!failedPatches.has(shelf.toString()) && rockAt(floor) && rockAt(shelf.offset(0, 1, 0)) &&
        rockAt(shelf.offset(x, 0, z)) && safeStairOpening(bot, shelf) && !gravelCellOccupied(bot, shelf)) {
      const block = bot.blockAt(shelf, false);
      if (AIR_NAMES.has(block.name) && gravelFaceVisible(bot, shelf, false)) return {position: shelf, kind: 'shelf'};
      if (!sidewall && PASSAGE_STONE.has(block.name) && gravelFaceVisible(bot, shelf, true) &&
          (!block.canHarvest || !bot.inventory?.items || bot.inventory.items().some(item => block.canHarvest(item.type))) &&
          (!bot.canDigBlock || bot.canDigBlock(block))) sidewall = {position: shelf, kind: 'sidewall'};
    }
    // 空地至少可从两侧绕过临时方块，单宽过道及阶梯不占用。
    if (openGround || failedPatches.has(floor.toString()) || !AIR_NAMES.has(bot.blockAt(floor, false)?.name) ||
        gravelCellOccupied(bot, floor) || !safeStairOpening(bot, floor) || !gravelFaceVisible(bot, floor, false)) continue;
    if (canWalkAroundGravel(bot, feet, floor)) {
      openGround = {position: floor, kind: 'open_ground'};
    }
  }
  return openGround || sidewall;
}
