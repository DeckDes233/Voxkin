import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import { Vec3 } from 'vec3';
import { ExecutionController } from '../execution_controller.js';
import { installBridgeSessionLifecycle } from '../session_lifecycle.js';
import { validateActionState } from '../action_response.js';
import { isAutomaticCombatTarget, RANGED_THREATS, assessCombatEncounter } from '../combat_encounter.js';
import { WindowTransaction } from '../window_transaction.js';
import { skills as storage } from '../skills/storage.js';
import { skills as craft } from '../skills/craft.js';
import { estimateStronghold } from '../skills/end.js';
import { skills as nether } from '../skills/nether.js';
import { runCombatSession } from '../combat_session.js';
import { isOverworldSpiderThreat } from '../local_reflex.js';

const cycle = () => new Promise(resolve => setImmediate(resolve));

test('结果投递挂起时优先避险动作仍能开始', async () => {
  const resultDelivery = Promise.withResolvers();
  const executor = new ExecutionController();
  const next = [];
  try {
    executor.enqueue({id: 'finished', run: () => ({status: 'succeeded'}), onResult: () => resultDelivery.promise});
    await cycle();
    executor.enqueue({id: 'escape', kind: 'safety', run: () => {
      next.push('escape');
      return {status: 'succeeded'};
    }});
    await cycle();
    assert.deepEqual(next, ['escape']);
  } finally {
    resultDelivery.resolve();
  }
});

test('停止指令不能重新授予已死亡动作关闭窗口的权限', async () => {
  const ended = Promise.withResolvers();
  const unwind = Promise.withResolvers();
  const executor = new ExecutionController();
  const window = {id: 3};
  let canCleanup;
  executor.enqueue({
    id: 'craft',
    async run(token) {
      token.claimWindow(window);
      await unwind.promise;
      canCleanup = token.canCleanup(window);
      return {status: 'succeeded'};
    },
    onResult: ended.resolve,
  });
  executor.block('dead', '角色已死亡');
  executor.stop('玩家停止');
  unwind.resolve();
  assert.equal((await ended.promise).status, 'dead');
  assert.equal(canCleanup, false);
});

test('已确认回执在结果回调失败后仍提供结构化效果和续办依据', async () => {
  const executor = new ExecutionController();
  const effects = {transfers: [{item: 'iron_ingot', moved: 3}]};
  const continuation = {reconcile: 'inventory_and_container'};
  executor.enqueue({
    id: 'store',
    run: () => ({status: 'partial', reason: 'capacity', effects, continuation}),
    onResult() { throw new Error('网络已断开'); },
  });
  await cycle();
  assert.deepEqual(executor.status('store').data, {reason: 'capacity', effects, continuation});
});

test('观察版本字段不能把布尔值当作已观察的版本', () => {
  const current = {sessionId: 'world', revision: 1, ready: true};
  assert.equal(validateActionState({session_id: 'world', state_revision: 1}, current), null);
  assert.equal(validateActionState({session_id: 'world', state_revision: true}, current)?.status, 'blocked');
});

test('已断开的客户端迟到的生命周期事件不改变当前会话', () => {
  const bot = new EventEmitter();
  const client = new EventEmitter();
  let version = 0;
  let identity = {sessionId: 'old', revision: 5};
  let respawns = 0;
  installBridgeSessionLifecycle({
    bot, client,
    getIdentity: () => identity,
    setIdentity: next => { identity = next; },
    createSessionId: () => 'generated-' + ++version,
    isDeathPending: () => false,
    onRespawn: () => { respawns++; },
  });
  bot.emit('spawn');
  bot.emit('end');
  client.emit('respawn', {});
  bot.emit('death');
  assert.equal(respawns, 0);
  assert.deepEqual(identity, {sessionId: 'generated-2', revision: 0});
});
function item(name, count, variant) {
  return {name, count, stackSize: 64, ...(variant ? {components: [{type: 'custom_name', data: variant}]} : {})};
}

