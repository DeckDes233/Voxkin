import { besideDrop, dryMiningFooting, netherRouteExclusion, reachableNetherGround, walkNetherCell } from './dry_footing.js';
import { blazeBehindCover, confirmedBlazeDeath } from './combat_encounter.js';

const deferred = new WeakMap();

export function deferBlazeMelee(bot, entity) {
  deferred.set(entity, {bot, feet: bot.entity.position.clone(), mob: entity.position.clone(), until: Date.now() + 30000});
}

export function blazeMeleeDeferred(bot, entity) {
  const previous = deferred.get(entity);
  return Boolean(previous && previous.bot === bot && previous.until > Date.now() &&
    previous.feet.distanceTo(bot.entity.position) < 5 && previous.mob.distanceTo(entity.position) < 2 &&
    bot.entity.position.distanceTo(entity.position) > 3);
}

const masonry = ['cobblestone', 'cobbled_deepslate', 'blackstone', 'netherrack'];
const air = block => ['air', 'cave_air', 'void_air'].includes(block?.name);
const wall = block => block?.shapes?.some(s => s.length === 6 && s.every((v,i) => v === (i < 3 ? 0 : 1))) &&
  !['magma_block', 'tnt', 'sand', 'gravel', 'soul_sand'].includes(block.name);

export function insideBlazeShieldAngle(feet, facing, threat) {
  const dx = facing.x - feet.x, dz = facing.z - feet.z;
  const tx = threat.x - feet.x, tz = threat.z - feet.z;
  return dx * tx + dz * tz >= 0.5 * Math.hypot(dx, dz) * Math.hypot(tx, tz);
}

// 遇到夹击时借最近的墙角挡住一侧。最多走两格，全程持盾，重新检查正在蓄火的射手。
export async function turnBlazeCorner(ctx, target, aim, canStrike) {
  const bot = ctx.bot, start = bot.entity.position, health = bot.health;
  if (health < 16 || !bot.entity.onGround || !dryMiningFooting(bot, start) || besideDrop(bot, start)
      || !bot.usingHeldItem || !bot.world?.raycast || typeof bot.setControlState !== 'function') return false;
  const live = () => Object.values(bot.entities || {}).filter(e => e.name === 'blaze' && e.isValid !== false
    && !confirmedBlazeDeath(e) && e.position?.distanceTo(bot.entity.position) < 48);
  const endangered = (shooters, feet) => shooters.filter(e => !blazeBehindCover(bot, e, feet));
  const flag = bot.registry?.entitiesByName?.blaze?.metadataKeys?.indexOf('flags');
  const canGuard = feet => {
    if (ctx.interrupted || bot.health < health || target.isValid === false || confirmedBlazeDeath(target)) return null;
    const projectile = aim();
    const dangerous = endangered(live(), feet).filter(e => feet.distanceTo(e.position) < 2.5
      || (flag >= 0 && (Number(e.metadata?.[flag]) & 1) !== 0));
    const directions = projectile ? [projectile] : [target.position.offset(0, 1.1, 0),
      ...dangerous.filter(e => e !== target).map(e => e.position.offset(0, 1.1, 0))];
    return directions.find(point => dangerous.every(e => insideBlazeShieldAngle(feet, point, e.position))) || null;
  };
  if (!canGuard(start)) return false;
  const shooters = live();
  const original = endangered(shooters, start);
  const {here, points, parents} = await reachableNetherGround(ctx, 48, 2);
  for (const p of points) {
    const parent = parents.get(p.toString());
    if (!parent || (!parent.equals(here) && !parents.get(parent.toString())?.equals(here))) continue;
    const path = parent.equals(here) ? [p] : [parent, p];
    if (path.some(q => besideDrop(bot, q))) continue;
    const feet = p.offset(0.5, 0, 0.5);
    const visible = endangered(shooters, feet);
    if (!visible.includes(target) || visible.length >= original.length || !canStrike(feet, target)
        || visible.some(e => !insideBlazeShieldAngle(feet, target.position, e.position))) continue;
    if (path.some(q => {
      const next = q.offset(0.5, 0, 0.5);
      return endangered(shooters, next).length > original.length || !canGuard(next);
    })) continue;
    for (const step of path) {
      const next = step.offset(0.5, 0, 0.5);
      if (!canGuard(next) || await walkNetherCell(ctx, step, false, pos => canGuard(next) && canGuard(pos)) !== 'reached') {
        return false;
      }
    }
    const reached = bot.entity.position;
    const current = endangered(live(), reached);
    if (current.includes(target) && current.length < original.length
        && current.every(e => insideBlazeShieldAngle(reached, target.position, e.position))) {
      ctx.log?.('持盾走过墙角，侧后方火线已遮挡', {steps: path.length, before: original.length, after: current.length});
      return true;
    }
    return false;
  }
  return false;
}

