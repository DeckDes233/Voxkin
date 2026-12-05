import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import goto from 'mineflayer-pathfinder/lib/goto.js';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import WorldSync from 'prismarine-world/src/worldsync.js';
import { Vec3 } from 'vec3';
import { BlockReachGoal, FollowMotion, blockInReach, gotoUntilInventoryGain, gotoWithTimeout, pathfinderGoalPosition, stopPathfinderAndClearGoal, travelCompletionGoals, waitForInventoryGain } from '../pathfinder_control.js';

test('an empty path cannot report arrival eight blocks away', async () => {
  const pathfinder = { goto: async () => {} };
  const goal = { isEnd: p => p.x === 8 };
  await assert.rejects(gotoWithTimeout(pathfinder, goal, 50, '', () => ({ floored: () => ({ x: 0 }) })), { name: 'NoPath' });
  await gotoWithTimeout(pathfinder, goal, 50, '', () => ({ floored: () => ({ x: 8 }) }));
});

test('指定三维坐标时，站在出口下方同列不能结束寻路', async () => {
  const target = [126, 72, 93, 2];
  const strictGoals = travelCompletionGoals(...target, false);
  const [, horizontal] = travelCompletionGoals(...target, true);
  const pathfinder = {goto: async () => {}};
  const below = new Vec3(126.33, 55, 93.50);

  assert.equal(strictGoals.length, 1);
  assert.equal(horizontal.isEnd(below.floored()), true);
  await assert.rejects(gotoWithTimeout(pathfinder, strictGoals[0], 50, '', () => below), {name: 'NoPath'});
  await gotoWithTimeout(pathfinder, strictGoals[0], 50, '', () => new Vec3(126.5, 72, 93.5));
});

test('精确地面出口拒绝相邻的台阶', async () => {
  const [goal] = travelCompletionGoals(-9, 79, 96, 0, false);
  const pathfinder = {goto: async () => {}};
  await assert.rejects(gotoWithTimeout(pathfinder, goal, 50, '', () => new Vec3(-8.7, 78, 96.5)), {name: 'NoPath'});
  await gotoWithTimeout(pathfinder, goal, 50, '', () => new Vec3(-8.7, 79, 96.5));
});

test('半砖上的实际脚位能通过通行格验收，悬空与错层仍会拒绝', async () => {
  const pathfinder = {goto: async () => {}};
  const goal = {isEnd: p => p.equals(new Vec3(2, 64, -3))};
  const bot = {entity: {position: new Vec3(2.5, 63.5, -2.5), onGround: true},
    blockAt: () => ({shapes: [[0, 0, 0, 1, 0.5, 1]]})};
  await gotoWithTimeout(pathfinder, goal, 50, '', () => pathfinderGoalPosition(bot, goal));
  bot.entity.onGround = false;
  await assert.rejects(gotoWithTimeout(pathfinder, goal, 50, '', () => pathfinderGoalPosition(bot, goal)), {name: 'NoPath'});
  bot.entity.onGround = true;
  bot.entity.position.y = 63;
  await assert.rejects(gotoWithTimeout(pathfinder, goal, 50, '', () => pathfinderGoalPosition(bot, goal)), {name: 'NoPath'});
});

test('Java 1.21.1 从实际眼高计算矿石可见面，隔墙与超距站位不验收', () => {
  const data = minecraftData('1.21.1'), Block = blockFactory('1.21.1');
  const stand = new Vec3(0, 64, 0), orePosition = new Vec3(0, 70, 0);
  let covered = false;
  const world = {raycast: WorldSync.prototype.raycast, getBlock(point) {
    const p = point.floored();
    const name = p.equals(orePosition) ? 'iron_ore' : covered && p.y === 67 ? 'stone' : 'air';
    const block = Block.fromStateId(data.blocksByName[name].defaultState, 0);
    block.position = p;
    return block;
  }};
  const bot = {world, entity: {position: stand.offset(0.5, 0, 0.5), eyeHeight: 1.62}};
  const ore = world.getBlock(orePosition), goal = new BlockReachGoal(bot, ore);

  assert.equal(goal.isEnd(stand), true);
  assert.equal(blockInReach(bot, ore), true);
  assert.equal(goal.isEnd(stand.offset(0, -1, 0)), false);
  covered = true;
  assert.equal(goal.isEnd(stand), false);
  assert.equal(blockInReach(bot, ore), false);
});

