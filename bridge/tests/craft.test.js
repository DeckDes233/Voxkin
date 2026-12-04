import assert from 'node:assert/strict';
import test from 'node:test';
import { Vec3 } from 'vec3';

import { skills } from '../skills/craft.js';

const WOOD_SOURCES = [
  ['oak_log', 'oak_planks'],
  ['spruce_log', 'spruce_planks'],
  ['birch_log', 'birch_planks'],
  ['jungle_log', 'jungle_planks'],
  ['acacia_log', 'acacia_planks'],
  ['dark_oak_log', 'dark_oak_planks'],
  ['mangrove_log', 'mangrove_planks'],
  ['cherry_log', 'cherry_planks'],
];

function makeBowContext({ inventory = {}, availableLogs = [], interruptDuringMine = false } = {}) {
  const held = { ...inventory };
  const blocksByName = Object.fromEntries(
    WOOD_SOURCES.map(([log], index) => [log, { id: index + 1 }]),
  );
  const craftCalls = [];
  const mineCalls = [];
  const bot = {
    registry: { blocksByName },
    findBlocks({ matching, maxDistance }) {
      return availableLogs.includes(matching) && maxDistance >= 8 ? [{}] : [];
    },
  };
  const ctx = {
    bot,
    registry: bot.registry,
    interrupted: false,
    craftCalls,
    mineCalls,
    countItem: (name) => held[name] || 0,
    async runSkill(id, args) {
      mineCalls.push({ id, args });
      held[args.block] = Math.max(held[args.block] || 0, args.count);
      if (interruptDuringMine) ctx.interrupted = true;
      return { status: 'succeeded', detail: `采集了 ${args.block}` };
    },
    async craftItem({ item, count }) {
      craftCalls.push({ item, count });
      if (item.endsWith('_planks')) {
        const log = item.replace('_planks', '_log');
        const operations = Math.ceil(count / 4);
        if (log in held) held[log] -= operations;
        held[item] = (held[item] || 0) + operations * 4;
      } else if (item === 'stick') {
        const planks = [
          ...WOOD_SOURCES.map(([, plank]) => plank),
          'bamboo_planks',
          'crimson_planks',
          'warped_planks',
        ].find((name) => (held[name] || 0) >= 2);
        if (!planks) throw new Error('没有木板');
        const operations = Math.ceil(count / 4);
        held[planks] -= operations * 2;
        held.stick = (held.stick || 0) + operations * 4;
      } else if (item === 'crafting_table') {
        const planks = WOOD_SOURCES.map(([, plank]) => plank).find((name) => (held[name] || 0) >= 4);
        if (!planks) throw new Error('没有足够木板制作工作台');
        held[planks] -= 4;
        held.crafting_table = (held.crafting_table || 0) + 1;
      } else if (item === 'bow') {
        held.string -= 3;
        held.stick -= 3;
        held.bow = (held.bow || 0) + 1;
      } else if (item === 'arrow') {
        const operations = Math.ceil(count / 4);
        held.flint -= operations;
        held.feather -= operations;
        held.stick -= operations;
        held.arrow = (held.arrow || 0) + operations * 4;
      }
      return `合成 ${item}`;
    },
  };
  return ctx;
}

test('smelt_batch synchronizes inventory before verifying furnace output', async () => {
  const inventory = { beef: 3, coal: 1, cooked_beef: 0 };
  let pendingOutput = false;
  let syncCount = 0;
  const result = await skills.smelt_batch.handler(
    { item: 'beef', count: 3, output: 'cooked_beef' },
    {
      countItem: (name) => inventory[name] || 0,
      prepareFurnace: async () => ({ name: 'furnace' }),
      async smeltItem() {
        inventory.beef = 0;
        inventory.coal = 0;
        pendingOutput = true;
        return {detail: '熔炼出 3 个 cooked_beef'};
      },
      async syncInventory() {
        syncCount += 1;
        if (pendingOutput) {
          inventory.cooked_beef = 3;
          pendingOutput = false;
        }
      },
    },
  );

  assert.equal(syncCount, 1);
  assert.equal(result.status, 'succeeded');
  assert.match(result.detail, /背包共 3 个cooked_beef/);
});

