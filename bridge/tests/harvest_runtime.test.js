import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import { Vec3 } from 'vec3';
import { guardActionWrites } from '../action_ownership.js';
import { ExecutionController } from '../execution_controller.js';
import { loadSkills } from '../skills/registry.js';
import { syncWindowWithLease, writeWindowClickWithLease } from '../window_sync.js';

const skills = await loadSkills({strict: true});

test('withdraw_items 返回已有目标库存且没有找箱、移动或发包', async () => {
  let reads = 0;
  const unexpected = () => { throw new Error('发生了容器操作'); };
  const result = await skills.withdraw_items.handler({item: 'cobblestone', target: 64}, {
    bot: {openBlock: unexpected, clickWindow: unexpected}, nearbyBlock: unexpected, travelToBlock: unexpected,
    countItem(name) { assert.equal(name, 'cobblestone'); reads += 1; return 64; },
  });
  assert.equal(reads, 1);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.reason, 'inventory_target_met');
  assert.deepEqual(result.data.effects.transfers, []);
});

function runWithdrawal(scenario) {
  const executor = new ExecutionController();
  const bot = new EventEmitter();
  const writes = [];
  const window = {id: 7, type: 'minecraft:generic_9x3', inventoryStart: 27, inventoryEnd: 63,
    slots: Array(63).fill(null), selectedItem: null};
  const newWindow = {...window, slots: Array(63).fill(null)};
  window.slots[0] = {name: 'cobblestone', count: 8};
  window.acceptClick = ({slot}) => {
    if (scenario !== 'missing_destination') window.slots[27] = window.slots[slot];
    window.slots[slot] = null;
    return [slot, 27];
  };
  bot.inventory = {id: 0};
  bot.currentWindow = null;
  bot.supportFeature = () => true;
  bot.activateBlock = async () => {
    bot.currentWindow = window;
    bot.emit('windowOpen', window);
  };
  bot.closeWindow = owner => {
    assert.equal(owner, window);
    bot._client.write('close_window', {windowId: owner.id});
    bot.currentWindow = null;
    bot.emit('windowClose', owner);
  };
  bot.clickWindow = () => assert.fail('取消或未知后不能重发 Mineflayer 点击');
  let clicks = 0;
  bot._client = {write(name, packet) {
    writes.push({name, packet});
    if (name !== 'window_click') return;
    if (packet.stateId !== -1) {
      clicks += 1;
      if (scenario === 'cancel') executor.cancel('withdraw', '停止');
    } else if (clicks && scenario === 'replace') {
      bot.currentWindow = newWindow;
      bot.emit('setWindowItems:7');
    } else if (!clicks || scenario !== 'timeout') bot.emit('setWindowItems:7');
  }};
  guardActionWrites(bot);
  const result = new Promise(resolve => executor.enqueue({id: 'withdraw', onResult: resolve, run: async token => {
    const ctx = {
      bot, actionToken: token,
      nearbyBlock: () => ({name: 'chest', position: new Vec3(1, 10, 0)}),
      travelToBlock: async () => 'reached', countItem: () => 0,
      syncWindow: (opened, timeoutMs) => syncWindowWithLease(bot, opened, token, () => ({}), Math.min(timeoutMs, 10)),
      clickWindowSlot: (opened, slot, mouseButton, mode) => writeWindowClickWithLease(bot, opened, {
        slot, mouseButton, mode, stateId: 50, toNotchSlot: () => ({}), token, wait: async () => {},
      }),
    };
    try {
      return await skills.withdraw_items.handler({item: 'cobblestone', count: 8}, ctx);
    } catch (error) {
      return {status: error.code === 'UNKNOWN_WINDOW_STATE' ? 'unknown' : 'failed', detail: error.message, data: error.data};
    }
  }}));
  return {result, writes, bot, newWindow, businessClicks: () => clicks};
}

test('已发出的单次业务点击取消后只允许关自己的窗口', async () => {
  const fixture = runWithdrawal('cancel');
  const result = await fixture.result;
  assert.equal(result.status, 'cancelled');
  assert.equal(result.data.window_state_unknown, true);
  assert.equal(fixture.businessClicks(), 1);
  assert.deepEqual(fixture.writes.map(({name}) => name), ['window_click', 'window_click', 'close_window']);
  assert.equal(fixture.bot.currentWindow, null);
  assert.equal(fixture.bot.listenerCount('setWindowItems:7'), 0);
});

test('未确认的转移不会重发，新窗口收到旧确认也不算成功或关闭', async () => {
  for (const scenario of ['timeout', 'replace', 'missing_destination']) {
    const fixture = runWithdrawal(scenario);
    const result = await fixture.result;
    assert.equal(result.status, 'unknown', scenario);
    assert.equal(result.data.reason, 'window_state_unknown', scenario);
    assert.deepEqual(result.data.effects.confirmed_transfers, [], scenario);
    assert.equal(fixture.businessClicks(), 1, scenario);
    assert.equal(fixture.bot.listenerCount('setWindowItems:7'), 0, scenario);
    if (scenario === 'replace') {
      assert.equal(fixture.bot.currentWindow, fixture.newWindow);
      assert.ok(fixture.writes.every(({name}) => name !== 'close_window'));
    }
  }
});

