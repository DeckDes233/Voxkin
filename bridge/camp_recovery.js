import {Vec3} from 'vec3';
import {dryMiningFooting} from './dry_footing.js';
import {navigationHazard} from './navigation_risk.js';
import {placeAboveVisibleSupport, playerOverlapsBlock} from './placement.js';
import {touchesWater, waterRecoveryCanRelease} from './water_escape.js';

const SIDES = [[1,0], [-1,0], [0,1], [0,-1]];
const STOCK = /^(dirt|cobblestone|cobbled_deepslate|stone|(?:oak|spruce|birch|jungle|acacia|dark_oak|mangrove|cherry)_(?:log|planks))$/;
const ROOFS = /^(dirt|coarse_dirt|grass_block|andesite|granite|diorite|stone|tuff|deepslate|sandstone|cobblestone|cobbled_deepslate|(?:oak|birch|spruce|acacia|jungle|dark_oak|mangrove|cherry)_(?:planks|log))$/;
const block = (bot, p) => bot.blockAt(p, false);
const air = b => b?.name === 'air' || b?.name === 'cave_air';
const solid = b => b?.boundingBox === 'block' && !navigationHazard(b) &&
  b.shapes?.some(([x,y,z,a,h,c]) => x === 0 && y === 0 && z === 0 && a === 1 && h === 1 && c === 1);
const flowing = b => b?.name === 'water' && Number(b.getProperties?.().level) > 0;

function campOrigin(ctx) {
  const camp = ctx.getRememberedShelter?.(), p = camp?.position;
  const bot = ctx.bot, at = bot.entity?.position;
  if (camp?.size !== 3 || !at || ![p?.x, p?.y, p?.z].every(Number.isInteger) ||
      !['overworld', 'minecraft:overworld'].includes(bot.game?.dimension) ||
      (camp.dimension && camp.dimension !== bot.game.dimension) ||
      Math.floor(at.x) !== p.x || Math.floor(at.z) !== p.z) return null;
  return new Vec3(p.x, p.y + 1, p.z);
}

function guard(ctx, actor, origin) {
  if (ctx.interrupted || ctx.actionToken?.cancelled || ctx.sameWorldSession?.() !== true ||
      actor !== ctx.bot.entity || !(ctx.bot.health > 0) || !campOrigin(ctx)?.equals(origin)) {
    throw new Error('庇护所会话、脚位或控制权变化，停止施工');
  }
}

function supplies(bot, count) {
  const items = bot.inventory.items();
  return items.filter(i => i.count >= count && STOCK.test(i.name))
    .sort((a, b) => Number(b.name === 'dirt') - Number(a.name === 'dirt') || b.count - a.count)[0];
}

// 只接管房间中与单列破口相通的流动水。水源、水下植物和未知方块不能推断为破口。
function floodPlan(bot, origin) {
  if (!origin || !bot.entity.position.floored().equals(origin) || !touchesWater(bot)) return null;
  const leaks = [];
  for (let x = -1; x <= 1; x++) for (let z = -1; z <= 1; z++) {
    for (let y = -1; y <= 2; y++) {
      const p = origin.offset(x,y,z), b = block(bot, p);
      if (!x && !z && (y === 0 || y === 1)) {
        if (!flowing(b) && !air(b)) return null;
      } else if (Math.abs(x) + Math.abs(z) === 1 && (y === 1 || y === 2) && flowing(b)) {
        leaks.push(p);
      } else if (!solid(b)) return null;
    }
  }
  const low = leaks.find(p => p.y === origin.y + 1);
  if (!low || leaks.some(p => p.x !== low.x || p.z !== low.z)) return null;
  return leaks.reverse();
}

export function floodedCamp(ctx) {
  return Boolean(floodPlan(ctx.bot, campOrigin(ctx)));
}

