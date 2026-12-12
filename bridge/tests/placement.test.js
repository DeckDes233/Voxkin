import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import test from 'node:test';
import { Vec3 } from 'vec3';
import minecraftData from 'minecraft-data';
import {Movements} from 'mineflayer-pathfinder';
import genericPlace from 'mineflayer/lib/plugins/generic_place.js';
import placeBlock from 'mineflayer/lib/plugins/place_block.js';
import blockFactory from 'prismarine-block';
import WorldSync from 'prismarine-world/src/worldsync.js';

import {
  dryStationAlcove,
  findSupportedPlacementTargets,
  inspectSupportedPlacementTargets,
  isDryPlacementTarget,
  placeAboveVisibleSupport,
  placementHeightOffsets,
  placementOffsets,
  playerOverlapsBlock,
  visiblePlacementSupport,
} from '../placement.js';
import {centerForStation, observeStationReposition} from '../station_reposition.js';
import {createObservation} from '../world_observation.js';

function crampedShaft() {
  const registry = minecraftData('1.21.1'), Block = blockFactory('1.21.1');
  const blockAt = p => {
    const position = p.floored();
    const name = position.y < 65 ? 'stone' : 'air';
    return Object.assign(Block.fromStateId(registry.blocksByName[name].defaultState, 0), {position});
  };
  return {registry, blockAt, game: {dimension: 'overworld'}, health: 20, food: 20, entities: {},
    entity: {position: new Vec3(1.5316, 65, 102.14559), onGround: true, width: 0.6, height: 1.8},
    inventory: {items: () => [{name: 'crafting_table', count: 1}]},
    world: {getBlock: blockAt, raycast: WorldSync.prototype.raycast}};
}

test('矿井唯一可见台位压住脚边时，未让开前不发放置包', async () => {
  const bot = crampedShaft(), target = new Vec3(1, 65, 101);
  assert.ok(visiblePlacementSupport(bot, target));
  assert.equal(playerOverlapsBlock(bot.entity, target), true);
  assert.equal(playerOverlapsBlock(bot.entity, target.offset(0, -1, 0)), false);
  assert.equal(playerOverlapsBlock(bot.entity, target.offset(0, 1, 0)), true);
  assert.equal(await placeAboveVisibleSupport(bot, target, () => {}), false);
  bot.entity.position.z = 102.3;
  assert.equal(playerOverlapsBlock(bot.entity, target), false);
  bot.lookAt = async () => { bot.entity.position.z = 102.29; };
  bot._placeBlockWithOptions = () => assert.fail('转身后身体已重新压入台位');
  assert.equal(await placeAboveVisibleSupport(bot, target, () => {}), false);
});

test('同格回中只报告空闲、已加载、可安全走到的台位', () => {
  const bot = crampedShaft();
  const read = (extra = {}) => createObservation(bot, {ready: true, executor: {}, overworldMiningHostiles: [],
    makeVec: (x, y, z) => new Vec3(x, y, z), ...extra}).station_reposition;
  assert.deepEqual(read(), {origin: {x: 1, y: 65, z: 102}, target: {x: 1, y: 65, z: 101}});
  assert.equal(read({executor: {safety_handoff_pending: true}}), undefined);
  assert.equal(read({overworldMiningHostiles: [{}]}), undefined);
  assert.equal(read({nearbyCraftingTable: true}), undefined);
  assert.equal(read({nearbyOwnedCraftingTable: true}), undefined);
  bot.entity.isInWater = true;
  assert.equal(read(), undefined);
  bot.entity.isInWater = false;
  bot.entity.position.z = 102.4;
  assert.equal(read(), undefined);
});

test('回中必须实际让开，遇敌、取消或切换世界都停止', async () => {
  for (const event of ['centered', 'hostile', 'session', 'cancel', 'displaced']) {
    const bot = crampedShaft(), plan = observeStationReposition(bot), controls = {};
    let ticks = 0;
    bot.look = async (yaw, pitch) => Object.assign(bot.entity, {yaw, pitch});
    bot.setControlState = (key, value) => { controls[key] = value; };
    const result = await centerForStation({bot, sameWorldSession: () => !(ticks && event === 'session'),
      findHostile: () => ticks && event === 'hostile', get interrupted() { return ticks && event === 'cancel'; },
      async sleep() {
        assert.equal(controls.forward, true);
        ticks++;
        bot.entity.position.z = event === 'displaced' ? 103.1 : ticks === 1 ? 102.2432 : 102.39411;
      }}, plan);
    assert.equal(result, event === 'centered', event);
    assert.equal(ticks, event === 'centered' ? 2 : 1, event);
    assert.equal(controls.forward, false);
  }
});

