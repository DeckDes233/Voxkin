import assert from 'node:assert/strict';
import test from 'node:test';
import { Vec3 } from 'vec3';

import {
  assessCombatEncounter,
  bestMeleeWeapon,
  blazeRangedAim,
  chooseRetreatDestination,
  combatEquipment,
  creeperBehindRock,
  currentZombifiedPiglinAttacker,
  evaluateEncounterStep,
  isAutomaticCombatTarget,
  MINE_HOSTILE_RADIUS,
  retreatSafetyScore,
  zombieBehindFloor,
  magmaCubeAboveCeiling,
  magmaCubeBehindCover,
  witherSkeletonBehindRock,
} from '../combat_encounter.js';

function makeEntity(id, name, x, options = {}) {
  return {
    id,
    name,
    type: 'hostile',
    isValid: true,
    position: { x, y: 64, z: options.z || 0 },
    velocity: options.velocity || { x: 0, y: 0, z: 0 },
    ...(options.metadata ? { metadata: options.metadata } : {}),
  };
}

const origin = { x: 0, y: 64, z: 0 };

test('满弓仅对实际射程内且预计箭道畅通的烈焰人选角', () => {
  const position = new Vec3(0.5, 64, 0.5);
  const blaze = {id: 4, name: 'blaze', position: new Vec3(14.5, 64, 0.5), isValid: true};
  const ranged = {bow: {name: 'bow'}, arrows: {name: 'arrow', count: 3}};
  const radii = [];
  const bot = {entity: {position}, world: {raycast(_origin, _direction, distance) { radii.push(distance); return null; }}};
  assert.ok(blazeRangedAim(bot, blaze, ranged));
  assert.ok(radii.some(distance => distance < 3.1) && radii.some(distance => distance > 12));
  bot.world.raycast = (start, _direction, length) => length < 3.1 && start.x > 2 ? {name: 'nether_bricks'} : null;
  assert.equal(blazeRangedAim(bot, blaze, ranged), null);
  bot.world.raycast = () => null;
  assert.equal(blazeRangedAim(bot, blaze, {...ranged, arrows: {name: 'arrow', count: 0}}), null);
  blaze.position = new Vec3(18.5, 64, 0.5);
  assert.equal(blazeRangedAim(bot, blaze, ranged), null);
});

test('凋灵骷髅在受击前就进入近战威胁评估', () => {
  const witherSkeleton = makeEntity(1, 'wither_skeleton', 6);
  const encounter = assessCombatEncounter({entities: [witherSkeleton], origin, health: 14,
    equipment: {weapon_tier: 3, armor_protective_pieces: 0, combat_ready: false}, radius: 8});
  assert.equal(encounter.primary?.entity, witherSkeleton);
  assert.equal(encounter.should_retreat, true);
});

test('隔着两层完整堡垒砖底板的凋灵骷髅不抢占脚下采集', () => {
  const feet = new Vec3(214.53, 53, 318.5);
  const mob = {name: 'wither_skeleton', position: new Vec3(218.52, 57, 327.05)};
  const shapes = [[0, 0, 0, 1, 1, 1]];
  const bot = {entity: {position: feet}, blockAt: p => ({shapes: [55, 56].includes(p.y) ? shapes : []})};
  assert.equal(witherSkeletonBehindRock(bot, mob), true);
  bot.blockAt = p => ({shapes: p.y === 56 ? shapes : []});
  assert.equal(witherSkeletonBehindRock(bot, mob), false);
  bot.blockAt = () => null;
  assert.equal(witherSkeletonBehindRock(bot, mob), false);
});

test('错开三层时检查沿水平方向的堡垒砖，贴近或朝角色移动时恢复警戒', () => {
  const feet = new Vec3(216.5, 54, 320.5);
  const mob = {name: 'wither_skeleton', position: new Vec3(217.78, 57, 328.14)};
  const full = [[0, 0, 0, 1, 1, 1]];
  const bot = {entity: {position: feet}, blockAt: p => ({shapes: p.z >= 323 && p.z <= 324 &&
    p.y >= 55 && p.y <= 56 && p.x >= 216 && p.x <= 218 ? full : []})};
  assert.equal(witherSkeletonBehindRock(bot, mob), true);
  assert.equal(witherSkeletonBehindRock(bot, {...mob, velocity: new Vec3(0, 0, -0.3)}), false);
  assert.equal(witherSkeletonBehindRock(bot, {...mob, position: new Vec3(216.5, 56, 323.5)}), false);
});

