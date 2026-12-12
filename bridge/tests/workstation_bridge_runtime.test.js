import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import {createRequire, registerHooks} from 'node:module';
import test from 'node:test';
import {Vec3} from 'vec3';

const require = createRequire(import.meta.url);
const version = '1.21.1';
const registry = require('prismarine-registry')(version);
const Block = require('prismarine-block')(registry);
const Item = require('prismarine-item')(registry);
const {createWindow} = require('prismarine-windows')(registry);
const {Recipe} = require('prismarine-recipe')(registry);
const {raycast} = require('prismarine-world/src/worldsync.js').prototype;
const makeItem = (name, count = 1) => new Item(registry.itemsByName[name].id, count);

function localWorld() {
  const blocks = new Map();
  const effects = [];
  const origin = new Vec3(0.5, 64, 0.5);
  const inventory = createWindow(0, 'minecraft:inventory', 'inventory');
  for (const [index, [name, count]] of Object.entries([
    ['crafting_table', 1], ['cobblestone', 8], ['raw_iron', 1], ['coal', 1], ['stone_pickaxe', 1],
  ])) inventory.updateSlot(9 + Number(index), makeItem(name, count));

  const blockAt = point => {
    const position = point.floored();
    const name = blocks.get(position.toString()) ?? (position.y < 64 || position.y === 67 ? 'stone' : 'air');
    const block = Block.fromProperties(name, {}, 0);
    block.position = position;
    return block;
  };
  const putBlock = (position, name) => {
    const before = blockAt(position);
    blocks.set(position.toString(), name);
    bot.emit(`blockUpdate:${position}`, before, blockAt(position));
  };
  const pasteInventory = (source, target) => {
    for (let index = 0; index < 36; index += 1) {
      const item = source.slots[source.inventoryStart + index];
      target.updateSlot(target.inventoryStart + index, item ? makeItem(item.name, item.count) : null);
    }
  };
  const bot = Object.assign(new EventEmitter(), {
    version, registry, inventory, blockAt, health: 20, food: 20, oxygenLevel: 20, currentWindow: null,
    _client: new EventEmitter(), game: {dimension: 'overworld'}, players: {}, entities: {},
    entity: {type: 'player', position: origin.clone(), eyeHeight: 1.62, onGround: true},
    world: {getBlock: blockAt, getColumn: () => null, raycast},
    pathfinder: {
      setMovements(movements) { this.movements = movements; },
      stop() {},
      setGoal(goal) { this.goal = goal; },
      async goto() { assert.fail('回归使用当前位置作为转场目标'); },
    },
    tool: {async equipForBlock() { bot.heldItem = inventory.items().find(item => item.name === 'stone_pickaxe'); }},
    loadPlugin() {},
    clearControlStates() {},
    stopDigging() {},
    findBlock: () => null,
    findBlocks: () => [],
    nearestEntity: () => null,
    canSeeBlock: () => true,
    canDigBlock: () => true,
    recipesAll: id => Recipe.find(id, null),
    async equip(item, destination) {
      assert.equal(destination, 'hand');
      this.heldItem = item;
      await this.afterEquip?.();
    },
    async placeBlock(support, face) {
      const target = support.position.plus(face);
      effects.push(['place', this.heldItem.name]);
      putBlock(target, this.heldItem.name);
      inventory.updateSlot(this.heldItem.slot, null);
    },
    async dig(block) {
      effects.push(['dig', block.name]);
      putBlock(block.position, 'air');
      inventory.updateSlot(inventory.firstEmptyInventorySlot(), makeItem(block.name));
    },
    async activateBlock(block) {
      effects.push(['open', block.name]);
      const type = block.name === 'furnace' ? 'minecraft:furnace' : 'minecraft:crafting';
      const window = createWindow(1, type, block.name);
      pasteInventory(inventory, window);
      this.currentWindow = window;
      this.emit('windowOpen', window);
    },
    closeWindow(window) {
      assert.equal(this.currentWindow, window);
      pasteInventory(window, inventory);
      this.currentWindow = null;
      this.emit('windowClose', window);
    },
    supportFeature: feature => registry.supportFeature(feature),
  });

  bot._client.write = (kind, packet) => {
    assert.equal(kind, 'window_click');
    const window = bot.currentWindow || inventory;
    assert.equal(packet.windowId, window.id);
    if (packet.stateId === -1 && packet.slot === -999) {
      bot._client.emit('window_items', {stateId: 1});
      bot.emit(`setWindowItems:${window.id}`);
    } else if (window.type === 'minecraft:crafting' && packet.slot !== 0
        && [1, 2, 3, 4, 6, 7, 8, 9].every(slot => window.slots[slot]?.name === 'cobblestone')) {
      window.updateSlot(0, makeItem('furnace'));
    } else if (window.type === 'minecraft:furnace' && window.slots[0] && window.slots[1]) {
      window.updateSlot(0, null);
      window.updateSlot(1, null);
      window.updateSlot(2, makeItem('iron_ingot'));
      bot._client.emit('craft_progress_bar', {windowId: window.id, property: 0, value: 1400});
    }
  };
  return {bot, effects, origin};
}

