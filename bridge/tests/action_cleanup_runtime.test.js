import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { setImmediate as nextTurn, setTimeout as wait } from 'node:timers/promises';
import test from 'node:test';
import pathfinder from 'mineflayer-pathfinder';
import createRegistry from 'prismarine-registry';
import blockFactory from 'prismarine-block';
import physicsModule from 'prismarine-physics';
import { Vec3 } from 'vec3';
import installInventory from 'mineflayer/lib/plugins/inventory.js';
import installInventoryConvenience from 'mineflayer/lib/plugins/simple_inventory.js';

import { currentOwner, guardActionWrites, runWithOwner } from '../action_ownership.js';
import { ExecutionController } from '../execution_controller.js';
import { navigationPathfinderPlugin, runNavigationGoal } from '../navigation_session.js';
import { stopPathfinderAndClearGoal } from '../pathfinder_control.js';
import { WindowTransaction } from '../window_transaction.js';

function inventoryBot() {
  const packets = [];
  const bot = new EventEmitter();
  const registry = createRegistry('1.21.1');
  Object.assign(bot, {
    registry,
    version: '1.21.1',
    supportFeature: name => registry.supportFeature(name),
    entity: {yaw: 0, pitch: 0},
    _client: Object.assign(new EventEmitter(), {
      write: (type, packet) => packets.push({type, ...packet}),
    }),
  });
  installInventory(bot, {});
  installInventoryConvenience(bot);
  return {bot, packets, registry};
}

test('取消时按 Mineflayer 1.21.1 的实际协议收盾，收盾后才开始下一动作', async () => {
  const {bot, packets, registry} = inventoryBot();
  bot.inventory.updateSlot(45, {name: 'shield', type: registry.itemsByName.shield.id, count: 1});
  guardActionWrites(bot);

  const queue = new ExecutionController();
  const holding = new Promise(resolve => queue.enqueue({
    id: 'raised-shield',
    run: async token => {
      bot.activateItem(true);
      await token.wait(1000);
    },
    onResult: resolve,
  }));
  queue.cancel('raised-shield');

  const next = await new Promise(resolve => queue.enqueue({
    id: 'next-owner',
    run() {
      assert.equal(bot.usingHeldItem, false);
      assert.deepEqual(packets.map(packet => [packet.type, packet.hand ?? packet.status]), [
        ['use_item', 1],
        ['block_dig', 5],
      ]);
      return {status: 'succeeded'};
    },
    onResult: resolve,
  }));
  assert.equal((await holding).status, 'cancelled');
  assert.equal(next.status, 'succeeded', next.detail);
});

test('取消蓄弓只切槽，死亡或手部物品被替换时交权不发旧包', async () => {
  for (const mode of ['switch-slot', 'dead', 'replaced']) {
    const {bot, packets, registry} = inventoryBot();
    bot.inventory.updateSlot(bot.QUICK_BAR_START, {name: 'bow', type: registry.itemsByName.bow.id, count: 1});
    bot.setQuickBarSlot(0);
    packets.length = 0;
    guardActionWrites(bot);

    const queue = new ExecutionController();
    const drawing = new Promise(resolve => queue.enqueue({
      id: 'drawn-bow',
      run: async token => {
        bot.activateItem();
        await token.wait(1000);
      },
      onResult: resolve,
    }));
    if (mode === 'replaced') {
      bot.inventory.updateSlot(bot.QUICK_BAR_START, {name: 'bow', type: registry.itemsByName.bow.id, count: 1});
    }
    const status = mode === 'dead' ? 'dead' : 'cancelled';
    queue.cancel('drawn-bow', '停止射击', status);
    assert.equal((await drawing).status, status);
    assert.deepEqual(packets.map(packet => packet.type), mode === 'switch-slot'
      ? ['use_item', 'held_item_slot']
      : ['use_item']);
    if (mode === 'switch-slot') assert.equal(packets.at(-1).slotId, 1);
  }
});

test('第一个容器请求取消后按清理窗口交权', async t => {
  t.mock.timers.enable({apis: ['setTimeout', 'Date']});
  const bot = new EventEmitter();
  const packets = [];
  bot.currentWindow = null;
  bot._client = Object.assign(new EventEmitter(), {write: type => packets.push(type)});
  bot.activateBlock = () => bot._client.write('block_place');
  guardActionWrites(bot);

  const queue = new ExecutionController();
  const opening = new Promise(resolve => queue.enqueue({
    id: 'open-container',
    run: token => WindowTransaction.openBlock({bot, actionToken: token}, {}, () => true),
    onCancel: (_reason, _status, token) => {
      for (const cleanup of token.cancelHooks ?? []) cleanup();
    },
    onResult: resolve,
  }));
  let handedOff = false;
  queue.enqueue({
    id: 'next-owner',
    run: () => {
      handedOff = true;
      return {status: 'succeeded'};
    },
  });
  queue.cancel('open-container');
  t.mock.timers.tick(149);
  await nextTurn();
  assert.equal(handedOff, false);
  t.mock.timers.tick(2);
  await nextTurn();
  const handedOffInWindow = handedOff;

  t.mock.timers.tick(2_000);
  assert.equal((await opening).status, 'cancelled');
  assert.equal(handedOffInWindow, true);
  for (const event of ['windowOpen', 'windowClose', 'end', 'respawn']) {
    assert.equal(bot.listenerCount(event), 0, event);
  }
  assert.deepEqual(packets, ['block_place']);
});