function reachableFace(bot, target, upper) {
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  const supports = upper ? SIDES.map(([x,z]) => [x,0,z]) : [[0,-1,0]];
  for (const [x,y,z] of supports) {
    const p = target.offset(x,y,z), support = block(bot,p);
    if (!solid(support) || bot.pathfinder?.movements?.interactableBlocks?.has(support.name)) continue;
    const face = new Vec3(-x,-y,-z);
    // 从两格高的小屋里只能看见上层方块侧面的下沿，面心会被屋顶挡住。
    const delta = new Vec3(0.5 - x/2, upper ? 0.1 : 1, 0.5 - z/2);
    const point = p.plus(delta), ray = point.minus(eye), length = ray.norm();
    if (!(length > 0 && length < 4) || ray.dot(face) >= 0) continue;
    const hit = bot.world.raycast(eye, ray.scaled(1 / length), length + 0.01);
    if (hit?.position?.equals(p) && hit.intersect?.distanceTo(point) < 0.02) {
      return {support, face, delta, point};
    }
  }
  return null;
}

// Java 的浅水只占方块的一部分。缺氧气元数据时只累计能确认眼睛露出水面的服务器刻。
function clearEyes(bot) {
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  const b = block(bot,eye);
  if (air(b)) return true;
  const level = Number(b?.getProperties?.().level);
  if (!flowing(b) || level > 7 || !solid(block(bot,eye.offset(0,1,0)))) return false;
  return eye.y - Math.floor(eye.y) > (8 - level) / 9 + 0.02;
}

async function takeBreath(ctx, check) {
  const bot = ctx.bot, actor = bot.entity;
  if (bot.oxygenLevel >= 12) return true;
  let first = null;
  bot.setControlState('jump', true);
  try {
    for (let i = 0; i < 145; i++) {
      check();
      if (bot.oxygenLevel >= 12) return true;
      if (bot.oxygenLevel == null && Number.isFinite(bot.time?.age) && clearEyes(bot)) {
        first ??= bot.time.age;
        if (bot.time.age - first >= 100) return true;
      } else {
        first = null;
        if (bot.oxygenLevel != null && (bot.oxygenLevel <= 3 || i >= 40)) return false;
      }
      await ctx.sleep(50);
    }
  } finally {
    if (bot.entity === actor) bot.setControlState('jump', false);
  }
  return false;
}

export async function repairFloodedCamp(ctx) {
  const bot = ctx.bot, actor = bot.entity, origin = campOrigin(ctx);
  const plan = floodPlan(bot, origin);
  if (!plan) return false;
  const material = supplies(bot, plan.length);
  if (!material) return false;
  const check = () => {
    guard(ctx, actor, origin);
    if (!actor.position.floored().equals(origin) || actor.isInLava || (actor.metadata?.[0] & 1)) {
      throw new Error('封水位置或环境变化');
    }
  };
  check();
  if (!await takeBreath(ctx, check)) return false;
  check();
  // 缺少氧气包时，装备和瞄准也占用物理刻。保持眼位露出水面，不能在两次放置之间下沉。
  const afloat = bot.oxygenLevel == null;
  if (afloat) bot.setControlState('jump', true);
  try {
    await bot.equip(material, 'hand');
    for (const [i, target] of plan.entries()) {
      const upper = target.y === origin.y + 2;
      const read = () => {
        check();
        const b = block(bot, target);
        if (bot.heldItem?.name !== material.name || !(bot.oxygenLevel == null ? clearEyes(bot) : bot.oxygenLevel >= 10) ||
            playerOverlapsBlock(actor, target) || !(flowing(b) || (!upper && i > 0 && air(b)))) return null;
        return reachableFace(bot, target, upper);
      };
      const attempt = read();
      if (!attempt) return false;
      await bot.lookAt(attempt.point, true);
      const fresh = read();
      if (!fresh || !fresh.point.equals(attempt.point) || fresh.support.name !== attempt.support.name) return false;
      await bot._placeBlockWithOptions(fresh.support, fresh.face, {
        delta: fresh.delta, forceLook: 'ignore', swingArm: 'right',
      });
      check();
      if (block(bot,target)?.name !== material.name) return false;
    }
  } finally {
    if (afloat && bot.entity === actor) bot.setControlState('jump', false);
  }
  let drySince = null;
  for (let i = 0; i < (bot.oxygenLevel == null ? 180 : 100); i++) {
    check();
    if (plan.some(p => block(bot,p)?.name !== material.name)) return false;
    if (!touchesWater(bot) && clearEyes(bot)) {
      if (Number.isFinite(bot.time?.age)) drySince ??= bot.time.age;
      const ticks = drySince == null ? 0 : bot.time.age - drySince;
      if (waterRecoveryCanRelease(bot, ticks >= 100)) {
        ctx.campDryTicks = ticks;
        return true;
      }
    } else drySince = null;
    await ctx.sleep(50);
  }
  return false;
}

