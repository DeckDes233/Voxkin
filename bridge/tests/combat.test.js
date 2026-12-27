import assert from 'node:assert/strict';
import test from 'node:test';
import { EventEmitter } from 'node:events';
import createEntity from 'prismarine-entity';
import createItem from 'prismarine-item';
import createRegistry from 'prismarine-registry';

import { canEatOutsideBlazeFire, clearShelteredBlazeGuard, crystalAimPoint, defendWitherSkeleton, exposedBlaze, inHuntingReach, nearbyFoodAnimal, retreatFromBlaze, shieldFromCreeper, skills, visibleCrystalAim } from '../skills/combat.js';
import { runCombatSession } from '../combat_session.js';
import { Vec3 } from 'vec3';

function combatWorld(ctx, onAttack) {
  if (!ctx.bot.emit) ctx.bot = Object.assign(new EventEmitter(), ctx.bot);
  const bot = ctx.bot;
  const vector = point => point instanceof Vec3 ? point : new Vec3(point.x, point.y, point.z);
  let now = 0;
  const sleep = ctx.sleep;
  ctx.sleep = async ms => { now += ms; await sleep?.(ms); };
  ctx.combatNow = () => now;
  bot.world ??= { raycast: () => null };
  bot.lookAt ??= async () => {};
  bot.attack = target => {
    onAttack?.(target);
    bot.emit('entityHurt', target, bot.entity);
    bot.emit('entityDead', target);
    target.isValid = false;
    bot.emit('entityGone', target);
  };
  ctx.attackEntity = (target, options) => {
    bot.entity.position = vector(bot.entity.position);
    target.position = vector(target.position);
    return runCombatSession(ctx, target, options);
  };
}

test('瞄准猎物前复查实际剑距和遮挡', () => {
  const pig = {name: 'pig', height: 0.9, position: new Vec3(2.5, 64, 0.5)};
  const bot = {entity: {position: new Vec3(0.5, 64, 0.5)}, world: {raycast: () => ({name: 'stone'})}};
  assert.equal(inHuntingReach(bot,pig),false);
  bot.world.raycast = () => null;
  assert.equal(inHuntingReach(bot,pig),true);
  pig.position.x = 4.2;
  assert.equal(inHuntingReach(bot,pig),false);
});

