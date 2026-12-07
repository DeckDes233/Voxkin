import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import test from 'node:test';
import {Vec3} from 'vec3';
import {
  furnaceFuelPlan, furnaceHasContents, nearbyOwnedFurnace, ownedFurnaceWork, ownsFurnace, recordOwnedFurnaceWork,
  rememberOwnedFurnace, safeFurnaceRecoveryFooting, shouldPackFurnace, smeltInWindow, withFurnaceWindow,
} from '../furnace_work.js';

function fixture() {
  const bot = new EventEmitter();
  const block = {name: 'furnace', position: new Vec3(1, 64, 0)};
  const ids = {mutton: 1, raw_iron: 2, coal: 3};
  const stock = {mutton: 4, raw_iron: 1, coal: 1};
  const outputs = {mutton: 'cooked_mutton', raw_iron: 'iron_ingot'};
  const events = [];
  let input = null, fuel = null, output = null;
  let burning = 0, cooking = 0, windowId = 0;
  bot.inventory = {items: () => Object.entries(stock).filter(([, count]) => count > 0)
    .map(([name, count]) => ({name, count, type: ids[name]}))};
  bot.registry = {
    itemsByName: Object.fromEntries(Object.entries(ids).map(([name, id]) => [name, {id}])),
    items: Object.fromEntries(Object.entries(ids).map(([name, id]) => [id, {name}])),
  };
  bot.world = {};
  bot.game = {dimension: 'overworld'};
  bot.entity = {position: new Vec3(0.5, 64, 0.5), eyeHeight: 1.62};
  bot.blockAt = () => block;
  bot.canSeeBlock = () => true;
  bot._client = new EventEmitter();
  const loadWindow = window => {
    window.slots = [input, fuel, output, ...bot.inventory.items(), ...Array(36).fill(null)].slice(0, 39);
  };
  bot.currentWindow = null;
  bot.activateBlock = async location => {
    assert.equal(location, block);
    const window = {id: ++windowId, type: 'minecraft:furnace', inventoryStart: 3, inventoryEnd: 39,
      selectedItem: null, items: () => window.slots.slice(3).filter(Boolean)};
    loadWindow(window);
    bot.currentWindow = window;
    bot._client.emit('craft_progress_bar', {windowId, property: 0, value: burning});
    // 即使其他窗口上的旧数据迟到，计时只收当前这台窗口的回执。
    bot._client.emit('craft_progress_bar', {windowId: windowId + 100, property: 0, value: 1600});
    bot.emit('windowOpen', window);
  };
  bot.closeWindow = window => {
    assert.equal(bot.currentWindow, window);
    bot.currentWindow = null;
  };
  const ctx = {
    bot,
    syncWindow: async window => assert.equal(bot.currentWindow, window),
    clickWindowSlot: async (window, slot, button, mode) => {
      assert.equal(bot.currentWindow, window);
      const item = window.slots[slot];
      if (mode === 1) {
        assert.equal(slot, 2);
        window.slots[window.slots.findIndex((item, index) => index >= 3 && !item)] = item;
        window.slots[slot] = null;
      } else if (!window.selectedItem) {
        window.selectedItem = item;
        window.slots[slot] = null;
      } else {
        const held = window.selectedItem;
        const count = button === 1 ? 1 : held.count;
        window.slots[slot] = {...held, count: (item?.count || 0) + count};
        window.selectedItem = held.count > count ? {...held, count: held.count - count} : null;
      }
      if (window.selectedItem) return;
      const newStock = Object.fromEntries(Object.keys(stock).map(name => [name, 0]));
      for (const {name, count} of window.items()) newStock[name] = (newStock[name] || 0) + count;
      const [newInput, newFuel, newOutput] = window.slots;
      if (newInput && (newInput.count - (input?.count || 0)) > 0) {
        events.push(['input', newInput.name, newInput.count - (input?.count || 0)]);
      }
      if (newFuel && (newFuel.count - (fuel?.count || 0)) > 0) {
        events.push(['fuel', newFuel.name, newFuel.count - (fuel?.count || 0)]);
      }
      if (output && !newOutput) events.push(['output', output.name, output.count]);
      Object.assign(stock, newStock);
      [input, fuel, output] = [newInput, newFuel, newOutput];
    },
  };
  const open = work => withFurnaceWindow(bot, block, work, ctx);
  const wait = async ms => {
    for (let step = 0; step < ms / 50; step++) {
      if (burning) burning--;
      if (!burning && input && fuel) {
        burning = 1600;
        if (!--fuel.count) fuel = null;
      }
      if (!input || !burning) continue;
      if (++cooking !== 200) continue;
      output = {name: outputs[input.name], count: (output?.count || 0) + 1};
      if (!--input.count) input = null;
      cooking = 0;
    }
    if (bot.currentWindow) loadWindow(bot.currentWindow);
    bot._client.emit('craft_progress_bar', {windowId, property: 0, value: burning});
  };
  const run = (inputName, count, options = {}) => open((furnace, readHeat) =>
    smeltInWindow(bot, furnace, {
      inputName, outputName: outputs[inputName], count, preferred: 'coal',
      ownedStation: ownsFurnace(bot, block), readHeat, verify: () => {}, wait, ...options,
    }));
  return {bot, block, stock, events, run, wait, open};
}