// 一侧门柱遮住本人，隔壁留两格高的门口；门后与侧向退路必须在同层干地上。
export function blazeDoorway(bot, target) {
  const here = bot.entity.position.floored();
  if (!bot.world?.raycast || !dryMiningFooting(bot, here) || Math.abs(target.position.y - here.y) > 5 ||
      target.position.distanceTo(bot.entity.position) > 12) return null;
  const options = [];
  for (const [dx,dz] of [[1,0],[-1,0],[0,1],[0,-1]]) {
    const direction = target.position.minus(bot.entity.position);
    if (direction.x * dx + direction.z * dz < 0.65 * Math.hypot(direction.x, direction.z)) continue;
    for (const side of [-1,1]) {
      const px = dz * side, pz = -dx * side;
      const pillar = here.offset(dx, 0, dz), peek = here.offset(px, 0, pz);
      const opening = pillar.offset(px, 0, pz), other = opening.offset(px, 0, pz);
      if (![here.offset(-dx, 0, -dz), peek, opening].every(p => dryMiningFooting(bot, p) && !netherRouteExclusion(bot,{position:p}))) continue;
      const frame = [pillar, pillar.offset(0,1,0), pillar.offset(0,2,0), other, other.offset(0,1,0),
        other.offset(0,2,0), opening.offset(0,2,0)];
      const missing = frame.filter(p => !wall(bot.blockAt(p, false)));
      if (missing.some(p => !air(bot.blockAt(p, false)) || p.distanceTo(bot.entity.position) > 4) ||
          [pillar,other].some(p => !wall(bot.blockAt(p.offset(0,-1,0), false)))) continue;
      options.push({here, peek, opening, missing});
    }
  }
  return options.sort((a,b) => a.missing.length - b.missing.length)[0] || null;
}

// 门楣从对面门柱朝自己的一面搭出；不向被侧柱挡住的背面发放置包。
export function visibleSupport(bot, target) {
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  for (const [x,y,z] of [[0,-1,0],[1,0,0],[-1,0,0],[0,0,1],[0,0,-1],[0,1,0]]) {
    const at = target.offset(x,y,z), reference = bot.blockAt(at, false);
    if (!wall(reference)) continue;
    const face = target.minus(at), center = at.offset(0.5,0.5,0.5).plus(face.scaled(0.5));
    if (eye.minus(center).dot(face) <= 0) continue;
    const ray = center.minus(eye), length = ray.norm();
    if (length > 0 && length <= 4.5 && bot.world.raycast(eye, ray.scaled(1/length), length + 0.03)?.position?.equals(at)) {
      return {reference, face};
    }
  }
  return null;
}

// 眼睛和躯干的四条射线均被挡住后，才把新墙认作完整掩体。
export function behindBlazeScreen(bot, e, feet) {
  if (!blazeBehindCover(bot,e,feet)) return false;
  const torso = feet.offset(0,.8,0);
  return [.55,1.5].every(h => {
    const ray = e.position.offset(0,h,0).minus(torso), length = ray.norm();
    return length > 0 && bot.world.raycast(torso,ray.scaled(1/length),length);
  });
}