test('已经装备副手盾时，原地反击会先举盾再出剑，并在结束时收盾', async () => {
  const position = new Vec3(0.5, 64, 0.5);
  const target = {id: 1, name: 'wither_skeleton', position: new Vec3(2.5, 64, 0.5), isValid: true};
  const sword = {name: 'iron_sword'};
  const steps = [];
  const bot = Object.assign(new EventEmitter(), {entity: {position}, health: 20, entities: {1: target},
    world: {raycast: () => null},
    inventory: {slots: {45: {name: 'shield'}}, items: () => [sword]},
    blockAt: p => p.y === 63 ? {name: 'nether_bricks', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'},
    async equip(item, slot) { assert.equal(item, sword); assert.equal(slot, 'hand'); },
    async lookAt() {},
    activateItem(offhand) { assert.equal(offhand, true); this.usingHeldItem = true; steps.push('raise'); },
    deactivateItem() { this.usingHeldItem = false; steps.push('lower'); },
    attack(enemy) { assert.equal(enemy, target); steps.push('attack'); this.emit('entityDead', enemy); enemy.isValid = false; },
  });
  assert.equal(await defendWitherSkeleton({bot, sleep: async () => {}, log() {}}, target), true);
  assert.deepEqual(steps, ['raise', 'lower', 'attack', 'raise', 'lower']);
});

function shieldAlertScene(distance = 6.791369) {
  const steps = [];
  const bot = {
    health: 19, game: {dimension: 'overworld'},
    entity: {position: new Vec3(58.508, 64, 143.612), onGround: true},
    inventory: {slots: {45: {name: 'shield'}}, items: () => []},
    blockAt: p => p.y === 63 ? {name: 'grass_block', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'},
    async lookAt(p) { steps.push(['look', p.x]); },
    activateItem(offhand) { assert.equal(offhand, true); this.usingHeldItem = true; steps.push('raise'); },
    deactivateItem() { this.usingHeldItem = false; steps.push('lower'); },
  };
  const threat = {id: 1275, name: 'creeper', position: bot.entity.position.offset(distance, 0, 0), isValid: true};
  const ctx = {bot, INDEPENDENT: true, log() {}, async sleep(ms) { steps.push(ms); }};
  return {bot, steps, threat, ctx};
}

test('独立模式在 6.79 格警戒时面向来敌，起爆跨过旧超时仍持盾', async () => {
  const {bot, steps, threat, ctx} = shieldAlertScene();
  let rounds = 0;
  const sleep = ctx.sleep;
  ctx.sleep = async ms => {
    await sleep(ms);
    if (ms !== 100) return;
    assert.equal(bot.usingHeldItem, true);
    if (++rounds === 24) {
      threat.position = bot.entity.position.offset(2.75, 0, 0);
      threat.swellDirection = 1;
    }
    if (rounds === 32) threat.isValid = false;
  };
  assert.equal(await shieldFromCreeper(ctx, threat), true);
  assert.deepEqual(steps.slice(0, 3), [['look', bot.entity.position.x + 6.791369], 'raise', 250]);
  assert.equal(rounds, 32);
  assert.equal(steps.filter(s => s === 'lower').length, 1);
  assert.equal(bot.usingHeldItem, false);
});

test('独立模式远端警戒只在已持盾、有干地且目标仍有效时接管', async () => {
  for (const change of ['far', 'invalid', 'missing', 'wet', 'not-grounded', 'interactive']) {
    const {bot, steps, threat, ctx} = shieldAlertScene(change === 'far' ? 7.05 : 6.791369);
    if (change === 'missing') delete bot.inventory.slots[45];
    if (change === 'invalid') threat.isValid = false;
    if (change === 'wet') bot.entity.isInWater = true;
    if (change === 'not-grounded') bot.entity.onGround = false;
    if (change === 'interactive') ctx.INDEPENDENT = false;
    assert.equal(await shieldFromCreeper(ctx, threat), false);
    assert.deepEqual(steps, []);
  }
});

test('七格警戒转身过程中状态改变必须在激活盾牌之前重新核对', async () => {
  for (const issue of ['wet', 'air', 'far', 'invalid', 'lost', 'ground']) {
    const {bot, threat, ctx, steps} = shieldAlertScene();
    bot.lookAt = async () => {
      if (issue === 'wet') bot.entity.isInWater = true;
      if (issue === 'air') bot.entity.onGround = false;
      if (issue === 'far') threat.position = bot.entity.position.offset(7.2, 0, 0);
      if (issue === 'invalid') threat.isValid = false;
      if (issue === 'lost') delete bot.inventory.slots[45];
      if (issue === 'ground') bot.blockAt = () => null;
    };
    assert.equal(await shieldFromCreeper(ctx, threat), false);
    assert.deepEqual(steps, []);
  }
});

test('独立模式防爆时取消要收盾，失盾或敌人不动不会误报脱险', async () => {
  for (const issue of ['cancelled', 'broken', 'stationary']) {
    const {bot, threat, ctx, steps} = shieldAlertScene();
    ctx.sleep = async ms => {
      if (ms !== 100) return;
      if (issue === 'cancelled') ctx.interrupted = true;
      if (issue === 'broken') delete bot.inventory.slots[45];
    };
    if (issue === 'cancelled') await assert.rejects(shieldFromCreeper(ctx, threat), /打断/);
    else assert.equal(await shieldFromCreeper(ctx, threat), false);
    assert.equal(steps.filter(s => s === 'lower').length, 1);
    assert.ok(steps.length < 60);
  }
});

test('苦力怕消失前保持面向来袭方向并持续举盾', async () => {
  const bot = {entity: {position: new Vec3(0.5, 64, 0.5)},
    inventory: {slots: {45: {name: 'shield'}}},
    async lookAt(point) { assert.equal(point.x, 4.5); },
    activateItem(offhand) { assert.equal(offhand, true); this.usingHeldItem = true; },
    deactivateItem() { this.usingHeldItem = false; },
  };
  const threat = {position: new Vec3(4.5, 64, 0.5), isValid: true};
  const ctx = {bot, log() {}, async sleep(time) { if (time === 100) { assert.equal(bot.usingHeldItem, true); threat.isValid = false; } }};
  assert.equal(await shieldFromCreeper(ctx, threat), true);
  assert.equal(bot.usingHeldItem, false);
});

test('a healthy respawn can observe a nearby dry food source in daylight', () => {
  let wet = false;
  const bot = {
    entity: {position: new Vec3(0, 64, 0)}, health: 20, food: 20, time: {isDay: true},
    game: {dimension: 'overworld'}, entities: {1: {name: 'sheep', position: new Vec3(10, 64, 0)}},
    blockAt: p => p.y === 63 ? {name: 'dirt', boundingBox: 'block'} : {name: wet ? 'water' : 'air', boundingBox: 'empty'},
  };
  assert.equal(nearbyFoodAnimal(bot), true);
  wet = true;
  assert.equal(nearbyFoodAnimal(bot), false);
  wet = false;
  bot.time.isDay = false;
  assert.equal(nearbyFoodAnimal(bot), false);
  Object.assign(bot, {health: 6, food: 14});
  assert.equal(nearbyFoodAnimal(bot), true);
});

test('low hunger still observes nearby food animals on safe daylight footing', () => {
  const pig = {name: 'pig', position: new Vec3(6, 64, 0), isValid: true};
  const bot = {
    entity: {position: new Vec3(0, 64, 0)}, health: 18, food: 6,
    time: {isDay: true}, game: {dimension: 'overworld'}, entities: {1: pig},
    blockAt: p => p.y === 63 ? {name: 'dirt', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'},
  };
  assert.equal(nearbyFoodAnimal(bot), true);
  pig.position.x = 25;
  assert.equal(nearbyFoodAnimal(bot), false);
  pig.position.x = 6;
  bot.time.isDay = false;
  assert.equal(nearbyFoodAnimal(bot), false);
});

test('a fully charged Java arrow reaches an elevated crystal at the computed angle', () => {
  const feet = new Vec3(40.5, 61, 8.5);
  const bot = { entity: { position: feet, eyeHeight: 1.62 } };
  const crystal = { position: new Vec3(33.5, 83, 24.5), height: 2 };
  const aim = crystalAimPoint(bot, crystal);
  let velocity = aim.minus(feet.offset(0, 1.62, 0)).normalize().scaled(3);
  let p = feet.offset(0, 1.52, 0);
  let distance = Infinity;
  for (let tick = 0; tick < 30; tick++) {
    for (let i = 0; i < 10; i++) distance = Math.min(distance, p.plus(velocity.scaled(i / 10)).distanceTo(crystal.position.offset(0, 1, 0)));
    p = p.plus(velocity);
    velocity = velocity.scaled(0.99).offset(0, -0.05, 0);
  }
  assert.ok(distance < 0.35);
});

test('crystal shots ignore a block intersection beyond the checked segment and stop at a nearer one', () => {
  const feet = new Vec3(0.5, 64, 0.5);
  const crystal = { position: new Vec3(25.5, 75, 1.5), height: 2 };
  let beyond = true;
  const block = { position: new Vec3(0, 0, 0), shapes: [[0, 0, 0, 1, 1, 1]] };
  const world = { raycast(origin, direction, range, matches) {
    const distance = beyond ? range + 0.1 : range / 2;
    const iterator = { intersect: () => ({ pos: origin.plus(direction.scaled(distance)) }) };
    return matches(block, iterator) ? block : null;
  } };
  const bot = { entity: { position: feet, eyeHeight: 1.62 }, world };
  assert.ok(visibleCrystalAim(bot, crystal));
  beyond = false;
  assert.equal(visibleCrystalAim(bot, crystal), null);
});

function makeSheep(id, colorIndex = 0, sheared = false, baby = false) {
  const metadata = {};
  metadata[16] = baby;
  metadata[17] = colorIndex | (sheared ? 0x10 : 0);
  return {
    id,
    name: 'sheep',
    type: 'animal',
    isValid: true,
    position: { x: id, y: 0, z: 0 },
    metadata,
  };
}

function makeContext(sheep, { color = 'white', wool = 0, giveWool = true, woolPerSheep = 3, shears = true } = {}) {
  const itemName = `${color}_wool`;
  const inventory = { [itemName]: wool };
  const botPosition = {
    x: 0,
    y: 0,
    z: 0,
    distanceTo(position) {
      return Math.hypot(this.x - position.x, this.y - position.y, this.z - position.z);
    },
  };
  const bot = {
    entity: { position: botPosition },
    time: { timeOfDay: 6000 },
    health: 20,
    food: 20,
    entities: Object.fromEntries(sheep.map((entity) => [entity.id, entity])),
    pathfinder: { movements: { liquidCost: 12, blocksToAvoid: new Set() } },
    blockAt(position) {
      if (position.y === 0) return { name: 'grass_block', boundingBox: 'block' };
      return { name: 'air', boundingBox: 'empty' };
    },
    findBlocks({ matching, maxDistance }) {
      const supports = [];
      for (let index = 0; index < 48; index += 1) {
        const angle = (Math.PI * 2 * index) / 48;
        const distance = 12 + (index % 4);
        const position = {
          x: Math.round(botPosition.x + Math.cos(angle) * distance),
          y: 0,
          z: Math.round(botPosition.z + Math.sin(angle) * distance),
        };
        if (Math.hypot(position.x - botPosition.x, position.z - botPosition.z) > maxDistance) continue;
        if (matching({ name: 'grass_block', boundingBox: 'block' })) supports.push(position);
      }
      return supports;
    },
    inventory: {
      items: () => shears ? [{ name: 'shears' }] : [],
    },
    async equip() {},
    async activateEntity(entity) {
      entity.metadata[17] |= 0x10;
    },
  };
  return {
    bot,
    registry: {
      blocksByName: {
        water: { id: 8 },
        flowing_water: { id: 9 },
        bubble_column: { id: 10 },
      },
      entitiesByName: {
        sheep: { metadataKeys: ['shared_flags', 'air_supply', 'custom_name', 'custom_name_visible', 'silent', 'no_gravity', 'pose', 'ticks_frozen', 'living_entity_flags', 'health', 'effect_particles', 'effect_ambience', 'arrow_count', 'stinger_count', 'sleeping_pos', 'mob_flags', 'baby', 'wool'] },
      },
    },
    countItem: (name) => inventory[name] || 0,
    itemLabel: (name) => name,
    async approach() {},
    async sleep() {},
    isSleepTime: () => false,
    isThunderstorm: () => false,
    nearbyHostiles: () => [],
    walkOnce: async () => 'unreachable',
    async collectDrops(range, name) {
      assert.equal(range, 6);
      assert.equal(name, itemName);
      if (giveWool) inventory[itemName] += woolPerSheep;
      return { picked: giveWool ? { [itemName]: woolPerSheep } : {}, missed: giveWool ? [] : [itemName] };
    },
  };
}

test('hunt_material wool completes one color without shears and ignores babies and shorn sheep', async () => {
  const ctx = makeContext([makeSheep(1, 15), makeSheep(2), makeSheep(3, 15),
    makeSheep(4, 15, true), makeSheep(5, 15, false, true)],
    { color: 'black', wool: 1, woolPerSheep: 1, shears: false });
  const attacked = [];
  combatWorld(ctx, target => attacked.push(target.id));
  const result = await skills.hunt_material.handler({ item: 'wool', count: 3 }, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(attacked, [1, 3]);
  assert.equal(ctx.countItem('black_wool'), 3);
});

test('hunt_material wool wanders when no sheep are loaded and verifies drops after finding them', async () => {
  const ctx = makeContext([], { woolPerSheep: 1, shears: false });
  let walked = 0;
  ctx.walkOnce = async (x, y, z) => {
    walked += 1;
    Object.assign(ctx.bot.entity.position, { x, y, z });
    const sheep = makeSheep(walked);
    sheep.position = { x: x + 1, y, z };
    ctx.bot.entities[sheep.id] = sheep;
    return 'reached';
  };
  combatWorld(ctx);
  assert.equal((await skills.hunt_material.handler({ item: 'wool', count: 3 }, ctx)).status, 'succeeded');
  assert.equal(walked, 3);
  assert.equal(ctx.countItem('white_wool'), 3);
});

test('找羊毛时跳过走不到的羊，尚无该色羊毛就选择可达的颜色', async () => {
  const gray = [makeSheep(1, 7), makeSheep(2, 7)];
  gray[0].position = {x: 10, y: 1, z: 0};
  gray[1].position = {x: 11, y: 1, z: 0};
  const white = makeSheep(3);
  const ctx = makeContext([...gray, white], {woolPerSheep: 1, shears: false});
  const attempted = [];
  const attacked = [];
  ctx.approach = async target => {attempted.push(target.id); return false;};
  combatWorld(ctx, target => attacked.push(target.id));
  const result = await skills.hunt_material.handler({item: 'wool', count: 1}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(attempted, [1, 2]);
  assert.deepEqual(attacked, [3]);
});

function makePosition(x, y, z) {
  return new Vec3(x, y, z);
}

function makeCombatSearchContext({ species = 'spider', item = 'string', targetAtStep = 0, dropsPerKill = 1, initialCount = 0 } = {}) {
  const inventory = { [item]: initialCount };
  const position = makePosition(0, 1, 0);
  const walked = [];
  let hostileAtStep = 0;
  const bot = Object.assign(new EventEmitter(), {
    entity: { position },
    health: 20,
    entities: {},
    pathfinder: { movements: { liquidCost: 12, blocksToAvoid: new Set([99]) } },
    blockAt(blockPosition) {
      if (Math.floor(blockPosition.y) === 0) return { name: 'stone', boundingBox: 'block' };
      return { name: 'air', boundingBox: 'empty' };
    },
    findBlocks({ matching, maxDistance }) {
      const supports = [];
      for (let dx = -18; dx <= 18; dx += 3) {
        for (let dz = -18; dz <= 18; dz += 3) {
          const candidate = {
            x: Math.floor(position.x) + dx,
            y: 0,
            z: Math.floor(position.z) + dz,
          };
          if (Math.hypot(dx, dz) > maxDistance) continue;
          if (matching({ name: 'stone', boundingBox: 'block', position: candidate })) supports.push(candidate);
        }
      }
      return supports;
    },
    attack(target) { this.emit('entityDead', target); target.isValid = false; },
    async lookAt() {},
  });
  const ctx = {
    bot,
    registry: {
      blocksByName: {
        water: { id: 8 },
        flowing_water: { id: 9 },
        bubble_column: { id: 10 },
      },
    },
    interrupted: false,
    countItem: (name) => inventory[name] || 0,
    itemLabel: (name) => name,
    nearbyHostiles: () => walked.length >= hostileAtStep ? (hostileAtStep ? [{ name: 'zombie' }] : []) : [],
    blockIsWater: () => false,
    findRangedWeapon: () => null,
    async approach() {},
    async collectDrops(_range, name) {
      inventory[name] = (inventory[name] || 0) + dropsPerKill;
      return { picked: { [name]: dropsPerKill }, missed: [] };
    },
    async syncInventory() {},
    async sleep() {},
    log() {},
    random: () => 0.25,
    walked,
    setHostileAtStep(step) { hostileAtStep = step; },
    async walkOnce(x, y, z) {
      walked.push({ x, y, z });
      position.x = x;
      position.y = y;
      position.z = z;
      if (targetAtStep === walked.length) {
        const target = {
          id: 100 + walked.length,
          name: species,
          isValid: true,
          position: makePosition(x + 2, y, z),
        };
        bot.entities[target.id] = target;
      }
      if (typeof ctx.onWalk === 'function') return ctx.onWalk();
      return 'reached';
    },
  };
  combatWorld(ctx);
  return { ctx, inventory, walked, bot };
}

function makeAnimalSearchContext(options = {}) {
  const search = makeCombatSearchContext({
    species: options.species || 'pig',
    item: options.item || 'porkchop',
    targetAtStep: options.targetAtStep || 0,
  });
  const { ctx } = search;
  ctx.bot.food = 20;
  ctx.bot.time = { day: 1, timeOfDay: 6000 };
  ctx.isSleepTime = () => false;
  ctx.isThunderstorm = () => false;
  ctx.findHostile = () => ctx.nearbyHostiles(16).length > 0
    ? { name: 'zombie', position: makePosition(ctx.bot.entity.position.x + 1, ctx.bot.entity.position.y, ctx.bot.entity.position.z) }
    : null;
  ctx.retreatFrom = async () => {};
  return search;
}

test('combat material search advances to a new supported waypoint before hunting', async () => {
  const { ctx, inventory, walked } = makeCombatSearchContext({ targetAtStep: 2 });

  const result = await skills.hunt_material.handler({ item: 'string', count: 1, radius: 48, min_health: 12 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(inventory.string, 1);
  assert.equal(walked.length, 2);
  assert.notDeepEqual(walked[0], walked[1]);
});

test('nearby material hunt stops when the observed target has left', async () => {
  const { ctx, bot, walked } = makeCombatSearchContext();
  bot.entity.position.floored = () => makePosition(0, 1, 0);
  await assert.rejects(
    skills.hunt_material.handler({item: 'string', count: 1, nearby_only: true}, ctx),
    /还差 1 个string/,
  );
  assert.equal(walked.length, 0);
});

test('surface material search skips underground and failed targets before moving on', async () => {
  const { ctx, bot, walked } = makeCombatSearchContext({ targetAtStep: 1 });
  function onBlock() {
    return makePosition(Math.floor(this.x), Math.floor(this.y), Math.floor(this.z));
  }
  bot.game = { dimension: 'overworld' };
  const underground = { id: 1, name: 'spider', position: makePosition(2, -5, 0) };
  const inaccessible = { id: 2, name: 'spider', position: makePosition(5, 1, 0) };
  bot.entities = { 1: underground, 2: inaccessible };
  const approaches = [];
  ctx.approach = async entity => {
    approaches.push(entity.id);
    return false;
  };
  for (const entity of [bot.entity, underground, inaccessible]) entity.position.floored = onBlock;
  const originalWalk = ctx.walkOnce;
  ctx.walkOnce = async (...args) => {
    const result = await originalWalk(...args);
    bot.entities[101].position.floored = onBlock;
    return result;
  };

  const result = await skills.hunt_material.handler({ item: 'string', count: 1 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.deepEqual(approaches, [2]);
  assert.equal(walked.length, 1);
});

test('combat material search preserves partial drops when its waypoint budget is exhausted', async () => {
  const { ctx, inventory, walked } = makeCombatSearchContext({ targetAtStep: 1, dropsPerKill: 1 });

  await assert.rejects(
    skills.hunt_material.handler({ item: 'string', count: 2, radius: 48, min_health: 12 }, ctx),
    /还差 1 个string/,
  );

  assert.equal(inventory.string, 1);
  assert.equal(walked.length, 8);
  assert.equal(new Set(walked.map(({ x, z }) => `${x},${z}`)).size, walked.length);
  // 固定朝 +Z 搜索，每一段都必须向前推进，不能绕回旧区域。
  let previousZ = 0;
  for (const waypoint of walked) {
    assert.ok(waypoint.z > previousZ + 3, JSON.stringify(walked));
    previousZ = waypoint.z;
  }
});

test('hunt_material stops before attacking when health drops during the chase', async () => {
  const { ctx, bot } = makeCombatSearchContext();
  const spider = {
    id: 70,
    name: 'spider',
    isValid: true,
    position: makePosition(5, 1, 0),
  };
  bot.entities[spider.id] = spider;
  bot.health = 13;
  let attacks = 0;
  ctx.approach = async () => {
    bot.health = 10;
    spider.position = makePosition(2, 1, 0);
  };
  ctx.attackEntity = async () => { attacks += 1; };

  await assert.rejects(
    skills.hunt_material.handler({ item: 'string', count: 1, min_health: 12 }, ctx),
    /血量不足/,
  );

  assert.equal(attacks, 0);
});

test('hunt_material treats count as total inventory and gathers only the remaining amount', async () => {
  const { ctx, inventory, walked } = makeCombatSearchContext({ targetAtStep: 1, initialCount: 1 });

  const result = await skills.hunt_material.handler({ item: 'string', count: 2 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(inventory.string, 2);
  assert.equal(walked.length, 1);
});

test('enderman search advances across distinct waypoints and keeps the earned pearl', async () => {
  const { ctx, inventory, walked } = makeCombatSearchContext({
    species: 'enderman',
    item: 'ender_pearl',
    targetAtStep: 3,
  });

  const result = await skills.hunt_enderman.handler({ count: 1, radius: 48 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(inventory.ender_pearl, 1);
  assert.equal(walked.length, 3);
  assert.equal(new Set(walked.map(({ x, z }) => `${x},${z}`)).size, walked.length);
});

test('hunt_enderman stops before engaging a visible target at its health floor', async () => {
  const { ctx, bot } = makeCombatSearchContext({ species: 'enderman', item: 'ender_pearl' });
  const enderman = {
    id: 80,
    name: 'enderman',
    isValid: true,
    position: makePosition(2, 1, 0),
  };
  bot.entities[enderman.id] = enderman;
  bot.health = 8;
  let attacks = 0;
  bot.attack = () => { attacks += 1; };

  await assert.rejects(
    skills.hunt_enderman.handler({ count: 1, radius: 48 }, ctx),
    /血量不足/,
  );

  assert.equal(attacks, 0);
});

test('hunt_enderman counts prior pearls toward the requested total', async () => {
  const { ctx, inventory, walked } = makeCombatSearchContext({
    species: 'enderman',
    item: 'ender_pearl',
    targetAtStep: 1,
    initialCount: 1,
  });

  const result = await skills.hunt_enderman.handler({ count: 2, radius: 48 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(inventory.ender_pearl, 2);
  assert.equal(walked.length, 1);
});

test('hunt_enderman uses melee and does not spend arrows even when a bow is available', async () => {
  const { ctx, inventory, bot } = makeCombatSearchContext({
    species: 'enderman',
    item: 'ender_pearl',
    targetAtStep: 1,
  });
  ctx.bot.blockAt = () => ({ name: 'air', boundingBox: 'empty' });
  let shots = 0;
  let attacks = 0;
  ctx.findRangedWeapon = () => ({ bow: { name: 'bow' }, arrows: { name: 'arrow' } });
  ctx.shootAt = async () => { shots += 1; return true; };
  bot.attack = (target) => {
    attacks += 1;
    bot.emit('entityDead', target);
    target.isValid = false;
  };

  const result = await skills.hunt_enderman.handler({ count: 1, radius: 48 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(inventory.ender_pearl, 1);
  assert.equal(shots, 0);
  assert.equal(attacks, 1);
  assert.doesNotMatch(result.detail, /水源|硬追/);
  assert.doesNotMatch(result.detail, /服务器曾报告末影人乘载状态/);
});

test('末影人离开加载范围时不报告击杀，也不把消失当成掉落', async () => {
  const {ctx, inventory, bot} = makeCombatSearchContext({
    species: 'enderman', item: 'ender_pearl', targetAtStep: 1,
  });
  bot.attack = target => {
    bot.emit('entityMoved', target);
    bot.emit('entityGone', target);
    target.isValid = false;
    delete bot.entities[target.id];
  };
  await assert.rejects(skills.hunt_enderman.handler({count: 1}, ctx), /只拿到 0 颗/);
  assert.equal(inventory.ender_pearl, 0);
  assert.equal(bot.listenerCount('entityDead'), 0);
});

test('有连续两格净高的掩体时在掩体内引末影人，直到它进入近战距离', async () => {
  const {ctx, bot} = makeCombatSearchContext({species: 'enderman', item: 'ender_pearl'});
  const start = new Vec3(0.5, 64, 0.5);
  const target = {id: 80, name: 'enderman', isValid: true, position: start.offset(6, 0, 0)};
  bot.entity.position = start;
  bot.entities = {80: target};
  bot.blockAt = p => p.y === 63 || (p.y === 66 && p.z === 0 && [-1, 0].includes(p.x))
    ? {name: 'stone', boundingBox: 'block', shapes: [[0, 0, 0, 1, 1, 1]]}
    : {name: 'air', boundingBox: 'empty'};
  bot.world = {raycast: () => null};
  const aims = [];
  bot.lookAt = async aim => { aims.push(aim); };
  ctx.approach = async () => assert.fail('从掩体走出去追末影人');
  ctx.sleep = async () => {
    if (aims.length === 1) target.position = start.offset(2.5, 0, 0);
  };
  const result = await skills.hunt_enderman.handler({count: 1}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(aims[0].y, 66.55);
  assert.equal(aims[1].y, 65.25);
  assert.equal(bot.entity.position, start);
});

test('下界搜末影人沿连通干地优先向已观察的诡异森林移动', async () => {
  const {ctx, bot, inventory} = makeCombatSearchContext({species: 'enderman', item: 'ender_pearl'});
  bot.game = {dimension: 'the_nether'};
  bot.entity = {position: new Vec3(0.5, 64, 0.5), onGround: true};
  const controls = {};
  bot.blockAt = p => p.y === 63
    ? {name: 'netherrack', boundingBox: 'block'}
    : {name: 'air', boundingBox: 'empty', biome: {name: p.x >= 3 ? 'warped_forest' : 'nether_wastes'}};
  bot.look = async yaw => { bot.yaw = yaw; };
  bot.setControlState = (name, enabled) => { controls[name] = enabled; };
  ctx.walkOnce = async () => assert.fail('下界搜索绕过逐格支撑核验');
  ctx.sleep = async () => {
    if (controls.forward) {
      bot.entity.position = bot.entity.position.offset(-Math.sin(bot.yaw) * 0.25, 0, -Math.cos(bot.yaw) * 0.25);
    }
    if (bot.entity.position.x > 7 && !(41 in bot.entities)) {
      bot.entities[41] = {id: 41, name: 'enderman', isValid: true, position: new Vec3(9.5, 64, 0.5)};
    }
  };
  const result = await skills.hunt_enderman.handler({count: 1}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(inventory.ender_pearl, 1);
  assert.ok(bot.entity.position.x > 7);
  assert.equal(result.data.inventory.ender_pearl, 1);
  const route = result.data.pearl_search.visited;
  assert.deepEqual(route[0], {x: 1, y: 64, z: 0});
  assert.deepEqual(route.at(-1), {x: 8, y: 64, z: 0});
});

test('低顶挡住末影人的眼睛时，沿干地走到能看清目标的檐口再引怪', async () => {
  const {ctx, bot, inventory} = makeCombatSearchContext({species: 'enderman', item: 'ender_pearl'});
  const {default: worldLoader} = await import('prismarine-world');
  const {default: chunkLoader} = await import('prismarine-chunk');
  const {default: dataLoader} = await import('minecraft-data');
  const stone = dataLoader('1.21.1').blocksByName.stone.defaultState;
  const World = worldLoader('1.21.1'), Chunk = chunkLoader('1.21.1');
  const column = new Chunk();
  bot.world = new World(null).sync;
  for (let x = 0; x < 16; x++) for (let z = 0; z < 16; z++) {
    column.setBlockStateId(new Vec3(x, 63, z), stone);
    if (x >= 1 && x <= 8 && z >= 7 && z <= 9) column.setBlockStateId(new Vec3(x, 66, z), stone);
  }
  bot.world.setColumn(0, 0, column, false);
  bot.blockAt = p => bot.world.getBlock(p);
  bot.game = {dimension: 'the_nether'};
  const start = new Vec3(3.5, 64, 8.5);
  bot.entity = {position: start, onGround: true};
  const target = {id: 81, name: 'enderman', isValid: true, position: start.offset(8, 0, 0)};
  bot.entities = {81: target};
  const obstruction = (aim) => {
    const eye = bot.entity.position.offset(0, 1.62, 0);
    const ray = aim.minus(eye);
    const distance = ray.norm();
    return bot.world.raycast(eye, ray.scaled(1 / distance), distance);
  };
  assert.equal(obstruction(target.position.offset(0, 2.55, 0))?.name, 'stone');
  const controls = {};
  let lured = false;
  bot.look = async yaw => { bot.yaw = yaw; };
  bot.setControlState = (key, value) => { controls[key] = value; };
  bot.lookAt = async aim => {
    if (aim.y < 66) return;
    assert.equal(obstruction(aim), null);
    assert.equal(bot.blockAt(bot.entity.position.offset(0, 2, 0)).name, 'stone');
    lured = true;
    target.position = bot.entity.position.offset(2.3, 0, 0);
  };
  ctx.approach = async () => assert.fail('在有可达檐口时离开掩体追怪');
  ctx.sleep = async ms => {
    if (controls.forward) bot.entity.position = bot.entity.position.offset(-Math.sin(bot.yaw) * .25, 0, -Math.cos(bot.yaw) * .25);
    if (ms === 350 && !lured) assert.fail('目标眼睛被低顶遮挡时仍停在洞内等待');
  };
  const result = await skills.hunt_enderman.handler({count: 1}, ctx);
  assert.equal(lured, true);
  assert.equal(result.status, 'succeeded');
  assert.equal(inventory.ender_pearl, 1);
});

test('enderman search stops at its finite waypoint budget', async () => {
  const { ctx, walked } = makeCombatSearchContext({ species: 'enderman', item: 'ender_pearl' });

  const failure = await skills.hunt_enderman.handler({ count: 2, radius: 48 }, ctx).catch((error) => error);
  assert.ok(failure instanceof Error);
  assert.match(failure.message, /有限安全搜索未能确认附近有末影人.*有限安全搜索路线耗尽/);
  assert.doesNotMatch(failure.message, /附近 48 格内没有末影人/);

  assert.equal(walked.length, 8);
  assert.equal(ctx.bot.pathfinder.movements.liquidCost, 12);
  assert.deepEqual([...ctx.bot.pathfinder.movements.blocksToAvoid], [99]);
});

test('换位后能再次发现瞬移到剑距的同一只末影人', async () => {
  const {ctx, bot} = makeCombatSearchContext({species: 'enderman', item: 'ender_pearl'});
  bot.game = {dimension: 'the_nether'};
  bot.entity = {position: new Vec3(0.5, 64, 0.5), onGround: true};
  const target = {id: 71, name: 'enderman', isValid: true, position: new Vec3(15.5, 64, 0.5)};
  bot.entities = {71: target};
  bot.blockAt = p => p.y === 63 ? {name: 'netherrack', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'};
  let forward = false;
  bot.look = async yaw => { bot.yaw = yaw; };
  bot.setControlState = (key, value) => { if (key === 'forward') forward = value; };
  ctx.sleep = async () => {
    if (!forward) return;
    bot.entity.position = bot.entity.position.offset(-Math.sin(bot.yaw) * .25, 0, -Math.cos(bot.yaw) * .25);
    if (bot.entity.position.x >= 7.5 && target.position.x === 15.5) {
      target.position = bot.entity.position.offset(2, 0, 0);
    }
  };
  const result = await skills.hunt_enderman.handler({count: 1}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(target.isValid, false);
});

test('combat search stops on cancellation and restores pathfinder safety settings', async () => {
  const { ctx, walked, bot } = makeCombatSearchContext();
  ctx.onWalk = () => {
    ctx.interrupted = true;
    return 'stopped';
  };

  await assert.rejects(
    skills.hunt_material.handler({ item: 'string', count: 1, radius: 48, min_health: 12 }, ctx),
    /被新的指令打断/,
  );

  assert.equal(walked.length, 1);
  assert.equal(bot.pathfinder.movements.liquidCost, 12);
  assert.deepEqual([...bot.pathfinder.movements.blocksToAvoid], [99]);
});

test('enderman search observes cancellation at its first waypoint', async () => {
  const { ctx, walked, bot } = makeCombatSearchContext({ species: 'enderman', item: 'ender_pearl' });
  ctx.onWalk = () => {
    ctx.interrupted = true;
    return 'stopped';
  };

  await assert.rejects(
    skills.hunt_enderman.handler({ count: 1, radius: 48 }, ctx),
    /被新的指令打断/,
  );

  assert.equal(walked.length, 1);
  assert.equal(bot.pathfinder.movements.liquidCost, 12);
  assert.deepEqual([...bot.pathfinder.movements.blocksToAvoid], [99]);
});

test('combat search stops when hostiles appear after a waypoint without continuing the route', async () => {
  const { ctx, walked, bot } = makeCombatSearchContext();
  ctx.setHostileAtStep(1);

  await assert.rejects(
    skills.hunt_material.handler({ item: 'string', count: 1, radius: 48, min_health: 12 }, ctx),
    error => error.data.reason === 'nearby_hostiles' && error.data.radius === 12 && error.data.hostiles.length > 0,
  );

  assert.equal(walked.length, 1);
  assert.equal(bot.pathfinder.movements.liquidCost, 12);
  assert.deepEqual([...bot.pathfinder.movements.blocksToAvoid], [99]);
});

test('缺粮时步行寻找附近的猎物，拾取后恢复寻路设置', async () => {
  const {ctx, inventory, walked} = makeAnimalSearchContext({targetAtStep: 1});
  ctx.bot.food = 7;
  const movements = ctx.bot.pathfinder.movements;
  Object.assign(movements, {allowSprinting: true, allowParkour: true, canDig: true});
  ctx.onWalk = () => {
    assert.equal(movements.allowSprinting, false);
    assert.equal(movements.allowParkour, false);
    assert.equal(movements.canDig, false);
    return 'reached';
  };
  await assert.rejects(skills.hunt_animal.handler({count: 1}, ctx), /饥饿值/);
  const result = await skills.hunt_animal.handler({count: 1, walk_only: true}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.ok(inventory.porkchop >= 1);
  assert.equal(walked.length, 1);
  assert.ok(movements.allowSprinting && movements.allowParkour && movements.canDig);
});

test('最近的猎物连续无法接近时，改追同一片区域的其他猎物', async () => {
  const {ctx, bot, inventory} = makeAnimalSearchContext();
  const pig = id => ({id, name: 'pig', isValid: true, position: makePosition(id, 1, 0)});
  const near = pig(7), far = pig(12);
  bot.entities = {7: near, 12: far};
  let failedApproaches = 0;
  ctx.approach = async target => {
    if (target === near) assert.ok(++failedApproaches <= 3);
    else bot.entity.position.x = target.position.x;
  };
  const result = await skills.hunt_animal.handler({count: 1}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.ok(inventory.porkchop && near.isValid && !far.isValid);
});

test('干地就近寻食命中后短时失去猎物，原地等落稳，仍需真实拾取', async () => {
  for (const outcome of ['back', 'gone', 'not-grounded', 'burn', 'danger', 'cancel', 'no-hit', 'airborne']) {
    const {ctx, bot, walked, inventory} = makeAnimalSearchContext();
    let strikes = 0, checks = 0;
    ctx.INDEPENDENT = true;
    bot.health = 9;
    bot.food = 16;
    bot.entity.onGround = true;
    bot.time.isDay = true;
    const pig = {id: 16, name: 'pig', isValid: true, position: makePosition(2, 1, 0)};
    bot.entities = {16: pig};
    ctx.attackEntity = async () => {
      strikes++;
      if (strikes === 1) {
        pig.position.y = 2;
        if (outcome === 'gone') pig.isValid = false;
        return {observed: {combat: {targets: [{entity_id: 16, damage_attributed: outcome === 'no-hit' ? 0 : 1}]}}};
      }
      assert.equal(pig.position.y, 1);
      pig.isValid = false;
      return {killed: true};
    };
    ctx.sleep = async ms => {
      if (ms !== 150) return;
      checks++;
      if (outcome === 'back' && checks === 3) pig.position.y = 1;
      if (outcome === 'airborne') {
        pig.position.y = 1;
        bot.entity.onGround = false;
        bot.entity.position.y = 1.25;
      }
      if (outcome === 'burn') bot.entity.metadata = [1];
      if (outcome === 'cancel') ctx.interrupted = true;
      if (outcome === 'danger') ctx.nearbyHostiles = () => [{name: 'skeleton'}];
    };
    ctx.collectDrops = async () => { inventory.porkchop++; return {picked: {porkchop: 1}}; };
    const run = skills.hunt_animal.handler({count: 1, walk_only: true, nearby_only: true, min_health: 8}, ctx);
    if (['cancel', 'danger', 'burn', 'airborne'].includes(outcome)) {
      await assert.rejects(run, /打断|威胁|敌|着火|未站稳/);
    } else {
      if (outcome === 'back') assert.equal((await run).status, 'succeeded');
      else await assert.rejects(run, /还差 1 块生肉/);
      assert.equal(checks, outcome === 'not-grounded' ? 20 : outcome === 'back' ? 3 : 0);
    }
    assert.equal(strikes, outcome === 'back' ? 2 : 1);
    assert.equal(inventory.porkchop, outcome === 'back' ? 1 : 0);
    assert.equal(walked.length, 0);
  }
});

test('nearby-only recovery stops without wandering and restores movement restrictions', async () => {
  const {ctx, walked} = makeAnimalSearchContext({targetAtStep: 1});
  ctx.bot.health = 3;
  const mov = ctx.bot.pathfinder.movements;
  const exclusions = [];
  Object.assign(mov, {maxDropDown: 4, infiniteLiquidDropdownDistance: true, exclusionAreasStep: exclusions});
  await assert.rejects(skills.hunt_animal.handler({nearby_only: true, min_health: 2}, ctx), /附近没有可从干地接近的猎物/);
  assert.deepEqual(walked, []);
  assert.equal(mov.maxDropDown, 4);
  assert.equal(mov.infiniteLiquidDropdownDistance, true);
  assert.equal(mov.exclusionAreasStep, exclusions);
});

test('普通白天狩猎也排除水路，并在寻猎结束后恢复原设置', async () => {
  const {ctx} = makeAnimalSearchContext({targetAtStep: 1});
  const mov = ctx.bot.pathfinder.movements;
  const previous = [];
  Object.assign(mov, {exclusionAreasStep: previous, maxDropDown: 4, infiniteLiquidDropdownDistance: true});
  let checked = false;
  ctx.onWalk = () => {
    const blockAt = ctx.bot.blockAt;
    try {
      ctx.bot.blockAt = () => ({name: 'water', boundingBox: 'empty'});
      assert.ok(mov.exclusionAreasStep.at(-1)({position: new Vec3(0,63,0)}) >= 100);
      assert.equal(mov.infiniteLiquidDropdownDistance, false);
      assert.equal(mov.maxDropDown, 1);
    } finally { ctx.bot.blockAt = blockAt; }
    checked = true;
    return 'reached';
  };
  await skills.hunt_animal.handler({count: 1}, ctx);
  assert.ok(checked);
  assert.equal(mov.exclusionAreasStep, previous);
});

test('hunt_animal exits after route cancellation even if an animal appears at the waypoint', async () => {
  const { ctx, walked } = makeAnimalSearchContext({ targetAtStep: 1 });
  let approaches = 0;
  let attacks = 0;
  ctx.onWalk = () => {
    ctx.interrupted = true;
    return 'stopped';
  };
  ctx.approach = async () => { approaches += 1; };
  ctx.attackEntity = async () => { attacks += 1; };

  await assert.rejects(
    skills.hunt_animal.handler({ count: 1, species: 'pig' }, ctx),
    /新的指令打断/,
  );

  assert.equal(walked.length, 1);
  assert.equal(approaches, 0);
  assert.equal(attacks, 0);
});

test('hunt_animal checks hostiles after a waypoint before chasing a discovered animal', async () => {
  const { ctx, walked } = makeAnimalSearchContext({ targetAtStep: 1 });
  let approaches = 0;
  let attacks = 0;
  ctx.setHostileAtStep(1);
  ctx.approach = async () => { approaches += 1; };
  ctx.attackEntity = async () => { attacks += 1; };

  await assert.rejects(
    skills.hunt_animal.handler({ count: 1, species: 'pig' }, ctx),
    /附近仍有敌对生物/,
  );

  assert.equal(walked.length, 1);
  assert.equal(approaches, 0);
  assert.equal(attacks, 0);
});

test('hunt_animal stops when a waypoint is stopped without cancellation metadata', async () => {
  const { ctx, walked } = makeAnimalSearchContext();
  ctx.onWalk = () => 'stopped';

  await assert.rejects(
    skills.hunt_animal.handler({ count: 1, species: 'pig' }, ctx),
    /搜索动物时移动已停止/,
  );

  assert.equal(walked.length, 1);
});

test('狩猎搜索按动作血量下限停手，并保持至少十点血的远行保护', async () => {
  const args = {count: 1, species: 'pig', min_health: 10};
  const {ctx, walked} = makeAnimalSearchContext();
  ctx.bot.health = 11.3333;
  ctx.onWalk = () => 'stopped';
  await assert.rejects(skills.hunt_animal.handler(args, ctx), /搜索动物时移动已停止/);
  assert.equal(walked.length, 1);
  ctx.bot.health = 10;
  await assert.rejects(skills.hunt_animal.handler({...args, min_health: 2}, ctx), /血量未知或不足/);
  assert.equal(walked.length, 1);
});

test('hunt_animal reports a finite search result without claiming the full radius is empty', async () => {
  const { ctx, walked } = makeAnimalSearchContext();
  const realNow = Date.now;
  let currentTime = realNow();
  Date.now = () => currentTime;
  ctx.sleep = async (ms) => { currentTime += Number(ms) || 0; };

  try {
    const failure = await skills.hunt_animal.handler({ count: 1, species: 'pig', radius: 48 }, ctx)
      .catch((error) => error);
    assert.ok(failure instanceof Error);
    assert.match(failure.message, /有限安全搜索未能确认附近有可猎的猪/);
    assert.doesNotMatch(failure.message, /附近没有可以狩猎的动物/);
    assert.equal(walked.length, 8);
  } finally {
    Date.now = realNow;
  }
});

test('combat material search does not move when health is at its configured minimum', async () => {
  const { ctx, walked } = makeCombatSearchContext();
  ctx.bot.health = 12;

  await assert.rejects(
    skills.hunt_material.handler({ item: 'string', count: 1, radius: 48, min_health: 12 }, ctx),
    /血量不足/,
  );

  assert.equal(walked.length, 0);
});

test('hunt_material verifies the requested drop count', async () => {
  const inventory = { string: 0 };
  const position = {
    x: 0,
    y: 0,
    z: 0,
    distanceTo(other) { return Math.hypot(this.x - other.x, this.y - other.y, this.z - other.z); },
  };
  const spider = { id: 1, name: 'spider', isValid: true, position: { x: 1, y: 0, z: 0 } };
  const ctx = {
    bot: { entity: { position }, entities: { 1: spider }, health: 20 },
    interrupted: false,
    countItem: (name) => inventory[name] || 0,
    itemLabel: (name) => name,
    async approach() {},
    async attackEntity(target) { target.isValid = false; },
    async collectDrops() { inventory.string += 1; return { picked: { string: 1 }, missed: [] }; },
    async syncInventory() {},
    async sleep() {},
    log() {},
  };
  combatWorld(ctx);

  const result = await skills.hunt_material.handler({ item: 'string', count: 1 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(inventory.string, 1);
});

test('追羊超时但挪近一格也会换另一个可达猎物，不再为同一条失败路径续时', async () => {
  const sheep={id:1,name:'sheep',position:new Vec3(8,64,0)}, pig={id:2,name:'pig',position:new Vec3(13,64,0)};
  const bot={entity:{position:new Vec3(0,64,0)},health:20,food:20,entities:{1:sheep,2:pig}};
  let pork=0;
  const chased=[];
  const ctx={bot, countItem:name=>name==='porkchop'?pork:0, itemLabel:name=>name, log(){}, async sleep(){},
    async approach(target) {
      chased.push(target.id);
      if (target===sheep) { bot.entity.position.x++; return false; }
      bot.entity.position.x=12;
      return true;
    },
    async collectDrops() { pork=1; return {picked:{porkchop:1}}; },
  };
  combatWorld(ctx, target => assert.equal(target, pig));
  const attack = ctx.attackEntity;
  ctx.attackEntity = (target, options) => { assert.equal(options.contactOnly, true); return attack(target, options); };
  assert.equal((await skills.hunt_animal.handler({count:1},ctx)).status,'succeeded');
  assert.deepEqual(chased,[1,2]);
});

test('hunt_animal can exclude sheep while hunting other meat sources', async () => {
  const inventory = { beef: 0, porkchop: 0 };
  const position = {
    x: 0,
    y: 0,
    z: 0,
    distanceTo(other) { return Math.hypot(this.x - other.x, this.y - other.y, this.z - other.z); },
  };
  const sheep = { id: 1, name: 'sheep', isValid: true, position: { x: 1, y: 0, z: 0 } };
  const pig = { id: 2, name: 'pig', isValid: true, position: { x: 2, y: 0, z: 0 } };
  const ctx = {
    bot: { entity: { position }, entities: { 1: sheep, 2: pig }, health: 20, time: { timeOfDay: 6000 } },
    interrupted: false,
    countItem: (name) => inventory[name] || 0,
    itemLabel: (name) => name,
    async approach() {},
    async attackEntity(target) { target.isValid = false; },
    async collectDrops(_range, name) {
      inventory[name] = (inventory[name] || 0) + 1;
      return { picked: { [name]: 1 }, missed: [] };
    },
    async sleep() {},
    log() {},
  };
  combatWorld(ctx);

  const result = await skills.hunt_animal.handler(
    { count: 1, exclude_species: ['sheep'] },
    ctx,
  );

  assert.equal(result.status, 'succeeded');
  assert.equal(inventory.porkchop, 1);
  assert.equal(sheep.isValid, true);
});

test('hunt_material does not claim success when a kill yields no requested drop', async () => {
  const inventory = { feather: 0 };
  const realNow = Date.now;
  let currentTime = realNow();
  Date.now = () => currentTime;
  const position = {
    x: 0,
    y: 0,
    z: 0,
    distanceTo(other) { return Math.hypot(this.x - other.x, this.y - other.y, this.z - other.z); },
  };
  const entities = Object.fromEntries(
    Array.from({ length: 8 }, (_, index) => [index + 1, {
      id: index + 1,
      name: 'chicken',
      isValid: true,
      position: { x: index + 1, y: 0, z: 0 },
    }]),
  );
  const ctx = {
    bot: { entity: { position }, entities, health: 20 },
    interrupted: false,
    countItem: (name) => inventory[name] || 0,
    itemLabel: (name) => name,
    async approach() {},
    async attackEntity(target) { target.isValid = false; },
    async collectDrops() { return { picked: {}, missed: ['feather'] }; },
    async syncInventory() {},
    async sleep(ms) { currentTime += ms; },
    log() {},
  };
  combatWorld(ctx);

  try {
    await assert.rejects(skills.hunt_material.handler({ item: 'feather', count: 1 }, ctx), /还差 1 个feather/);
    assert.equal(inventory.feather, 0);
  } finally {
    Date.now = realNow;
  }
});

test('hunt_material stops before attacking when below the health threshold', async () => {
  const position = {
    x: 0,
    y: 0,
    z: 0,
    distanceTo(other) { return Math.hypot(this.x - other.x, this.y - other.y, this.z - other.z); },
  };
  const spider = { id: 1, name: 'spider', isValid: true, position: { x: 1, y: 0, z: 0 } };
  let attacks = 0;
  const ctx = {
    bot: { entity: { position }, entities: { 1: spider }, health: 10 },
    interrupted: false,
    countItem: () => 0,
    itemLabel: (name) => name,
    async approach() {},
    async attackEntity() { attacks += 1; },
    log() {},
  };

  await assert.rejects(skills.hunt_material.handler({ item: 'string', count: 1, min_health: 12 }, ctx), /血量不足/);
  assert.equal(attacks, 0);
});

test('shear_sheep verifies wool gain and skips already-sheared sheep', async () => {
  const shorn = makeSheep(1, 0, true);
  const sheep = makeSheep(2, 0);
  const ctx = makeContext([shorn, sheep]);

  const result = await skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('white_wool'), 3);
  assert.equal(shorn.metadata[17], 0x10);
  assert.equal(sheep.metadata[17], 0x10);
});

test('shear_sheep treats omitted default wool metadata as an adult white sheep', async () => {
  const sheep = makeSheep(1);
  sheep.metadata = {};
  const ctx = makeContext([sheep]);

  const result = await skills.shear_sheep.handler({ count: 3, color: 'white' }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('white_wool'), 3);
  assert.equal(sheep.metadata[17], 0x10);
});

test('shear_sheep skips lambs', async () => {
  const lamb = makeSheep(1, 0, false, true);
  const ctx = makeContext([lamb]);

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, color: 'white' }, ctx),
    /没有可剪的white羊/,
  );
  assert.equal(ctx.countItem('white_wool'), 0);
  assert.equal(lamb.metadata[17], 0);
});

test('shear_sheep skips an unreachable sheep and continues with another', async () => {
  const unreachable = makeSheep(1);
  unreachable.position.x = 10;
  const reachable = makeSheep(2);
  const ctx = makeContext([unreachable, reachable]);
  ctx.approach = async (target) => {
    if (target.id === reachable.id) {
      ctx.bot.entity.position.x = target.position.x;
      ctx.bot.entity.position.z = target.position.z;
    }
  };

  const result = await skills.shear_sheep.handler({ count: 3, color: 'white' }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(unreachable.metadata[17], 0);
  assert.equal(reachable.metadata[17], 0x10);
});

test('shear_sheep succeeds from inventory without nearby sheep', async () => {
  const ctx = makeContext([], { wool: 3 });

  const result = await skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.match(result.detail, /已经有 3 个/);
});

test('shear_sheep explores random waypoints until it discovers a sheep', async () => {
  const ctx = makeContext([]);
  const sheep = makeSheep(1);
  let searches = 0;
  let randomState = 42;
  const waypoints = [];
  ctx.random = () => {
    randomState = (randomState * 1664525 + 1013904223) >>> 0;
    return randomState / 0x100000000;
  };
  ctx.walkOnce = async (x, y, z, radius, timeout, horizontalOnly) => {
    searches += 1;
    assert.deepEqual([y, radius, timeout, horizontalOnly], [1, 3, 18000, true]);
    waypoints.push({ x, z });
    ctx.bot.entity.position.x = x;
    ctx.bot.entity.position.z = z;
    sheep.position.x = x;
    sheep.position.z = z;
    ctx.bot.entities[sheep.id] = sheep;
    ctx.approach = async (target) => {
      ctx.bot.entity.position.x = target.position.x;
      ctx.bot.entity.position.z = target.position.z;
    };
    return 'reached';
  };

  const result = await skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx);

  assert.equal(searches, 4);
  assert.equal(new Set(waypoints.map(({ x, z }) => `${x},${z}`)).size, waypoints.length);
  assert.ok(waypoints.every(({ x, z }) => Math.hypot(x, z) <= 48));
  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('white_wool'), 3);
});

test('shear_sheep discovers sheep while exploring a random walk route', async () => {
  const ctx = makeContext([]);
  const waypoints = [];
  let randomState = 7;
  ctx.random = () => {
    randomState = (randomState * 1664525 + 1013904223) >>> 0;
    return randomState / 0x100000000;
  };
  ctx.walkOnce = async (x, y, z) => {
    waypoints.push({ x, z });
    ctx.bot.entity.position.x = x;
    ctx.bot.entity.position.z = z;
    if (waypoints.length === 3) {
      for (const id of [1, 2, 3]) {
        const sheep = makeSheep(id);
        sheep.position.x = x;
        sheep.position.z = z;
        ctx.bot.entities[id] = sheep;
      }
      ctx.approach = async (target) => {
        ctx.bot.entity.position.x = target.position.x;
        ctx.bot.entity.position.z = target.position.z;
      };
    }
    return 'reached';
  };

  const result = await skills.shear_sheep.handler({ count: 3, radius: 48 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('white_wool'), 3);
  assert.equal(waypoints.length, 3);
  for (let index = 0; index < waypoints.length; index += 1) {
    const waypoint = waypoints[index];
    assert.ok(Math.hypot(waypoint.x, waypoint.z) <= 48);
    if (index > 0) {
      const previous = waypoints[index - 1];
      assert.ok(Math.hypot(waypoint.x - previous.x, waypoint.z - previous.z) >= 10);
    }
  }
});

test('shear_sheep revisits an eligible sheep discovered before walking farther away', async () => {
  const ctx = makeContext([]);
  const sheep = makeSheep(1);
  ctx.bot.findBlocks = () => [];
  const randomValues = [0, 0, 0.5, 1, 0.5, 1, 0.5, 1, 0, 1, 0.5, 1];
  let randomIndex = 0;
  ctx.random = () => randomValues[randomIndex++] ?? 0;
  let searches = 0;
  ctx.walkOnce = async (x, y, z) => {
    searches += 1;
    ctx.bot.entity.position.x = x;
    ctx.bot.entity.position.z = z;
    if (searches === 1) {
      sheep.position.x = x;
      sheep.position.z = z;
      ctx.bot.entities[sheep.id] = sheep;
    }
    ctx.approach = async (target) => {
      ctx.bot.entity.position.x = target.position.x;
      ctx.bot.entity.position.z = target.position.z;
    };
    return 'reached';
  };

  const result = await skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx);

  assert.equal(searches, 4);
  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('white_wool'), 3);
});

test('shear_sheep auto samples beyond one rare-colored sheep before selecting a flock', async () => {
  const ctx = makeContext([], { color: 'white' });
  let searches = 0;
  ctx.walkOnce = async (x, y, z) => {
    searches += 1;
    ctx.bot.entity.position.x = x;
    ctx.bot.entity.position.z = z;
    if (searches === 1) {
      const sheep = makeSheep(1, 6);
      sheep.position.x = x;
      sheep.position.z = z;
      ctx.bot.entities[sheep.id] = sheep;
    }
    if (searches === 4) {
      for (const id of [2, 3, 4]) {
        const sheep = makeSheep(id, 0);
        sheep.position.x = x;
        sheep.position.z = z;
        ctx.bot.entities[sheep.id] = sheep;
      }
      ctx.approach = async (target) => {
        ctx.bot.entity.position.x = target.position.x;
        ctx.bot.entity.position.z = target.position.z;
      };
    }
    return 'reached';
  };

  const result = await skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx);

  assert.equal(searches, 4);
  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('white_wool'), 3);
  assert.equal(ctx.countItem('pink_wool'), 0);
});

test('shear_sheep chooses dry supported waypoints and restores pathfinding settings', async () => {
  const ctx = makeContext([]);
  let selectedWaypoint;
  let liquidCostDuringSearch;
  let avoidedBlocksDuringSearch;
  ctx.bot.findBlocks = ({ matching }) => {
    const wetGround = { x: 12, y: 0, z: 0 };
    const dryGround = { x: 0, y: 0, z: 12 };
    return [
      ...(matching({ name: 'water', boundingBox: 'empty' }) ? [wetGround] : []),
      ...(matching({ name: 'grass_block', boundingBox: 'block' }) ? [dryGround] : []),
    ];
  };
  ctx.random = () => 0;
  ctx.walkOnce = async (x, y, z) => {
    selectedWaypoint = { x, y, z };
    liquidCostDuringSearch = ctx.bot.pathfinder.movements.liquidCost;
    avoidedBlocksDuringSearch = [...ctx.bot.pathfinder.movements.blocksToAvoid];
    ctx.interrupted = true;
    return 'reached';
  };

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, radius: 48 }, ctx),
    /被新的指令打断/,
  );
  assert.deepEqual(selectedWaypoint, { x: 0, y: 1, z: 12 });
  assert.equal(liquidCostDuringSearch, 32);
  assert.deepEqual(avoidedBlocksDuringSearch, [8, 9, 10]);
  assert.equal(ctx.bot.pathfinder.movements.liquidCost, 12);
  assert.deepEqual([...ctx.bot.pathfinder.movements.blocksToAvoid], []);
});

test('shear_sheep filters nearby supports before Mineflayer truncates block results', async () => {
  const ctx = makeContext([]);
  let selectedWaypoint;
  ctx.bot.findBlocks = ({ matching, maxDistance, count }) => {
    const supports = [];
    for (let x = -20; x <= 20; x += 1) {
      for (let z = -20; z <= 20; z += 1) {
        const distance = Math.hypot(x, z);
        const position = { x, y: 0, z };
        if (distance <= maxDistance && matching({ name: 'grass_block', boundingBox: 'block', position })) {
          supports.push(position);
        }
      }
    }
    return supports
      .sort((left, right) => Math.hypot(left.x, left.z) - Math.hypot(right.x, right.z))
      .slice(0, count);
  };
  ctx.random = () => 0;
  ctx.walkOnce = async (x, y, z) => {
    selectedWaypoint = { x, y, z };
    ctx.interrupted = true;
    return 'reached';
  };

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, radius: 48 }, ctx),
    /被新的指令打断/,
  );
  assert.ok(Math.hypot(selectedWaypoint.x, selectedWaypoint.z) >= 10);
  assert.ok(Math.hypot(selectedWaypoint.x, selectedWaypoint.z) <= 18);
});

test('shear_sheep expands its bounded search route instead of randomly revisiting nearby ground', async () => {
  const ctx = makeContext([]);
  const waypoints = [];
  ctx.bot.findBlocks = ({ matching, maxDistance, count }) => {
    const supports = [];
    for (let x = -24; x <= 24; x += 1) {
      for (let z = -24; z <= 24; z += 1) {
        const position = { x, y: 0, z };
        if (Math.hypot(x - ctx.bot.entity.position.x, z - ctx.bot.entity.position.z) > maxDistance) continue;
        if (matching({ name: 'grass_block', boundingBox: 'block', position })) supports.push(position);
      }
    }
    return supports
      .sort((left, right) => Math.hypot(left.x - ctx.bot.entity.position.x, left.z - ctx.bot.entity.position.z) -
        Math.hypot(right.x - ctx.bot.entity.position.x, right.z - ctx.bot.entity.position.z))
      .slice(0, count);
  };
  ctx.random = () => 0;
  ctx.walkOnce = async (x, y, z) => {
    waypoints.push({ x, y, z });
    ctx.bot.entity.position.x = x;
    ctx.bot.entity.position.z = z;
    if (waypoints.length === 6) ctx.interrupted = true;
    return 'reached';
  };

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, radius: 48 }, ctx),
    /被新的指令打断/,
  );

  const radii = waypoints.map(({ x, z }) => Math.hypot(x, z));
  assert.equal(waypoints.length, 6);
  assert.ok(radii[0] >= 11 && radii[0] <= 15);
  assert.ok(radii.every((radius) => radius <= 48));
  assert.ok(Math.max(...radii) > radii[0]);
  assert.equal(new Set(waypoints.map(({ x, z }) => `${x},${z}`)).size, waypoints.length);
  assert.ok(waypoints.every(({ x, y, z }) => Number.isFinite(x) && y === 1 && Number.isFinite(z)));
});

test('shear_sheep expands searches to the requested radius', async () => {
  const ctx = makeContext([]);
  const waypoints = [];
  ctx.bot.findBlocks = ({ matching, maxDistance, count }) => {
    const supports = [];
    for (let x = -72; x <= 72; x += 1) {
      for (let z = -72; z <= 72; z += 1) {
        const position = { x, y: 0, z };
        if (Math.hypot(x - ctx.bot.entity.position.x, z - ctx.bot.entity.position.z) > maxDistance) continue;
        if (matching({ name: 'grass_block', boundingBox: 'block', position })) supports.push(position);
      }
    }
    return supports
      .sort((left, right) => Math.hypot(left.x - ctx.bot.entity.position.x, left.z - ctx.bot.entity.position.z) -
        Math.hypot(right.x - ctx.bot.entity.position.x, right.z - ctx.bot.entity.position.z))
      .slice(0, count);
  };
  ctx.random = () => 0;
  ctx.walkOnce = async (x, y, z) => {
    waypoints.push({ x, y, z });
    ctx.bot.entity.position.x = x;
    ctx.bot.entity.position.z = z;
    if (waypoints.length === 40) ctx.interrupted = true;
    return 'reached';
  };

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, radius: 64 }, ctx),
    /被新的指令打断/,
  );

  assert.equal(waypoints.length, 40);
  assert.ok(waypoints.at(-1));
  assert.ok(Math.hypot(waypoints.at(-1).x, waypoints.at(-1).z) > 35);
  assert.ok(waypoints.every(({ x, y, z }) => Math.hypot(x, z) <= 96 && y === 1));
});

test('shear_sheep uses a bounded pathfinding waypoint when no safe support data is available', async () => {
  const ctx = makeContext([]);
  let selectedWaypoint;
  const waypoints = [];
  ctx.bot.findBlocks = () => [];
  ctx.random = () => 0;
  ctx.walkOnce = async (x, y, z) => {
    selectedWaypoint = { x, y, z };
    waypoints.push(selectedWaypoint);
    ctx.bot.entity.position.x = x;
    ctx.bot.entity.position.z = z;
    ctx.interrupted = true;
    return 'reached';
  };

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, radius: 48 }, ctx),
    /被新的指令打断/,
  );
  assert.deepEqual(selectedWaypoint, { x: 13, y: 0, z: 0 });
  assert.ok(waypoints.every(({ x, z }) => Math.hypot(x, z) <= 48));
});

test('shear_sheep allows pathfinding to choose an exit when exploration starts in water', async () => {
  const ctx = makeContext([]);
  ctx.bot.blockAt = (position) => position.y === 0
    ? { name: 'water', boundingBox: 'empty' }
    : { name: 'air', boundingBox: 'empty' };
  let liquidCostDuringSearch;
  let avoidedBlocksDuringSearch;
  ctx.walkOnce = async () => {
    liquidCostDuringSearch = ctx.bot.pathfinder.movements.liquidCost;
    avoidedBlocksDuringSearch = [...ctx.bot.pathfinder.movements.blocksToAvoid];
    ctx.interrupted = true;
    return 'reached';
  };

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, radius: 48 }, ctx),
    /被新的指令打断/,
  );
  assert.equal(liquidCostDuringSearch, 32);
  assert.deepEqual(avoidedBlocksDuringSearch, []);
  assert.equal(ctx.bot.pathfinder.movements.liquidCost, 12);
});