test('无碰撞的郁金香、农作物和人造方块不进入干地工作站落点', () => {
  const data = minecraftData('1.21.1'), Block = blockFactory('1.21.1');
  const at = name => Block.fromStateId(data.blocksByName[name].defaultState, 0);
  const names = ['red_tulip', 'orange_tulip', 'wheat', 'redstone_wire', 'rail', 'water', 'soul_fire', 'short_grass', 'fern', 'air'];
  for (const name of names) assert.equal(at(name).boundingBox, 'empty', name);
  const scan = inspectSupportedPlacementTargets({base: {x: 0, y: 64, z: 0},
    offsets: names.map((_, i) => [1 + i, 0]), heights: [-1],
    getBlock: p => p.y === 63 ? at('grass_block') : p.y === 64 && names[p.x - 1] ? at(names[p.x - 1]) : at('air')});
  assert.deepEqual(scan.targets.map(({target}) => names[target.x - 1]), ['short_grass', 'fern', 'air']);
  assert.equal(isDryPlacementTarget(null), false);
});

test('工作站排除脚部或头部进水的空间', () => {
  for (const wetY of [63, 64, 65]) {
    const cells = y => ({name: y === wetY ? 'water' : y === 63 ? 'stone' : 'air',
      boundingBox: y === 63 ? 'block' : 'empty'});
    const { targets } = inspectSupportedPlacementTargets({base: {x: 0, y: 64, z: 0},
      offsets: [[1, 0]], heights: [-1], getBlock: p => cells(p.y)});
    assert.deepEqual(targets, []);
  }
});

test('挖工作站凹位时保留含水层的侧壁，改用另一侧岩石', () => {
  const bot = {entity: {position: new Vec3(0.5, 64, 0.5)}, blockAt: p => p.x === 2
    ? {name: 'water', boundingBox: 'empty'} : {name: 'stone', boundingBox: 'block'}};
  assert.equal(dryStationAlcove(bot).target.x, -1);
});

test('在能看到支撑面时才放置工作台', () => {
  const target = new Vec3(2, 64, 0);
  const support = {position: target.offset(0, -1, 0), boundingBox: 'block'};
  const wall = {position: new Vec3(1, 65, 0), boundingBox: 'block'};
  const bot = {entity: {position: new Vec3(0.5, 64, 0.5)}, blockAt: () => support,
    world: {raycast: () => wall}};
  assert.equal(visiblePlacementSupport(bot, target), null);
  bot.world.raycast = () => support;
  assert.equal(visiblePlacementSupport(bot, target), support);
  bot.entity.position = new Vec3(-8, 64, 0.5);
  assert.equal(visiblePlacementSupport(bot, target), null);
});

test('向炉面放工作台先潜行，服务端拒绝或动作被接管时恢复控制', async () => {
  const registry = minecraftData('1.21.1'), Block = blockFactory('1.21.1');
  const interactableBlocks = new Movements({registry}).interactableBlocks;
  const support = new Vec3(60, 50, 81), target = support.offset(0, 1, 0);
  for (const scenario of ['placed', 'already_sneaking', 'refused', 'preempted', 'preempted_after_send', 'flooded', 'furnace_on_table']) {
    const originalSneak = scenario === 'already_sneaking';
    const supportName = scenario === 'furnace_on_table' ? 'crafting_table' : 'furnace';
    const placedName = scenario === 'furnace_on_table' ? 'furnace' : 'crafting_table';
    let sneaking = originalSneak, cancelled = false, targetName = 'air';
    const packets = [], controls = [];
    const blockAt = p => {
      const position = p.floored();
      const name = position.equals(support) ? supportName : position.equals(target) ? targetName : 'air';
      return Object.assign(Block.fromStateId(registry.blocksByName[name].defaultState, 0), {position});
    };
    const bot = Object.assign(new EventEmitter(), {
      registry, blockAt, supportFeature: feature => registry.supportFeature(feature),
      entity: {position: new Vec3(59.5, 50, 81.5), eyeHeight: 1.62},
      world: {getBlock: blockAt, raycast: WorldSync.prototype.raycast},
      pathfinder: {movements: {interactableBlocks}}, heldItem: {name: placedName},
      getControlState: () => sneaking,
      setControlState: (_control, enabled) => { sneaking = enabled; controls.push(enabled); },
      swingArm() {},
      async lookAt() {
        if (scenario === 'preempted') cancelled = true;
        if (scenario === 'flooded') targetName = 'water';
      },
      _client: {write(type, packet) {
        assert.equal(type, 'block_place');
        assert.ok(packet.location.equals(support));
        assert.equal(packet.direction, 1);
        packets.push(sneaking);
        const accepted = sneaking && scenario !== 'refused';
        setImmediate(() => {
          const old = blockAt(target), furnace = blockAt(support);
          if (accepted) targetName = placedName;
          if (scenario === 'preempted_after_send') cancelled = true;
          bot.emit(`blockUpdate:${support}`, furnace, furnace);
          bot.emit(`blockUpdate:${target}`, old, blockAt(target));
        });
      }},
    });
    genericPlace(bot);
    placeBlock(bot);
    const check = () => { if (cancelled) throw new Error('安全反射接管'); };
    if (scenario === 'placed') {
      await assert.rejects(bot.placeBlock(blockAt(support), new Vec3(0, 1, 0)), /the block is still air/);
      assert.deepEqual(packets.splice(0), [false]);
    }

    const placing = placeAboveVisibleSupport(bot, target, check);
    if (scenario.startsWith('preempted')) await assert.rejects(placing, /安全反射接管/);
    else if (scenario === 'refused') await assert.rejects(placing, /the block is still air/);
    else assert.equal(await placing, scenario !== 'flooded');
    const sent = !['preempted', 'flooded'].includes(scenario);
    assert.deepEqual(packets, sent ? [true] : []);
    assert.deepEqual(controls, originalSneak ? [] : [true, false]);
    assert.equal(sneaking, originalSneak);
    if (sent && scenario !== 'refused') assert.equal(blockAt(target).name, placedName);
    assert.equal(blockAt(support).name, supportName);
  }
});

