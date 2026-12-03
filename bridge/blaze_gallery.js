import {assessCombatEncounter, blazeBehindCover, RANGED_THREATS} from './combat_encounter.js';
import {besideDrop, dryFootCell, dryMiningFooting, netherRouteExclusion} from './dry_footing.js';
import {approachFortressPassage} from './fortress_entry.js';

const cardinal = [[1, 0], [-1, 0], [0, 1], [0, -1]];
const neighbors = [[0, 1, 0], [0, -1, 0], ...cardinal.map(([x, z]) => [x, 0, z])];
const air = block => ['air', 'cave_air'].includes(block?.name);
const solid = block => block?.shapes?.some(s => s.length === 6 && s.every((n, i) => n === (i < 3 ? 0 : 1)));
const stations = new WeakMap();

export function currentBlazeGallery(bot) {
  const site = stations.get(bot);
  if (!site || !['the_nether','minecraft:the_nether'].includes(bot.game?.dimension) ||
      !dryFootCell(bot,bot.entity.position).equals(site.stand) || !dryMiningFooting(bot,site.stand) ||
      !air(bot.blockAt(site.hole,false)) || bot.blockAt(site.spawner,false)?.name !== 'spawner') return null;
  return site;
}

function visibleBrickFace(bot, eye, block) {
  const center = block.position.offset(0.5, 0.5, 0.5);
  for (const [dx, dy, dz] of neighbors) {
    const surface = center.offset(dx * 0.5, dy * 0.5, dz * 0.5);
    const ray = surface.minus(eye), length = ray.norm();
    if (!length || length > 4.5 || ray.x * dx + ray.y * dy + ray.z * dz >= 0) continue;
    if (bot.world.raycast(eye, ray.scaled(1 / length), length + 0.01)?.position?.equals(block.position)) {
      return {x: dx, y: dy, z: dz};
    }
  }
  return null;
}

// 从骷髅眼睛向角色脚边和头部各查一次。两层实心掩体都得在施工范围外，开孔才不会打通箭路。
export function skeletonBehindGalleryCover(bot, entity) {
  if (entity.name !== 'skeleton' || !bot.world?.raycast) return false;
  const feet = bot.entity.position;
  if (feet.distanceTo(entity.position) <= 16) return false;
  const source = entity.position.offset(0, entity.eyeHeight ?? 1.74, 0);
  return [0.3, bot.entity.eyeHeight ?? 1.62].every(height => {
    const ray = feet.offset(0, height, 0).minus(source);
    const length = ray.norm(), direction = ray.scaled(1 / length);
    const axis = Math.abs(ray.x) > Math.abs(ray.z) ? 'x' : 'z';
    const depth = Math.abs(ray.y) > Math.abs(ray[axis]) ? 'y' : axis;
    let firstLayer, blocked = false;
    bot.world.raycast(source, direction, length - 6, (block, iterator) => {
      if (!solid(block)) return false;
      const hit = iterator.intersect(block.shapes, block.position);
      if (!hit || hit.pos.distanceTo(source) >= length - 6) return false;
      firstLayer ??= block.position[depth];
      blocked = block.position[depth] !== firstLayer;
      return blocked;
    });
    return blocked;
  });
}

export function ghastBehindGalleryCover(bot, entity, positions = [bot.entity.position], excavation = []) {
  if (entity.name !== 'ghast' || !entity.position?.offset || !bot.world?.raycast ||
      positions.some(feet => entity.position.distanceTo(feet) <= 16)) return false;
  const source = entity.position.offset(0, 2.6, 0);
  const opened = new Set(excavation.map(String));
  // Java 1.21.1 的恶魂先做眼到眼遮挡检查。另检查身体射线，并排除即将挖掉的方块。
  return positions.every(feet => [0.9, bot.entity.eyeHeight ?? 1.62].every(height => {
    const ray = feet.offset(0, height, 0).minus(source);
    const distance = ray.norm();
    let previous, covered = false;
    bot.world.raycast(source, ray.scaled(1 / distance), distance, (block, iterator) => {
      if (!solid(block) || opened.has(String(block.position))) return false;
      const hit = iterator.intersect(block.shapes, block.position);
      if (!hit || hit.pos.distanceTo(source) >= distance) return false;
      // 相邻方块必须各自有实际碰撞，擦过角时不能把同一位置的两个面当成两层。
      if (previous && previous.distanceTo(hit.pos) >= 0.45) covered = true;
      previous ??= hit.pos;
      return covered;
    });
    return covered;
  }));
}