test('shear_sheep continues safe search when discovered sheep may not yield enough wool', async () => {
  const first = makeSheep(1);
  first.position.x = 24;
  const ctx = makeContext([first], { woolPerSheep: 1 });
  const second = makeSheep(2);
  const visited = [];
  ctx.walkOnce = async (x, y, z) => {
    visited.push([x, z]);
    ctx.bot.entity.position.x = x;
    ctx.bot.entity.position.z = z;
    if (visited.length === 1) {
      second.position.x = x;
      second.position.z = z;
      ctx.bot.entities[second.id] = second;
    }
    if (visited.length === 3) {
      first.position.x = x;
      first.position.z = z;
      second.position.x = x;
      second.position.z = z;
    }
    ctx.approach = async (target) => {
      ctx.bot.entity.position.x = target.position.x;
      ctx.bot.entity.position.z = target.position.z;
    };
    return 'reached';
  };

  const result = await skills.shear_sheep.handler({ count: 2, color: 'auto' }, ctx);

  assert.equal(visited.length, 1);
  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('white_wool'), 2);
});

test('shear_sheep stops searching when the guaranteed wool amount is sufficient', async () => {
  const ctx = makeContext([]);
  let searches = 0;
  ctx.walkOnce = async (x, y, z) => {
    searches += 1;
    ctx.bot.entity.position.x = x;
    ctx.bot.entity.position.z = z;
    for (const id of [1, 2, 3]) {
      const sheep = makeSheep(id);
      sheep.position.x = x;
      sheep.position.z = z;
      ctx.bot.entities[id] = sheep;
    }
    ctx.approach = async (target) => {
      ctx.bot.entity.position.x = target.position.x;
      ctx.bot.entity.position.z = target.position.z;
    };
    return 'reached';
  };

  const result = await skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx);

  assert.equal(searches, 1);
  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('white_wool'), 3);
});

