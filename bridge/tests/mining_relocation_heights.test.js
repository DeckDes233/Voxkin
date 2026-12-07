import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import physicsModule from 'prismarine-physics';
import {Vec3} from 'vec3';
import {walkDryCell} from '../dry_footing.js';
import {skills} from '../skills/exploration.js';

const args = {connected_route: true, covered_escape: true, min_distance: 12, search_surface_bank: false};
const well = {x: 13, y: 53, z: 0};

function dryMiningRoute() {
  const registry = minecraftData('1.21.1');
  const Block = blockFactory('1.21.1');
  const controls = {forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false};
  const edits = new Map();
  const set = (x, y, z, value) => edits.set(new Vec3(x, y, z).toString(), value);
  for (let x = 0; x <= 13; x++) {
    const y = 53 + Math.max(0, Math.min(x - 4, 3));
    for (let dy = 0; dy < 3; dy++) set(x, y + dy, 0, 'air');
  }
  const world = {getBlock(pos) {
    const position = pos.floored();
    const key = position.toString();
    const name = edits.has(key) ? edits.get(key) : 'stone';
    if (!name) return null;
    const block = Block.fromStateId(registry.blocksByName[name].defaultState, 0);
    return Object.assign(block, {position, skyLight: 0});
  }};
  const bot = Object.assign(new EventEmitter(), {
    world, registry, version: '1.21.1', game: {dimension: 'overworld'}, health: 20, food: 15,
    entity: {position: new Vec3(0.5, 53, 0.5), onGround: true, yaw: 0, pitch: 0,
      velocity: new Vec3(0, 0, 0), effects: {}, attributes: {}},
    jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0,
    inventory: {slots: []}, pathfinder: {movements: {}}, blockAt: p => world.getBlock(p),
    setControlState(name, value) { controls[name] = value; },
    async look(yaw, pitch) { Object.assign(bot.entity, {yaw, pitch}); },
    dig() { assert.fail('连通干地换区不会挖掘'); },
  });
  const physics = physicsModule.Physics(registry, world);
  const walked = [];
  const ctx = {bot, nearbyHostiles: () => [],
    sleep: async () => physics.simulatePlayer(new physicsModule.PlayerState(bot, controls), world).apply(bot),
    async walkOnce(x, y, z) {
      for (let from = Math.floor(bot.entity.position.x); from < x;) {
        const step = new Vec3(++from, y, z);
        const result = await walkDryCell(ctx, step, 'overworld');
        walked.push({step, result});
        if (result !== 'reached') return result;
      }
      return 'reached';
    },
  };
  return {bot, ctx, set, walked};
}

const relocate = (ctx, exclusions) => skills.explore_mining_site.handler({...args, ...exclusions}, ctx);
const noCandidate = error => error.data?.relocation?.attempted_positions.length === 0;

test('已确认的旧井底只过滤本层附近，走过干燥台阶才会确认另层新矿区', async () => {
  const {bot, ctx, walked} = dryMiningRoute();
  const result = await relocate(ctx, {avoid_mining_landings: [well]});
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(result.data.relocation.attempted_positions, [{x: 13, y: 56, z: 0}]);
  assert.deepEqual(bot.entity.position.floored(), new Vec3(13, 56, 0));
  assert.ok(bot.entity.position.x - 0.5 >= args.min_distance);
  assert.ok(bot.entity.onGround);
  assert.ok(walked.every(step => step.result === 'reached'));
});

test('通用危险范围跨层保留，矿道排除仍适用于同层及紧邻高度', async () => {
  for (const exclusions of [
    {avoid_positions: [well], avoid_mining_landings: [well]},
    {avoid_mining_landings: [{...well, y: 56}]},
    {avoid_mining_landings: [{...well, y: 57}]},
  ]) {
    const {ctx, walked} = dryMiningRoute();
    await assert.rejects(() => relocate(ctx, exclusions), noCandidate);
    assert.deepEqual(walked, []);
  }
});

test('旧井底分类不会让路线跨过流体、未知支撑或低顶', async () => {
  for (const [y, block] of [[55, 'water'], [55, null], [57, 'stone']]) {
    const {ctx, set, walked} = dryMiningRoute();
    set(12, y, 0, block);
    await assert.rejects(() => relocate(ctx, {avoid_mining_landings: [well]}), noCandidate);
    assert.deepEqual(walked, []);
  }
});

test('另层候选的脚位尚未站稳时不会确认换区', async () => {
  const {bot, ctx} = dryMiningRoute();
  const walkOnce = ctx.walkOnce;
  ctx.walkOnce = async (x, y, z) => {
    const result = await walkOnce(x, y, z);
    if (x === 13) bot.entity.onGround = false;
    return result;
  };
  await assert.rejects(() => relocate(ctx, {avoid_mining_landings: [well]}),
    error => error.data?.relocation?.attempted_positions[0]?.x === 13);
});