test('smelt_batch cooks kelp into dried kelp with the requested fuel', async () => {
  const inventory = {kelp: 5, oak_planks: 4, dried_kelp: 0};
  const furnace = {name: 'furnace'};
  const result = await skills.smelt_batch.handler({item: 'kelp', count: 5, output: 'dried_kelp', fuel: 'oak_planks'}, {
    countItem: name => inventory[name] || 0,
    prepareFurnace: async () => furnace,
    async smeltItem(recipe, station) {
      assert.deepEqual(recipe, {item: 'kelp', count: 5, output: 'dried_kelp', fuel: 'oak_planks'});
      assert.equal(station, furnace);
      inventory.kelp -= 5;
      inventory.oak_planks -= 4;
      inventory.dried_kelp += 5;
      return {detail: '熔炼出 5 个干海带'};
    },
  });
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(inventory, {kelp: 0, oak_planks: 0, dried_kelp: 5});
});

test('smelt_batch pins one furnace and a sufficient non-oak fuel preference through each round', async () => {
  const inventory = { raw_iron: 9, iron_ingot: 0, coal: 1, spruce_planks: 7 };
  const calls = [];
  let opens = 0;
  const station = {name: 'furnace'};
  const result = await skills.smelt_batch.handler({ item: 'raw_iron', count: 9 }, {
    countItem: name => inventory[name] || 0,
    async prepareFurnace() {
      opens++;
      return station;
    },
    async smeltItem(args, chosen) {
      calls.push(args);
      assert.equal(chosen, station);
      assert.equal(args.fuel, 'spruce_planks');
      inventory.spruce_planks -= Math.ceil(args.count / 1.5);
      inventory.raw_iron -= args.count;
      inventory.iron_ingot += args.count;
      return {detail: '已取出铁锭'};
    },
  });
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(calls.map(args => args.count), [8, 1]);
  assert.equal(inventory.iron_ingot, 9);
  assert.equal(inventory.coal, 1);
  assert.equal(opens, 1);
});

test('smelt_batch recovery requests only the owned furnace and verifies the acquired ingots', async () => {
  let ingots = 0;
  const station = {name: 'furnace'};
  const results = await skills.smelt_batch.handler({item: 'raw_iron', count: 1, recover_owned: true}, {
    countItem: name => name === 'iron_ingot' ? ingots : 0,
    async prepareFurnace(check, recoverOwned) {
      assert.equal(recoverOwned, true);
      return station;
    },
    async smeltItem(args, chosen) {
      assert.deepEqual(args, {item: 'raw_iron', count: 1, fuel: '', output: 'iron_ingot', recover_owned: true});
      assert.equal(chosen, station);
      ingots += 8;
      return {detail: '已取出铁锭'};
    },
  });
  assert.equal(results.status, 'succeeded');
  assert.match(results.detail, /背包共 8 个/);
});