test('shear_sheep skips blocked waypoints and stops after the finite search', async () => {
  const ctx = makeContext([]);
  let attempts = 0;
  ctx.walkOnce = async () => {
    attempts += 1;
    return attempts < 8 ? 'stopped' : 'reached';
  };

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx),
    /已尝试有限白天搜索/,
  );
  assert.equal(attempts, 48);
});

test('shear_sheep stops random exploration when a hostile appears', async () => {
  const ctx = makeContext([]);
  let searches = 0;
  ctx.walkOnce = async () => {
    searches += 1;
    ctx.nearbyHostiles = () => [{ name: 'zombie' }];
    return 'reached';
  };

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx),
    /附近有敌对生物.*停止外出寻找羊/,
  );
  assert.equal(searches, 1);
});

test('shear_sheep retreats from a hostile and resumes only after safety is confirmed', async () => {
  const ctx = makeContext([]);
  const hostile = { name: 'zombie', position: { x: 4, y: 0, z: 0 } };
  let hostileNearby = false;
  let searches = 0;
  let retreats = 0;
  ctx.nearbyHostiles = () => hostileNearby ? [hostile] : [];
  ctx.findHostile = () => hostileNearby ? hostile : null;
  ctx.retreatFrom = async () => {
    retreats += 1;
    hostileNearby = false;
  };
  ctx.walkOnce = async () => {
    searches += 1;
    if (searches === 1) hostileNearby = true;
    if (searches === 2) {
      for (const id of [3, 4, 5]) {
        const sheep = makeSheep(id);
        sheep.position.x = id - 2;
        ctx.bot.entities[sheep.id] = sheep;
      }
    }
    return 'reached';
  };

  const result = await skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('white_wool'), 3);
  assert.equal(retreats, 1);
  assert.equal(searches, 2);
});