test('两层完整岩石隔开的苦力怕在洞顶或脚下时可继续采矿', () => {
  const low = new Vec3(-0.44, 68, 198.5), high = new Vec3(1.51, 75, 196.21);
  const solid = {shapes: [[0, 0, 0, 1, 1, 1]]};
  const bot = {entity: {position: low}, blockAt: p => [71, 72].includes(p.y) ? solid : {shapes: []}};
  const mob = {name: 'creeper', position: high};
  assert.equal(creeperBehindRock(bot, mob), true);
  bot.entity.position = high;
  mob.position = low;
  assert.equal(creeperBehindRock(bot, mob), true);
  assert.equal(creeperBehindRock(bot, {...mob, isIgnited: true}), false);
  assert.equal(creeperBehindRock(bot, {...mob, position: high.offset(0, -3, 0)}), false);
  bot.blockAt = p => [71, 72].includes(p.y) && p.x !== 0 ? solid : {shapes: []};
  assert.equal(creeperBehindRock(bot, mob), false);
  bot.blockAt = () => null;
  assert.equal(creeperBehindRock(bot, mob), false);
});

test('上层岩浆怪须隔两层实心顶板才能排除为近战威胁', () => {
  const bot = {entity: {position: new Vec3(-32, 83, 86)}, blockAt: p => ({shapes: p.y === 86 || p.y === 87 ? [[0,0,0,1,1,1]] : []})};
  const mob = {name: 'magma_cube', position: new Vec3(-29, 90, 83)};
  assert.equal(magmaCubeAboveCeiling(bot, mob), true);
  bot.blockAt = p => ({shapes: p.y === 87 ? [[0,0,0,1,1,1]] : []});
  assert.equal(magmaCubeAboveCeiling(bot, mob), false);
  assert.equal(magmaCubeAboveCeiling(bot, {...mob, position: new Vec3(-29, 84, 83)}), false);
});

test('地下斜对面的岩浆怪由实测厚墙隔开，薄墙、缺口和贴身仍有威胁', () => {
  const feet = new Vec3(-4.5, 58, -129.46);
  const mob = {name: 'magma_cube', position: new Vec3(0.52, 55, -133.52)};
  const solid = {shapes: [[0,0,0,1,1,1]]}, air = {shapes: []};
  const wall = p => [-2,-1].includes(p.x) && p.z >= -133 && p.z <= -131 && p.y >= 56 && p.y <= 59;
  const bot = {entity: {position: feet}, blockAt: p => wall(p) ? solid : air};
  assert.equal(magmaCubeBehindCover(bot, mob), true);
  bot.blockAt = p => p.x === -2 && wall(p) ? solid : air;
  assert.equal(magmaCubeBehindCover(bot, mob), false);
  bot.blockAt = p => p.x === -2 && p.z === -132 && p.y === 58 ? null : wall(p) ? solid : air;
  assert.equal(magmaCubeBehindCover(bot, mob), false);
  assert.equal(magmaCubeBehindCover(bot, {...mob, position: feet.offset(1, 0, 0)}), false);
});

test('有连续岩顶的低巷可以从五格上方的岩浆怪脚下经过', () => {
  const feet = new Vec3(-28.5, 77, 11.5);
  const mob = {name: 'magma_cube', position: new Vec3(-22.26, 82, 10.24)};
  const full = {shapes: [[0, 0, 0, 1, 1, 1]]}, air = {shapes: []};
  const bot = {entity: {position: feet}, blockAt: p => [80, 81].includes(p.y) ? full : air};
  assert.equal(magmaCubeAboveCeiling(bot, mob), true);
  bot.blockAt = p => [80, 81].includes(p.y) && !(p.y === 80 && p.x === -29 && p.z === 11) ? full : air;
  assert.equal(magmaCubeAboveCeiling(bot, mob), false);
  const side = {...mob, position: new Vec3(-25.28, 82, 11.44)};
  const underRoof = new Vec3(-30.41, 77, 13.5);
  bot.blockAt = p => [80, 81].includes(p.y) && p.x >= -32 && p.x <= -30 && p.z >= 12 && p.z <= 14 ? full : air;
  assert.equal(magmaCubeAboveCeiling(bot, side, underRoof), true);
});