test('raw furnace packets allow four mutton and one iron on one coal across separate windows', async () => {
  const {bot, block, stock, events, run, wait} = fixture();
  rememberOwnedFurnace(bot, block);
  const food = await run('mutton', 4);
  assert.deepEqual(food.fuel_added, {item: 'coal', count: 1});
  assert.equal(food.heat_ticks, 0);
  await wait(1600);
  assert.equal(nearbyOwnedFurnace(bot), block);
  const ore = await run('raw_iron', 1);
  assert.ok(ore.heat_ticks >= 700);
  assert.equal(ore.fuel_added, null);
  assert.deepEqual(stock, {mutton: 0, raw_iron: 0, coal: 0, cooked_mutton: 4, iron_ingot: 1});
  assert.deepEqual(events.filter(ev => ev[0] === 'fuel'), [['fuel', 'coal', 1]]);
  assert.equal(bot._client.listenerCount('craft_progress_bar'), 0);
  assert.equal(bot.currentWindow, null);
  assert.equal(shouldPackFurnace('eat_if_hungry'), false);
  assert.equal(shouldPackFurnace('smelt_batch'), false);
  assert.equal(shouldPackFurnace('collect_flint'), true);
});

test('an interrupted batch leaves its physical input and resumes without adding it twice', async () => {
  const {bot, block, stock, events, run, open} = fixture();
  rememberOwnedFurnace(bot, block);
  await assert.rejects(run('mutton', 4, {wait: async () => { throw new Error('中断'); }}), /中断/);
  const hasInput = await open(window => furnaceHasContents(window));
  assert.equal(hasInput, true);
  assert.equal(stock.mutton, 0);
  await assert.rejects(run('raw_iron', 1), /熔炉内仍有别的材料/);
  assert.equal(stock.raw_iron, 1);
  assert.deepEqual(events, [['input', 'mutton', 4], ['fuel', 'coal', 1]]);
  await run('mutton', 4);
  assert.equal(stock.cooked_mutton, 4);
  assert.deepEqual(events, [['input', 'mutton', 4], ['fuel', 'coal', 1], ['output', 'cooked_mutton', 4]]);
  assert.equal(bot._client.listenerCount('craft_progress_bar'), 0);
});

test('recovering an interrupted iron batch consumes only the existing furnace contents', async () => {
  const {bot, block, stock, events, run, wait, open} = fixture();
  rememberOwnedFurnace(bot, block);
  const observe = () => recordOwnedFurnaceWork(bot, block, bot.currentWindow, 'raw_iron', 'iron_ingot');
  await assert.rejects(run('raw_iron', 1, {verify: observe, wait: async () => { throw new Error('中断'); }}), /中断/);
  assert.equal(stock.raw_iron, 0);
  assert.deepEqual(ownedFurnaceWork(bot, block), {item: 'raw_iron', count: 1, position: {x: 1, y: 64, z: 0}});
  await wait(10000);
  await run('raw_iron', 1, {recoverOwned: true, verify: observe});
  await open(observe);
  assert.equal(ownedFurnaceWork(bot, block), null);
  assert.equal(stock.iron_ingot, 1);
  assert.deepEqual(events, [['input', 'raw_iron', 1], ['fuel', 'coal', 1], ['output', 'iron_ingot', 1]]);

  stock.raw_iron = 1;
  await assert.rejects(run('raw_iron', 1, {recoverOwned: true}), /没有可回收/);
  assert.equal(stock.raw_iron, 1);
  assert.equal(events.length, 3);
});

test('furnace ownership survives lit changes and unload but not a replacement, another world or a blocked view', () => {
  const {bot, block} = fixture();
  rememberOwnedFurnace(bot, block);
  const event = `blockUpdate:${block.position}`;
  bot.emit(event, block, {...block, lit: true});
  bot.emit(event, block, null);
  assert.equal(nearbyOwnedFurnace(bot), block);
  bot.canSeeBlock = () => false;
  assert.equal(nearbyOwnedFurnace(bot), null);
  bot.canSeeBlock = () => true;
  const world = bot.world;
  bot.world = {};
  assert.equal(nearbyOwnedFurnace(bot), null);
  bot.world = world;
  bot.emit(event, block, {name: 'air'});
  assert.equal(nearbyOwnedFurnace(bot), null);
  assert.equal(bot.listenerCount(event), 0);
});

test('count exact extra fuel, honor a queued stack and reject mismatched partial fuel before it is used', () => {
  const coal = {name: 'coal', count: 1, type: 3};
  assert.deepEqual(furnaceFuelPlan([], 1, 240, null), {item: null, add: 0});
  assert.deepEqual(furnaceFuelPlan([coal], 8, 600, null), {item: coal, add: 1});
  assert.deepEqual(furnaceFuelPlan([], 8, 0, coal), {item: null, add: 0});
  assert.equal(furnaceFuelPlan([coal], 4, 0, {name: 'oak_planks', count: 1}, 'coal'), null);
  assert.equal(furnaceFuelPlan([], 1, 50, null), null);
});

test('leave an owned furnace intact when it supports the bot or borders fluid', () => {
  const {bot, block} = fixture();
  bot.blockAt = () => ({name: 'air'});
  assert.equal(safeFurnaceRecoveryFooting(bot, block), true);
  bot.entity.position = new Vec3(0.85, 65, 0.5);
  assert.equal(safeFurnaceRecoveryFooting(bot, block), false);
  bot.entity.position = new Vec3(0.5, 64, 0.5);
  bot.blockAt = position => ({name: position.x === 2 ? 'lava' : 'air'});
  assert.equal(safeFurnaceRecoveryFooting(bot, block), false);
  bot.blockAt = position => position.x === 2 ? null : {name: 'air'};
  assert.equal(safeFurnaceRecoveryFooting(bot, block), false);
});