function clearAbove(bot, origin) {
  const top = origin.offset(0,3,0);
  if (![0,1,2].every(h => air(block(bot, top.offset(0,h,0))))) return false;
  const drySides = SIDES.filter(([x,z]) => dryMiningFooting(bot, top.offset(x,0,z)));
  return drySides.length >= 2 && SIDES.every(([x,z]) => [0,1,2].every(h =>
    !navigationHazard(block(bot, top.offset(x,h,z)))));
}

export function hasCampReturn(bot, position) {
  const origin = new Vec3(position.x, position.y - 3, position.z);
  return clearAbove(bot, origin) && SIDES.every(([x,z]) =>
    [0,1,2].every(h => solid(block(bot, origin.offset(x,h,z)))));
}

export async function leaveBuriedCamp(ctx, openOnly = false) {
  const bot = ctx.bot, actor = bot.entity, origin = campOrigin(ctx);
  if (!origin || actor.position.y < origin.y || actor.position.y >= origin.y + 3) return null;
  // 地面棚有通往室外的平路。地下营地不能把实心地层当作一面薄墙。
  const buried = SIDES.filter(([x,z]) => !air(block(bot, origin.offset(x*2,0,z*2)))).length >= 3;
  if (!buried) return null;
  const top = origin.offset(0,3,0), roof = origin.offset(0,2,0);
  const base = actor.position.floored();
  const material = supplies(bot, top.y - base.y);
  const check = () => {
    guard(ctx, actor, origin);
    const hostiles = ctx.nearbyHostiles?.(12);
    if (!Array.isArray(hostiles) || hostiles.length || bot.time?.isDay !== true ||
        !(bot.health > 10) || (actor.metadata?.[0] & 1) || actor.isInLava || touchesWater(bot) ||
        (bot.oxygenLevel != null && bot.oxygenLevel < 19) || !hasCampReturn(bot,top)) {
      throw new Error('原竖井口不安全，保留庇护所');
    }
  };
  const standing = p => actor.onGround === true && Math.abs(actor.position.y - p.y) < 0.01 &&
    dryMiningFooting(bot,actor.position) && solid(block(bot,p.offset(0,-1,0)));
  check();
  if (!material || !standing(base)) throw new Error('竖井回升缺少垫脚材料或稳定支撑');
  const lid = block(bot,roof);
  if (!air(lid)) {
    if (openOnly) throw new Error('原开口已经改变，停止竖井回升');
    if (!solid(lid) || !ROOFS.test(lid.name)) throw new Error('屋顶材质不适合安全开挖');
    // 工具切换之后再做一次现场检查，不在非预期位置挖掘。
    await ctx.equipToolFor?.(lid);
    check();
    if (!standing(base) || block(bot,roof)?.name !== lid.name) throw new Error('开顶条件已经改变');
    await ctx.breakBlock({x:roof.x, y:roof.y, z:roof.z});
    check();
    if (!air(block(bot,roof))) throw new Error('屋顶仍未打开');
  }
  await bot.equip(material, 'hand');
  for (let y = base.y; y < top.y; y++) {
    const target = new Vec3(origin.x,y,origin.z);
    check();
    if (!standing(target) || bot.heldItem?.name !== material.name ||
        ![0,1,2,3].every(h => air(block(bot,target.offset(0,h,0))))) {
      throw new Error('没有确认上升空间或落脚点');
    }
    // 拆顶后视线还朝上。站稳时先转向脚下支撑面，避免空中转身耗尽能放置的几刻。
    const support = block(bot, target.offset(0,-1,0));
    const aim = await bot.lookAt(target.offset(0.5, 0, 0.5), true);
    check();
    if (aim === false || !standing(target) || bot.heldItem?.name !== material.name ||
        block(bot,target.offset(0,-1,0))?.name !== support.name ||
        ![0,1,2,3].every(h => air(block(bot,target.offset(0,h,0))))) {
      throw new Error('竖井起跳前未确认支撑面、视线或净空');
    }
    bot.setControlState('jump', true);
    try {
      for (let i = 0; i < 12 && actor.position.y < y + 1.05; i++) {
        await ctx.sleep(50);
        check();
      }
    } finally {
      if (bot.entity === actor) bot.setControlState('jump', false);
    }
    check();
    if (actor.onGround || actor.position.y < y + 1.05) throw new Error('未跳到可放置竖井垫脚方块的高度');
    if (!await placeAboveVisibleSupport(bot, target, check)) throw new Error('竖井垫脚支撑面不可见或放置时机已过');
    if (block(bot,target)?.name !== material.name) throw new Error('未收到竖井垫脚方块落地确认');
    const next = target.offset(0,1,0);
    for (let i = 0; i < 14 && !standing(next); i++) {
      await ctx.sleep(50);
      check();
    }
    if (!standing(next)) throw new Error('没有确认在新一层落稳');
  }
  check();
  return standing(top) && actor.position.floored().equals(top);
}