test('emergency foraging discounts a zombie only across two confirmed solid layers', () => {
  const ground = new Set([68, 67]);
  const bot = {entity: {position: new Vec3(39, 70, 90)}, blockAt: p => ({shapes: ground.has(p.y) ? [[0,0,0,1,1,1]] : []})};
  const mob = {...makeEntity(1, 'zombie', 39), position: new Vec3(42, 59, 90)};
  const args = {entities: [mob], origin: bot.entity.position, health: 3, behindFloor: e => zombieBehindFloor(bot, e)};
  assert.equal(assessCombatEncounter(args).threats.length, 0);
  assert.equal(assessCombatEncounter({...args, currentTarget: mob}).threats.length, 1);
  assert.equal(zombieBehindFloor(bot, {...mob, name: 'warden'}), false);
  ground.delete(67);
  assert.equal(assessCombatEncounter(args).threats.length, 1);
  bot.blockAt = () => null;
  assert.equal(zombieBehindFloor(bot, mob), false);
});

test('combat encounter switches to a visibly higher-threat hostile instead of retaining the nearest target', async () => {
  const zombie = makeEntity(1, 'zombie', 7);
  const skeleton = makeEntity(2, 'skeleton', 4);
  const entities = { [zombie.id]: zombie, [skeleton.id]: skeleton };
  const result = await evaluateEncounterStep({
    entities,
    origin,
    health: 20,
    currentTarget: zombie,
    requestedTarget: zombie,
    allowTargetSwitch: true,
  });

  assert.equal(result.status, 'continue');
  assert.equal(result.target, skeleton);
  assert.equal(result.switched, true);
  assert.equal(result.encounter.primary.entity, skeleton);
});

test('僵尸村民在采矿和等待时可见，贴身反击仍优先避开正在引爆的苦力怕', async () => {
  const attacker = makeEntity(1, 'zombie_villager', 1.7);
  const distantCreeper = makeEntity(2, 'creeper', 12.4);
  const distantSkeleton = makeEntity(3, 'skeleton', -15.53);
  const entities = [attacker, distantCreeper, distantSkeleton];
  const sensed = {entities, origin, health: 19};
  const miningEncounter = assessCombatEncounter({...sensed, radius: MINE_HOSTILE_RADIUS});
  assert.deepEqual(miningEncounter.threats.map(entry => entry.entity), [attacker]);
  assert.equal(assessCombatEncounter({...sensed, radius: 16}).primary.entity, attacker);
  assert.equal(isAutomaticCombatTarget(attacker), true);

  const defense = {...sensed, currentTarget: attacker, requestedTarget: attacker, allowTargetSwitch: true};
  const retained = await evaluateEncounterStep(defense);
  assert.equal(retained.status, 'continue');
  assert.equal(retained.target, attacker);
  assert.equal(retained.switched, false);

  const fusingCreeper = makeEntity(4, 'creeper', 10, {metadata: {swell_dir: 1}});
  const retreatedFrom = [];
  const retreat = await evaluateEncounterStep({
    ...defense,
    entities: [attacker, fusingCreeper, distantSkeleton],
    retreat: async threat => { retreatedFrom.push(threat); return true; },
  });
  assert.equal(retreat.status, 'retreated');
  assert.equal(retreat.encounter.urgent.fusing, true);
  assert.deepEqual(retreatedFrom, [fusingCreeper]);
});

