import {bowTrajectoryAim, HOSTILE_MOBS, magmaCubeBehindCover} from './combat_encounter.js';
import {besideDrop, dryFootCell, dryMiningFooting, exposedMagmaCube, netherRouteExclusion} from './dry_footing.js';

const attempts = new WeakMap();

export function magmaCubeSize(bot, entity) {
  const index = bot.registry?.entitiesByName?.magma_cube?.metadataKeys?.indexOf('size');
  const size = entity.metadata?.[index];
  return Number.isInteger(size) && size >= 1 ? size : null;
}

export function magmaExitAim(bot, target, ranged) {
  const feet = bot.entity.position;
  if (!['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension) || !bot.entity.onGround ||
      !(bot.health >= 16) || !(bot.food >= 14) || bot.inventory?.slots?.[45]?.name !== 'shield' ||
      ranged?.bow?.name !== 'bow' || ranged.arrows?.name !== 'arrow' || !(ranged.arrows.count > 8) ||
      !bot.world?.raycast || !target?.position || target.name !== 'magma_cube' || target.isValid === false ||
      magmaCubeSize(bot, target) !== 1 ||
      bot.entities?.[target.id] !== target || !dryMiningFooting(bot, feet) ||
      besideDrop(bot, dryFootCell(bot, feet)) || netherRouteExclusion(bot, {position: dryFootCell(bot, feet)})) return null;
  const distance = feet.distanceTo(target.position);
  if (distance < 3.5 || distance > 16 || magmaCubeBehindCover(bot, target)) return null;
  const height = target.height;
  if (!Number.isFinite(height) || height <= 0) return null;
  const eye = feet.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  const sight = target.position.offset(0, height / 2, 0).minus(eye), length = sight.norm();
  for (let d = 0; d <= length; d += 1) {
    if (!bot.blockAt(eye.plus(sight.scaled(d / length)).floored(), false)) return null;
  }
  if (bot.world.raycast(eye, sight.scaled(1 / length), length)) return null;
  const others = Object.values(bot.entities).filter(e => e !== bot.entity && e !== target && e?.position &&
    e.isValid !== false && feet.distanceTo(e.position) <= 18);
  if (others.some(e => e.name === 'magma_cube' ? feet.distanceTo(e.position) < 4 :
    (HOSTILE_MOBS.has(e.name) || e.name?.includes('fireball')) && feet.distanceTo(e.position) <= 10)) return null;
  const bodies = others.filter(e => e.type === 'player' || e.username || e.height > 0.4);
  return bowTrajectoryAim(bot, target, feet, [height / 2], (from, to) => {
    const segment = to.minus(from);
    return bodies.some(e => {
      const center = e.position.offset(0, (e.height || 1.8) / 2, 0);
      const t = Math.max(0, Math.min(1, center.minus(from).dot(segment) / segment.dot(segment)));
      const point = from.plus(segment.scaled(t));
      return Math.abs(center.y - point.y) <= (e.height || 1.8) / 2 + 0.25 &&
        Math.hypot(center.x - point.x, center.z - point.z) <= (e.width || 0.6) / 2 + 0.3;
    });
  });
}

// 只从实地射向已确认挡住出口的实体。放箭后必须重新勘察，不推断命中、死亡或通行。
export async function clearMagmaExit(ctx, route, blockers) {
  if (!ctx.shootAt || !ctx.findRangedWeapon || (route.cubeShots?.length || 0) >= 2) return false;
  const ranged = ctx.findRangedWeapon();
  const nearest = [...blockers].sort((a, b) =>
    ctx.bot.entity.position.distanceTo(a.position) - ctx.bot.entity.position.distanceTo(b.position));
  for (const {entity, tile} of nearest) {
    const previous = attempts.get(entity);
    if (previous && (previous.released || previous.count >= 2 ||
        (entity.position.distanceTo(previous.position) < 1.5 && ctx.bot.entity.position.distanceTo(previous.feet) < 3))) continue;
    const check = (bot, target, ammo) => ctx.interrupted || !tile || !exposedMagmaCube(bot, tile, [target]) ||
      netherRouteExclusion(bot, {position: tile}) ? null : magmaExitAim(bot, target, ammo);
    if (!check(ctx.bot, entity, ranged)) continue;
    const position = entity.position.clone();
    const attempt = {position, feet: ctx.bot.entity.position.clone(), count: (previous?.count || 0) + 1, released: false};
    attempts.set(entity, attempt);
    const released = await ctx.shootAt(entity, check);
    attempt.released = released === true;
    (route.cubeShots ??= []).push({target_id: entity.id, released: released === true,
      position: {x: position.x, y: position.y, z: position.z}});
    return released === true;
  }
  return false;
}