export function blazeScreen(bot, feet, shooters, refused) {
  if (!bot.world?.raycast || !shooters.length) return null;
  const candidates = new Map();
  const origin = bot.entity.position, eye = origin.offset(0,bot.entity.eyeHeight ?? 1.62,0);
  const overlaps = (p, at, width, height) => p.x < at.x + width / 2 && p.x + 1 > at.x - width / 2 &&
    p.z < at.z + width / 2 && p.z + 1 > at.z - width / 2 && p.y < at.y + height && p.y + 1 > at.y;
  const stand = origin.floored(), exits = [];
  for (const [dx,dz] of [[1,0],[-1,0],[0,1],[0,-1]]) for (const dy of [0,1,-1]) {
    const next = stand.offset(dx,dy,dz);
    if (dryMiningFooting(bot,next) && !besideDrop(bot,next) && !netherRouteExclusion(bot,{position:next}) &&
        (dy === 0 || air(bot.blockAt((dy > 0 ? stand : next).offset(0,2,0),false)))) exits.push(next);
  }
  const usable = cell => !refused?.has(cell.toString()) && !overlaps(cell,feet,.6,1.8) && !overlaps(cell,origin,.6,1.8) &&
    (!exits.length || exits.some(p => p.x !== cell.x || p.z !== cell.z || cell.y < p.y || cell.y > p.y + 1)) &&
    Object.values(bot.entities || {}).every(e => e.isValid === false || !e.position || e.type === 'object' ||
      !overlaps(cell,e.position,e.width || .6,e.height || 1.8));
  for (const e of shooters) {
    const rays = [];
    for (const src of [feet.offset(0,.8,0),feet.offset(0,bot.entity.eyeHeight ?? 1.62,0)]) for (const h of [0.55, 1.5]) {
      const ray = e.position.offset(0, h, 0).minus(src), length = ray.norm();
      if (!length) return null;
      const cells = new Map();
      const hit = bot.world.raycast(src, ray.scaled(1 / length), length, (b, iter) => {
        if (iter.intersect(b.shapes, b.position)) return true;
        if (air(b) && b.position.offset(.5,.5,.5).distanceTo(eye) <= 4.5) {
          cells.set(b.position.toString(), b.position);
        }
        return false;
      });
      if (!hit) rays.push(cells);
    }
    if (!rays.length) continue;
    const crossed = new Map(rays.flatMap(points => [...points]));
    for (const [key, cell] of crossed) {
      if (!candidates.has(key)) candidates.set(key, {cell, hidden: [], count:0});
      const count = rays.filter(points => points.has(key)).length, c = candidates.get(key);
      if (count === rays.length) c.hidden.push(e);
      c.count += count;
    }
  }
  for (const {cell, hidden} of [...candidates.values()].sort((a,b) => b.hidden.length - a.hidden.length || b.count - a.count ||
      a.cell.distanceTo(origin) - b.cell.distanceTo(origin))) {
    if (!usable(cell)) continue;
    let support = visibleSupport(bot, cell);
    if (support) return {cell, hidden, support};
    // 有时先在低一层的实地上垫一块，才看得到所需挡火块的支撑面。
    const below = cell.offset(0,-1,0);
    if (eye.y <= cell.y || !air(bot.blockAt(below,false)) || !usable(below)) continue;
    support = visibleSupport(bot,below);
    if (support) return {cell:below, hidden:[], support};
  }
  return null;
}

// 面对三只以上射手时，只从能一步退入实墙后的干地探头。
export function shelteredBlazeApproach(bot, from, to, shooters) {
  const feet = to.offset(.5,0,.5);
  if (shooters.filter(e => !blazeBehindCover(bot, e, feet)).length < 3) return true;
  const escape = [from];
  for (const [dx,dz] of [[1,0],[-1,0],[0,1],[0,-1]]) escape.push(to.offset(dx,0,dz));
  return escape.some(p => !besideDrop(bot, p) && dryMiningFooting(bot, p) && !netherRouteExclusion(bot, {position:p}) &&
    (from.y === to.y || p !== from || air(bot.blockAt((from.y < to.y ? from : to).offset(0,2,0)))) &&
    shooters.every(e => behindBlazeScreen(bot, e, p.offset(.5,0,.5))));
}