test('encounter is reassessed between strikes and retreats from a side creeper closing on the bot', async () => {
  const zombie = makeEntity(1, 'zombie', 2);
  const entities = { [zombie.id]: zombie };
  const first = await evaluateEncounterStep({
    entities,
    origin,
    health: 20,
    currentTarget: zombie,
    requestedTarget: zombie,
    allowTargetSwitch: true,
  });
  assert.equal(first.status, 'continue');

  const creeper = makeEntity(2, 'creeper', 8, { velocity: { x: -1, y: 0, z: 0 } });
  entities[creeper.id] = creeper;
  const retreats = [];
  const second = await evaluateEncounterStep({
    entities,
    origin,
    health: 20,
    currentTarget: zombie,
    requestedTarget: zombie,
    allowTargetSwitch: true,
    retreat: async (target) => { retreats.push(target); return true; },
  });

  assert.equal(second.status, 'retreated');
  assert.equal(second.threat, creeper);
  assert.equal(second.moved_away, true);
  assert.match(second.encounter.retreat_reason, /苦力怕正在接近/);
  assert.deepEqual(retreats, [creeper]);
});

test('1.21.1 creeper swell and ignition metadata trigger a retreat before another hit', async () => {
  const metadataKeys = [
    'shared_flags', 'air_supply', 'custom_name', 'custom_name_visible', 'silent',
    'no_gravity', 'pose', 'ticks_frozen', 'living_entity_flags', 'health',
    'effect_particles', 'effect_ambience', 'arrow_count', 'stinger_count',
    'sleeping_pos', 'mob_flags', 'swell_dir', 'is_powered', 'is_ignited',
  ];
  const metadata = [];
  metadata[metadataKeys.indexOf('swell_dir')] = 1;
  const creeper = makeEntity(3, 'creeper', 10, { metadata });
  const registry = { entitiesByName: { creeper: { metadataKeys } } };
  const zombie = makeEntity(1, 'zombie', 2);
  const encounter = assessCombatEncounter({
    entities: { [zombie.id]: zombie, [creeper.id]: creeper },
    origin,
    registry,
    health: 20,
    radius: 16,
  });

  assert.equal(encounter.should_retreat, true);
  assert.equal(encounter.urgent.entity, creeper);
  assert.equal(encounter.urgent.fusing, true);
  assert.match(encounter.retreat_reason, /正在引爆/);

  metadata[metadataKeys.indexOf('swell_dir')] = -1;
  metadata[metadataKeys.indexOf('is_ignited')] = true;
  const ignited = assessCombatEncounter({
    entities: { [creeper.id]: creeper }, origin, registry, health: 20, radius: 16,
  });
  assert.equal(ignited.urgent.fusing, true);
});

test('low health and several nearby mobs produce an explicit retreat decision', async () => {
  const entities = {
    1: makeEntity(1, 'zombie', 2),
    2: makeEntity(2, 'skeleton', -3),
    3: makeEntity(3, 'spider', 4),
  };
  let retreatedFrom = null;
  const result = await evaluateEncounterStep({
    entities,
    origin,
    health: 8,
    requestedTarget: entities[1],
    currentTarget: entities[1],
    retreat: async (target) => { retreatedFrom = target; return false; },
  });

  assert.equal(result.status, 'retreated');
  assert.equal(result.moved_away, false);
  assert.equal(retreatedFrom, result.encounter.primary.entity);
  assert.match(result.encounter.retreat_reason, /群怪威胁过高/);
});

test('a creeper fuse check uses metadata keys and ignores unrelated entity metadata', () => {
  const metadataKeys = ['shared_flags', 'swell_dir', 'is_powered', 'is_ignited'];
  const creeper = makeEntity(3, 'creeper', 3, { metadata: [0, -1, 0, false] });
  const encounter = assessCombatEncounter({
    entities: { [creeper.id]: creeper },
    origin,
    registry: { entitiesByName: { creeper: { metadataKeys } } },
    health: 20,
    radius: 16,
  });

  assert.equal(encounter.should_retreat, true);
  assert.equal(encounter.urgent.fusing, false);
  assert.match(encounter.retreat_reason, /苦力怕正在接近/);
});

