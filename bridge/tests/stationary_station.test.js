import assert from 'node:assert/strict';
import test from 'node:test';
import {createRequire} from 'node:module';
import {Vec3} from 'vec3';
import {coveredWorkFooting, openStationSite, pinnedStation, stationarySites} from '../stationary_station.js';

const require = createRequire(import.meta.url);
const Block = require('prismarine-block')('1.21.1');
const WorldSync = require('prismarine-world/src/worldsync.js');

function tunnel() {
  const feet = new Vec3(-35.643913544872255, 70, 122.500114337676);
  const blocks = new Map([
    ['-36,70,122', 'air'], ['-36,71,122', 'air'], ['-36,69,122', 'dirt'], ['-36,72,122', 'dirt'],
    ['-35,69,122', 'air'], ['-35,70,122', 'air'], ['-35,68,122', 'stone'],
    ['-34,69,122', 'air'], ['-34,70,122', 'air'], ['-34,68,122', 'stone'],
  ]);
  const key = p => [p.x, p.y, p.z].join(',');
  const blockAt = p => {
    const location = p.floored();
    const name = blocks.get(key(location));
    const block = Block.fromProperties(name ?? 'stone', {}, 0);
    block.position = location;
    return block;
  };
  const placements = [];
  const bot = {
    entity: {position: feet.clone(), eyeHeight: 1.62, onGround: true},
    game: {dimension: 'overworld'},
    world: {getBlock: blockAt, raycast: WorldSync.prototype.raycast},
    blockAt,
    inventory: {items: () => [{name: 'furnace'}]},
    async equip(item, slot) {
      assert.equal(slot, 'hand');
      this.heldItem = item;
    },
    async placeBlock(support, face) {
      placements.push([support.position, face]);
      blocks.set(key(support.position.plus(face)), this.heldItem.name);
    },
  };
  return {bot, blocks, placements, feet};
}

test('a supported dry step one level below the stationary player supplies a verified furnace face', async () => {
  const {bot, placements, feet} = tunnel();
  assert.equal(coveredWorkFooting(bot), true);
  const expected = new Vec3(-35, 68, 122);
  assert.deepEqual(stationarySites(bot).placement.position, expected);
  const result = await openStationSite(bot, 'furnace', () => {});
  assert.equal(result.placed, true);
  assert.deepEqual(placements, [[expected, new Vec3(0, 1, 0)]]);
  assert.deepEqual(pinnedStation(bot, result.station, 'furnace').position, expected.offset(0, 1, 0));
  assert.deepEqual(bot.entity.position, feet);
});

test('a changed support after tool equip never receives a placement packet', async () => {
  const {bot, blocks, placements} = tunnel();
  bot.equip = async () => blocks.set('-35,68,122', 'water');
  await assert.rejects(openStationSite(bot, 'furnace', () => {}), /放置面发生变化/);
  assert.deepEqual(placements, []);
});

test('local placement aborts on safety interruption before mutating the world', async () => {
  const {bot, placements} = tunnel();
  let cancelled = false;
  bot.equip = async () => { cancelled = true; };
  const guard = () => { if (cancelled) throw new Error('安全反射接管'); };
  await assert.rejects(openStationSite(bot, 'furnace', guard), /安全反射接管/);
  assert.deepEqual(placements, []);
});

test('native local placement rechecks safety after turning toward the support', async () => {
  const {bot, placements} = tunnel();
  let cancelled = false;
  bot._placeBlockWithOptions = () => assert.fail('视角异步完成后已被接管');
  bot.lookAt = async () => { cancelled = true; };
  const guard = () => { if (cancelled) throw new Error('安全反射接管'); };
  await assert.rejects(openStationSite(bot, 'furnace', guard), /安全反射接管/);
  assert.deepEqual(placements, []);
});

test('stationary sites are not offered under unsupported or non-covering blocks', () => {
  const {bot, blocks} = tunnel();
  blocks.set('-36,72,122', 'gravel');
  assert.deepEqual(stationarySites(bot), {});
  blocks.set('-36,72,122', 'dirt');
  bot.entity.onGround = false;
  assert.deepEqual(stationarySites(bot), {});
});
