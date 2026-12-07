import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import physicsModule from 'prismarine-physics';
import {Vec3} from 'vec3';
import {walkDryCell} from '../dry_footing.js';
import {skills} from '../skills/gather.js';
import {createObservation} from '../world_observation.js';

const origin = {x: 50, y: 51, z: 236};
const northStep = {x: 50, y: 52, z: 235};
const northAnchor = {x: 50, y: 53, z: 234};
const vec = ({x, y, z}) => new Vec3(x, y, z);
const key = (x, y, z) => new Vec3(x, y, z).toString();

function miningWorld() {
  const registry = minecraftData('1.21.1');
  const Block = blockFactory('1.21.1');
  const edits = new Map();
  const writes = [];
  const controls = {forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false};
  const set = (x, y, z, block) => edits.set(key(x, y, z), block);
  for (const {x, y, z} of [origin, northStep, northAnchor]) {
    for (let dy = 0; dy < 3; dy++) set(x, y + dy, z, 'air');
  }
  set(51, 50, 236, 'water');
  set(49, 51, 237, 'water');
  set(50, 51, 238, 'water');
  const world = {
    getBlock(point) {
      const position = point.floored();
      const id = position.toString();
      const name = edits.has(id) ? edits.get(id) : 'andesite';
      if (!name) return null;
      const block = Block.fromStateId(registry.blocksByName[name].defaultState, 0);
      Object.assign(block, {position, skyLight: 0});
      return block;
    },
    raycast() { return null; },
  };
  const bot = Object.assign(new EventEmitter(), {
    world, registry, version: '1.21.1', game: {dimension: 'overworld'}, health: 20, food: 15,
    entity: {position: new Vec3(50.49981856404852, 51, 236.7), onGround: true, velocity: new Vec3(0, 0, 0),
      width: 0.6, height: 1.8, eyeHeight: 1.62, yaw: 0, pitch: 0, effects: {}, attributes: {}},
    jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0,
    inventory: {slots: []}, entities: {}, blockAt: p => world.getBlock(p),
    heldItem: {name: 'stone_pickaxe', type: registry.itemsByName.stone_pickaxe.id},
    setControlState(name, value) { writes.push(['control', name, value]); controls[name] = value; },
    async look(yaw, pitch) { writes.push(['look']); Object.assign(bot.entity, {yaw, pitch}); },
    async dig(block) { writes.push(['dig', block.position.toString()]); edits.set(block.position.toString(), 'air'); },
  });
  const physics = physicsModule.Physics(registry, world);
  const ctx = {bot, countItem: () => 0, equipToolFor: async () => {},
    sleep: async () => physics.simulatePlayer(new physicsModule.PlayerState(bot, controls), world).apply(bot)};
  return {bot, ctx, writes, controls, set};
}

function observe(bot, executor = {}) {
  return createObservation(bot, {ready: true, executor, makeVec: (x, y, z) => new Vec3(x, y, z)}).overworld_mining_exits;
}

test('生产观察只读报告四向横移和实走可达的向上回程', async () => {
  const {bot, ctx, writes, controls} = miningWorld();
  const exits = observe(bot);
  assert.deepEqual(exits.origin, origin);
  assert.deepEqual(exits.candidates.map(({direction, feasible, loaded, reason}) => [direction, feasible, loaded, reason]), [
    ['south', false, true, 'water'], ['west', false, true, 'water'],
    ['north', false, true, 'up_stair_support'], ['east', false, true, 'unsafe_support'],
  ]);
  assert.deepEqual(exits.candidates.find(row => row.direction === 'north').up_step, northStep);
  assert.deepEqual(exits.retreat, {position: northAnchor, path: [origin, northStep, northAnchor]});
  assert.deepEqual(writes, []);
  for (const position of exits.retreat.path.slice(1)) {
    assert.equal(await walkDryCell(ctx, vec(position), 'overworld'), 'reached');
    assert.deepEqual(bot.entity.position.floored(), vec(position));
  }
  assert.equal(writes.some(([type]) => type === 'dig'), false);
  assert.equal(Boolean(controls.forward || controls.jump), false);
});

test('观察省略忙碌时的出口，方块未知时保留未知并拒绝横挖', async () => {
  const {bot, ctx, writes, set} = miningWorld();
  assert.equal(observe(bot, {active_action_id: 'mining'}), undefined);
  assert.equal(observe(bot, {safety_handoff_pending: true}), undefined);
  assert.equal(observe(bot, {safety_active: true}), undefined);
  for (const [x, z] of [[51, 236], [49, 236], [50, 235], [50, 237]]) set(x, 50, z, null);
  const exits = observe(bot);
  assert.ok(exits.candidates.every(row => !row.feasible && !row.loaded && row.reason === 'unknown_terrain'));
  assert.deepEqual(writes, []);
  const mine = () => skills.strip_mine.handler({direction: 'west', length: 1, branches: 0, torchInterval: 0, covered_only: true}, ctx);
  await assert.rejects(mine, error => error.data.mining_exit.reason === 'unknown_terrain');
  assert.deepEqual(writes, []);
});

test('真实横移入口保留向上回程支撑，并使用重新观测到的干燥平路', async () => {
  const {bot, ctx, writes, set} = miningWorld();
  const mine = direction => skills.strip_mine.handler({direction, length: 1, branches: 0, torchInterval: 0, covered_only: true}, ctx);
  await assert.rejects(() => mine('north'), error => error.data.mining_exit.reason === 'up_stair_support');
  assert.deepEqual(writes, []);
  set(49, 51, 237, 'andesite');
  const west = observe(bot).candidates.find(row => row.direction === 'west');
  assert.equal(west.feasible, true);
  assert.equal(west.requires_dig, true);
  assert.equal((await mine('west')).status, 'succeeded');
  assert.deepEqual(writes.filter(([type]) => type === 'dig'), [['dig', key(49, 52, 236)], ['dig', key(49, 51, 236)]]);
  assert.deepEqual(bot.entity.position.floored(), new Vec3(49, 51, 236));
  assert.equal(bot.blockAt(new Vec3(50, 51, 235)).name, 'andesite');
});
