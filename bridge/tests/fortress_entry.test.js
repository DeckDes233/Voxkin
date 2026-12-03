import assert from 'node:assert/strict';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import physicsModule from 'prismarine-physics';
import {Vec3} from 'vec3';
import {approachFortressFloor} from '../fortress_entry.js';
import {dryFootCell, followNetherPath, reachableNetherGround} from '../dry_footing.js';

function tunnelWorld(hazard) {
  const data = minecraftData('1.21.1'), Block = blockFactory('1.21.1');
  const dug = new Set();
  const controls = {forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false};
  const world = {getBlock(point) {
    const p = point.floored(), floor = 59 - Math.max(0, Math.min(4, p.x));
    if (Math.abs(p.z) > 1 || p.x < -1 || p.x > 6) return null;
    let name = 'netherrack';
    if (p.x === 5 && p.z === 0 && p.y === 55) name = 'nether_bricks';
    else if (p.z === 0 && p.y > floor && p.y <= floor + 3 && (p.x <= 0 || p.x >= 5)) name = 'air';
    else if (p.z === 0 && p.x === 1 && p.y === 60) name = hazard ?? 'nether_bricks';
    if (dug.has(p.toString())) name = 'air';
    const block = Block.fromStateId(data.blocksByName[name].defaultState, 0);
    block.position = p;
    return block;
  }};
  const bot = {
    version: '1.21.1', game: {dimension: 'the_nether'}, health: 20, inventory: {slots: []},
    entity: {position: new Vec3(0.5, 60, 0.5), velocity: new Vec3(0, 0, 0), yaw: 0, pitch: 0,
      onGround: true, height: 1.8, eyeHeight: 1.62, effects: {}, attributes: {}},
    jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0,
    blockAt: p => world.getBlock(p), setControlState: (name, value) => { controls[name] = value; },
    async look(yaw, pitch) { this.entity.yaw = yaw; this.entity.pitch = pitch; },
    canDigBlock: block => block.position.distanceTo(bot.entity.position) < 4,
    digTime: () => 250,
    async dig(block) {
      assert.ok(['netherrack', 'nether_bricks'].includes(block.name));
      dug.add(block.position.toString());
    },
  };
  const physics = physicsModule.Physics(data, world);
  const ctx = {bot, equipToolFor: async () => {}, async sleep(ms) {
    for (let t = 0; t < ms; t += 50) physics.simulatePlayer(new physicsModule.PlayerState(bot, controls), world).apply(bot);
  }};
  return {bot, ctx, dug};
}

test('沿逐级下降的可回走开口进入已有要塞砖走廊', async () => {
  const {bot, ctx, dug} = tunnelWorld();
  const doorway = new Vec3(5, 56, 0);
  assert.equal(await approachFortressFloor(ctx, doorway), true, `位置 ${bot.entity.position}，已挖 ${[...dug]}`);
  assert.equal(await approachFortressFloor(ctx, doorway), true);
  assert.ok(dryFootCell(bot, bot.entity.position).equals(doorway));
  assert.ok(dug.has(new Vec3(1, 60, 0).toString()));
  assert.equal(bot.blockAt(new Vec3(5, 55, 0)).name, 'nether_bricks');
  const entrance = new Vec3(0, 60, 0);
  const retreat = await reachableNetherGround(ctx);
  assert.equal(await followNetherPath(ctx, retreat.parents, entrance), 'reached');
});

for (const block of ['lava', 'spawner', 'nether_brick_fence', 'nether_brick_stairs', 'gravel']) {
  test(`停在原处，保留 ${block} 并拒绝没有安全路径的走廊`, async () => {
    const {ctx, dug} = tunnelWorld(block);
    assert.equal(await approachFortressFloor(ctx, new Vec3(5, 56, 0)), false);
    assert.equal(dug.size, 0);
  });
}