test('stationary smelt_batch uses one guarded furnace and confirms all output before finishing', async () => {
  const inventory = { raw_iron: 3, coal: 3, iron_ingot: 0 };
  const station = {name: 'furnace'};
  const calls = [];
  const guard = () => calls.push('check');
  const result = await skills.smelt_batch.handler({item: 'raw_iron', count: 3, fuel: 'coal', stationary: true}, {
    countItem: name => inventory[name] || 0,
    stationaryGuard: () => guard,
    async prepareFurnace(check) {
      assert.equal(check, guard);
      calls.push('place');
      return station;
    },
    nearbyBlock() { assert.fail('就地生产不得找远处熔炉'); },
    placeInventoryBlock() { assert.fail('就地生产不得走到另一个放置点'); },
    async smeltItem(args, chosen, check) {
      assert.deepEqual(args, {item: 'raw_iron', count: 3, fuel: 'coal', output: 'iron_ingot'});
      assert.equal(chosen, station);
      assert.equal(check, guard);
      calls.push('smelt');
      inventory.raw_iron -= 3;
      inventory.coal -= 1;
      return {detail: '已取出铁锭', fuel_added: {item: 'coal', count: 1}};
    },
    async syncInventory() {
      calls.push('inventory');
      inventory.iron_ingot += 3;
    },
  });
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(calls, ['place', 'check', 'smelt', 'inventory']);
  assert.deepEqual(result.data.furnace_batches[0].fuel_added, {item: 'coal', count: 1});
  assert.deepEqual(inventory, {raw_iron: 0, coal: 2, iron_ingot: 3});
});

test('interrupted stationary smelt leaves the newly placed furnace intact', async () => {
  const inventory = { raw_iron: 3, coal: 3, iron_ingot: 0 };
  const station = {name: 'furnace'};
  await assert.rejects(skills.smelt_batch.handler({item: 'raw_iron', count: 3, fuel: 'coal', stationary: true}, {
    countItem: name => inventory[name] || 0,
    stationaryGuard: () => () => {},
    prepareFurnace: async () => station,
    smeltItem: async () => { throw new Error('安全反射接管'); },
    async recoverLocalStation() { assert.fail('炉内还有材料时不得挖掉熔炉'); },
  }), /安全反射接管/);
});