test('shear_sheep stops after bounded retreats when the hostile remains nearby', async () => {
  const ctx = makeContext([]);
  const hostile = { name: 'creeper', position: { x: 4, y: 0, z: 0 } };
  let hostileNearby = false;
  let searches = 0;
  let retreats = 0;
  ctx.nearbyHostiles = () => hostileNearby ? [hostile] : [];
  ctx.findHostile = () => hostileNearby ? hostile : null;
  ctx.retreatFrom = async () => { retreats += 1; };
  ctx.walkOnce = async () => {
    searches += 1;
    hostileNearby = true;
    return 'reached';
  };

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx),
    /撤离后附近仍有敌对生物/,
  );
  assert.equal(retreats, 2);
  assert.equal(searches, 1);
});

test('shear_sheep does not search outside at night or near hostiles', async () => {
  const night = makeContext([]);
  night.bot.time.timeOfDay = 14000;
  night.isSleepTime = () => true;
  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, color: 'auto' }, night),
    /夜晚.*停止外出寻找羊/,
  );

  const danger = makeContext([]);
  danger.nearbyHostiles = () => [{ name: 'zombie' }];
  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, color: 'auto' }, danger),
    /附近有敌对生物.*停止外出寻找羊/,
  );

  const unknown = makeContext([]);
  unknown.bot.health = undefined;
  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, color: 'auto' }, unknown),
    /血量未知或不足.*停止寻找羊/,
  );
});
test('shear_sheep rejects a server interaction that yields no wool', async () => {
  const ctx = makeContext([makeSheep(1)], { giveWool: false });

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, color: 'white' }, ctx),
    /没有增加羊毛/,
  );
});