export function galleryGhastFireball(bot, positions = [bot.entity.position]) {
  return Object.values(bot.entities || {}).some(entity => {
    if (!['fireball', 'large_fireball'].includes(entity?.name) || entity.isValid === false || !entity.position) return false;
    return positions.some(feet => {
      const toBody = feet.offset(0, 0.9, 0).minus(entity.position);
      const distance = toBody.norm();
      if (distance <= 24) return true;
      if (distance > 64) return false;
      const speed = entity.velocity?.norm();
      if (!(speed > 0.02)) return true;
      const direction = entity.velocity.scaled(1 / speed);
      const forward = toBody.dot(direction);
      return forward > 0 && toBody.minus(direction.scaled(forward)).norm() < 4;
    });
  });
}

export function blazeMeleeAim(bot, entity, feet = bot.entity.position) {
  if (!bot.world?.raycast) return null;
  const eye = feet.offset(0, bot.entity.eyeHeight ?? 1.62, 0), p = entity.position;
  const half = (entity.width || 0.6) / 2, height = entity.height || 1.8;
  const clamp = (n, low, high) => Math.max(low, Math.min(high, n));
  const x = clamp(eye.x, p.x - half, p.x + half), z = clamp(eye.z, p.z - half, p.z + half);
  for (const [dx, dz] of [[x - p.x, z - p.z], [0, 0]]) {
    for (const y of [height * 0.6, 0.25, height * 0.35, height * 0.8, clamp(eye.y - p.y, 0.03, height - 0.03)]) {
      const point = p.offset(dx, y, dz), ray = point.minus(eye), length = ray.norm();
      if (length <= 3 && (!length || !bot.world.raycast(eye, ray.scaled(1 / length), length))) return point;
    }
  }
  return null;
}

// 仅依据实读刷怪笼和砖台选边孔。台下必须已有能站立的走廊、头顶掩体和承托掉落物的砖。
export function findBlazeGallery(bot, spawner) {
  const start = bot.entity.position;
  if (!spawner || bot.blockAt(spawner, false)?.name !== 'spawner' || !bot.world?.raycast ||
      start.y > spawner.y - 2 || start.y < spawner.y - 6 || start.distanceTo(spawner) > 11) return null;
  let best = null;
  for (let x = -2; x <= 2; x++) for (let z = -2; z <= 2; z++) {
    if (!x && !z) continue;
    const hole = spawner.offset(x, -1, z), block = bot.blockAt(hole, false);
    const open = air(block) && cardinal.filter(([dx,dz]) => bot.blockAt(hole.offset(dx,0,dz),false)?.name === 'nether_bricks').length >= 2;
    if ((!open && block?.name !== 'nether_bricks') || !air(bot.blockAt(hole.offset(0, 1, 0), false)) ||
        bot.blockAt(hole.offset(0, -1, 0), false)?.name !== 'nether_bricks') continue;
    for (const [dx, dz] of cardinal) {
      const stand = hole.offset(dx, -2, dz), feet = stand.offset(0.5, 0, 0.5);
      const score = feet.distanceTo(start) + 0.2 * hole.distanceTo(spawner);
      if ((best && ((best.open && !open) || (best.open === open && score >= best.score))) ||
          !dryMiningFooting(bot, stand) || besideDrop(bot, stand) ||
          netherRouteExclusion(bot, {position: stand}) || ![2, 3].some(y => solid(bot.blockAt(stand.offset(0, y, 0), false))) ||
          (!open && !visibleBrickFace(bot, feet.offset(0, 1.62, 0), block))) continue;
      if (open) {
        const eye = feet.offset(0, 1.62, 0), ray = hole.offset(0.5, 1.25, 0.5).minus(eye), length = ray.norm();
        if (bot.world.raycast(eye, ray.scaled(1 / length), length)) continue;
      }
      best = {stand, hole, score, open};
    }
  }
  return best;
}