test('calm Endermen are excluded from pressure and automatic target selection', () => {
  const metadataKeys = ['shared_flags', 'creepy', 'stared_at'];
  const enderman = makeEntity(7, 'enderman', 2, { metadata: [0, false, false] });
  const registry = { entitiesByName: { enderman: { metadataKeys } } };
  const encounter = assessCombatEncounter({
    entities: { [enderman.id]: enderman }, origin, registry, health: 20,
  });
  assert.equal(encounter.threats.length, 0);
  assert.equal(isAutomaticCombatTarget(enderman, registry), false);

  enderman.metadata[1] = true;
  const aggressive = assessCombatEncounter({
    entities: { [enderman.id]: enderman }, origin, registry, health: 20,
  });
  assert.equal(aggressive.threats.length, 1);
  assert.equal(isAutomaticCombatTarget(enderman, registry), true);
});

function piglinHitFixture() {
  const attacker = makeEntity(128, 'zombified_piglin', 253.2004);
  attacker.position = new Vec3(253.2004, 59, 250.3580);
  attacker.metadata = [];
  const metadataKeys = Array(9).fill(null).concat('health');
  attacker.metadata[9] = 20;
  const bystander = makeEntity(129, 'zombified_piglin', 253);
  bystander.position = new Vec3(253, 59, 251);
  const blaze = makeEntity(127, 'blaze', 252);
  blaze.position = new Vec3(252, 60, 250);
  const bot = {
    entity: { position: new Vec3(253.5, 59, 252) },
    entities: { 127: blaze, 128: attacker, 129: bystander },
    game: { dimension: 'the_nether' },
    registry: { entitiesByName: { zombified_piglin: { metadataKeys } } },
  };
  const hit = {
    source: attacker, player: bot.entity, sessionId: 'nether-11', dimension: 'the_nether',
    position: { x: 253.2, y: 59, z: 251.5 }, at: 1000, expiresAt: 2000,
  };
  return { bot, hit, attacker, bystander, blaze };
}

test('避险保持当前同次伤害的近身猪灵，普通遇敌选择仍只看见烈焰人', () => {
  const { bot, hit, attacker, bystander, blaze } = piglinHitFixture();
  assert.equal(currentZombifiedPiglinAttacker(bot, undefined, 'nether-11', 1050), null);
  assert.equal(currentZombifiedPiglinAttacker(bot, hit, 'nether-11', 1050), attacker);
  assert.equal(isAutomaticCombatTarget(bystander, bot.registry), false);
  const encounter = assessCombatEncounter({
    entities: bot.entities, origin: bot.entity.position, registry: bot.registry,
    currentTarget: attacker, health: 12,
  });
  assert.deepEqual(encounter.threats.map(({ entity }) => entity), [blaze]);
});

test('旧时间、实体替换、无效或死亡猪灵、切换会话或实际远离都不能沿用伤源', () => {
  const { bot, hit, attacker } = piglinHitFixture();
  const current = (sessionId = 'nether-11', now = 1050) =>
    currentZombifiedPiglinAttacker(bot, hit, sessionId, now);
  assert.equal(current('nether-11', 999), null);
  assert.equal(current('nether-11', 2000), null);
  assert.equal(current('new-session'), null);
  bot.game.dimension = 'overworld';
  assert.equal(current(), null);
  bot.game.dimension = 'the_nether';
  bot.entity = { ...hit.player };
  assert.equal(current(), null);
  bot.entity = hit.player;

  delete bot.entities[128];
  assert.equal(current(), null);
  bot.entities[128] = { ...attacker };
  assert.equal(current(), null);
  bot.entities[128] = attacker;
  attacker.isValid = false;
  assert.equal(current(), null);
  attacker.isValid = true;
  attacker.metadata[9] = 0;
  assert.equal(current(), null);
  attacker.metadata[9] = 20;

  attacker.position = attacker.position.offset(9, 0, 0);
  assert.equal(current(), null);
  bot.entity.position = bot.entity.position.offset(9, 0, 0);
  assert.equal(current(), null);
});

test('an explicitly engaged calm Enderman remains part of its encounter', () => {
  const enderman = makeEntity(7, 'enderman', 2, { metadata: { creepy: false, stared_at: false } });
  const encounter = assessCombatEncounter({
    entities: { [enderman.id]: enderman }, origin, health: 20, currentTarget: enderman,
  });
  assert.equal(encounter.threats.length, 1);
  assert.equal(encounter.threats[0].entity, enderman);
});

