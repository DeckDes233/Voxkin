import {FUEL_BURN, selectFuel} from './fuel.js';
import {inventoryItemType} from './action_lifecycle.js';
import {waterLike} from './water_escape.js';
import {inventoryRange, WindowTransaction} from './window_transaction.js';

const owned = new WeakMap();
const leavingTools = new Set([
  'goto', 'follow_player', 'come_to_player', 'leave_shelter', 'explore_mining_site', 'mine_collect',
  'collect_blocks', 'collect_flint', 'collect_obsidian', 'strip_mine', 'safe_descend', 'hunt_animal',
  'hunt_enderman', 'hunt_material', 'nether_travel', 'raid_fortress', 'throw_eye', 'enter_end',
]);
const COOK_TICKS = 200;
const FURNACE_NEIGHBORS = [[0, 1, 0], [1, 0, 0], [-1, 0, 0], [0, 0, 1], [0, 0, -1]];

export function shouldPackFurnace(tool, args = {}) {
  return leavingTools.has(tool) && args.within_reach !== true;
}

export function rememberOwnedFurnace(bot, block) {
  const last = owned.get(bot);
  if (last) bot.removeListener(last.event, last.changed);
  const position = block.position.clone();
  const event = `blockUpdate:${position}`;
  const changed = (_old, latest) => {
    // lit 切换和区块卸载不等于拆炉。看到方块真的换掉才解除本次所有权。
    if (latest && latest.name !== 'furnace') {
      bot.removeListener(event, changed);
      owned.delete(bot);
    }
  };
  owned.set(bot, {position, dimension: bot.game.dimension, world: bot.world, event, changed});
  bot.on(event, changed);
}

export function ownsFurnace(bot, block) {
  const ref = owned.get(bot);
  return Boolean(ref && block?.name === 'furnace' && ref.dimension === bot.game?.dimension
    && ref.world === bot.world && ref.position.equals(block.position));
}

export function nearbyOwnedFurnace(bot) {
  const ref = owned.get(bot);
  if (!ref || !bot?.entity || ref.dimension !== bot.game?.dimension || ref.world !== bot.world
      || bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0)
        .distanceTo(ref.position.offset(0.5, 0.5, 0.5)) > 3) return null;
  const block = bot.blockAt(ref.position, false);
  return block?.name === 'furnace' && bot.canSeeBlock?.(block) ? block : null;
}

export function recordOwnedFurnaceWork(bot, block, furnace, item, product) {
  if (!ownsFurnace(bot, block)) return;
  const input = furnace.inputItem(), output = furnace.outputItem();
  const matching = (!input || input.name === item) && (!output || output.name === product);
  const count = matching ? (input?.count || 0) + (output?.count || 0) : 0;
  owned.get(bot).work = count > 0 ? {item, count} : null;
}

export function ownedFurnaceWork(bot, block) {
  const work = ownsFurnace(bot, block) && owned.get(bot).work;
  if (!work) return null;
  const {x, y, z} = block.position;
  return {...work, position: {x, y, z}};
}

export function safeFurnaceRecoveryFooting(bot, block) {
  const feet = bot.entity.position;
  const {x, y, z} = block.position;
  // 脚下支撑包括身体跨在炉子边缘的情形。
  if (Math.floor(feet.y) === y + 1 && feet.x > x - 0.3 && feet.x < x + 1.3
      && feet.z > z - 0.3 && feet.z < z + 1.3) return false;
  return FURNACE_NEIGHBORS.every(([dx, dy, dz]) => {
    const neighbor = bot.blockAt(block.position.offset(dx, dy, dz), false);
    return neighbor && !waterLike(neighbor) && neighbor.name !== 'lava';
  });
}

export function furnaceFuelPlan(items, count, burningTicks, queued, preferred = '') {
  const burn = FUEL_BURN[queued?.name];
  const queuedTicks = burn ? queued.count * burn * COOK_TICKS : 0;
  const ticksMissing = Math.max(0, count * COOK_TICKS - burningTicks - queuedTicks);
  if (!ticksMissing) return {item: null, add: 0};
  // 单个燃料格无法叠放不同物品。保留已有库存，先核足差额才允许投料。
  if (queued && (!burn || (preferred && preferred !== queued.name))) return null;
  const fuel = selectFuel(items, [ticksMissing / COOK_TICKS], queued?.name || preferred);
  if (!fuel) return null;
  const add = Math.ceil(ticksMissing / (FUEL_BURN[fuel.name] * COOK_TICKS));
  if (add + (queued?.count ?? 0) > (fuel.stackSize ?? 64)) return null;
  return {item: fuel, add};
}

