import assert from 'node:assert/strict';
import test from 'node:test';
import { Vec3 } from 'vec3';
import { isEndKnockback, pearlLandingAim } from '../ender_pearl_landing.js';

function terrain(hasGround) {
  return {
    entity: {position: new Vec3(20, 70, 3), velocity: new Vec3(0.95, 0.28, -0.2), onGround: false},
    entities: {},
    blockAt(position) {
      return hasGround && position.y === 62 ? {name: 'end_stone', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'};
    },
    world: {
      raycast(origin, direction, length) {
        const distance = (63 - origin.y) / direction.y;
        if (!hasGround || direction.y >= 0 || distance < 0 || distance > length) return null;
        const point = origin.plus(direction.scaled(distance));
        return {name: 'end_stone', face: 1, position: new Vec3(Math.floor(point.x), 62, Math.floor(point.z))};
      },
    },
  };
}

test('an end pearl can counter a sideways launch and arrive on a dry loaded surface', () => {
  const bot = terrain(true);
  assert.equal(isEndKnockback(bot.entity), true);
  const aim = pearlLandingAim(bot);
  assert.ok(aim && aim.x < bot.entity.position.x && aim.y < bot.entity.position.y + 1.62);
  bot.entity.velocity = new Vec3(0.2, 0.42, 0.1);
  assert.equal(isEndKnockback(bot.entity), false);
});

test('a pearl is not aimed over unobserved ground', () => {
  assert.equal(pearlLandingAim(terrain(false)), null);
});
