import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import { Vec3 } from 'vec3';
import { runGatheringSegment } from '../directional_exploration.js';
import { findBlocksWithExploration } from '../resource_search.js';
import { skills } from '../skills/exploration.js';

const registry = minecraftData('1.21.1');
const Block = blockFactory('1.21.1');
const args = {direction: {x: 1, z: 0}, distance: 8};

function world() {
  const start = new Vec3(0.5, 64, 0.5);
  const bot = Object.assign(new EventEmitter(), {
    world: {}, game: {dimension: 'overworld'}, registry, health: 20, food: 8, entities: {},
    entity: {position: start.clone(), onGround: true},
    pathfinder: {movements: {allowSprinting: true, canDig: true, allowParkour: true, exclusionAreasStep: []}},
    blockAt(point) {
      const position = point.floored();
      const name = position.y < 64 ? 'stone' : 'air';
      const block = Block.fromStateId(registry.blocksByName[name].defaultState, 0);
      block.position = position;
      return block;
    },
  });
  const measured = {walks: 0, scans: 0, authorizations: 0};
  const observed = new Vec3(9, 64, 0);
  const ctx = {
    bot, sleep: async () => {},
    async walkOnce(x, y, z) {
      measured.walks += 1;
      assert.equal(bot.pathfinder.movements.allowSprinting, false);
      assert.equal(bot.pathfinder.movements.canDig, false);
      assert.equal(bot.pathfinder.movements.allowParkour, false);
      const target = new Vec3(x + 0.5, y, z + 0.5);
      while (target.distanceTo(bot.entity.position) > 0.4) {
        bot.entity.position = bot.entity.position.plus(target.minus(bot.entity.position).normalize().scaled(0.35));
        bot.emit('physicsTick');
      }
      bot.entity.position = target;
      bot.emit('physicsTick');
      return 'reached';
    },
  };
  bot.findBlocks = () => {
    measured.scans += 1;
    return bot.entity.position.distanceTo(start) >= 8 ? [observed] : [];
  };
  const authorize = () => { measured.authorizations += 1; };
  return {bot, ctx, start, observed, measured, authorize};
}

test('低饥饿时短程资源搜索沿共享干路步行并在新位置找到资源', async () => {
  const {bot, ctx, start, observed, measured, authorize} = world();
  ctx.exploreResource = async () => {
    const result = await runGatheringSegment(args, ctx, {authorize});
    assert.equal(result.status, 'succeeded');
    assert.ok(result.observed.direction_projection >= 8);
    return 'reached';
  };
  assert.deepEqual(await findBlocksWithExploration(ctx, 1, 32, 1), [observed]);
  assert.ok(bot.entity.position.distanceTo(start) >= 8);
  assert.ok(measured.walks > 0 && measured.authorizations > 1);
  assert.equal(bot.pathfinder.movements.allowSprinting, true);
  assert.equal(bot.listenerCount('physicsTick'), 0);
});

test('玩家长程探索保留补给门槛，资源搜索收到门槛后不再原地扫描', async () => {
  const {ctx, measured} = world();
  let segments = 0;
  ctx.exploreResource = async () => {
    segments += 1;
    const result = await skills.explore_segment.handler({...args, gathering: true}, ctx);
    assert.equal(result.status, 'blocked');
    return result.reason;
  };
  await assert.rejects(findBlocksWithExploration(ctx, 1, 32, 1), {
    status: 'blocked', data: {reason: 'resources_required', resource_search: {
      steps: 1, outcome: 'resources_required', position: {x: 0.5, y: 64, z: 0.5},
    }},
  });
  assert.equal(segments, 1);
  assert.equal(measured.walks, 0);
  assert.equal(measured.scans, 4);
});

test('资源搜索遇到会话切换立即交还未知结果，跳过旧位置重扫', async () => {
  const {bot, ctx, measured, authorize} = world();
  ctx.walkOnce = async () => {
    measured.walks += 1;
    bot.world = {};
    bot.entity = null;
    return 'stopped';
  };
  ctx.exploreResource = async () => (await runGatheringSegment(args, ctx, {authorize})).status;
  await assert.rejects(findBlocksWithExploration(ctx, 1, 32, 1), {
    code: 'UNKNOWN_TERRAIN', data: {reason: 'navigation_world_changed', resource_search: {steps: 1, outcome: 'unknown'}},
  });
  assert.equal(measured.walks, 1);
  assert.equal(measured.scans, 4);
  assert.equal(bot.listenerCount('physicsTick'), 0);
});

test('低饥饿补给仍在行走前以当前威胁为准', async () => {
  const {ctx, measured} = world();
  let threatened = false;
  const danger = new Error('附近有敌怪');
  danger.data = {reason: 'nearby_hostiles'};
  await assert.rejects(runGatheringSegment(args, ctx, {
    onCandidate: () => { threatened = true; },
    authorize() { if (threatened) throw danger; },
  }), danger);
  assert.equal(measured.walks, 0);
});