export async function prepareBlazeGallery(ctx, spawner, reportRejection) {
  const bot = ctx.bot;
  let plan;
  const reject = (reason, observation) => {
    if (reportRejection) {
      reportRejection({reason, position: bot.entity.position.clone(), spawner,
        ...(plan && {stand: plan.stand, hole: plan.hole}), ...observation});
      reportRejection = null;
    }
    return false;
  };
  if (!bot.dig || !bot.canDigBlock || !ctx.equipToolFor || !bot.entity?.onGround ||
      bot.inventory?.slots?.[45]?.name !== 'shield' || ctx.findRangedWeapon?.() ||
      !['iron_sword', 'diamond_sword', 'netherite_sword'].some(n => ctx.countItem?.(n) > 0)) {
    return reject('equipment_or_footing', {on_ground: bot.entity?.onGround, off_hand: bot.inventory?.slots?.[45]?.name});
  }
  plan = findBlazeGallery(bot, spawner);
  if (!plan) return reject('no_gallery_geometry');
  const initialHealth = bot.health;
  const safe = ({next, excavation = []} = {}) => {
    if (ctx.interrupted || !(bot.health >= 16 && bot.health >= initialHealth && bot.food >= 14) ||
        !['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)) {
      return reject('work_interrupted_or_unsafe', {health: bot.health, food: bot.food});
    }
    if (Object.values(bot.entities || {}).some(e => e.name === 'small_fireball' && e.isValid !== false &&
        e.position?.distanceTo(bot.entity.position) < 12)) return reject('incoming_fireball');
    const here = bot.entity.position;
    const landing = next?.offset(0.5, 0, 0.5);
    const positions = landing ? [here, here.plus(landing).scaled(0.5), landing] : [here];
    if (galleryGhastFireball(bot, positions)) return reject('incoming_fireball');
    const threat = assessCombatEncounter({entities: bot.entities, origin: here, registry: bot.registry, radius: 64,
      behindFloor: e => blazeBehindCover(bot, e) || skeletonBehindGalleryCover(bot, e) ||
        ghastBehindGalleryCover(bot, e, positions, [...excavation, plan.hole])})
      .threats.find(t => t.name === 'ghast' ||
        (t.distance <= 48 && (t.name === 'blaze' || t.distance < 10 || RANGED_THREATS.has(t.name))));
    return !threat || reject('hostile', {mob: threat.name, id: threat.entity.id, distance: threat.distance});
  };
  const safeHole = () => neighbors.every(offset => {
    const b = bot.blockAt(plan.hole.offset(...offset), false);
    return b && !/^(lava|water|fire|soul_fire|magma_block|gravel|sand|red_sand|.*anvil|.*concrete_powder)$/.test(b.name);
  });
  if (!safe() || !safeHole()) return reject('unsafe_opening');
  const previous = bot.heldItem;
  const stopOnFireball = () => {
    if (bot.targetDigBlock && galleryGhastFireball(bot)) bot.stopDigging?.();
  };
  bot.on?.('physicsTick', stopOnFireball);
  try {
    if (!dryFootCell(bot, bot.entity.position).equals(plan.stand)) {
      if (!await approachFortressPassage(ctx, plan.stand, safe)) return reject('passage_not_reached');
      if (!dryFootCell(bot, bot.entity.position).equals(plan.stand)) return 'advanced';
    }
    const block = bot.blockAt(plan.hole, false);
    if (plan.open && air(block)) {
      if (!safe()) return false;
      stations.set(bot,{stand:plan.stand,hole:plan.hole,spawner});
      return 'ready';
    }
    const eye = () => bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
    if (!safe() || block?.name !== 'nether_bricks' || !visibleBrickFace(bot, eye(), block)) return reject('brick_face_not_visible');
    await ctx.equipToolFor(block);
    const digTime = bot.digTime(block);
    const face = visibleBrickFace(bot, eye(), block);
    if (!face || !safe() || !safeHole() || !bot.entity.onGround || !dryFootCell(bot, bot.entity.position).equals(plan.stand) ||
        bot.blockAt(plan.hole, false)?.name !== block.name || !bot.canDigBlock(block) ||
        !Number.isFinite(digTime) || digTime > 4000) return reject('dig_precondition', {visible_face: Boolean(face), on_ground: bot.entity.onGround});
    await bot.dig(block, true, face);
    if (!air(bot.blockAt(plan.hole, false))) return reject('hole_still_closed');
    stations.set(bot,{stand:plan.stand,hole:plan.hole,spawner});
    ctx.log?.('已从有顶侧廊打开刷怪平台观察孔', {stand: plan.stand, hole: plan.hole});
    return 'opened';
  } catch (error) {
    if (ctx.interrupted) throw error;
    ctx.log?.('刷怪平台观察孔未打通', error.message);
    return reject('dig_failed');
  } finally {
    bot.removeListener?.('physicsTick', stopOnFireball);
    if (!ctx.interrupted && bot.health > 0 && previous && bot.heldItem?.name !== previous.name) await bot.equip(previous, 'hand');
  }
}