function makePathfinder(bot) {
  return {
    goal: null,
    stopping: false,
    stop() { this.stopping = true; },
    setGoal(goal) {
      this.goal = goal;
      bot.emit('goal_updated', goal);
      if (this.stopping) {
        this.stopping = false;
        this.goal = null;
        bot.emit('path_stop');
      }
    },
    goto(goal) { return goto(bot, goal); },
  };
}

test('跟随在真实间距满足时停住，微小移动不会反复设置路径', async () => {
  const bot = new EventEmitter();
  bot.entity = {position: new Vec3(0.5, 64, 0.5), yaw: 0, pitch: 0, eyeHeight: 1.62};
  bot.pathfinder = makePathfinder(bot);
  bot.pathfinder.movements = {allowSprinting: false};
  bot.pathfinder.isMoving = () => true;
  const originalSet = bot.pathfinder.setGoal.bind(bot.pathfinder);
  const calls = [], looks = [];
  bot.pathfinder.setGoal = (goal, dynamic) => {
    calls.push({goal, dynamic});
    originalSet(goal);
  };
  bot.look = async (yaw, pitch) => {
    looks.push(yaw);
    Object.assign(bot.entity, {yaw, pitch});
  };
  const target = {position: new Vec3(15.5, 64, 0.5)};
  const follow = new FollowMotion(bot, 2);
  await follow.update(target, 100);
  const first = bot.pathfinder.goal;
  assert.equal(calls[0].dynamic, true);
  assert.equal(bot.pathfinder.movements.allowSprinting, true);
  assert.equal(looks.length, 0);
  target.position.x += 1;
  assert.equal(first.hasChanged(), false);
  target.position.x += 2;
  assert.equal(first.hasChanged(), true);
  await follow.update(target, 200);
  assert.equal(bot.pathfinder.goal, first);
  assert.equal(calls.length, 1);
  bot.pathfinder.isMoving = () => false;
  bot.emit('blockUpdate', {type: 1}, {type: 0, position: new Vec3(1, 64, 1)});
  assert.equal(first.hasChanged(), true);
  assert.equal(first.hasChanged(), false);
  let hardStops = 0;
  const originalStop = bot.pathfinder.stop.bind(bot.pathfinder);
  bot.pathfinder.stop = () => { hardStops++; originalStop(); };
  bot.entity.position = new Vec3(16.4, 64, 0.5);
  await follow.update(target, 300);
  assert.equal(bot.pathfinder.goal, null);
  assert.equal(bot.pathfinder.stopping, false);
  assert.equal(bot.pathfinder.movements.allowSprinting, false);
  assert.equal(hardStops, 0);
  assert.ok(Math.abs(looks.at(-1)) <= Math.PI / 12 + 1e-8);
  target.position.x += 0.4;
  await follow.update(target, 400);
  assert.equal(calls.length, 2);
  target.position.x += 1;
  await follow.update(target, 500);
  assert.equal(calls.length, 3);
  const takeover = {owner: 'safety'};
  bot.pathfinder.setGoal(takeover);
  await follow.update(target, 600);
  follow.stop();
  assert.equal(bot.pathfinder.goal, takeover);
  assert.equal(bot.listenerCount('blockUpdate'), 0);
});

test('空路线结束会释放旧目标，不留下一条失效的寻路', async () => {
  const events = new EventEmitter();
  const pathfinder = events.pathfinder = makePathfinder(events);
  const goal = {isEnd: () => false};
  const movement = gotoWithTimeout(pathfinder, goal, 500, '', () => new Vec3(0, 64, 0));
  events.emit('path_update', {path: [], status: 'noPath'});
  await assert.rejects(movement, {name: 'NoPath'});
  assert.equal(pathfinder.goal, null);
  assert.equal(events.listenerCount('path_update'), 0);
});