test('prepare_bow_arrows uses available non-oak wood and verifies actual inventory', async () => {
  const ctx = makeBowContext({
    inventory: { spruce_log: 4, string: 3, feather: 16, flint: 16 },
  });

  const result = await skills.prepare_bow_arrows.handler({ count: 64, range: 64 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('bow'), 1);
  assert.equal(ctx.countItem('arrow'), 64);
  assert.deepEqual(ctx.mineCalls, []);
  assert.equal(ctx.craftCalls[0].count, 14);
  assert.deepEqual(ctx.craftCalls.map((call) => call.item), [
    'spruce_planks', 'crafting_table', 'stick', 'bow', 'arrow',
  ]);
});

test('prepare_bow_arrows selects a nearby wood species and composes mine_collect', async () => {
  const ctx = makeBowContext({
    inventory: { string: 3, feather: 16, flint: 16 },
    availableLogs: [3],
  });

  const result = await skills.prepare_bow_arrows.handler({ count: 64, range: 32 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.deepEqual(ctx.mineCalls, [{
    id: 'mine_collect',
    args: { block: 'birch_log', count: 4, range: 32 },
  }]);
  assert.equal(ctx.craftCalls[0].count, 14);
  assert.equal(ctx.countItem('bow'), 1);
  assert.equal(ctx.countItem('arrow'), 64);
});

test('prepare_bow_arrows accepts bamboo planks and an existing crafting table', async () => {
  const ctx = makeBowContext({
    inventory: {
      bamboo_planks: 10,
      crafting_table: 1,
      string: 3,
      feather: 16,
      flint: 16,
    },
  });

  const result = await skills.prepare_bow_arrows.handler({ count: 64 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('bow'), 1);
  assert.equal(ctx.countItem('arrow'), 64);
  assert.deepEqual(ctx.craftCalls.map((call) => call.item), ['stick', 'bow', 'arrow']);
});

test('prepare_bow_arrows invokes wood exploration when the initial local scan is empty', async () => {
  const ctx = makeBowContext({ inventory: { string: 3, feather: 16, flint: 16 } });
  const original = ctx.runSkill;
  ctx.runSkill = async (id, args) => {
    assert.equal(args.block, 'wood_log');
    return original(id, { ...args, block: 'spruce_log' });
  };
  assert.equal((await skills.prepare_bow_arrows.handler({ count: 64 }, ctx)).status, 'succeeded');
  assert.equal(ctx.countItem('bow'), 1);
  assert.equal(ctx.countItem('arrow'), 64);
});

test('prepare_bow_arrows fails closed when required arrow materials are missing', async () => {
  const ctx = makeBowContext({ inventory: { string: 3, feather: 15, flint: 16 } });

  await assert.rejects(
    skills.prepare_bow_arrows.handler({ count: 64 }, ctx),
    /还差 1 根羽毛/,
  );
  assert.deepEqual(ctx.craftCalls, []);
  assert.deepEqual(ctx.mineCalls, []);
});

test('prepare_bow_arrows does not craft after its nested collection is interrupted', async () => {
  const ctx = makeBowContext({
    inventory: { string: 3, feather: 16, flint: 16 },
    availableLogs: [2],
    interruptDuringMine: true,
  });

  await assert.rejects(
    skills.prepare_bow_arrows.handler({ count: 64, range: 32 }, ctx),
    /被新的指令打断/,
  );
  assert.deepEqual(ctx.craftCalls, []);
  assert.equal(ctx.mineCalls.length, 1);
});

test('craft_bed delegates placement and orientation to the shared bridge bed helper', async () => {
  const inventory = { white_wool: 3, oak_planks: 3, white_bed: 0 };
  const blocks = new Map();
  const key = (x, y, z) => `${x},${y},${z}`;
  for (let x = -3; x <= 4; x += 1) {
    for (let z = -3; z <= 3; z += 1) blocks.set(key(x, 0, z), { name: 'stone', boundingBox: 'block' });
  }
  const bedPlacements = [];
  const bot = {
    entity: { position: new Vec3(0.5, 1, 0.5) },
    inventory: {
      items: () => Object.entries(inventory)
        .filter(([, count]) => count > 0)
        .map(([name, count]) => ({ name, count })),
    },
    blockAt: (position) => {
      const { x, y, z } = position.floored();
      return blocks.get(key(x, y, z)) || { name: 'air', boundingBox: 'empty' };
    },
  };
  const ctx = {
    bot,
    countItem: (name) => inventory[name] || 0,
    async craftItem({ item }) {
      inventory[item] = (inventory[item] || 0) + 1;
      return `合成 ${item}`;
    },
    async placeBedAt(foot, item) {
      const head = { x: foot.x + 1, y: foot.y, z: foot.z };
      bedPlacements.push({ foot, item });
      blocks.set(key(foot.x, foot.y, foot.z), { name: item, boundingBox: 'empty' });
      blocks.set(key(head.x, head.y, head.z), { name: item, boundingBox: 'empty' });
      inventory[item] -= 1;
      return { foot, head, item };
    },
  };

  const result = await skills.craft_bed.handler({ color: 'white', count: 1, place: true }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(bedPlacements.length, 1);
  assert.equal(bedPlacements[0].item, 'white_bed');
  assert.equal(blocks.get(key(1, 1, 0)).name, 'white_bed');
  assert.equal(blocks.get(key(2, 1, 0)).name, 'white_bed');
});

test('craft_bed converts the missing planks instead of trying to craft logs', async () => {
  const inventory = { white_wool: 3, spruce_planks: 2, spruce_log: 1 };
  const calls = [];
  const ctx = {
    countItem: name => inventory[name] || 0,
    async craftItem({ item, count }) {
      calls.push({ item, count });
      if (item === 'spruce_planks') {
        inventory.spruce_log -= 1;
        inventory.spruce_planks += 4;
      } else {
        assert.equal(item, 'white_bed');
        inventory.spruce_planks -= 3;
        inventory.white_wool -= 3;
        inventory.white_bed = 1;
      }
      return '完成';
    },
  };
  assert.equal((await skills.craft_bed.handler({ count: 1, color: 'white', place: false }, ctx)).status, 'succeeded');
  assert.deepEqual(calls, [{ item: 'spruce_planks', count: 1 }, { item: 'white_bed', count: 1 }]);
});
