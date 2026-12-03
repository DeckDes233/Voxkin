import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import armorManager from 'mineflayer-armor-manager';
import minecraftData from 'minecraft-data';

import { hasCarriedArmor, installArmorManagerApi } from '../armor_manager.js';
import { createObservation } from '../world_observation.js';
import { skills } from '../skills/survival.js';

test('armor manager exposes leased API without keeping its direct playerCollect writer', async () => {
  const bot = new EventEmitter();
  bot.username = 'Voxkin';
  bot.inventory = { items: () => [] };
  const existingListener = () => {};
  bot.on('playerCollect', existingListener);
  const api = installArmorManagerApi(bot, armorManager);

  assert.equal(api, bot.armorManager);
  assert.deepEqual(bot.listeners('playerCollect'), [existingListener]);
  await bot.armorManager.equipAll();
  bot.emit('playerCollect', bot, { getDroppedItem: () => ({ name: 'iron_helmet' }) });
  assert.deepEqual(bot.listeners('playerCollect'), [existingListener]);
});

test('automatic armor maintenance only needs the executor when equipment is carried', () => {
  let items = [{name: 'wooden_pickaxe'}, {name: 'bread'}];
  const bot = {inventory: {items: () => items}};
  assert.equal(hasCarriedArmor(bot), false);
  for (const name of ['iron_helmet', 'diamond_chestplate', 'chainmail_leggings', 'golden_boots', 'shield', 'totem_of_undying']) {
    items = [{name}];
    assert.equal(hasCarriedArmor(bot), true, name);
  }
});

test('1.21.1 七锭做铁护腿，整理后背包和腿部装备槽分别反映变化', async () => {
  const data = minecraftData('1.21.1'), iron = data.itemsByName.iron_ingot.id, pants = data.itemsByName.iron_leggings.id;
  assert.ok(data.recipes[pants].some(recipe => recipe.inShape?.flat().filter(item => item === iron).length === 7));
  const slots = Array(46).fill(null), bot = new EventEmitter();
  slots[12] = {name: 'iron_leggings', type: pants, count: 1, slot: 12};
  bot.entity = {};
  bot.inventory = {slots, items: () => slots.slice(9, 45).filter(Boolean)};
  bot.supportFeature = () => false;
  bot.equip = async (item, destination) => {
    assert.equal(destination, 'legs');
    slots[item.slot] = null;
    item.slot = 7;
    slots[7] = item;
  };
  installArmorManagerApi(bot, armorManager);
  const before = createObservation(bot, {});
  assert.deepEqual(before.inventory, {iron_leggings: 1});
  assert.equal(before.armor_slots.leggings, null);
  const result = await skills.equip_armor.handler({}, {bot});
  assert.equal(result.equippedSlots.leggings.name, 'iron_leggings');
  const after = createObservation(bot, {});
  assert.deepEqual(after.inventory, {});
  assert.deepEqual(after.armor_slots, {helmet: null, chestplate: null, leggings: 'iron_leggings', boots: null});
  assert.equal(hasCarriedArmor(bot), false);
  delete bot.inventory.slots;
  assert.equal(createObservation(bot, {}).armor_slots, undefined);
});
