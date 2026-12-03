import {dryFootCell, dryMiningFooting, netherRouteExclusion, walkNetherCell} from './dry_footing.js';
import {waterLike} from './water_escape.js';

const CUTTABLE = new Set(['netherrack', 'basalt', 'smooth_basalt', 'blackstone', 'soul_sand', 'soul_soil', 'nether_bricks']);
const AIR = new Set(['air', 'cave_air']);
const DANGER = /^(lava|fire|soul_fire|magma_block|campfire|soul_campfire|nether_portal)$/;
const FALLING = /^(sand|red_sand|gravel|.*anvil|.*concrete_powder)$/;
const HEADINGS = [[1, 0], [-1, 0], [0, 1], [0, -1]];
const MAX_PASSAGE_PATH = 18;

function safeBlock(block) {
  return block && !waterLike(block) && !DANGER.test(block.name) && !FALLING.test(block.name);
}

function safeOpening(bot, p) {
  return [p, p.offset(0, 1, 0), p.offset(0, -1, 0), ...HEADINGS.map(([x, z]) => p.offset(x, 0, z))]
    .every(cell => safeBlock(bot.blockAt(cell, false)));
}

function clearance(from, to) {
  const cells = [to.offset(0, 1, 0), to];
  if (from.y > to.y) cells.unshift(to.offset(0, 2, 0));
  if (from.y < to.y) cells.unshift(from.offset(0, 2, 0));
  return cells;
}

async function findEntryPath(ctx, start, target) {
  const bot = ctx.bot;
  const queue = [{p: start, path: [], cut: new Set(), supports: new Set([start.offset(0, -1, 0).toString()]), cost: 0}];
  const best = new Map([[start.toString(), 0]]);
  for (let attempts = 0; queue.length && attempts < 360; attempts++) {
    if (attempts % 24 === 0) {
      await new Promise(resolve => setImmediate(resolve));
      if (ctx.interrupted) return [];
    }
    queue.sort((a, b) => a.cost + a.p.distanceTo(target) - b.cost - b.p.distanceTo(target));
    const {p, path, cut, supports, cost} = queue.shift();
    if (p.equals(target)) return path;
    // 保留四格实际执行分段，允许入口路线先绕离一两格再沿护墙回来。
    if (path.length >= MAX_PASSAGE_PATH || cost > best.get(p.toString())) continue;
    for (const [dx, dz] of HEADINGS) {
      for (const dy of [0, -1, 1]) {
        const next = p.offset(dx, dy, dz), key = next.toString();
        const floor = next.offset(0, -1, 0), support = bot.blockAt(floor, false);
        if (next.distanceTo(start) > 12 || cut.has(floor.toString()) || !safeBlock(support) || support.boundingBox !== 'block'
            || netherRouteExclusion(bot, {position: next})) continue;
        const cells = clearance(p, next);
        if (!cells.every(cell => {
          if (!safeOpening(bot, cell)) return false;
          const name = bot.blockAt(cell, false).name;
          return AIR.has(name) || cut.has(cell.toString()) || (CUTTABLE.has(name) && !supports.has(cell.toString()));
        })) continue;
        const excavate = cells.filter(cell => !cut.has(cell.toString()) && !AIR.has(bot.blockAt(cell, false).name));
        const nextCost = cost + 1 + excavate.length * 2;
        if (nextCost >= (best.get(key) ?? Infinity)) continue;
        best.set(key, nextCost);
        queue.push({p: next, path: [...path, next], cost: nextCost,
          cut: new Set([...cut, ...excavate.map(String)]), supports: new Set([...supports, floor.toString()])});
      }
    }
  }
  return [];
}

export function approachFortressFloor(ctx, target) {
  return approachFortressPassage(ctx, target, () => true, true);
}

export async function approachFortressPassage(ctx, target, safeToWork, brickFloor = false) {
  const bot = ctx.bot;
  if (ctx.interrupted || !['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)
      || ![target?.x, target?.y, target?.z].every(Number.isFinite) || !bot.entity?.onGround) return false;
  const start = dryFootCell(bot, bot.entity.position);
  const goal = start.offset(Math.floor(target.x) - start.x, Math.floor(target.y) - start.y, Math.floor(target.z) - start.z);
  if (start.equals(goal) || start.distanceTo(goal) > 10 || !dryMiningFooting(bot, start)
      || !AIR.has(bot.blockAt(goal, false)?.name) || !AIR.has(bot.blockAt(goal.offset(0, 1, 0), false)?.name)
      || !dryMiningFooting(bot,goal) || (brickFloor && bot.blockAt(goal.offset(0,-1,0), false)?.name !== 'nether_bricks')
      || !safeToWork()) return false;
  const initialHealth = bot.health;
  const path = await findEntryPath(ctx, start, goal);
  let current = start;
  for (const next of path.slice(0, 4)) {
    const excavation = clearance(current, next);
    const active = () => {
      const support = bot.blockAt(next.offset(0, -1, 0), false);
      return !ctx.interrupted && safeToWork({next, excavation}) && bot.health >= initialHealth && bot.health > 0
        && ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)
        && bot.entity.onGround && dryFootCell(bot, bot.entity.position).equals(current)
        && safeBlock(support) && support.boundingBox === 'block'
        && dryMiningFooting(bot, current) && !netherRouteExclusion(bot, {position: next});
    };
    if (!active()) break;
    let opened = true;
    for (const cell of excavation) {
      const block = bot.blockAt(cell, false);
      if (AIR.has(block?.name)) continue;
      if (!CUTTABLE.has(block?.name) || !safeOpening(bot, cell) || !bot.canDigBlock(block)) { opened = false; break; }
      try {
        await ctx.equipToolFor(block);
        const observed = bot.blockAt(cell, false);
        const digTime = observed && bot.digTime(observed);
        if (!active() || observed?.name !== block.name || !safeOpening(bot, cell)
            || !bot.canDigBlock(observed) || !Number.isFinite(digTime) || digTime > 4000) {
          opened = false;
          break;
        }
        await bot.dig(observed, true, 'raycast');
        await ctx.sleep(100);
      } catch (error) {
        ctx.log?.('要塞入口开挖停止', error.message);
        opened = false;
        break;
      }
      if (!AIR.has(bot.blockAt(cell, false)?.name)) { opened = false; break; }
    }
    if (!opened || !active() || !dryMiningFooting(bot, next) || await walkNetherCell(ctx, next) !== 'reached') break;
    if (!bot.entity.onGround || !dryFootCell(bot, bot.entity.position).equals(next)) break;
    current = next;
  }
  return !current.equals(start);
}