test('寻路超时清空 goal、结束真实 goto 监听器，并允许后续寻路', async () => {
  const bot = new EventEmitter();
  bot.pathfinder = makePathfinder(bot);
  await assert.rejects(gotoWithTimeout(bot.pathfinder, {}, 10), { name: 'CollectTimeout' });
  assert.equal(bot.pathfinder.goal, null);
  assert.equal(bot.pathfinder.stopping, false);
  assert.equal(bot.listenerCount('goal_updated'), 0);
  const next = gotoWithTimeout(bot.pathfinder, {}, 1000);
  bot.emit('goal_reached');
  await next;
  assert.equal(bot.listenerCount('goal_updated'), 0);
});

test('先调用 stop() 会让紧随其后的撤退 goto 收到 PathStopped', async () => {
  const bot = new EventEmitter();
  bot.pathfinder = makePathfinder(bot);

  bot.pathfinder.stop();

  await assert.rejects(bot.pathfinder.goto({ id: 'retreat' }), { name: 'PathStopped' });
  assert.equal(bot.pathfinder.stopping, false);
  assert.equal(bot.listenerCount('path_stop'), 0);
});

test('清除软停止标志后撤退 goto 可启动并到达路点', async () => {
  const bot = new EventEmitter();
  bot.pathfinder = makePathfinder(bot);

  bot.pathfinder.stop();
  assert.equal(stopPathfinderAndClearGoal(bot.pathfinder), true);
  const retreat = bot.pathfinder.goto({ id: 'retreat' });
  bot.emit('goal_reached');

  await retreat;
  assert.equal(bot.pathfinder.stopping, false);
  assert.equal(bot.listenerCount('path_stop'), 0);
});

test('服务器槽位确认拾取后结束真实 goto；拾取动画或其他槽变动均不会提前结束', async () => {
  const bot = new EventEmitter();
  bot.pathfinder = makePathfinder(bot);
  const inventory = new EventEmitter();
  const goal = {};
  let rawIron = 0;
  const walking = gotoUntilInventoryGain(bot.pathfinder, goal, inventory, () => rawIron > 0,
    () => false, () => gotoWithTimeout(bot.pathfinder, goal, 500));
  bot.emit('playerCollect');
  inventory.emit('updateSlot', 1);
  assert.equal(bot.pathfinder.goal, goal);
  rawIron = 1;
  inventory.emit('updateSlot', 2);
  assert.equal(bot.pathfinder.goal, null);
  await walking;
  assert.equal(inventory.listenerCount('updateSlot'), 0);
  assert.equal(bot.listenerCount('goal_updated'), 0);
});

test('真正走不到会继续报错，取消后新目标不会被库存更新清掉', async () => {
  const bot = new EventEmitter();
  bot.pathfinder = makePathfinder(bot);
  const inventory = new EventEmitter();
  const first = {};
  await assert.rejects(gotoUntilInventoryGain(bot.pathfinder, first, inventory, () => false,
    () => false, () => gotoWithTimeout(bot.pathfinder, first, 10)), {name: 'CollectTimeout'});
  const second = {};
  const safer = {};
  let cancelled = false, gained = false;
  const active = gotoUntilInventoryGain(bot.pathfinder, second, inventory, () => gained,
    () => cancelled, () => gotoWithTimeout(bot.pathfinder, second, 500));
  cancelled = true;
  bot.pathfinder.setGoal(safer);
  gained = true;
  inventory.emit('updateSlot', 1);
  await assert.rejects(active, {name: 'GoalChanged'});
  assert.equal(bot.pathfinder.goal, safer);
  assert.equal(inventory.listenerCount('updateSlot'), 0);
});

test('在目标点听候库存增量，有确认或取消即释放监听', async () => {
  const inventory = new EventEmitter();
  let gained = false;
  const first = waitForInventoryGain(inventory, () => gained, 500);
  gained = true;
  inventory.emit('updateSlot', 1);
  await first;
  assert.equal(inventory.listenerCount('updateSlot'), 0);
  const token = {cancelled: false};
  const second = waitForInventoryGain(inventory, () => false, 500, token);
  for (const cancel of token.cancelHooks) cancel();
  await second;
  assert.equal(token.cancelHooks.size, 0);
  assert.equal(inventory.listenerCount('updateSlot'), 0);
});
