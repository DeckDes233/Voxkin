import {dryMiningFooting, reachableDryGround, walkDryCell, withDryGroundMovement} from './dry_footing.js';
import {waterLike} from './water_escape.js';

const ROCK = new Set(['stone', 'cobblestone', 'cobbled_deepslate', 'deepslate', 'tuff', 'granite', 'andesite', 'diorite', 'dirt', 'grass_block']);
const AIR = new Set(['air', 'cave_air']);
const AROUND = [[1,0],[-1,0],[0,1],[0,-1]];
const HAZARD = new Set(['lava', 'fire', 'soul_fire', 'magma_block', 'powder_snow', 'campfire', 'soul_campfire']);

function ordinaryOpening(bot, p) {
  const here = bot.blockAt(p, false);
  if (!here || !ROCK.has(here.name) && !AIR.has(here.name)) return false;
  const roof = bot.blockAt(p.offset(0, 1, 0), false);
  if (!roof || /(?:sand|gravel|anvil|concrete_powder)$/.test(roof.name)) return false;
  return [roof, ...AROUND.map(([x,z]) => bot.blockAt(p.offset(x,0,z), false))].every(b =>
    b && !waterLike(b) && !HAZARD.has(b.name));
}

// 只在补水时亲眼看过的出口列旁设计四格盘旋台阶。先验整段，再逐块复核；
// 末端必须通向原有双格高的干燥矿道，不能以继续开新矿洞收尾。
export function planOldPillarStairs(bot, start, exit) {
  if (![exit.x, exit.z, exit.low, exit.high].every(Number.isInteger) ||
      Math.abs(start.x - exit.x) > 1 || Math.abs(start.z - exit.z) > 1 ||
      start.y > exit.high + 1 || start.y - exit.low < 2 || start.y - exit.low > 12 ||
      !dryMiningFooting(bot, start)) return null;
  const col = start.offset(exit.x - start.x, 0, exit.z - start.z);
  let stacked = false;
  for (let y = exit.low; y < start.y - 1; y++) {
    if ([y,y+1].every(h => bot.blockAt(col.offset(0,h-col.y,0),false)?.name === 'cobblestone')) { stacked = true; break; }
  }
  if (!stacked) return null;
  let best = null;
  for (const sx of [-1,1]) for (const sz of [-1,1]) {
    const ring = [col, col.offset(sx,0,0), col.offset(sx,0,sz), col.offset(0,0,sz)];
    const from = ring.findIndex(p => p.equals(start));
    if (from < 0) continue;
    for (const turn of [-1,1]) {
      const steps = [], cleared = new Set();
      for (let n = 1; n <= start.y - exit.low + 1; n++) {
        const stand = ring[(from + 4*n + turn*n) % 4].offset(0,-n,0);
        const below = stand.offset(0,-1,0);
        // 下楼时碰撞箱的头仍在上一级高度，前方比最终站姿多需一格净空。
        const passage = [stand.offset(0,2,0), stand.offset(0,1,0), stand];
        if (!ROCK.has(bot.blockAt(below,false)?.name) || cleared.has(below.toString()) ||
            !passage.every(p => ordinaryOpening(bot,p))) break;
        const clear = passage.filter(p => ROCK.has(bot.blockAt(p,false)?.name) && !cleared.has(p.toString()));
        clear.forEach(p => cleared.add(p.toString()));
        steps.push({stand, clear});
        const oldPassage = stand.y <= exit.low + 1 && [stand,...AROUND.map(([x,z])=>stand.offset(x,0,z))]
          .some(p => dryMiningFooting(bot,p) && !cleared.has(p.offset(0,-1,0).toString()));
        if (oldPassage && (!best || cleared.size < best.cost)) best = {start,steps:steps.slice(),cost:cleared.size};
        if (oldPassage) break;
      }
    }
  }
  return best;
}