function chestFixture() {
  const window = {
    id: 12,
    type: 'minecraft:generic_9x3',
    slots: Array(63).fill(null),
    inventoryStart: 27,
    inventoryEnd: 63,
    selectedItem: null,
  };
  const calls = [];
  const chest = {name: 'chest', position: new Vec3(1, 64, 0)};
  const bot = {
    currentWindow: null,
    async openBlock() {
      calls.push('open');
      bot.currentWindow = window;
      return window;
    },
    closeWindow() { bot.currentWindow = null; },
  };
  const compatible = (left, right) => left.name === right.name &&
    JSON.stringify(left.components) === JSON.stringify(right.components);
  const ctx = {
    bot,
    nearbyBlock: () => chest,
    travelToBlock: async () => 'reached',
    countItem: name => window.slots.slice(27).reduce((sum, stack) => sum + (stack?.name === name ? stack.count : 0), 0),
    syncWindow: async () => true,
    async clickWindowSlot(_window, slot, _button, mode) {
      calls.push(slot);
      assert.equal(mode, 1);
      const source = window.slots[slot];
      const targetSlots = slot < 27 ? window.slots.slice(27) : window.slots.slice(0, 27);
      const offset = slot < 27 ? 27 : 0;
      for (const [index, target] of targetSlots.entries()) {
        if (target && !compatible(source, target)) continue;
        const moved = Math.min(source.count, 64 - (target?.count || 0));
        if (moved <= 0) continue;
        window.slots[offset + index] = {...source, count: (target?.count || 0) + moved};
        source.count -= moved;
        if (!source.count) {
          window.slots[slot] = null;
          break;
        }
      }
    },
  };
  return {window, ctx, calls};
}

test('箱内多叠同种物品的剩余空间都能被利用', async () => {
  const {window, ctx} = chestFixture();
  window.slots.fill(item('dirt', 64), 0, 27);
  window.slots[0] = item('cobblestone', 32);
  window.slots[1] = item('cobblestone', 32);
  window.slots[27] = item('cobblestone', 64);
  const result = await storage.store_items.handler({item: 'cobblestone', count: 64}, ctx);
  assert.equal(result.status, 'succeeded', result.detail);
  assert.equal(result.data.observed.container.cobblestone, 128);
});

test('首个同名堆叠无法合并时仍搬运可以合并的另一堆', async () => {
  const {window, ctx} = chestFixture();
  window.slots.fill(item('dirt', 64), 0, 27);
  window.slots[0] = item('cobblestone', 60);
  window.slots[27] = item('cobblestone', 4, '纪念品');
  window.slots[28] = item('cobblestone', 4);
  const transaction = await WindowTransaction.open(ctx, ctx.bot.openBlock);
  const moved = await transaction.transferExact('cobblestone', 4, 'deposit');
  assert.equal(moved, 4);
  assert.equal(window.slots[27].count, 4);
});

test('窗口状态未知的回执仍标明需要核对的窗口编号', async () => {
  const {window, ctx} = chestFixture();
  window.slots[27] = item('cobblestone', 1);
  ctx.clickWindowSlot = async () => { throw new Error('点击后失去连接'); };
  const transaction = await WindowTransaction.open(ctx, ctx.bot.openBlock);
  await assert.rejects(transaction.transferExact('cobblestone', 1, 'deposit'), {
    code: 'UNKNOWN_WINDOW_STATE',
    data: {reason: 'window_state_unknown', window_state_unknown: true,
      observed: {window_id: 12, pending_click: {window_id: 12, slot: 27, button: 0, mode: 1}}, effects: {confirmed_transfers: []},
      continuation: {reconcile: 'inventory_and_container'}},
  });
});

test('库存检查点无法移走超过目标的物品时报告受阻', async () => {
  const {window, ctx} = chestFixture();
  window.slots[0] = item('cobblestone', 5);
  window.slots.fill(item('dirt', 64), 27);
  const result = await storage.checkpoint_stock.handler({items: {cobblestone: 3}, mode: 'store'}, ctx);
  assert.equal(result.status, 'blocked');
  assert.match(result.detail, /多出 2 个/);
  assert.equal(result.data.observed.container.cobblestone, 5);
});

test('库存检查点拒绝拼错的模式且不打开箱子', async () => {
  const {ctx, calls} = chestFixture();
  await assert.rejects(storage.checkpoint_stock.handler({items: {cobblestone: 3}, mode: 'reprot'}, ctx), /模式/);
  assert.deepEqual(calls, []);
});