test('shear_sheep rejects missing shears before interacting', async () => {
  const ctx = makeContext([makeSheep(1)], { shears: false });

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, color: 'white' }, ctx),
    /没有剪刀/,
  );
});

test('shear_sheep prefers a color already present in inventory', async () => {
  const ctx = makeContext([makeSheep(1, 14)], { color: 'red', wool: 2 });

  const result = await skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('red_wool'), 5);
  assert.equal(ctx.countItem('white_wool'), 0);
});

test('shear_sheep reports insufficient matching sheep without false success', async () => {
  const ctx = makeContext([makeSheep(1, 0)], { woolPerSheep: 1 });

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, color: 'auto' }, ctx),
    /羊毛不够，还差/,
  );
  assert.equal(ctx.countItem('white_wool'), 1);
});

test('shear_sheep stops before interaction after cancellation', async () => {
  const sheep = makeSheep(1);
  const ctx = makeContext([sheep]);
  ctx.approach = async () => {
    ctx.interrupted = true;
  };

  await assert.rejects(
    skills.shear_sheep.handler({ count: 3, color: 'white' }, ctx),
    /被新的指令打断/,
  );
  assert.equal(ctx.countItem('white_wool'), 0);
  assert.equal(sheep.metadata[17], 0);
});

for (const death of [true, false]) test(`fight_blaze ${death ? 'collects after confirmed death' : 'does not count entity removal as a death'}`, async () => {
  const inventory = { blaze_rod: 0 };
  const position = new Vec3(0, 64, 0);
  const blaze = {
    id: 9,
    name: 'blaze',
    isValid: true,
    position: new Vec3(1, 64, 0),
  };
  const bot = Object.assign(new EventEmitter(), {
    entity: { position, metadata: {} },
    entities: { [blaze.id]: blaze },
    health: 20,
    world: { raycast: () => null },
    blockAt: () => null,
    async lookAt() {},
    attack(target) {
      if (death) this.emit('entityDead', target);
      else this.emit('entityDead', {...target});
      target.isValid = false;
      this.emit('entityGone', target);
    },
  });
  let collected = 0;
  const ctx = {
    bot,
    countItem: (name) => inventory[name] || 0,
    findRangedWeapon: () => null,
    async collectDrops(range, name) {
      assert.equal(range, 6);
      assert.equal(name, 'blaze_rod');
      collected += 1;
      inventory.blaze_rod += 1;
      return { picked: { blaze_rod: 1 }, missed: [] };
    },
    async syncInventory() {},
    async sleep() {},
    async approach() {},
    log() {},
  };

  const action = skills.fight_blaze.handler({count: 1}, ctx);
  if (death) {
    const result = await action;
    assert.equal(result.status, 'succeeded');
    assert.match(result.detail, /1 只烈焰人死亡/);
  } else {
    await assert.rejects(action, /只拿到 0 根/);
  }
  assert.equal(inventory.blaze_rod, Number(death));
  assert.equal(collected, Number(death));
  assert.equal(bot.listenerCount('entityDead'), 0);
});