test('已有未确认的打开请求时，同类迟到窗口只能清理一次', async () => {
  const controller = new ExecutionController();
  const bot = new EventEmitter();
  let activated = 0, synchronized = 0, closed = 0;
  const window = id => ({id, type: 'minecraft:generic_9x3', inventoryStart: 27, inventoryEnd: 63,
    slots: Array(63).fill(null), selectedItem: null});
  bot.currentWindow = null;
  bot._client = {write() {}};
  bot.closeWindow = target => {
    assert.equal(target, bot.currentWindow);
    closed += 1;
    bot.currentWindow = null;
    bot.emit('windowClose', target);
  };
  const deliver = target => {
    bot.currentWindow = target;
    bot.emit('windowOpen', target);
  };
  bot.activateBlock = async () => {
    activated += 1;
    if (activated === 1) controller.cancel('original', '停止');
    else deliver(window(8));
  };
  guardActionWrites(bot);
  const run = id => new Promise(resolve => controller.enqueue({id, onResult: resolve, run: async token => {
    try {
      return await skills.list_chest.handler({}, {bot, actionToken: token, sessionId: 'session-a',
        nearbyBlock: () => ({name: 'chest', position: new Vec3(1, 10, 0)}), travelToBlock: async () => 'reached',
        syncWindow: async () => { synchronized += 1; }});
    } catch (error) {
      return {status: error.code === 'UNKNOWN_WINDOW_STATE' ? 'unknown' : 'failed', detail: error.message, data: error.data};
    }
  }}));
  assert.equal((await run('original')).status, 'cancelled');
  assert.equal((await run('while_waiting')).status, 'unknown');
  assert.equal(activated, 1);
  deliver(window(7));
  assert.equal((await run('drain')).status, 'unknown');
  assert.equal(activated, 1);
  assert.equal(synchronized, 0);
  assert.equal(closed, 1);
  assert.equal((await run('fresh')).status, 'succeeded');
  assert.equal(activated, 2);
  assert.equal(synchronized, 1);
  assert.equal(closed, 2);
  assert.equal(bot.listenerCount('windowOpen'), 0);
});

test('craft_torch 只确认一处布光时保留制作效果并报告 partial', async () => {
  const building = {torch: 0, stick: 1, coal: 1};
  const placed = new Set();
  const bot = {
    entity: {position: new Vec3(0, 64, 0), yaw: 0},
    blockAt(p) { return {name: p.y === 63 ? 'stone' : placed.has(p.toString()) ? 'torch' : 'air', position: p,
      boundingBox: p.y === 63 ? 'block' : 'empty'}; },
  };
  const result = await skills.craft_torch.handler({count: 4, spacing: 1}, {
    bot, countItem: name => building[name] || 0,
    craftItem: async () => { building.torch += 4; return '合成了火把'; },
    placeBlock: async ({x, y, z}) => {
      if (placed.size) throw new Error('服务器拒绝了放置请求');
      placed.add(new Vec3(x, y, z).toString());
      building.torch -= 1;
    },
  });
  assert.equal(result.status, 'partial');
  assert.deepEqual(result.data.effects, {crafted: 4, placed: 1});
  assert.equal(result.data.continuation.place_remaining, 3);
  assert.equal(result.data.observed.positions.length, 1);
});

function miningWorld(scenario, initial = 0) {
  const bot = new EventEmitter();
  const position = new Vec3(1, 10, 0);
  const clay = {name: 'dirt', position, stateId: 10, canHarvest: () => true};
  const entity = {position: new Vec3(0, 10, 0), onGround: true};
  const drop = id => ({id, name: 'item', position: position.offset(0.5, 0.5, 0.5), getDroppedItem: () => ({name: 'dirt', count: 1})});
  const old = drop(1);
  const fresh = drop(2);
  const other = drop(3);
  let present = true;
  let inventory = initial;
  let pickupCalls = 0;
  Object.assign(bot, {
    entity, entities: {1: old}, game: {dimension: 'overworld'}, health: 20,
    registry: {blocksByName: {dirt: {name: 'dirt', id: 10}}},
    _client: new EventEmitter(),
    findBlocks: () => present ? [position] : [],
    blockAt: () => present ? clay : {name: 'air', stateId: 0, position},
    async dig() {
      present = false;
      bot._client.emit('block_change', {location: position, type: 0});
      bot.emit('itemDrop', fresh);
      bot.emit('itemDrop', other);
      bot.emit('playerCollect', {}, other);
      if (scenario === 'automatic') {
        bot.emit('playerCollect', entity, fresh);
        inventory += 1;
      } else if (scenario === 'disappeared') bot.emit('entityGone', fresh);
    },
  });
  return {
    bot, pickupCalls: () => pickupCalls,
    ctx: {
      bot, countItem: () => inventory, equipToolFor: async () => {},
      collectDrops: async () => {
        pickupCalls += 1;
        if (scenario === 'old') {
          bot.emit('playerCollect', entity, old);
          inventory += 1;
        }
      },
    },
  };
}

