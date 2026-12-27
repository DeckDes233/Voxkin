import { setImmediate as yieldToGame } from 'node:timers/promises';
import { dryFootCell, dryMiningFooting, followDryGroundCells, reachableDryGround, walkDryCell } from './dry_footing.js';
import { surfaceSkyLight } from './water_escape.js';
import { placeAgainstSupport, playerOverlapsBlock, visiblePlacementSupport } from './placement.js';
import { COMBAT_SEARCH_HOSTILE_RADIUS } from './combat_encounter.js';

// 只用可再生木板和常用实心方块，始终为封顶和次日回升留下四块。
const materials = ['oak','spruce','birch','jungle','dark_oak','acacia','cherry','mangrove']
  .map(name => name + '_planks').concat(['dirt','cobblestone']);
const directions = [[1,0],[0,1],[-1,0],[0,-1]];
const dist = (a,b) => Math.hypot(a.x-b.x, a.z-b.z);
const center = p => p.offset(0.5,0,0.5);

function stock(ctx) {
  // 拆顶后回升必须用三块同料。先整组预留，不把两块泥土加两块圆石当成合格储备。
  const inventory = ctx.bot.inventory.items();
  const reserve = [...materials].reverse().find(name => inventory.some(i => i.name === name && i.count >= 4));
  if (!reserve) return [];
  const items = [];
  for (const name of materials) {
    const n = ctx.countItem(name) - (name === reserve ? 4 : 0);
    if (Number.isSafeInteger(n) && n > 0) {
      for (let i = 0; i < n && items.length < 8; i++) items.push(name);
    }
  }
  return items;
}

function clear(bot, p) {
  return [0,1].every(d => bot.blockAt(p.offset(0,d,0), false)?.name === 'air')
    && surfaceSkyLight(bot, p) >= 12;
}

function fullBlock(block) {
  return block?.boundingBox === 'block' && block.shapes?.some(s => s.length === 6 &&
    s.every((v, index) => v === (index < 3 ? 0 : 1)));
}

function bank(bot, p) {
  return clear(bot, p) && dryMiningFooting(bot,p) && fullBlock(bot.blockAt(p.offset(0,-1,0), false));
}

function stillWater(bot, p) {
  const block = bot.blockAt(p.offset(0,-1,0), false);
  return block?.name === 'water' && [0,'0'].includes(block.getProperties?.()?.level ?? block.metadata)
    && fullBlock(bot.blockAt(p.offset(0,-2,0), false))
    && block.boundingBox === 'empty' && clear(bot,p);
}

export function checkFoodBridge(ctx) {
  const {bot} = ctx;
  const hostiles = ctx.nearbyHostiles?.(COMBAT_SEARCH_HOSTILE_RADIUS);
  if (ctx.interrupted || !bot.entity || !['overworld','minecraft:overworld'].includes(bot.game?.dimension)
      || bot.time?.isDay !== true || !Number.isFinite(bot.time?.timeOfDay) || bot.time.timeOfDay < 0
      || bot.time.timeOfDay >= 9500 || ctx.isThunderstorm?.() !== false
      || !(Number.isFinite(bot.health) && bot.health >= 16 && bot.health <= 20)
      || !(Number.isFinite(bot.food) && bot.food > 0 && bot.food < 10)
      || bot.entity.isInWater || bot.entity.isInLava || bot.entity.isOnFire || (bot.entity.metadata?.[0] & 1)
      || !Array.isArray(hostiles) || hostiles.length) throw new Error('铺路寻食的安全条件已改变');
}

// 只接受实际加载、同高且两侧有干地的短直线。不能以地图种子、旧坐标或未知区块推断去处。
export async function findFoodBridge(ctx, ground, newSite) {
  const {bot} = ctx, max = stock(ctx).length;
  checkFoodBridge(ctx);
  if (!max || !bot.entity.onGround || !dryMiningFooting(bot, bot.entity.position)) return null;
  const land = [ground.here, ...ground.points], seen = new Set(land.map(p => p.toString()));
  const candidates = [];
  for (const [i, start] of land.entries()) {
    if (i % 48 === 0) { await yieldToGame(); checkFoodBridge(ctx); }
    if (!bank(bot, start)) continue;
    for (const [dx,dz] of directions) {
      const tiles = [];
      for (let step = 1; step <= max+1; step++) {
        const p = start.offset(dx*step, 0, dz*step);
        if (step <= max && stillWater(bot,p)) { tiles.push(p); continue; }
        if (tiles.length && !seen.has(p.toString()) && newSite(p) && bank(bot,p)) {
          candidates.push({start, tiles, end:p});
        }
        break;
      }
    }
  }
  candidates.sort((a,b) => a.tiles.length-b.tiles.length || dist(a.start,ground.here)-dist(b.start,ground.here));
  for (const route of candidates.slice(0,12)) {
    const inland = await reachableDryGround(ctx, 340, 16, false, true, -Infinity, false, route.end, true,
      {check: () => checkFoodBridge(ctx)});
    if (inland.points.length >= 64 && inland.points.some(p => dist(p,route.end) >= 10)
        && !inland.points.some(p => seen.has(p.toString()))) return route;
  }
  return null;
}

export async function walkFoodBridge(ctx, ground, route, check) {
  const {bot} = ctx, actor = bot.entity, startHealth = bot.health;
  const guard = () => {
    check();
    checkFoodBridge(ctx);
    if (bot.entity !== actor || bot.health < startHealth || !bank(bot,route.end)) {
      throw new Error('角色受伤或对岸已变化，停止铺路');
    }
  };
  const at = p => actor.onGround && dryFootCell(bot,actor.position).equals(p)
    && Math.abs(actor.position.y-p.y) <= 0.03 && dist(center(p),actor.position) <= 0.3 && bank(bot,p);
  const walk = async p => {
    guard();
    const status = await walkDryCell(ctx,p,'overworld',false,null,() => { guard(); return true; });
    guard();
    return status === 'reached' && at(p);
  };
  guard();
  if (await followDryGroundCells(ctx,ground.parents,route.start,guard,null,() => { guard(); return true; })
      !== 'reached' || !await walk(route.start)) return false;
  let from = route.start;
  for (const [i, tile] of route.tiles.entries()) {
    guard();
    const material = stock(ctx);
    if (material.length < route.tiles.length-i || !at(from) || !route.tiles.slice(i).every(p => stillWater(bot,p))
        || from.distanceTo(tile) !== 1 || tile.y !== from.y) return false;
    const item = bot.inventory.items().find(entry => entry.name === material[0]);
    if (!item) return false;
    const target = tile.offset(0,-1,0);
    await bot.equip(item, 'hand');
    const read = () => {
      guard();
      return at(from) && bot.heldItem?.name === material[0] && stock(ctx).length >= route.tiles.length-i && stillWater(bot,tile)
        && !playerOverlapsBlock(actor,target) ? visiblePlacementSupport(bot,target) : null;
    };
    const previous = read();
    if (!previous || !await placeAgainstSupport(bot,previous,target.minus(previous.position),guard,read)) return false;
    guard();
    // 以服务器回传的方块和实际脚位为准，缺任一项都不继续。
    if (bot.blockAt(target,false)?.name !== material[0] || !bank(bot,tile) || !await walk(tile)) return false;
    from = tile;
  }
  return from.distanceTo(route.end) === 1 && await walk(route.end);
}