async function openOldPillar(ctx, exits) {
  const bot = ctx.bot;
  const local = exits.filter(e => Number.isInteger(e?.x) && Number.isInteger(e?.z) &&
    Math.hypot(bot.entity.position.x-e.x, bot.entity.position.z-e.z) <= 18 && bot.entity.position.y >= e.low + 2);
  if (!local.length) return false;
  const {here, points} = await reachableDryGround(ctx, 500, 20);
  let best = null;
  for (const exit of local) for (const start of [here,...points]) {
    const plan = planOldPillarStairs(bot, start, exit);
    if (!plan) continue;
    const score = plan.cost + start.distanceTo(here);
    if (!best || score < best.score) best = {...plan,score};
  }
  if (!best) return false;
  if (!here.equals(best.start) && await ctx.walkOnce(best.start.x,best.start.y,best.start.z,0,20000) !== 'reached') return false;
  if (!bot.entity.position.floored().equals(best.start)) return false;
  for (const {clear,stand} of best.steps) {
    if (!dryMiningFooting(bot, bot.entity.position) || !ROCK.has(bot.blockAt(stand.offset(0,-1,0),false)?.name)) return false;
    for (const p of clear) {
      ensureSafe(ctx);
      const block = bot.blockAt(p,false);
      if (!block || !ordinaryOpening(bot,p)) return false;
      if (AIR.has(block.name)) continue;
      await ctx.equipToolFor(block);
      ensureSafe(ctx);
      const eye = bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0);
      const ray = p.offset(.5,.5,.5).minus(eye), reach = ray.norm();
      if (!bot.canDigBlock(block) || !bot.world?.raycast(eye,ray.scaled(1/reach),reach+.05)?.position.equals(p)) return false;
      await bot.dig(block,true,'raycast');
      if (!AIR.has(bot.blockAt(p,false)?.name)) return false;
    }
    ensureSafe(ctx);
    if (!dryMiningFooting(bot,stand) || await walkDryCell(ctx,stand,'overworld') !== 'reached') return false;
    // 盘旋台阶每步都转直角，在已经落地的格内消除上一步的横向惯性。
    for (let tick=0; tick<4; tick++) { ensureSafe(ctx); await ctx.sleep(50); }
  }
  return true;
}

function ensureSafe(ctx) {
  const bot = ctx.bot;
  if (ctx.interrupted || String(bot.game?.dimension).replace(/^minecraft:/, '') !== 'overworld' ||
      bot.health <= 8 || !dryMiningFooting(bot, bot.entity.position) || ctx.nearbyHostiles(8).length) {
    throw new Error('当前站位或敌情不允许返回黑曜石工作面');
  }
}

export async function returnToObsidianFooting(ctx, target, oldExits = []) {
  const bot = ctx.bot;
  ensureSafe(ctx);
  const movements = bot.pathfinder.movements, original = movements.scafoldingBlocks;
  movements.scafoldingBlocks = [];
  try {
    return await withDryGroundMovement(bot, async () => {
      // Pathfinder 的 getLandingBlock 用起点脚高减去落地支撑块高度。
      // 下一级台阶差 2；设置成 1 会让直线下楼的所有合法边消失。
      movements.maxDropDown = 2;
      for (let attempt = 0; attempt <= oldExits.length; attempt++) {
        const outcome = await ctx.walkOnce(target.x,target.y,target.z,1,70000);
        ensureSafe(ctx);
        if (outcome === 'reached' && bot.entity.position.distanceTo(target) <= 2.5) {
          return `已沿干地回到原黑曜石路线的落脚点 ${target}`;
        }
        if (outcome !== 'unreachable') throw new Error('返回黑曜石工作面的步行被打断');
        if (attempt === oldExits.length || !await openOldPillar(ctx,oldExits)) {
          ensureSafe(ctx);
          break;
        }
      }
      const error = new Error('当前干地无法步行到已记录的黑曜石返程落脚点');
      error.data = {reason: 'obsidian_return_unreachable'};
      throw error;
    }, true);
  } finally {
    movements.scafoldingBlocks = original;
  }
}