test('mine_collect 区分自动入包、本来就在地上的物品、他人拾取和物品消失', async () => {
  for (const scenario of ['automatic', 'old', 'disappeared']) {
    const {bot, ctx, pickupCalls} = miningWorld(scenario);
    const result = await skills.mine_collect.handler({block: 'dirt', count: 1, within_reach: true}, ctx)
      .catch(error => ({status: 'failed', data: error.data}));
    const {observed, effects} = result.data;
    assert.equal(observed.processed[0].confirmed, true, scenario);
    assert.equal(observed.drops.find(drop => drop.entity_id === 3).collector, 'other', scenario);
    assert.equal(bot.listenerCount('playerCollect'), 0, scenario);
    assert.equal(bot.listenerCount('itemDrop'), 0, scenario);
    if (scenario === 'automatic') {
      assert.equal(result.status, 'succeeded');
      assert.deepEqual(effects.collected_near_mined_blocks, {dirt: 1});
      assert.equal(pickupCalls(), 0);
    } else if (scenario === 'old') {
      assert.equal(result.status, 'succeeded');
      assert.deepEqual(effects.collected_preexisting, {dirt: 1});
      assert.deepEqual(effects.collected_near_mined_blocks, {});
    } else {
      assert.equal(result.status, 'failed');
      assert.deepEqual(effects.inventory_net, {dirt: 0});
      assert.deepEqual(effects.collected_near_mined_blocks, {});
    }
  }
});

test('mine_collect 保留总库存语义，additional 选择增量语义', async () => {
  const {ctx} = miningWorld('automatic', 2);
  const total = await skills.mine_collect.handler({block: 'dirt', count: 2, within_reach: true}, ctx);
  assert.equal(total.status, 'succeeded');
  assert.equal(total.data.observed.attempted_blocks, 0);
  assert.equal(total.data.continuation.requirement.mode, 'inventory_total');
  const extra = await skills.mine_collect.handler({block: 'dirt', count: 1, additional: true, within_reach: true}, ctx);
  assert.equal(extra.status, 'succeeded');
  assert.equal(extra.data.observed.inventory.dirt, 3);
  assert.equal(extra.data.effects.inventory_net.dirt, 1);
  assert.deepEqual(extra.data.continuation.requirement, {names: ['dirt'], count: 1, mode: 'additional'});
});

test('mine_collect 换世界时保留旧快照并等待对账', async () => {
  const {bot, ctx} = miningWorld('disappeared');
  bot.world = {};
  ctx.collectDrops = async () => {
    bot.world = {};
    ctx.countItem = () => 64;
  };
  const result = await skills.mine_collect.handler({block: 'dirt', count: 1, within_reach: true}, ctx)
    .catch(error => ({status: error.status, data: error.data}));
  assert.equal(result.status, 'unknown');
  assert.equal(result.data.reason, 'harvest_session_changed');
  assert.equal(result.data.observed.inventory_current, false);
  assert.equal(result.data.effects.inventory_net.dirt, 0);
  assert.equal(bot.listenerCount('itemDrop'), 0);
});

test('strip_mine 遇到同一站位的两个失败方向会停止，地形变化后才重验', async () => {
  const start = new Vec3(0, 10, 0);
  const seen = [];
  const open = new Set();
  const bot = {
    entity: {position: start, onGround: true}, game: {dimension: 'overworld'}, health: 20,
    blockAt(position) {
      const {x, y, z} = position;
      let name = 'air';
      if (y < 10) name = 'stone';
      if (y === 10) {
        if (Math.abs(x) === 2 || Math.abs(z) === 2) {
          if (!(x === 2 && z === 0) && !(x === 0 && z === 2)) name = 'lava';
        } else if (!position.equals(start) && !open.has(position.toString())) name = 'stone';
      }
      return {position, name, boundingBox: name === 'stone' ? 'block' : 'empty', canHarvest: () => true};
    },
    async dig(block) {
      seen.push(block.position.toString());
      throw new Error('服务器没有完成挖掘');
    },
  };
  const ctx = {bot, countItem: () => 0, sleep: async () => {}, equipToolFor: async () => {},
    walkOnce: async (x, y, z) => { bot.entity.position = new Vec3(x, y, z); return 'reached'; }};
  const args = {length: 1, branches: 0, direction: 'east', torchInterval: 0};
  await assert.rejects(skills.strip_mine.handler(args, ctx), error => {
    const failures = error.data.continuation.failed;
    assert.deepEqual(failures.map(failure => [failure.direction, failure.reason]), [['east', 'dig'], ['south', 'dig']]);
    return true;
  });
  assert.deepEqual(seen, ['(1, 10, 0)', '(0, 10, 1)']);
  await assert.rejects(skills.strip_mine.handler(args, ctx), /仍受阻/);
  assert.equal(seen.length, 2);
  open.add('(1, 10, 0)');
  const result = await skills.strip_mine.handler(args, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(result.data.observed.position, {x: 1, y: 10, z: 0});
});