test('placement offsets search nearest candidates first across the requested radius', () => {
  const offsets = placementOffsets(1);

  assert.equal(offsets.length, 8);
  assert.deepEqual(offsets.slice(0, 4), [
    [-1, 0],
    [0, -1],
    [0, 1],
    [1, 0],
  ]);
  const extended = placementOffsets(4);
  assert.equal(extended.length, 80);
  assert.ok(extended.some(([x, z]) => Math.max(Math.abs(x), Math.abs(z)) === 4));
});

test('placement heights cover uneven terrain and try the nearest floor first', () => {
  const offsets = placementHeightOffsets();

  assert.equal(offsets.length, 25);
  assert.equal(offsets[0], -1);
  assert.ok(offsets.includes(-16));
  assert.ok(offsets.includes(8));
});

test('supported placement search finds a valid nearby surface beyond the immediate ring', () => {
  const blocks = new Map();
  const key = ({ x, y, z }) => `${x},${y},${z}`;
  blocks.set('3,63,0', { name: 'stone', boundingBox: 'block' });
  blocks.set('3,64,0', { name: 'air', boundingBox: 'empty' });
  blocks.set('3,65,0', { name: 'air', boundingBox: 'empty' });
  const getBlock = (position) => blocks.get(key(position)) || null;
  const base = { x: 0.5, y: 64, z: 0.5 };

  assert.deepEqual(findSupportedPlacementTargets({ base, searchRadius: 1, getBlock }), []);
  const expanded = findSupportedPlacementTargets({ base, searchRadius: 4, getBlock });
  assert.ok(expanded.some(({ target }) => key(target) === '3,64,0'));
});

test('placement diagnostics distinguish unloaded blocks from known empty terrain', () => {
  const base = { x: 0.5, y: 64, z: 0.5 };
  const unloaded = inspectSupportedPlacementTargets({
    base,
    searchRadius: 1,
    getBlock: () => null,
  });
  assert.equal(unloaded.targets.length, 0);
  assert.ok(unloaded.diagnostics.unknown_count > 0);
  assert.deepEqual(unloaded.diagnostics.bot_floor, { x: 0, y: 64, z: 0 });
  assert.ok(unloaded.diagnostics.columns[0].ground.query);
  assert.equal(unloaded.diagnostics.columns[0].ground.name, null);

  const knownAir = inspectSupportedPlacementTargets({
    base,
    searchRadius: 1,
    getBlock: () => ({ name: 'air', boundingBox: 'empty' }),
  });
  assert.equal(knownAir.targets.length, 0);
  assert.equal(knownAir.diagnostics.unknown_count, 0);
});

test('placement scan sees support on a loaded 7x7 stone platform at the bot position', () => {
  const base = { x: 18.5, y: 76, z: 75.5 };
  const getBlock = ({ x, y, z }) => {
    if (y === 75 && x >= 15 && x <= 21 && z >= 72 && z <= 78) {
      return { name: 'stone', boundingBox: 'block' };
    }
    if (y === 76 || y === 77) return { name: 'air', boundingBox: 'empty' };
    return { name: 'stone', boundingBox: 'block' };
  };

  const scan = inspectSupportedPlacementTargets({ base, searchRadius: 4, getBlock });
  assert.ok(scan.targets.length > 0);
  assert.equal(scan.diagnostics.unknown_count, 0);
  assert.equal(scan.diagnostics.columns[0].ground.name, 'stone');
  assert.equal(scan.diagnostics.columns[0].above.name, 'air');
  assert.equal(scan.diagnostics.columns[0].body.name, 'air');
});