export function furnaceHasContents(furnace) {
  return Boolean(furnace.inputItem() || furnace.fuelItem() || furnace.outputItem());
}

export async function smeltInWindow(bot, furnace, {
  inputName, outputName, count, preferred, ownedStation, recoverOwned = false, readHeat, verify, wait,
}) {
  verify();
  const input = furnace.inputItem(), output = furnace.outputItem(), queued = furnace.fuelItem();
  if ((!ownedStation && (input || output || queued)) || (input && input.name !== inputName)
      || (output && output.name !== outputName)) {
    throw new Error('熔炉内仍有别的材料，保持原样');
  }
  const items = furnace.items?.() ?? bot.inventory.items();
  const cooking = Math.max(0, count - (output?.count || 0));
  const addInput = Math.max(0, cooking - (input?.count || 0));
  if (recoverOwned && (!ownedStation || addInput > 0)) throw new Error('原熔炉已没有可回收的这批材料');
  const have = items.filter(item => item.name === inputName).reduce((sum, item) => sum + item.count, 0);
  if (have < addInput) throw new Error(`还差 ${addInput - have} 个 ${inputName}`);
  const heatTicks = readHeat();
  const fuel = furnaceFuelPlan(items, cooking, heatTicks, queued, preferred);
  const fuelType = fuel?.add ? inventoryItemType(fuel.item) : null;
  if (!fuel || (fuel.add && fuelType === null)) throw new Error('燃料不足或与炉内燃料不同，炉子原样保留');
  if (addInput) await furnace.putInput(bot.registry.itemsByName[inputName].id, null, addInput);
  verify();
  if (fuel.add) await furnace.putFuel(fuelType, null, fuel.add);

  let waited = 0;
  while (waited < 90 && (furnace.outputItem()?.count || 0) < count) {
    verify();
    await wait(1000);
    waited += 1;
  }
  verify();
  if (furnace.outputItem()?.name === outputName) await furnace.takeOutput();
  return {
    heat_ticks: heatTicks,
    fuel_added: fuel.add ? {item: fuel.item.name, count: fuel.add} : null,
    waited_s: waited,
  };
}

export async function withFurnaceWindow(bot, block, work, ctx) {
  if (bot.currentWindow) throw new Error('已有容器打开，无法确认熔炉窗口归属');
  const client = bot._client;
  let observed = null;
  let furnace;
  let transaction;
  const onBurn = packet => {
    const window = bot.currentWindow;
    // Paper 1.21.1 的 property 0 是本炉实报的剩余热量 tick。
    // 先挂监听，Mineflayer openFurnace 要等 windowOpen，可能晚于首个 property 包。
    if (window?.id === packet.windowId && packet.property === 0 && Number.isInteger(packet.value) && packet.value >= 0) {
      observed = {window, ticks: packet.value, at: performance.now()};
    }
  };
  client.on('craft_progress_bar', onBurn);
  try {
    transaction = await WindowTransaction.openBlock(ctx, block, window => window.type === 'minecraft:furnace');
    furnace = transaction.window;
    await transaction.sync();
    furnace.inputItem = () => furnace.slots[0];
    furnace.fuelItem = () => furnace.slots[1];
    furnace.outputItem = () => furnace.slots[2];
    const inventory = inventoryRange(furnace);
    const put = async (slot, type, count, observeConsumption) => {
      const name = bot.registry.items[type]?.name;
      if (!name) throw new Error(`找不到物品 ${type}`);
      const moved = await transaction.transfer(name, count, inventory, {start: slot, end: slot + 1}, {observeConsumption});
      if (moved !== count) throw new Error(`熔炉只收到 ${moved}/${count} 个 ${name}`);
    };
    furnace.putInput = (type, _metadata, count) => put(0, type, count, () => {
      const before = furnace.outputItem()?.count || 0;
      return () => Math.max(0, (furnace.outputItem()?.count || 0) - before);
    });
    furnace.putFuel = (type, _metadata, count) => put(1, type, count, () => {
      const before = observed;
      return () => observed?.window === furnace && observed !== before && observed.ticks > (before?.ticks || 0) ? 1 : 0;
    });
    furnace.takeOutput = () => {
      const output = furnace.outputItem();
      return output && transaction.transfer(output.name, output.count, {start: 2, end: 3}, inventory, {shift: true});
    };
    const burningTicks = () => observed?.window === furnace && bot.currentWindow === furnace
      // 扣除收到包至今的时间，再预留提交原料的短窗口。
      ? Math.max(0, observed.ticks - Math.ceil((performance.now() - observed.at) / 50) - 10) : 0;
    return await work(furnace, burningTicks);
  } finally {
    client.removeListener('craft_progress_bar', onBurn);
    await transaction?.close();
  }
}