test('下界持盾交战优先攻击实际够得着的烈焰人', async () => {
  const position = new Vec3(0.5, 64, 0.5);
  const hidden = {id: 1, name: 'blaze', position: new Vec3(0.5, 64, 2.5), isValid: true};
  const nearby = {id: 2, name: 'blaze', position: new Vec3(3, 65, 0.5), isValid: true};
  const bot = Object.assign(new EventEmitter(), {entity: {position}, entities: {1: hidden, 2: nearby}, health: 20, game: {dimension: 'the_nether'},
    inventory: {slots: {45: {name: 'shield'}}, items: () => [{name: 'iron_sword'}]},
    blockAt: p => p.y === 63 ? {name: 'nether_bricks', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'},
    world: {raycast: (_eye, direction) => direction.z > 0.5 ? {name: 'nether_bricks'} : null},
    async equip() {}, async lookAt() {}, activateItem() {}, deactivateItem() {},
    attack(entity) { assert.equal(entity, nearby); this.emit('entityDead', entity); },
  });
  let rods = 0;
  const ctx = {bot, countItem: () => rods, findRangedWeapon: () => null, sleep: async () => {}, log() {},
    async collectDrops() { rods++; }};
  const result = await skills.fight_blaze.handler({count: 1}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(hidden.isValid, true);
  assert.equal(rods, 1);
});

function blazeCorner(hasCover = true) {
  const target = {id: 9, name: 'blaze', position: new Vec3(0.5, 64, -4.1), isValid: true};
  const actions = [], controls = {};
  const bot = {
    entity: {position: new Vec3(0.5, 64, 0.5), onGround: true}, entities: {9: target},
    health: 11, game: {dimension: 'the_nether'}, inventory: {slots: {45:{name:'shield'}}, items: () => []},
    blockAt(p) {
      const solid = p.y <= 63 || p.z !== 0 || p.x < 0 || p.x > 1;
      return {name: solid ? 'nether_bricks' : 'air', boundingBox: solid ? 'block' : 'empty'};
    },
    world: {raycast: p => hasCover && p.x >= 1.2 ? {name:'nether_bricks'} : null},
    async lookAt(p) { actions.push('look'); assert.equal(p.z, target.position.z); },
    setControlState(k, v) { controls[k] = v; },
    activateItem(offHand) { assert.equal(offHand, true); this.usingHeldItem = true; actions.push('up'); },
    deactivateItem() { this.usingHeldItem = false; actions.push('down'); },
  };
  const ctx = {bot, async sleep(ms) {
    if (ms !== 50) return;
    assert.ok(bot.usingHeldItem);
    assert.ok(controls.right);
    bot.entity.position.x += 0.25;
  }};
  return {ctx, bot, target, actions};
}

const dropRegistry = createRegistry('1.21.1');
const NativeDropEntity = createEntity('1.21.1');
const NativeDropItem = createItem('1.21.1');

function nativeRodDrop(id, position) {
  const entity = new NativeDropEntity(id);
  entity.name = 'item';
  entity.position = position;
  const hydrate = () => {
    entity.metadata[dropRegistry.supportFeature('metadataIxOfItem')] =
      NativeDropItem.toNotch(new NativeDropItem(dropRegistry.itemsByName.blaze_rod.id, 1));
  };
  return {entity, hydrate};
}

test('举盾从相邻干地拾棒，回执分别确认客户端已见物品、拾取包与库存变化', async () => {
  const {ctx, bot, target} = blazeCorner(false);
  Object.setPrototypeOf(bot, EventEmitter.prototype);
  EventEmitter.call(bot);
  bot.health = 20;
  target.position.z = -15;
  bot.entities[10] = {id: 10, name: 'blaze', position: new Vec3(1.5, 64, -18), isValid: true};
  const {entity: drop, hydrate} = nativeRodDrop(31, new Vec3(1.5, 64, 0.5));
  hydrate();
  bot.entities[drop.id] = drop;
  let inventory = 0;
  let armedAtPickup = false;
  const move = ctx.sleep;
  Object.assign(ctx, {countItem: () => inventory, log() {}, async sleep(ms) {
    await move(ms);
    if (bot.entity.position.distanceTo(drop.position) >= 0.3 || inventory) return;
    armedAtPickup = bot.usingHeldItem;
    bot.emit('playerCollect', bot.entity, drop);
    inventory++;
    drop.isValid = false;
    delete bot.entities[drop.id];
  }});
  const result = await skills.fight_blaze.handler({count: 1}, ctx);
  const record = result.data.blaze_combat;
  assert.ok(armedAtPickup);
  assert.equal(record.confirmed_deaths, 0);
  assert.deepEqual(record.rod_drops.sightings, [{entity_id: 31, distance: 1,
    position: {x: 1.5, y: 64, z: 0.5}, source: 'initial_entities', line_clear: true}]);
  assert.deepEqual(record.rod_drops.pickups, [{entity_id: 31}]);
  assert.equal(record.rod_drops.inventory_delta, 1);
  assert.equal(result.data.inventory.blaze_rod, 1);
  assert.equal(bot.listenerCount('itemDrop'), 0);
  assert.equal(bot.listenerCount('playerCollect'), 0);
});

for (const cancelled of [false, true]) {
  test(`真实物品元数据到达后保持掉落观测，${cancelled ? '取消' : '失败'}回执不冒充拾取`, async t => {
    t.mock.timers.enable({apis: ['Date'], now: 10000});
    const bot = Object.assign(new EventEmitter(), {entity: {position: new Vec3(0.5, 64, 0.5)}, entities: {},
      world: {raycast: () => ({name: 'nether_bricks'})}});
    const {entity: drop, hydrate} = nativeRodDrop(27, new Vec3(5.5, 64, 0.5));
    const xp = new NativeDropEntity(42);
    xp.name = 'experience_orb';
    const ctx = {bot, countItem: () => 0, log() {}, async sleep(ms) {
      bot.entities[drop.id] = drop;
      bot.emit('itemDrop', drop);
      hydrate();
      bot.emit('itemDrop', drop);
      bot.emit('itemDrop', drop);
      bot.emit('playerCollect', {id: 200}, drop);
      bot.emit('playerCollect', bot.entity, xp);
      ctx.interrupted = cancelled;
      t.mock.timers.tick(ms);
    }};
    await assert.rejects(skills.fight_blaze.handler({count: 1, timeout_s: 0.2}, ctx), error => {
      const record = error.data.blaze_combat;
      assert.equal(record.stop, cancelled ? 'interrupted' : 'deadline');
      assert.deepEqual(record.rod_drops.sightings, [{entity_id: 27, distance: 5,
        position: {x: 5.5, y: 64, z: 0.5}, source: 'item_drop', line_clear: false}]);
      assert.deepEqual(record.rod_drops.pickups, []);
      assert.equal(record.rod_drops.inventory_delta, 0);
      return true;
    });
    assert.equal(bot.listenerCount('itemDrop'), 0);
    assert.equal(bot.listenerCount('playerCollect'), 0);
  });
}

test('持盾横移一格躲到墙后才算避开火球，侧退几乎没有拉开距离', async () => {
  const {ctx, bot, target, actions} = blazeCorner();
  const before = bot.entity.position.distanceTo(target.position);
  assert.equal(await retreatFromBlaze(ctx, target), true);
  assert.ok(bot.entity.position.distanceTo(target.position) < before + 1);
  assert.equal(exposedBlaze(bot), null);
  assert.deepEqual(actions.slice(0, 2), ['look','up']);
  assert.equal(actions.at(-1), 'down');
});

test('无掩体仍暴露时保留盾并如实回报，敌人离开后才收盾', async () => {
  const {ctx, bot, target, actions} = blazeCorner(false);
  assert.equal(await retreatFromBlaze(ctx, target), false);
  assert.equal(exposedBlaze(bot), target);
  clearShelteredBlazeGuard(bot);
  assert.equal(bot.usingHeldItem, true);
  target.isValid = false;
  clearShelteredBlazeGuard(bot);
  assert.deepEqual(actions, ['look', 'up', 'down']);
});

test('射手被遮挡后，靠近的来袭火球经过之前仍保留进食窗口给盾', () => {
  const {bot} = blazeCorner();
  assert.equal(canEatOutsideBlazeFire(bot), false);
  bot.entity.position.x = 1.5;
  assert.equal(canEatOutsideBlazeFire(bot), true);
  bot.entities[10] = {name: 'small_fireball', position: new Vec3(1.5, 65, -1), velocity: new Vec3(0, 0, 0.4)};
  assert.equal(canEatOutsideBlazeFire(bot), false);
  bot.entities[10].velocity.z = -0.4;
  assert.equal(canEatOutsideBlazeFire(bot), true);
});

test('无弓时对十三格外可见的烈焰人先举盾，不直冲没有退路的走廊', async () => {
  const {ctx, bot, target, actions} = blazeCorner(false);
  bot.health = 20;
  target.position.z = -18;
  Object.assign(ctx, {log() {}, countItem: () => 0, findRangedWeapon: () => null,
    retreatFrom: enemy => retreatFromBlaze(ctx, enemy), approach: () => assert.fail('不应普通寻路冲向烈焰人')});
  await assert.rejects(skills.fight_blaze.handler({count:1}, ctx), error => {
    assert.match(error.message, /没有确认到能回掩体/);
    assert.equal(error.data.reason, 'fortress_approach_required');
    assert.equal(error.data.blaze_combat.stop, 'no_melee_position');
    assert.equal(error.data.blaze_combat.retreat, 'unconfirmed');
    assert.deepEqual(error.data.blaze_combat.visited, []);
    assert.equal(error.data.blaze_combat.confirmed_hits, 0);
    assert.equal(error.data.blaze_combat.confirmed_deaths, 0);
    return true;
  });
  assert.deepEqual(actions.slice(0, 2), ['look', 'up']);
  assert.ok(bot.usingHeldItem);
});

for (const crossfire of [false, true]) test(`已走完剑距路线后${crossfire ? '出现夹击先撤退' : '按目标小幅移动重新搜索相邻脚位'}`, async t => {
  t.mock.timers.enable({apis: ['Date'], now: 10000});
  const start = new Vec3(316.5, 56, 251.5), first = new Vec3(317, 56, 251), next = new Vec3(318, 56, 251);
  const target = {id: 104, name: 'blaze', width: 0.6, height: 1.8, position: new Vec3(320.45, 56, 251.85)};
  // _01 实机走完 x317 这一格时测到的猎物脚位。开局位置用于重现这次短距离变动。
  const moved = new Vec3(320.9779225726602, 56, 251.92333109727863);
  assert.ok(target.position.distanceTo(moved) < 3);
  const controls = {}, plans = [];
  let movedOnce = false, retreatRequested = false;
  const sword = {name: 'iron_sword'};
  const bot = Object.assign(new EventEmitter(), {
    entity: {position: start.clone(), onGround: true}, entities: {104: target}, health: 20, game: {dimension: 'the_nether'},
    heldItem: sword, inventory: {slots: {45: {name: 'shield'}}, items: () => [sword]},
    blockAt(p) {
      return p.y <= 55 ? {name: 'nether_bricks', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'};
    },
    world: {raycast: () => null}, async lookAt() {},
    setControlState(key, value) { controls[key] = value; },
    activateItem() { bot.usingHeldItem = true; },
    deactivateItem() { bot.usingHeldItem = false; },
    attack(entity) {
      assert.equal(entity, target);
      assert.ok(bot.entity.position.floored().equals(next));
      bot.emit('entityHurt', target, bot.entity);
      target.isValid = false;
    },
  });
  const ctx = {bot, findRangedWeapon: () => null, countItem: () => 0,
    log(message, {end, steps} = {}) {
      if (message === '已找到通向烈焰人剑距的干地路线') plans.push({end, steps});
    },
    async retreatFrom() { retreatRequested = true; return false; },
    async sleep(ms) {
      t.mock.timers.tick(ms);
      if (!controls.forward) return;
      assert.ok(bot.usingHeldItem);
      bot.entity.position.x += 0.25;
      if (movedOnce || bot.entity.position.x < 317.25) return;
      assert.deepEqual(plans, [{end: first, steps: 1}]);
      movedOnce = true;
      target.position = moved;
      if (crossfire) bot.entities[105] = {...target, id: 105, position: new Vec3(312.5, 56, 251.5)};
    }};

  await assert.rejects(skills.fight_blaze.handler({count: 1}, ctx), error => {
    const combat = error.data.blaze_combat;
    const visited = (crossfire ? [first] : [first, next]).map(({x, y, z}) => ({x, y, z}));
    assert.deepEqual(combat.visited, visited);
    assert.equal(combat.confirmed_hits, crossfire ? 0 : 1);
    assert.equal(combat.confirmed_deaths, 0);
    assert.equal(error.data.inventory.blaze_rod, 0);
    if (crossfire) assert.equal(combat.stop, 'crossfire');
    return true;
  });
  assert.equal(movedOnce, true);
  assert.equal(retreatRequested, crossfire);
  assert.deepEqual(plans, crossfire ? [{end: first, steps: 1}] : [{end: first, steps: 1}, {end: next, steps: 1}]);
});

test('原地尝试走向掩体失败时复用已经确认找不到剑距的路线', async t => {
  t.mock.timers.enable({apis: ['Date'], now: 10000});
  const {ctx, bot, target} = blazeCorner(false);
  const searchStarts = new Set();
  let stalls = 0;
  bot.health = 20;
  target.position = new Vec3(5.5, 72, 0.5);
  bot.world.raycast = eye => eye.x >= 2.5 ? {name: 'nether_bricks'} : null;
  bot.blockAt = p => {
    // 这一格在短距离换掩体的查询范围外，只会被通向剑距的长路线搜索读取。
    if (p.x === 14 && p.y === 64 && p.z === 0) searchStarts.add(Date.now());
    return p.y <= 63 ? {name: 'nether_bricks', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'};
  };
  Object.assign(ctx, {countItem: () => 0, findRangedWeapon: () => null, retreatFrom: async () => false,
    log(message) { if (message === '干地一步未到位') stalls++; },
    async sleep(ms) { t.mock.timers.tick(ms); },
  });
  await assert.rejects(skills.fight_blaze.handler({count: 1}, ctx), /还差/);
  assert.equal(stalls, 3);
  assert.equal(searchStarts.size, 1);
});

test('外层剩余战斗预算耗尽，只回报已经观察到的证据', async t => {
  t.mock.timers.enable({apis: ['Date'], now: 10000});
  const bot = {entity: {position: new Vec3(1, 64, 1)}, entities: {}};
  let waited = 0;
  const ctx = {bot, countItem: () => 0, async sleep(ms) { waited += ms; t.mock.timers.tick(ms); }};
  const action = skills.fight_blaze.handler({count: 1, timeout_s: 0.2}, ctx);
  await assert.rejects(action, error => {
    assert.equal(error.data.blaze_combat.stop, 'deadline');
    assert.deepEqual(error.data.blaze_combat.visited, []);
    assert.equal(error.data.reason, undefined);
    return true;
  });
  assert.equal(waited, 200);
});

test('fight_blaze stops before collecting drops after cancellation', async () => {
  const position = new Vec3(0, 64, 0);
  const blaze = {
    id: 10,
    name: 'blaze',
    isValid: true,
    position: new Vec3(1, 64, 0),
  };
  const bot = {
    entity: { position, metadata: {} },
    entities: { [blaze.id]: blaze },
    health: 20,
    world: {raycast: () => null},
    blockAt: () => null,
    async lookAt() {},
    attack(target) {
      target.isValid = false;
      ctx.interrupted = true;
    },
  };
  let collected = 0;
  const ctx = {
    bot,
    interrupted: false,
    countItem: () => 0,
    findRangedWeapon: () => null,
    async collectDrops() {
      collected += 1;
      return { picked: {}, missed: [] };
    },
    async sleep() {},
    async approach() {},
    log() {},
  };

  await assert.rejects(
    skills.fight_blaze.handler({ count: 1 }, ctx),
    error => {
      assert.match(error.message, /被新的指令打断/);
      assert.equal(error.data.blaze_combat.stop, 'interrupted');
      assert.equal(error.data.blaze_combat.swings, 1);
      assert.equal(error.data.blaze_combat.confirmed_hits, 0);
      assert.equal(error.data.reason, undefined);
      return true;
    },
  );
  assert.equal(collected, 0);
});

test('break_crystal releases the bow and cancels while charging', async () => {
  const position = {
    x: 0,
    y: 64,
    z: 0,
    distanceTo(other) {
      return Math.hypot(this.x - other.x, this.y - other.y, this.z - other.z);
    },
  };
  const crystal = {
    id: 11,
    name: 'end_crystal',
    position: {
      x: 20,
      y: 64,
      z: 0,
      distanceTo(other) {
        return Math.hypot(this.x - other.x, this.y - other.y, this.z - other.z);
      },
      offset(dx, dy, dz) {
        return { x: this.x + dx, y: this.y + dy, z: this.z + dz };
      },
    },
  };
  let deactivated = 0;
  const ctx = {
    bot: {
      entity: { position },
      entities: { [crystal.id]: crystal },
      health: 20,
      async equip() {},
      async lookAt() {},
      activateItem() {},
      deactivateItem() { deactivated += 1; },
    },
    interrupted: false,
    findRangedWeapon: () => ({ bow: { name: 'bow' }, arrows: { name: 'arrow' } }),
    async sleep() { this.interrupted = true; },
    log() {},
  };

  await assert.rejects(
    skills.break_crystal.handler({ count: 1 }, ctx),
    /射击末地水晶被新的指令打断/,
  );
  assert.equal(deactivated, 1);
});

test('break_crystal stops waiting for an explosion after cancellation', async () => {
  const position = {
    x: 0,
    y: 64,
    z: 0,
    distanceTo(other) {
      return Math.hypot(this.x - other.x, this.y - other.y, this.z - other.z);
    },
  };
  const crystal = {
    id: 12,
    name: 'end_crystal',
    position: {
      x: 20,
      y: 64,
      z: 0,
      distanceTo(other) {
        return Math.hypot(this.x - other.x, this.y - other.y, this.z - other.z);
      },
      offset(dx, dy, dz) {
        return { x: this.x + dx, y: this.y + dy, z: this.z + dz };
      },
    },
  };
  let sleeps = 0;
  const ctx = {
    bot: {
      entity: { position },
      entities: { [crystal.id]: crystal },
      health: 20,
      async equip() {},
      async lookAt() {},
      activateItem() {},
      deactivateItem() {},
    },
    interrupted: false,
    findRangedWeapon: () => ({ bow: { name: 'bow' }, arrows: { name: 'arrow' } }),
    async sleep() {
      sleeps += 1;
      if (sleeps === 2) this.interrupted = true;
    },
    log() {},
  };

  await assert.rejects(
    skills.break_crystal.handler({ count: 1 }, ctx),
    /等待水晶爆炸被新的指令打断/,
  );
  assert.equal(sleeps, 2);
});

test('break_crystal cancels while waiting for low health recovery', async () => {
  const position = {
    x: 0,
    y: 64,
    z: 0,
    distanceTo(other) {
      return Math.hypot(this.x - other.x, this.y - other.y, this.z - other.z);
    },
  };
  const crystal = {
    id: 13,
    name: 'end_crystal',
    position: {
      x: 20,
      y: 64,
      z: 0,
      distanceTo(other) {
        return Math.hypot(this.x - other.x, this.y - other.y, this.z - other.z);
      },
      offset(dx, dy, dz) {
        return { x: this.x + dx, y: this.y + dy, z: this.z + dz };
      },
    },
    isValid: true,
  };
  let sleeps = 0;
  const ctx = {
    bot: {
      entity: { position },
      entities: { [crystal.id]: crystal },
      health: 5,
      food: 20,
      async equip() {},
      async lookAt() {},
      activateItem() {},
      deactivateItem() {},
    },
    interrupted: false,
    findRangedWeapon: () => ({ bow: { name: 'bow' }, arrows: { name: 'arrow' } }),
    async sleep() {
      sleeps += 1;
      if (sleeps === 2) crystal.isValid = false;
      if (sleeps === 3) this.interrupted = true;
    },
    async retreatFrom() {},
    log() {},
  };

  await assert.rejects(
    skills.break_crystal.handler({ count: 1 }, ctx),
    /等待回血被新的指令打断/,
  );
  assert.equal(sleeps, 3);
});