test('真实 pathfinder 的旧挖掘在装备未确认时被取消，下一条路仍能到达', async () => {
  const {bot, packets, registry} = inventoryBot();
  const Block = blockFactory('1.21.1');
  const world = {
    getBlock(point) {
      const position = point.floored();
      const name = position.y < 64 ? 'stone' : 'air';
      const block = Block.fromStateId(registry.blocksByName[name].defaultState, 0);
      block.position = position;
      return block;
    },
  };
  const controlState = {forward:false, back:false, left:false, right:false, jump:false, sprint:false, sneak:false};
  const equip = Promise.withResolvers();
  let equipping = false;
  Object.assign(bot, {
    world, game: {dimension: 'overworld'}, controlState, entities: {}, food: 20,
    entity: {position:new Vec3(0.5, 64, 0.5), velocity:new Vec3(0, 0, 0), onGround:true,
      yaw:0, pitch:0, eyeHeight:1.62, effects:{}, attributes:{}},
    physics: physicsModule.Physics(registry, world),
    equip() { equipping = true; return equip.promise; },
    async dig() { bot._client.write('block_dig', {status: 0}); },
    stopDigging() {},
    blockAt: point => world.getBlock(point),
    setControlState: (name, active) => { controlState[name] = active; },
    clearControlStates: () => { for (const name of Object.keys(controlState)) controlState[name] = false; },
    async look(yaw, pitch) { Object.assign(bot.entity, {yaw, pitch}); },
  });
  const pickaxe = registry.itemsByName.wooden_pickaxe;
  bot.inventory.updateSlot(bot.QUICK_BAR_START, {name:pickaxe.name, type:pickaxe.id, count:1});
  let now = 0;
  navigationPathfinderPlugin(pathfinder.pathfinder, {now:() => now, currentOwner, runWithOwner})(bot);
  guardActionWrites(bot);
  const digging = new pathfinder.goals.GoalBlock(1, 64, 0);
  const walking = new pathfinder.goals.GoalBlock(3, 64, 0);
  const getPathTo = bot.pathfinder.getPathTo;
  // 给原版插件一条需要挖方块的路径，其他路线继续使用实际 A*。
  bot.pathfinder.getPathTo = (moves, goal, ...args) => goal === digging
    ? {status:'success', path:[{x:1.5, y:64, z:0.5, toBreak:[{x:1,y:63,z:0}], toPlace:[]}]}
    : getPathTo(moves, goal, ...args);
  const controller = new ExecutionController();
  const original = new Promise(resolve => controller.enqueue({
    id: 'old-path',
    run: token => runNavigationGoal(bot, digging, 2000, {token}),
    onCancel: () => stopPathfinderAndClearGoal(bot.pathfinder),
    onResult: resolve,
  }));
  bot.emit('physicsTick');
  assert.equal(equipping, true);
  assert.equal(bot.pathfinder.isMining(), true);
  controller.cancel('old-path');
  const destination = new Vec3(3, 64, 0);
  let walked = false;
  const replacement = new Promise(resolve => controller.enqueue({
    id: 'new-path',
    run: async token => {
      await runNavigationGoal(bot, walking, 2000, {token, verify:() => bot.entity.position.floored().equals(destination)});
      return {status:'succeeded'};
    },
    onResult: result => { walked = true; resolve(result); },
  }));
  // 先让新工作入队，再投递旧插件的异步装备回执。
  await Promise.race([original, wait(10)]);
  equip.resolve();
  assert.equal((await original).status, 'cancelled');
  await nextTurn();
  assert.equal(bot.pathfinder.isMining(), false);

  for (let step = 0; step < 100 && !walked; step++) {
    now += 50;
    bot.physics.simulatePlayer(new physicsModule.PlayerState(bot, controlState), world).apply(bot);
    bot.emit('physicsTick');
    await nextTurn();
  }
  assert.equal((await replacement).status, 'succeeded');
  assert.deepEqual(bot.entity.position.floored(), destination);
  assert.deepEqual(packets, []);
});