// S5 地面营地只拆已知棚墙。每次下锹都要确认墙外是已观察的干路，背后没有水或落沙。
export function clearCampDoor(ctx, exit) {
  const bot = ctx.bot, origin = campOrigin(ctx);
  if (!origin || ctx.sameWorldSession?.() !== true || ctx.interrupted || bot.entity.onGround !== true ||
      !bot.entity.position.floored().equals(origin) || !dryMiningFooting(bot,origin) ||
      ctx.nearbyHostiles?.(12)?.length !== 0) return false;
  const wall = new Vec3(exit.wallX, origin.y, exit.wallZ);
  const outside = new Vec3(exit.outsideX, origin.y, exit.outsideZ);
  if (origin.distanceTo(wall) !== 1 || origin.distanceTo(outside) !== 2 ||
      !dryMiningFooting(bot, outside) || !solid(block(bot,wall.offset(0,-1,0)))) return false;
  for (const p of [wall, outside]) {
    for (const h of [0,1]) {
      const cell = p.offset(0,h,0), b = block(bot, cell);
      if (!air(b) && !(p === wall && solid(b) && ROOFS.test(b.name))) return false;
      if (SIDES.some(([x,z]) => navigationHazard(block(bot,cell.offset(x,0,z))))) return false;
    }
    const above = block(bot,p.offset(0,2,0));
    if (navigationHazard(above) || /^(sand|red_sand|gravel|.*concrete_powder|.*anvil)$/.test(above.name)) return false;
  }
  return true;
}

// 顶料与回升垫脚分别预留。不能预支挖掘掉落，也不能拿无法安全拆掉的方块封顶。
export function returnableRoof(bot) {
  const items = bot.inventory.items();
  return items.find(roof => ROOFS.test(roof.name) && roof.count > 0 && items.some(item =>
    STOCK.test(item.name) && item.count - Number(item.name === roof.name) >= 3));
}

export function bindFloodedCamp(bot, message, sessionId, worldId) {
  const ref = message?.camp_recovery, camp = message?.shelter, feet = bot?.entity?.position;
  if (!ref || ref.goal_id !== 'stage:s5' || !sessionId || !worldId || ref.session_id !== sessionId ||
      ref.world_id !== worldId || camp?.size !== 3 || !(bot.health > 0) || !feet ||
      !['overworld', 'minecraft:overworld'].includes(bot.game?.dimension) ||
      ![camp.position?.x,camp.position?.y,camp.position?.z].every(Number.isInteger) ||
      !feet.floored().equals(new Vec3(camp.position.x,camp.position.y+1,camp.position.z))) return null;
  return {actor:bot.entity,sessionId,worldId,center:{...camp.position}};
}

export function matchesFloodedCamp(binding, ctx) {
  const p = ctx.getRememberedShelter?.()?.position;
  return !!binding && binding.actor === ctx.bot.entity && binding.sessionId === ctx.sessionId &&
    binding.worldId === ctx.worldId && ['x','y','z'].every(axis => p?.[axis] === binding.center[axis]);
}
