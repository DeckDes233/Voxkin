import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import pathfinder from 'mineflayer-pathfinder';
import {Vec3} from 'vec3';
import {navigationPathfinderPlugin} from '../navigation_session.js';
import {FollowMotion} from '../pathfinder_control.js';

function setup() {
  const bot = Object.assign(new EventEmitter(), {
    game: {dimension: 'overworld'},
    registry: minecraftData('1.21.1'),
    entity: {position: new Vec3(0.5, 64, 0.5), velocity: new Vec3(0, 0, 0)},
    clearControlStates() {},
    setControlState() {},
  });
  navigationPathfinderPlugin(pathfinder.pathfinder)(bot);
  const movements = bot.pathfinder.movements;
  const target = {position: new Vec3(4.5, 64, 0.5)};
  const follow = new FollowMotion(bot, 2);
  return {bot, target, follow, movements};
}

test('接管路径显式关闭冲刺时旧跟随不会恢复冲刺', async () => {
  const {bot, target, follow, movements} = setup();
  const original = Object.getOwnPropertyDescriptor(movements, 'allowSprinting');
  await follow.update(target);
  assert.equal(original.value, true);
  assert.equal(movements.allowSprinting, false);

  movements.allowSprinting = false;
  const replacement = new pathfinder.goals.GoalNear(8, 64, 0, 0);
  bot.pathfinder.setGoal(replacement);
  await follow.update(target);
  follow.stop();

  assert.equal(bot.pathfinder.goal, replacement);
  assert.equal(bot.pathfinder.movements, movements);
  assert.equal(movements.allowSprinting, false);
  assert.deepEqual(Object.getOwnPropertyDescriptor(movements, 'allowSprinting'), {...original, value: false});
  bot.pathfinder.setGoal(null);
});

test('跟随反复换权后还原冲刺属性并释放监听器', async () => {
  const {bot, target, follow, movements} = setup();
  const original = Object.getOwnPropertyDescriptor(movements, 'allowSprinting');
  const listenerCount = bot.listenerCount('goal_updated');
  for (let cycle = 0; cycle < 2; cycle++) {
    await follow.update(target);
    assert.equal(movements.allowSprinting, false);
    const replacement = new pathfinder.goals.GoalNear(8, 64, 0, 0);
    bot.pathfinder.setGoal(replacement);
    assert.deepEqual(Object.getOwnPropertyDescriptor(movements, 'allowSprinting'), original);
    assert.equal(bot.listenerCount('goal_updated'), listenerCount);
    await follow.update(target);
    assert.equal(bot.pathfinder.goal, replacement);
    bot.pathfinder.setGoal(null);
  }
});

test('跟随安装目标抛错后释放冲刺属性和跟随监听器', async () => {
  const {bot, target, follow, movements} = setup();
  const original = Object.getOwnPropertyDescriptor(movements, 'allowSprinting');
  const goalListeners = bot.listenerCount('goal_updated');
  const blockListeners = bot.listenerCount('blockUpdate');
  const error = new Error('目标未安装完');
  bot.once('goal_updated', () => { throw error; });
  await assert.rejects(follow.update(target), error);
  assert.equal(bot.pathfinder.goal, null);
  assert.deepEqual(Object.getOwnPropertyDescriptor(movements, 'allowSprinting'), original);
  assert.equal(bot.listenerCount('goal_updated'), goalListeners);
  assert.equal(bot.listenerCount('blockUpdate'), blockListeners);
});

test('跟随可在冲刺配置不可改写时沿用现有配置', async () => {
  const {bot, target, follow, movements} = setup();
  Object.defineProperty(movements, 'allowSprinting', {configurable: false, writable: false, value: true});
  const original = Object.getOwnPropertyDescriptor(movements, 'allowSprinting');
  await follow.update(target);
  assert.ok(bot.pathfinder.goal);
  assert.equal(movements.allowSprinting, true);
  follow.stop();
  assert.equal(bot.pathfinder.goal, null);
  assert.deepEqual(Object.getOwnPropertyDescriptor(movements, 'allowSprinting'), original);
});