test('第二炉失败时回执保留已经取出的第一炉结果', async () => {
  let iron = 0;
  const first = {position: {x: 1, y: 64, z: 0}, owned: true};
  const ctx = {
    bot: {inventory: {items: () => []}},
    countItem: name => name === 'iron_ingot' ? iron : 0,
    prepareFurnace: async () => ({}),
    async smeltItem({count}) {
      if (iron) throw Object.assign(new Error('第二炉中断'), {status: 'cancelled'});
      iron += count;
      return {detail: '已取出', ...first};
    },
  };
  await assert.rejects(craft.smelt_batch.handler({item: 'raw_iron', count: 9}, ctx), {
    message: '第二炉中断', status: 'cancelled', data: {furnace_batches: [first]},
  });
});

test('预警会计入 Java 版 1.21.1 的试炼远程敌怪', () => {
  const position = new Vec3(3, 64, 0);
  const entities = [{id: 1, name: 'bogged', position}, {id: 2, name: 'breeze', position}];
  const assessed = assessCombatEncounter({entities, origin: new Vec3(0, 64, 0), health: 9});
  assert.ok(entities.every(entity => isAutomaticCombatTarget(entity) && RANGED_THREATS.has(entity.name)));
  assert.equal(assessed.threats.length, 2);
  assert.equal(assessed.should_retreat, true);
});

test('要塞定位优先采用接近垂直的两次投掷', () => {
  const result = estimateStronghold([
    {x: 0, z: 0, dx: 1, dz: 0},
    {x: 100, z: 10, dx: -10, dz: -1.5},
    {x: 20, z: -20, dx: 0, dz: 1},
  ]);
  assert.deepEqual([result.x, result.z, result.angle_deg], [20, 0, 90]);
});

test('下界坐标换算在两个方向都保留指定高度', async () => {
  const bot = {entity: {position: new Vec3(0, 64, 0)}, game: {dimension: 'overworld'}};
  const result = await nether.nether_travel.handler({mode: 'convert', x: -120, y: 70, z: 32}, {bot});
  assert.match(result.detail, /主世界 \(-120, 70, 32\) 对应下界 \(-15, 70, 4\)/);
  assert.match(result.detail, /下界 \(-120, 70, 32\) 反算回主世界是 \(-960, 70, 256\)/);
});

test('与锚点水平重合但楼层不同仍按已记录高度找门', async () => {
  const bot = {entity: {position: new Vec3(0, 15, 0)}, game: {dimension: 'the_nether'}};
  const door = {name: 'nether_portal', position: new Vec3(0, 60, 0)};
  bot.blockAt = position => bot.entity.position.y >= 58 && position.equals(door.position) ? door : null;
  const visited = [];
  const result = await nether.nether_travel.handler({
    mode: 'exit', radius: 4, portal_hint: {
      source: {dimension: 'minecraft:overworld', position: new Vec3(0, 64, 0), observed: 'nether_portal_block'},
      target: {dimension: 'minecraft:the_nether', position: new Vec3(0, 60, 0), observed: 'arrival_checkpoint'},
    },
  }, {
    bot,
    nearbyBlock: () => bot.blockAt(door.position),
    travelTo: async (x, y, z) => {
      visited.push([x, y, z]);
      if (y === 60 && visited.length > 1) bot.game.dimension = 'overworld';
      else bot.entity.position = new Vec3(x, y, z);
    },
    walkOnce: async () => { bot.game.dimension = 'overworld'; },
    sleep: async () => {},
  });
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(visited[0], [0, 60, 0]);
});

test('白天未被激怒的蜘蛛不阻断对其他目标的战斗', async () => {
  const position = new Vec3(0, 64, 0);
  const mob = (id, name, x) => ({id, name, position: position.offset(x, 0, 0), height: 1, width: 0.6});
  const target = mob(1, 'cow', 2);
  const bot = Object.assign(new EventEmitter(), {
    entity: {position},
    health: 9,
    game: {dimension: 'overworld'},
    blockAt: () => ({light: 15}),
    world: {raycast: () => null},
    inventory: {items: () => []},
    entities: {1: target, 2: mob(2, 'spider', 2), 3: mob(3, 'spider', 3)},
    lookAt: async () => {},
    attack: entity => bot.emit('entityDead', entity),
  });
  const result = await runCombatSession({
    bot, sleep: async () => {}, isSpiderThreat: entity => isOverworldSpiderThreat(bot, entity, false),
  }, target);
  assert.equal(result.reason, 'target_death_observed');
  assert.equal(result.status, 'succeeded');
});
