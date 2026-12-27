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

function stock(ctx, report) {
  // 拆顶后回升必须用三块同料。先整组预留，不把两块泥土加两块圆石当成合格储备。
  const inventory = ctx.bot.inventory.items();
  const reserve = [...materials].reverse().find(name => inventory.some(i => i.name === name && i.count >= 4));
  if (report) report.reserve = reserve ?? null;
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

function surfaceStep(bot, from, to) {
  return [from,to].every(p => surfaceSkyLight(bot,p) >= 12 && dryMiningFooting(bot,p));
}

export function foodBridgeGround(ctx, check) {
  return reachableDryGround(ctx,4000,72,false,true,-Infinity,false,null,false,
    {check, allowStep: (from,to) => surfaceStep(ctx.bot,from,to)});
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
  if (ctx.interrupted || ctx.sameWorldSession?.() === false || !bot.entity || !['overworld','minecraft:overworld'].includes(bot.game?.dimension)
      || bot.time?.isDay !== true || !Number.isFinite(bot.time?.timeOfDay) || bot.time.timeOfDay < 0
      || bot.time.timeOfDay >= 9500 || ctx.isThunderstorm?.() !== false
      || !(Number.isFinite(bot.health) && bot.health >= 16 && bot.health <= 20)
      || !(Number.isFinite(bot.food) && bot.food > 0 && bot.food < 10)
      || bot.entity.isInWater || bot.entity.isInLava || bot.entity.isOnFire || (bot.entity.metadata?.[0] & 1)
      || !Array.isArray(hostiles) || hostiles.length) throw new Error('铺路寻食的安全条件已改变');
}

// 只接受实际加载、同高且两侧有干地的短直线。不能以地图种子、旧坐标或未知区块推断去处。
export async function findFoodBridge(ctx, ground, newSite, report = {}, frontier = {}) {
  const {bot} = ctx, max = stock(ctx,report).length;
  checkFoodBridge(ctx);
  const settled = bot.entity.onGround === true && dryMiningFooting(bot, bot.entity.position);
  Object.assign(report, {available: max, settled, dry: ground.points.length + 1, banks: 0, water: 0,
    longest: 0, unknown: 0, candidates: 0, dim: 0, overlaps: 0, inland: 0, span: 0});
  if (!max || !settled) return null;
  const remember = (start, length) => {
    if (length >= 2 && length > (frontier.length ?? 0)) Object.assign(frontier, {start, length});
  };
  const land = [ground.here, ...ground.points], seen = new Set(land.map(p => p.toString()));
  const candidates = [];
  for (const [i, start] of land.entries()) {
    if (i % 48 === 0) { await yieldToGame(); checkFoodBridge(ctx); }
    if (!bank(bot, start)) continue;
    report.banks++;
    for (const [dx,dz] of directions) {
      const tiles = [];
      for (let step = 1; step <= max+1; step++) {
        const p = start.offset(dx*step, 0, dz*step);
        if (step <= max && stillWater(bot,p)) {
          tiles.push(p);
          report.water++;
          report.longest = Math.max(report.longest, step);
          continue;
        }
        if (tiles.length && !bot.blockAt(p.offset(0,-1,0),false)) {
          report.unknown++;
          remember(start,tiles.length);
          break;
        }
        if (tiles.length && !seen.has(p.toString()) && newSite(p) && bank(bot,p)) {
          candidates.push({start, tiles, end:p});
        }
        break;
      }
    }
  }
  candidates.sort((a,b) => a.tiles.length-b.tiles.length || dist(a.start,ground.here)-dist(b.start,ground.here));
  report.candidates = candidates.length;
  for (const route of candidates.slice(0,12)) {
    const inland = await reachableDryGround(ctx, 340, 16, false, true, -Infinity, false, route.end, true,
      {check: () => checkFoodBridge(ctx), allowStep:(from,to) => surfaceStep(bot,from,to)});
    const span = inland.points.reduce((m,p) => Math.max(m,dist(p,route.end)),0);
    report.inland = Math.max(report.inland, inland.points.length);
    report.span = Math.max(report.span, span);
    if (inland.points.some(p => seen.has(p.toString()))) { report.overlaps++; continue; }
    if (inland.points.length >= 64 && span >= 10) return route;
    if (bot.blockAt(route.end,false)?.skyLight === 0) {
      report.dim++;
      remember(route.start,route.tiles.length);
    }
  }
  return null;
}

// 出生点就绪只覆盖附近区块。先在原地等一小段，再至多走到一次已知的干岸重查。
// 未知水格或缺光的对岸都不能作为落点，也不把改变观察位置记作已过桥。
export async function surveyFoodBridge(ctx, ground, newSite, check, scans) {
  const {bot} = ctx, actor = bot.entity, health = bot.health;
  const guard = () => {
    check();
    checkFoodBridge(ctx);
    if (bot.entity !== actor || bot.health < health) throw new Error('观察新岸时角色状态变化');
  };
  for (let i=0; i<3; i++) {
    guard();
    const report = {}, frontier = {};
    scans.push(report);
    const route = await findFoodBridge(ctx, ground, newSite, report, frontier);
    guard();
    if (route) return {ground, route};
    if (!frontier.start || i === 2 || !actor.onGround || !dryFootCell(bot,actor.position).equals(ground.here)) break;
    if (i === 1) {
      if (dist(ground.here, frontier.start) < 2 || !bank(bot,frontier.start)) break;
      report.approach = {x:frontier.start.x,y:frontier.start.y,z:frontier.start.z};
      ctx.reportProgress?.('relocating','仅沿已确认的干地靠近岸边，重新观察对岸',0,{bridge_scans:scans});
      if (await followDryGroundCells(ctx, ground.parents, frontier.start, guard, null,
          (from,to) => { guard(); return surfaceStep(bot,from,to); }) !== 'reached') break;
    }
    const expected = i === 0 ? ground.here : frontier.start;
    await ctx.sleep(1200);
    guard();
    if (!actor.onGround || !dryFootCell(bot,actor.position).equals(expected)
        || !dryMiningFooting(bot,actor.position) || !(surfaceSkyLight(bot,expected) >= 12)) break;
    ground = await foodBridgeGround(ctx,guard);
  }
  return {ground, route:null};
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
    const from = dryFootCell(bot,actor.position);
    const status = await walkDryCell(ctx,p,'overworld',false,null,() => { guard(); return surfaceStep(bot,from,p); });
    guard();
    return status === 'reached' && at(p);
  };
  guard();
  if (await followDryGroundCells(ctx,ground.parents,route.start,guard,null,
      (from,to) => { guard(); return surfaceStep(bot,from,to); })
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
