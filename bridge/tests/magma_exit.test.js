import test from 'node:test';
import assert from 'node:assert/strict';
import {Vec3} from 'vec3';
import {magmaExitAim, clearMagmaExit} from '../magma_exit.js';
import {skills} from '../skills/nether.js';

function fixture() {
  const pos = new Vec3(0.5, 80, 0.5);
  const cube = {id: 3, name: 'magma_cube', metadata: [1], position: pos.offset(6, 0, 0), height: 0.52, width: 0.52};
  const ranged = {bow: {name: 'bow'}, arrows: {name: 'arrow', count: 35}};
  const bot = {entity: {position: pos, onGround: true}, game: {dimension: 'the_nether'}, health: 20, food: 20,
    registry: {entitiesByName: {magma_cube: {metadataKeys: ['size']}}},
    inventory: {slots: {45: {name: 'shield'}}}, entities: {3: cube}, world: {raycast: () => null},
    pathfinder: {movements: {exclusionAreasStep: []}}, setControlState() {}, async look() {},
    blockAt(p) {
      const ground = p.y === 79;
      return {position: p, name: ground ? 'basalt' : 'air', boundingBox: ground ? 'block' : 'empty'};
    }};
  const ctx = {bot, findRangedWeapon: () => ranged, async sleep() {}, countItem: () => 0,
    walkOnce: assert.fail};
  return {bot, cube, ctx, ranged};
}

test('实测出口有活怪封路时在宽地只射一次，未确认清路继续停在原地', async () => {
  const {ctx, bot, ranged, cube} = fixture();
  const start = bot.entity.position.clone();
  let released = 0;
  ctx.shootAt = async (target, check) => {
    assert.equal(target, cube);
    assert.ok(check(bot, target, ranged));
    released++;
    return true;
  };
  await assert.rejects(skills.raid_fortress.handler({scout_only: true,
    surveyed: [{x: 0, y: 80, z: 0}], radius: 16, timeout_s: 10}, ctx), err => {
    const r = err.data.fortress_evidence.route;
    assert.equal(r.blocked_by, 'magma_cube');
    assert.deepEqual(r.blocking_cubes[0].position, {x: 6.5, y: 80, z: 0.5});
    assert.equal(r.clearance_shots[0].released, true);
    assert.equal(r.clearance_shots[0].target_id, 3);
    return true;
  });
  assert.equal(released, 1);
  assert.ok(start.equals(bot.entity.position));
  assert.equal(await clearMagmaExit(ctx, {}, [{entity: cube, position: cube.position, tile: start.floored()}]), false);
});

test('临崖、岩壁遮挡、玩家挡箭、余箭不足与拉弓期间失去视野都不能清路', async () => {
  const {ctx, bot, cube, ranged} = fixture();
  assert.ok(magmaExitAim(bot, cube, ranged));
  cube.metadata[0] = 4;
  assert.equal(magmaExitAim(bot, cube, ranged), null);
  cube.metadata[0] = 1;
  ranged.arrows.count = 8;
  assert.equal(magmaExitAim(bot, cube, ranged), null);
  ranged.arrows.count = 9;
  const ground = bot.blockAt;
  bot.blockAt = p => p.x === -1 && p.z === 0 ? {name: 'air', boundingBox: 'empty'} : ground(p);
  assert.equal(magmaExitAim(bot, cube, ranged), null);
  bot.blockAt = ground;
  bot.entities[7] = {username: 'player', position: new Vec3(3, 80, 0.5), height: 1.8, width: 0.6};
  assert.equal(magmaExitAim(bot, cube, ranged), null);
  delete bot.entities[7];
  let ammo = 9;
  ctx.shootAt = async (target, check) => {
    bot.world.raycast = () => ({name: 'basalt'});
    if (!check(bot, target, ranged)) return false;
    ammo--;
    return true;
  };
  const route = {};
  assert.equal(await clearMagmaExit(ctx, route, [{entity: cube, position: cube.position, tile: bot.entity.position.floored()}]), false);
  assert.equal(ammo, 9);
  assert.equal(route.cubeShots[0].released, false);
});
