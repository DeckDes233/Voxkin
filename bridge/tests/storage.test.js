import assert from 'node:assert/strict';
import test from 'node:test';
import { Vec3 } from 'vec3';
import { inspectResourceSites } from '../resource_sites.js';
import { skills } from '../skills/storage.js';

test('下界清理只丢多余的整组石料，每次重新读取背包并保留两组', async () => {
  const stacks = Array.from({length: 4}, () => ({name: 'basalt', count: 64}));
  stacks.push({name: 'diamond', count: 64});
  let syncs = 0;
  const bot = {inventory: {items: () => stacks, emptySlotCount: () => 5 - stacks.length},
    tossStack: async stack => { stacks.splice(stacks.indexOf(stack), 1); }};
  const ctx = {bot, sleep: async () => {}, syncInventory: async () => { syncs++; }};
  await assert.rejects(skills.discard_rubble.handler({item: 'diamond'}, ctx));
  const result = await skills.discard_rubble.handler({item: 'basalt'}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(syncs, 3);
  assert.equal(result.data.inventory_free_slots, 2);
  assert.deepEqual(stacks.map(s => s.name), ['basalt', 'basalt', 'diamond']);
});

test('石料回到背包后按稳定空格报告结果', async () => {
  const stack = {name: 'netherrack', count: 64};
  let count = 4;
  const bot = {inventory: {items: () => Array(count).fill(stack), emptySlotCount: () => 4 - count},
    tossStack: async () => { count--; }};
  const ctx = {bot, sleep: async () => { count = 4; }, syncInventory: async () => {}};
  const result = await skills.discard_rubble.handler({item: 'netherrack'}, ctx);
  assert.equal(result.status, 'blocked');
  assert.equal(result.data.inventory_free_slots, 0);
});

function junkContext() {
  const stacks = [
    {name: 'acacia_sapling', count: 3, slot: 9}, {name: 'rotten_flesh', count: 4, slot: 10},
    {name: 'oak_log', count: 2, slot: 11}, {name: 'cooked_mutton', count: 2, slot: 12},
    {name: 'diamond', count: 4, slot: 13},
  ];
  const clicks = [];
  const inventory = {inventoryStart: 9, inventoryEnd: 45, items: () => stacks, emptySlotCount: () => 6 - stacks.length};
  const bot = {
    inventory,
    entity: {position: new Vec3(0.5, 64, 0.5), onGround: true},
    game: {dimension: 'overworld'},
    pathfinder: {movements: {canDig: true}},
    registry: {foodsByName: {cooked_mutton: {foodPoints: 6}, raw_chicken: {foodPoints: 2}, golden_apple: {foodPoints: 4}}},
    food: 16,
    health: 20,
    blockAt: p => p.y === 63 ? {name: 'stone', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'},
    async lookAt(p) { bot.targetLook = p; },
  };
  let syncs = 0;
  const ctx = {
    bot,
    nearbyHostiles: () => [],
    async clickWindowSlot(window, slot, button, mode) {
      assert.equal(window, inventory);
      assert.equal(syncs, 1);
      clicks.push([slot, button, mode]);
      stacks.splice(stacks.findIndex(stack => stack.slot === slot), 1);
    },
    async walkOnce(x, y, z) {
      assert.equal(bot.pathfinder.movements.canDig, false);
      bot.entity.position = new Vec3(x + 0.5, y, z + 0.5);
      return 'reached';
    },
    async syncInventory(window) {
      assert.equal(window, inventory);
      syncs++;
      if (syncs === 2) ctx.afterWalk?.();
    },
  };
  return {ctx, bot, stacks, clicks};
}

test('只观察可清理的普通树苗与腐肉，保留口粮、稀缺木料、手持和自定义堆叠', () => {
  const {bot, stacks} = junkContext();
  const observed = () => inspectResourceSites(bot).discardable_junk;
  assert.deepEqual(observed(), ['acacia_sapling', 'rotten_flesh']);
  bot.heldItem = stacks[0];
  stacks[3].count = 1;
  assert.equal(observed(), undefined);
  bot.heldItem = null;
  stacks[2].count = 1;
  stacks[3].count = 2;
  assert.deepEqual(observed(), ['rotten_flesh']);
  stacks[3].name = 'golden_apple';
  stacks[3].count = 16;
  assert.equal(observed(), undefined);
  stacks[2].count = 2;
  stacks[0].components = [{type: 'custom_name'}];
  assert.equal(observed(), undefined);
  delete stacks[0].components;
  stacks[3].name = 'cooked_mutton';
  bot.food = 13;
  assert.deepEqual(observed(), ['acacia_sapling']);
  bot.inventory.emptySlotCount = () => 3;
  assert.equal(observed(), undefined);
});

test('从安全干地向后丢一组树苗，走开后按实际背包变化验收', async () => {
  const {ctx, bot, stacks, clicks} = junkContext();
  await assert.rejects(skills.discard_junk.handler({item: 'diamond'}, ctx), /没有符合清理条件/);
  const result = await skills.discard_junk.handler({item: 'acacia_sapling'}, ctx);
  assert.deepEqual(clicks, [[9, 1, 4]]);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(result.data, {item: 'acacia_sapling', dropped: 3, inventory_free_slots: 2, left_drop_site: true});
  assert.ok(bot.targetLook.x < 0.5 && bot.entity.position.x >= 4.5);
  assert.equal(bot.pathfinder.movements.canDig, true);
  assert.deepEqual(stacks.map(item => item.name), ['rotten_flesh', 'oak_log', 'cooked_mutton', 'diamond']);
});

test('无安全撤离路线不丢，服务端确认捡回物品时不计成功', async () => {
  const isolated = junkContext();
  const blockAt = isolated.bot.blockAt;
  isolated.bot.blockAt = p => p.x === 0 && p.z === 0 ? blockAt(p) : {name: 'air', boundingBox: 'empty'};
  await assert.rejects(skills.discard_junk.handler({item: 'acacia_sapling'}, isolated.ctx),
    {data: {reason: 'discard_route_unavailable'}});
  assert.deepEqual(isolated.clicks, []);

  const {ctx, stacks} = junkContext();
  const flesh = stacks[1];
  ctx.afterWalk = () => stacks.push(flesh);
  const result = await skills.discard_junk.handler({item: 'rotten_flesh'}, ctx);
  assert.equal(result.status, 'blocked');
  assert.deepEqual(result.data, {item: 'rotten_flesh', dropped: 0, inventory_free_slots: 1, left_drop_site: true});
});

test('存箱与取回多叠圆石按窗口确认的数量继续，留足指定的随身储备', async () => {
  const window = {inventoryStart: 27, inventoryEnd: 63, slots: Array(63).fill(null)};
  for (let slot = 27; slot < 32; slot++) window.slots[slot] = {name: 'cobblestone', count: 64};
  const count = start => window.slots.slice(start, start ? 63 : 27).reduce((n, stack) => n + (stack?.count || 0), 0);
  const ctx = {
    bot: {openBlock: async () => window, closeWindow: async () => {}},
    nearbyBlock: () => ({position: {x: 1, y: 50, z: 0}}),
    travelToBlock: async () => 'reached',
    countItem: () => count(27),
    syncWindow: async () => {},
    async clickWindowSlot(w, slot, button, mode) {
      assert.equal(w, window);
      assert.equal(mode, 1);
      const dest = window.slots.findIndex((stack, i) => !stack && (slot < 27 ? i >= 27 : i < 27));
      window.slots[dest] = window.slots[slot];
      window.slots[slot] = null;
    },
  };
  await skills.store_items.handler({item: 'cobblestone', count: 192}, ctx);
  assert.deepEqual([count(0), count(27)], [192, 128]);
  await skills.withdraw_items.handler({item: 'cobblestone', count: 128}, ctx);
  assert.deepEqual([count(0), count(27)], [64, 256]);
});
