import assert from 'node:assert/strict';
import test from 'node:test';
import { Vec3 } from 'vec3';
import { collectedEntityLabel, droppedItemName, inspectResourceSites } from '../resource_sites.js';

test('拾取包可包含经验球，日志保留实体类别，物品验收只看实际掉落物', () => {
  const orb = { id: 33, name: 'experience_orb', getDroppedItem: () => null };
  const rod = { id: 34, name: 'item', getDroppedItem: () => ({name: 'blaze_rod'}) };
  const pending = { id: 35, name: 'item', getDroppedItem: () => null };
  assert.equal(collectedEntityLabel(orb), '经验球');
  assert.equal(droppedItemName(orb), '');
  assert.equal(collectedEntityLabel(rod), 'blaze_rod');
  assert.equal(collectedEntityLabel(pending), 'item #35');
});

test('带砂砾时才观察可放置的地面，缺少支撑时返回空', () => {
  let stock = [], ground = true;
  const bot = {game: {dimension: 'overworld'}, entity: {position: new Vec3(0.5, 64, 0.5)},
    world: {raycast(eye, direction, range) {
      return {position: eye.plus(direction.scaled(range)).floored(), face: 1};
    }},
    inventory: {items: () => stock}, blockAt(p) {
      const solid = ground && p.y < 64;
      return {name: solid ? 'stone' : 'air', boundingBox: solid ? 'block' : 'empty', position: p};
    }};
  assert.equal(inspectResourceSites(bot).gravel_worksite, undefined);
  stock = [{name: 'gravel', count: 3}];
  const site = inspectResourceSites(bot).gravel_worksite;
  assert.equal(site.kind, 'open_ground');
  assert.equal(Math.abs(site.x) + Math.abs(site.z), 1);
  assert.equal(site.y, 64);
  ground = false;
  assert.equal(inspectResourceSites(bot).gravel_worksite, null);
  stock.push({name: 'flint', count: 16});
  assert.equal(inspectResourceSites(bot).gravel_worksite, undefined);
});

test('有树苗才观察附近种植位置，排除营地和低顶', () => {
  const origin = new Vec3(0, 64, 0);
  let low = false;
  const bot = {entity: {position: origin}, game: {dimension: 'overworld'}, time: {isDay: true},
    inventory: {items: () => [{name: 'oak_sapling'}]}, blockAt(p) {
      const solid = p.y < 64 || low && p.y === 67;
      return {name: solid ? 'grass_block' : 'air', boundingBox: solid ? 'block' : 'empty', skyLight: 15};
    }};
  assert.deepEqual(inspectResourceSites(bot).oak_planting_site, {x: 2, y: 64, z: 0});
  assert.equal(inspectResourceSites(bot, {position: origin}).oak_planting_site, undefined);
  low = true;
  assert.equal(inspectResourceSites(bot).oak_planting_site, undefined);
});

test('ranged supplies only include item drops on dry ground nearby', () => {
  const drop = (name, x, y = 64) => ({
    name: 'item', position: new Vec3(x, y, 0), getDroppedItem: () => ({ name }),
  });
  const bot = {
    game: { dimension: 'overworld' },
    entity: { position: new Vec3(0, 64, 0) },
    entities: [drop('bow', 2), drop('arrow', 3), drop('string', 4), drop('arrow', 2, 60), drop('feather', 7)],
    blockAt(p) {
      if (p.x === 3 && p.y === 64) return { name: 'water', boundingBox: 'empty' };
      if (p.y === 63) return { name: 'grass_block', boundingBox: 'block' };
      return { name: 'air', boundingBox: 'empty' };
    },
  };

  assert.deepEqual(inspectResourceSites(bot).ranged_drops, ['bow', 'string']);
});

test('复活装备只上报看得见、同层短路有连续干地的真实掉落物', () => {
  const drop = (name, x, z) => ({name: 'item', position: new Vec3(x, 64.1, z), getDroppedItem: () => ({name})});
  const bot = {game: {dimension: 'overworld'}, entity: {position: new Vec3(0.5, 64, 0.5)},
    entities: [drop('diamond_sword', 2.5, 0.5), drop('shield', -2.5, 0.5), drop('iron_pickaxe', 0.5, 3.5),
      {...drop('netherite_sword', 0.5, 1.5), isValid: false}],
    world: {raycast: (_eye, ray) => ray.z > 0.5 ? {name: 'stone'} : null},
    blockAt(p) {
      if (p.y === 63 && p.x === -1) return {name: 'lava', boundingBox: 'empty'};
      return p.y === 63 ? {name: 'stone', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'};
    }};
  assert.deepEqual(inspectResourceSites(bot).gear_drops, ['diamond_sword']);
});

test('burst observations reuse only positions and refresh on movement, new sessions and direct skill reads', () => {
  const position = new Vec3(1, 64, 0);
  const block = { name: 'hay_block', position };
  let scans = 0;
  const bot = { game: { dimension: 'overworld' }, entity: { position: new Vec3(0, 64, 0) }, entities: {},
    registry: { blocksByName: { hay_block: { name: 'hay_block', id: 1 } } },
    findBlocks: () => { scans++; return [position]; }, blockAt: () => block };
  assert.equal(inspectResourceSites(bot, null, 'a').hay.length, 1);
  block.name = 'air';
  bot.entities = { 1: { name: 'iron_golem', position } };
  for (let i = 0; i < 100; i++) {
    const observed = inspectResourceSites(bot, null, 'a');
    assert.equal(observed.hay.length, 0);
    assert.equal(observed.golems.length, 1);
  }
  assert.equal(scans, 1);
  bot.entity.position.x += 4;
  inspectResourceSites(bot, null, 'a');
  inspectResourceSites(bot, null, 'b');
  inspectResourceSites(bot);
  assert.equal(scans, 4);
});

test('resource sites require village evidence for chests and beds, protect shelter, and accept hay elsewhere', () => {
  const blocks = [
    { name: 'chest', id: 1, position: new Vec3(20, 64, 0) },
    { name: 'chest', id: 1, position: new Vec3(0, 64, 0) },
    { name: 'hay_block', id: 2, position: new Vec3(5, 64, 0) },
    { name: 'red_bed', id: 3, position: new Vec3(20, 64, 1), getProperties: () => ({ part: 'foot', occupied: false }) },
    { name: 'red_bed', id: 3, position: new Vec3(20, 64, 2), getProperties: () => ({ part: 'head', occupied: false }) },
    { name: 'red_bed', id: 3, position: new Vec3(20, 64, 3), getProperties: () => ({ part: 'foot', occupied: true }) },
  ];
  const bot = { game: { dimension: 'overworld' }, entity: { position: new Vec3(0, 64, 0) }, entities: {},
    registry: { blocksByName: Object.fromEntries(blocks.map(b => [b.name, b])) },
    findBlocks: () => blocks.map(b => b.position), blockAt: p => blocks.find(b => b.position.equals(p)) };
  let result = inspectResourceSites(bot);
  assert.equal(result.chests.length, 0);
  assert.equal(result.beds.length, 0);
  assert.ok(result.sleep_bed);
  assert.equal(result.hay.length, 1);
  bot.entities = { 4: { name: 'villager', position: new Vec3(20, 64, 0) } };
  result = inspectResourceSites(bot, { position: new Vec3(0, 63, 0) });
  assert.deepEqual(result.chests.map(p => p.x), [20]);
  assert.equal(result.beds.length, 1);
  assert.equal(result.hay.length, 1);
  assert.equal(result.village_evidence, true);
  bot.game.dimension = 'the_nether';
  assert.equal(inspectResourceSites(bot).hay.length, 0);
});
