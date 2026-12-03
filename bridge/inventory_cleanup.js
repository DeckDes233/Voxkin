import { foodTier } from './skills/survival.js';

const SAPLINGS = new Set([
  'oak_sapling', 'spruce_sapling', 'birch_sapling', 'jungle_sapling', 'acacia_sapling',
  'dark_oak_sapling', 'cherry_sapling', 'mangrove_propagule',
]);

export function discardableJunkStacks(bot) {
  const inventory = bot?.inventory;
  const free = inventory?.emptySlotCount?.();
  if (!Number.isInteger(free) || free < 0 || free > 2 || bot.currentWindow || inventory.selectedItem) return [];
  const items = inventory.items?.() || [];
  const foods = bot.registry?.foodsByName || {};
  let wood = 0, food = 0;
  for (const {name, count} of items) {
    if (typeof name !== 'string' || !Number.isInteger(count) || count <= 0) continue;
    if (name.endsWith('_planks')) wood += count;
    else if (name.endsWith('_log') || name.endsWith('_stem')) wood += 4 * count;
    const points = foods[name]?.foodPoints;
    if (points >= 3 && foodTier(name) >= 0 && !['golden_apple', 'enchanted_golden_apple'].includes(name)) {
      food += points * count;
    }
  }
  // 最后一点木料或能吃的应急食物仍然有用。自定义物品与当前手持物品留在背包里。
  return items.filter(item => Number.isInteger(item.slot) && item.slot >= inventory.inventoryStart &&
      item.slot < inventory.inventoryEnd && item.slot !== bot.heldItem?.slot && item.count > 0 &&
      !item.nbt && !item.components?.length && !item.removedComponents?.length &&
      (SAPLINGS.has(item.name) ? wood >= 8 : item.name === 'rotten_flesh' && bot.food >= 14 && food >= 12))
    .sort((a, b) => a.count - b.count);
}