test('the combat loadout reads a weapon and worn armor from the Mineflayer inventory', () => {
  const loadout = combatEquipment({
    inventory: {
      items: () => [{ name: 'iron_sword' }],
      slots: [null, null, null, null, null, { name: 'iron_helmet' }, { name: 'iron_chestplate' },
        { name: 'iron_leggings' }, { name: 'iron_boots' }],
    },
  });
  assert.deepEqual(loadout, {
    weapon_tier: 3,
    armor_tier: 3,
    armor_pieces: 4,
    armor_protective_pieces: 4,
    combat_ready: true,
  });

  const thinArmor = combatEquipment({
    inventory: {
      items: () => [{ name: 'iron_sword' }],
      slots: [null, null, null, null, null, { name: 'iron_helmet' }, { name: 'leather_chestplate' },
        { name: 'leather_leggings' }, null],
    },
  });
  assert.equal(thinArmor.combat_ready, false);
  assert.equal(thinArmor.armor_protective_pieces, 1);

  const weapons = [{ name: 'wooden_axe' }, { name: 'diamond_sword' }, { name: 'iron_sword' }];
  assert.equal(bestMeleeWeapon({ inventory: { items: () => weapons } }), weapons[1]);
});

test('a Warden always triggers avoidance and a low-gear Ravager triggers retreat', async () => {
  const warden = makeEntity(8, 'warden', 15);
  const wardenResult = await evaluateEncounterStep({
    entities: { [warden.id]: warden }, origin, health: 20,
  });
  assert.equal(wardenResult.status, 'retreated');
  assert.match(wardenResult.encounter.retreat_reason, /監守者/);

  const ravager = makeEntity(9, 'ravager', 4);
  const lowGear = assessCombatEncounter({
    entities: { [ravager.id]: ravager }, origin, health: 20,
  });
  assert.equal(lowGear.should_retreat, true);
  assert.match(lowGear.retreat_reason, /装备不足.*ravager/);

  const prepared = assessCombatEncounter({
    entities: { [ravager.id]: ravager }, origin, health: 20,
    equipment: { combat_ready: true },
  });
  assert.equal(prepared.should_retreat, false);
});

test('low combat capacity lowers the group pressure threshold while equipped gear retains it', () => {
  const entities = {
    1: makeEntity(1, 'zombie', 3),
    2: makeEntity(2, 'zombie', -3),
    3: makeEntity(3, 'zombie', 0, { z: 3 }),
  };
  const lowGear = assessCombatEncounter({ entities, origin, health: 20, equipment: {
    weapon_tier: 0, armor_protective_pieces: 0, combat_ready: false,
  } });
  const ready = assessCombatEncounter({ entities, origin, health: 20, equipment: { combat_ready: true } });
  assert.equal(lowGear.pressure, 15);
  assert.equal(lowGear.should_retreat, true);
  assert.equal(ready.should_retreat, false);
});

test('retreat destination opens distance from a fuse threat without entering another mob range', () => {
  const creeper = makeEntity(10, 'creeper', 2);
  const zombie = makeEntity(11, 'zombie', -8);
  const threats = [
    { entity: creeper, name: 'creeper', distance: 2, fusing: true },
    { entity: zombie, name: 'zombie', distance: 8, fusing: false },
  ];
  const destination = chooseRetreatDestination(origin, threats, { stepDistance: 12 });
  assert.ok(destination);

  const creeperDistance = Math.hypot(destination.x - creeper.position.x, destination.z - creeper.position.z);
  const zombieDistance = Math.hypot(destination.x - zombie.position.x, destination.z - zombie.position.z);
  assert.ok(creeperDistance >= 12);
  assert.ok(zombieDistance >= 7);
  const destinationScore = retreatSafetyScore({ ...destination, y: origin.y }, threats);
  assert.ok(Number.isFinite(destinationScore));
  assert.ok(destinationScore > retreatSafetyScore(origin, threats));
});
