import { besideDrop, dryMiningFooting } from './dry_footing.js';

export function isEndKnockback(entity) {
  const velocity = entity?.velocity;
  return Boolean(velocity && !entity.onGround &&
    (velocity.y > 0.52 || Math.hypot(velocity.x, velocity.z) > 0.72));
}

export function pearlLandingAim(bot) {
  const {position, velocity} = bot.entity;
  if (!bot.world?.raycast || !velocity) return null;
  const eye = position.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
  const start = eye.offset(0, -0.1, 0);
  const clouds = Object.values(bot.entities || {}).filter(entity => entity?.name === 'area_effect_cloud' &&
    entity.isValid !== false && entity.position?.distanceTo(position) < 32);
  const correction = Math.min(1, 1.15 / Math.max(0.01, Math.hypot(velocity.x, velocity.z)));
  const x = -velocity.x * correction, z = -velocity.z * correction;
  let best = null;
  // 末影珍珠会继承玩家的运动。先抵消横向速度，再测试附近几个可见的地面落点。
  for (const [dx, dz] of [[0,0],[0.38,0],[-0.38,0],[0,0.38],[0,-0.38],[0.48,0.48],[-0.48,-0.48]]) {
    const vector = position.offset(x + dx, -1.2, z + dz).minus(position);
    const direction = vector.unit();
    let motion = direction.scaled(1.5).plus(velocity), origin = start;
    for (let tick = 1; tick <= 32; tick++) {
      const length = motion.norm();
      if (length < 0.01) break;
      const hit = bot.world.raycast(origin, motion.scaled(1 / length), length);
      if (hit) {
        const stand = hit.position?.offset(0, 1, 0);
        if (hit.name === 'end_stone' && hit.face === 1 && stand && stand.y < position.y - 2.5 &&
            dryMiningFooting(bot, stand) && !besideDrop(bot, stand) &&
            !clouds.some(cloud => stand.distanceTo(cloud.position) < 6)) {
          if (best === null || tick < best.tick) best = {tick, aim: eye.plus(direction)};
        }
        break;
      }
      origin = origin.plus(motion);
      motion = motion.scaled(0.99).offset(0, -0.03, 0);
    }
  }
  return best?.aim || null;
}
