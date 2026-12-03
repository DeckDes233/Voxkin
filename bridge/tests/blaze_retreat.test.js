import assert from 'node:assert/strict';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import WorldSync from 'prismarine-world/src/worldsync.js';
import {Vec3} from 'vec3';
import {retreatFromBlaze, exposedBlaze} from '../skills/combat.js';

function openPlatform() {
  const registry = minecraftData('1.21.1'), Block = blockFactory('1.21.1');
  const placed = new Map();
  const world = {raycast: WorldSync.prototype.raycast, getBlock(point) {
    const p = point.floored();
    const floor = p.y === 60 && Math.abs(p.x) <= 3 && Math.abs(p.z) <= 1;
    const name = placed.get(p.toString()) || (floor ? 'nether_bricks' : 'air');
    const block = Block.fromStateId(registry.blocksByName[name].defaultState, 0);
    block.position = p;
    return block;
  }};
  const flag = registry.entitiesByName.blaze.metadataKeys.indexOf('flags');
  const target = {name: 'blaze', position: new Vec3(14.3, 61.5, 0.8), metadata: {[flag]: 0}};
  const stone = {name: 'cobblestone', count: 3}, sword = {name: 'iron_sword', count: 1};
  const bot = {registry, world, blockAt: p => world.getBlock(p), entities: {12: target}, health: 20,
    game: {dimension: 'the_nether'}, entity: {onGround: true, position: new Vec3(0.4, 61, 0.5)},
    inventory: {slots: {45:{name:'shield'}}, items: () => [sword, stone]}, heldItem: sword,
    async lookAt() {}, activateItem() {this.usingHeldItem = true;}, deactivateItem() {this.usingHeldItem = false;},
    async equip(item) {this.heldItem = item;}, async placeBlock(support, face) {
      assert.equal(this.usingHeldItem, false);
      assert.deepEqual(face, new Vec3(0, 1, 0));
      assert.equal(support.boundingBox, 'block');
      placed.set(support.position.plus(face).toString(), this.heldItem.name);
      stone.count--;
    }};
  return {ctx: {bot, sleep: async () => {}}, target, placed, stone, sword, flag};
}

test('无可达墙角时在火线前叠两块实心圆石，重新检查头和身体遮挡', async () => {
  const {ctx, target, placed, stone, sword} = openPlatform();
  const bot = ctx.bot;
  assert.equal(exposedBlaze(bot), target);
  assert.equal(await retreatFromBlaze(ctx, target), true);
  assert.equal(placed.size, 2);
  assert.equal(stone.count, 1);
  assert.equal(bot.heldItem, sword);
  assert.equal(exposedBlaze(bot), null);
  for (const height of [0.8, 1.62]) {
    const origin = bot.entity.position.offset(0,height,0);
    const ray = target.position.offset(0,1.1,0).minus(origin);
    assert.equal(bot.world.raycast(origin, ray.scaled(1 / ray.norm()), ray.norm()).name, 'cobblestone');
  }
});

test('掩体未放成或烈焰人已经蓄火时保留盾，返回失败', async () => {
  for (const charged of [false, true]) {
    const {ctx, target, placed, flag} = openPlatform();
    target.metadata[flag] = Number(charged);
    let attempts = 0;
    ctx.bot.placeBlock = async () => { attempts++; };
    assert.equal(await retreatFromBlaze(ctx, target), false);
    assert.equal(attempts, charged ? 0 : 1);
    assert.equal(placed.size, 0);
    assert.equal(exposedBlaze(ctx.bot), target);
    assert.equal(ctx.bot.usingHeldItem, true);
  }
});

test('石料不足不消耗最后一块，中途出现第二条火线时立即回盾', async () => {
  const shortage = openPlatform();
  shortage.stone.count = 1;
  assert.equal(await retreatFromBlaze(shortage.ctx, shortage.target), false);
  assert.equal(shortage.placed.size, 0);
  const {ctx, target, placed} = openPlatform();
  const place = ctx.bot.placeBlock.bind(ctx.bot);
  ctx.bot.placeBlock = async (support, face) => {
    await place(support, face);
    ctx.bot.entities[13] = {name: 'blaze', position: new Vec3(-10, 61, 0.5)};
  };
  assert.equal(await retreatFromBlaze(ctx, target), false);
  assert.equal(placed.size, 1);
  assert.equal(ctx.bot.usingHeldItem, true);
});