test('生产 Bridge 入口用同一动作令牌连接工作台、熔炉、回收和取消', {timeout: 12000}, async (t) => {
  const {bot, effects, origin} = localWorld();
  const mineflayer = require('mineflayer');
  t.mock.method(mineflayer, 'createBot', () => bot);
  const sockets = [];
  class CoreSocket extends EventEmitter {
    static OPEN = 1;
    readyState = CoreSocket.OPEN;
    constructor() {
      super();
      sockets.push(this);
    }
    send(raw) {
      this.emit('sent', JSON.parse(raw));
    }
  }
  // 保留真实入口、执行器和技能，只替换两个外部连接。
  const entry = new URL('../minecraft_bridge.js', import.meta.url);
  const socketKey = 'voxkin.workstation.test.CoreSocket';
  const socketSource = `export default globalThis[Symbol.for(${JSON.stringify(socketKey)})];`;
  const socketModule = `data:text/javascript,${encodeURIComponent(socketSource)}`;
  globalThis[Symbol.for(socketKey)] = CoreSocket;
  const loader = registerHooks({
    resolve(specifier, context, next) {
      if (specifier === 'ws' && context.parentURL === entry.href) return {url: socketModule, shortCircuit: true};
      return next(specifier, context);
    },
  });
  const startTimer = globalThis.setInterval;
  const timers = [];
  t.mock.method(globalThis, 'setInterval', (...args) => {
    const timer = startTimer(...args).unref();
    timers.push(timer);
    return timer;
  });
  t.after(() => timers.forEach(clearInterval));
  const events = ['uncaughtException', 'unhandledRejection', 'SIGINT', 'exit'];
  const originalHandlers = events.map(event => new Set(process.listeners(event)));
  try {
    await import(entry.href);
  } finally {
    loader.deregister();
    delete globalThis[Symbol.for(socketKey)];
    for (const [index, event] of events.entries()) {
      for (const listener of process.listeners(event)) {
        if (!originalHandlers[index].has(listener)) process.off(event, listener);
      }
    }
  }
  const [core] = sockets;
  core.emit('open');
  bot.emit('spawn');
  const send = message => core.emit('message', JSON.stringify(message));
  const action = (id, tool, args) => new Promise(resolve => {
    const onResult = message => {
      if (message.type !== 'action_result' || message.action_id !== id) return;
      core.off('sent', onResult);
      resolve(message);
    };
    core.on('sent', onResult);
    send({type: 'action', action_id: id, tool, arguments: args, goal_id: 'stage:s2'});
  });

  const craft = await action('craft-furnace', 'craft', {item: 'furnace', count: 1});
  assert.equal(craft.status, 'succeeded', craft.detail);
  assert.equal(craft.data.observation.nearby_owned_crafting_table, true);
  assert.equal(craft.data.observation.inventory.furnace, 1);
  assert.equal(bot.currentWindow, null);

  const initialWorld = bot.world;
  let observation;
  core.on('sent', message => { if (message.type === 'state') observation = message.data; });
  bot.world = {...initialWorld};
  send({type: 'state_request'});
  assert.equal(observation.nearby_owned_crafting_table, false);
  bot.world = initialWorld;

  const smelt = await action('smelt-iron', 'smelt', {item: 'raw_iron', count: 1, stationary: true});
  assert.equal(smelt.status, 'succeeded', smelt.detail);
  assert.equal(smelt.data.observation.nearby_owned_furnace, true);
  assert.equal(smelt.data.observation.inventory.iron_ingot, 1);
  assert.equal(smelt.data.furnace_batches[0].owned, true);
  assert.deepEqual(effects, [
    ['place', 'crafting_table'], ['open', 'crafting_table'], ['place', 'furnace'], ['open', 'furnace'],
  ]);

  const leave = await action('leave-worksite', 'goto', {x: origin.x, y: origin.y, z: origin.z});
  assert.equal(leave.status, 'succeeded', leave.detail);
  assert.equal(leave.data.observation.nearby_owned_crafting_table, false);
  assert.equal(leave.data.observation.nearby_owned_furnace, false);
  assert.equal(leave.data.observation.inventory.crafting_table, 1);
  assert.equal(leave.data.observation.inventory.furnace, 1);
  assert.deepEqual(effects.slice(4), [['open', 'furnace'], ['dig', 'furnace'], ['dig', 'crafting_table']]);

  bot.afterEquip = async () => send({type: 'action_cancel', action_id: 'cancel-before-place'});
  const cancelled = await action('cancel-before-place', 'smelt', {item: 'raw_iron', count: 1, stationary: true});
  assert.equal(cancelled.status, 'cancelled', cancelled.detail);
  assert.equal(cancelled.data.observation.inventory.furnace, 1);
  assert.equal(effects.length, 7);

  bot.afterEquip = async () => { bot.world = {...initialWorld}; };
  const changedWorld = await action('world-change-before-place', 'smelt', {item: 'raw_iron', count: 1, stationary: true});
  assert.equal(changedWorld.status, 'failed', changedWorld.detail);
  assert.equal(changedWorld.data.observation.inventory.furnace, 1);
  assert.equal(effects.length, 7);
});