// 即使同一格的中心还暴露，贴住墙的一侧也可能遮实。始终在当前支撑方块上持盾微移。
export async function tuckBehindBlazeScreen(ctx, shooters, aim) {
  const bot = ctx.bot, start = bot.entity.position, cell = start.floored();
  if (!bot.usingHeldItem || !bot.entity.onGround || !dryMiningFooting(bot,start) || besideDrop(bot,start) ||
      !bot.setControlState || !bot.world?.raycast) return false;
  const visible = p => shooters().filter(e => !behindBlazeScreen(bot,e,p));
  const initial = visible(start);
  if (!initial.length) return true;
  const targets = [];
  for (const x of [.32,.5,.68]) for (const z of [.32,.5,.68]) {
    const p = cell.offset(x,0,z);
    if (!visible(p).length && visible(start.plus(p).scaled(.5)).every(e => initial.includes(e))) targets.push(p);
  }
  const destination = targets.sort((a,b) => a.distanceTo(start) - b.distanceTo(start))[0];
  if (!destination) return false;
  const wasSneaking = bot.getControlState?.('sneak') === true;
  try {
    bot.setControlState('sneak', true);
    for (let tick = 0; tick < 32; tick++) {
      const p = bot.entity.position, seen = visible(p);
      if (ctx.interrupted || !bot.usingHeldItem || !bot.entity.onGround || !cell.equals(p.floored()) ||
          !dryMiningFooting(bot,p) || seen.some(e => !initial.includes(e))) return false;
      const guard = aim(p);
      if (!guard) return false;
      await bot.lookAt(guard, true);
      const delta = destination.minus(p), distance = Math.hypot(delta.x, delta.z);
      const yaw = Math.atan2(p.x - guard.x, p.z - guard.z);
      const along = -delta.x * Math.sin(yaw) - delta.z * Math.cos(yaw);
      const across = delta.x * Math.cos(yaw) - delta.z * Math.sin(yaw);
      const move = seen.length > 0 && distance > .025, threshold = distance * Math.sin(Math.PI / 8);
      bot.setControlState('forward', move && along > threshold);
      bot.setControlState('back', move && along < -threshold);
      bot.setControlState('right', move && across > threshold);
      bot.setControlState('left', move && across < -threshold);
      if (!seen.length && Math.hypot(bot.entity.velocity?.x || 0,bot.entity.velocity?.z || 0) < .015) return true;
      await ctx.sleep(50);
    }
    return false;
  } finally {
    for (const key of ['forward','back','left','right']) bot.setControlState(key,false);
    bot.setControlState('sneak',wasSneaking);
  }
}

export async function completeBlazeDoorway(ctx, plan, safeToPlace) {
  if (!plan || !plan.here.equals(ctx.bot.entity.position.floored())) return false;
  const bot = ctx.bot;
  if (plan.missing.length && !ctx.placeBlock && !bot.placeBlock) return false;
  for (const p of plan.missing) {
    if (ctx.interrupted || !plan.here.equals(bot.entity.position.floored()) || !safeToPlace()) return false;
    const current = bot.blockAt(p, false);
    if (wall(current)) continue;
    if (!air(current) || p.distanceTo(bot.entity.position) > 4) return false;
    const item = bot.inventory.items().find(i => masonry.includes(i.name) && i.count > 0);
    if (!item) return false;
    try {
      if (typeof bot.placeBlock === 'function') {
        await bot.equip(item, 'hand');
        if (ctx.interrupted || !safeToPlace() || !plan.here.equals(bot.entity.position.floored())) return false;
        let support = visibleSupport(bot, p);
        if (!support && p.y === plan.here.y + 2 && bot.entity.onGround && !besideDrop(bot,plan.here) &&
            air(bot.blockAt(plan.here.offset(0,2,0),false)) && air(bot.blockAt(plan.here.offset(0,3,0),false))) {
          // 两格高门柱的顶面高过眼睛。只在同一块完整地面上起跳，等到真的看见顶面才放。
          bot.setControlState('jump',true);
          try {
            for (let tick=0; tick<8 && !support; tick++) {
              await ctx.sleep(50);
              if (ctx.interrupted || !safeToPlace() || Math.floor(bot.entity.position.x) !== plan.here.x ||
                  Math.floor(bot.entity.position.z) !== plan.here.z) return false;
              support = visibleSupport(bot,p);
            }
          } finally {
            bot.setControlState('jump',false);
          }
        }
        if (!support) return false;
        await bot.placeBlock(support.reference, support.face);
        for (let tick=0; tick<16 && !ctx.interrupted && !bot.entity.onGround; tick++) await ctx.sleep(50);
      } else {
        await ctx.placeBlock({block:item.name, x:p.x, y:p.y, z:p.z});
      }
    } catch (error) {
      if (ctx.interrupted) throw error;
      ctx.log?.('要塞门边放置未确认', {position:p, reason:error.message});
      return false;
    }
    if (bot.blockAt(p, false)?.name !== item.name || !wall(bot.blockAt(p, false))) return false;
  }
  return !ctx.interrupted && dryMiningFooting(bot, plan.opening) && dryMiningFooting(bot, plan.peek);
}
