import assert from 'node:assert/strict';
import test from 'node:test';
import {EventEmitter} from 'node:events';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import physicsModule from 'prismarine-physics';
import entityFactory from 'prismarine-entity';
import itemFactory from 'prismarine-item';
import { Vec3 } from 'vec3';
import WorldSync from 'prismarine-world/src/worldsync.js';
import { dryMiningFooting, findNetherGroundRoute, followDryGround, followDryGroundCells, followNetherPath, reachableDryGround, returnToNetherWaypoint, supportedInwardDescent, walkDryCell } from '../dry_footing.js';
import {ironApproaches} from '../iron_approach.js';
import {blockInReach, VoxkinMovements} from '../pathfinder_control.js';
import {diagonalBodyCollision, inspectNavigationEdge} from '../navigation_risk.js';
import Move from 'mineflayer-pathfinder/lib/move.js';
import { leaveCoveredMiningSite, skills } from '../skills/gather.js';
import {observedSupportStep, returnToSupport} from '../skills/movement.js';
import {skills as survivalSkills} from '../skills/survival.js';
import { skills as explorationSkills } from '../skills/exploration.js';
import { skills as combatSkills } from '../skills/combat.js';
import { skills as netherSkills } from '../skills/nether.js';
import { deferBlazeMelee } from '../blaze_doorway.js';
import {evadeOverworldPursuit, exposedOverworldArcher, holdShieldAgainstSpider, takeArcherCover, takeCreeperDistance, takeSpiderDistance} from '../local_reflex.js';
import {planOldPillarStairs, returnToObsidianFooting} from '../obsidian_return.js';

function stairWorld(blockAt) {
  const data = minecraftData('1.21.1'), Block = blockFactory('1.21.1');
  const controls = {forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false};
  const world = {getBlock(point) {
    const p = point.floored(), floor = 60 + Math.max(0, Math.min(2, p.x));
    const name = blockAt ? blockAt(p) : (p.z !== 0 || p.y <= floor || p.y > floor + 3 ? 'stone' : 'air');
    const b = Block.fromStateId(data.blocksByName[name].defaultState, 0);
    b.position = p;
    return b;
  }};
  const bot = Object.assign(new EventEmitter(), {
    version: '1.21.1', game: {dimension: 'overworld'}, health: 20, inventory: {slots: []},
    entity: {position: new Vec3(0.5, 61, 0.5), velocity: new Vec3(0, 0, 0), yaw: 0, pitch: 0,
      onGround: true, height: 1.8, eyeHeight: 1.62, effects: {}, attributes: {}},
    jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0,
    blockAt: p => world.getBlock(p), setControlState: (name, value) => { controls[name] = value; },
    async look(yaw, pitch) { this.entity.yaw = yaw; this.entity.pitch = pitch; },
  });
  const physics = physicsModule.Physics(data, world);
  const ctx = {bot, sleep: async () => physics.simulatePlayer(new physicsModule.PlayerState(bot, controls), world).apply(bot)};
  return {ctx, bot, controls};
}

test('寻找食物时 A* 提前排除身体会擦到高草方块的对角线，并保留正交出口', () => {
  let corner = true;
  const {bot} = stairWorld(p => {
    const y = p.x === -10 && p.z === 103 && corner ? 75 : p.x === -10 && p.z === 104 ? 74 :
      p.x === -9 && p.z === 104 ? 72 : 73;
    return p.y <= y ? 'grass_block' : 'air';
  });
  bot.registry = minecraftData('1.21.1');
  bot.entity.position = new Vec3(-8.49023, 74, 103.51479);
  const start = new Move(-9, 74, 103, 0, 0);
  const diagonal = p => p.x === -10 && p.y === 75 && p.z === 104;
  const south = p => p.x === -9 && p.y === 73 && p.z === 104;
  bot.game.minY = -64;
  let hunting = false;
  const moves = new VoxkinMovements(bot, () => hunting);
  Object.assign(moves, {canDig: false, maxDropDown: 1, infiniteLiquidDropdownDistance: false, allowParkour: false, allow1by1towers: false, scafoldingBlocks: []});
  const neighbors = () => moves.getNeighbors(start);
  assert.ok(neighbors().some(diagonal));
  assert.ok(!neighbors().some(south));
  assert.equal(inspectNavigationEdge(bot, bot.entity.position, new Vec3(-9.5, 75, 104.5),
    {policy:'combat', jump:true}).reason, 'body_collision');
  hunting = true;
  assert.ok(!neighbors().some(diagonal));
  assert.ok(neighbors().some(south));
  corner = false;
  assert.ok(neighbors().some(diagonal));
  corner = true;
  hunting = false;
  assert.ok(neighbors().some(diagonal));
});

test('觅食下降一格要求完整干地、净空和已知支撑', () => {
  for (const obstacle of ['water', 'lava', 'stone', 'air', 'oak_slab', 'unknown', null]) {
    const {bot} = stairWorld(p => {
      if (p.z === 0) return p.y <= 73 ? 'stone' : 'air';
      if (p.y === 74 && obstacle === 'stone') return 'stone';
      if (p.y === 73 && ['water', 'lava'].includes(obstacle)) return obstacle;
      if (p.y === 72 && ['air', 'oak_slab'].includes(obstacle)) return obstacle;
      return p.y <= 72 ? 'stone' : 'air';
    });
    const at = bot.blockAt;
    if (obstacle === 'unknown') bot.blockAt = p => p.y === 72 && p.z === 1 ? null : at(p);
    bot.registry = minecraftData('1.21.1');
    bot.game.minY = -64;
    bot.entity.position = new Vec3(0.5, 74, 0.5);
    const moves = new VoxkinMovements(bot, () => true);
    Object.assign(moves, {canDig: false, maxDropDown: 1, infiniteLiquidDropdownDistance: false});
    const results = [];
    moves.getMoveDropDown(new Move(0, 74, 0, 0, 0), {x: 0, z: 1}, results);
    assert.equal(results.length, obstacle ? 0 : 1, String(obstacle));
  }
});

test('半砖上方有两格净空时保留可走的斜边', () => {
  const {bot} = stairWorld(p => p.y === 64 || (p.x === 1 && p.z === 0 && p.y === 66) ? 'oak_slab' : 'air');
  const at = bot.blockAt;
  bot.blockAt = p => {
    const b = at(p);
    if (b.name === 'oak_slab') b.shapes = b.position.y === 64 ? [[0, 0, 0, 1, 0.5, 1]] : [[0, 0.5, 0, 1, 1, 1]];
    return b;
  };
  assert.equal(diagonalBodyCollision(bot, new Move(0, 65, 0, 0, 0), new Move(1, 65, 1, 0, 0)), false);
});

function campCornerScene(change) {
  const blocks = new Map();
  const {ctx, bot, controls} = stairWorld(p => {
    if (change === 'shallow' && p.y < 64) return 'air';
    return blocks.get(p.toString()) ?? (p.y <= 64 ? 'grass_block' : 'air');
  });
  // 582 的站位和施工位置。到达室内格时寻路已经交权，但身体仍压着西北角。
  bot.entity.position = new Vec3(52.68, 65, 138.29);
  bot.entity.width = 0.6;
  bot.findBlocks = () => [new Vec3(53, 64, 139)];
  bot.inventory.items = () => [{name: 'cobblestone', count: 64}];
  bot.world = {};
  let danger = false;
  ctx.nearbyHostiles = () => danger ? [{name: 'skeleton'}] : [];
  ctx.travelTo = async (_x, _y, _z, radius) => {
    // 先在实心地面经历一帧重力，带入已站稳时的竖直速度。
    await tick();
    if (radius === 0) bot.entity.position = new Vec3(53.258997, 65, 139.272326);
  };
  const tick = ctx.sleep;
  ctx.sleep = async () => {
    await tick();
    if (change === 'interrupt') ctx.interrupted = true;
    if (change === 'hostile') danger = true;
    if (change === 'water') blocks.set(new Vec3(53, 65, 139).toString(), 'water');
    if (change === 'world') bot.world = {};
    if (change === 'damage') bot.health -= 1;
    if (change === 'obstruction') blocks.set(new Vec3(52, 65, 138).toString(), 'stone');
  };
  const placed = [];
  ctx.placeBlock = async ({x, y, z, block}) => {
    const p = bot.entity.position;
    if (Math.abs(p.x - x - 0.5) < 0.8 && Math.abs(p.z - z - 0.5) < 0.8 && y < p.y + 1.8 && y + 1 > p.y) {
      assert.fail('身体还挡住施工位置');
    }
    placed.push([x, y, z]);
    blocks.set(new Vec3(x, y, z).toString(), block);
  };
  return {ctx, bot, controls, placed};
}

test('庇护所走进室内格但仍挡角时，按 1.21.1 物理回中后再施工', async () => {
  const {ctx, bot, controls, placed} = campCornerScene();
  const {status, data} = await survivalSkills.make_shelter.handler({size: 3}, ctx);
  assert.equal(status, 'succeeded');
  assert.equal(data.sealed, true);
  assert.equal(data.placed, 25);
  assert.deepEqual(placed[0], [52, 65, 138]);
  assert.ok(bot.entity.position.distanceTo(new Vec3(53.5, 65, 139.5)) <= 0.185);
  assert.ok(Object.values(controls).every(value => !value));
});

for (const change of ['interrupt', 'hostile', 'water', 'world', 'damage', 'obstruction']) {
  test(`庇护所回中期间发生 ${change} 就停步，不放置`, async () => {
    const {ctx, controls, placed} = campCornerScene(change);
    await assert.rejects(survivalSkills.make_shelter.handler({size: 3}, ctx),
      change === 'interrupt' ? /打断/ : /回中/);
    assert.deepEqual(placed, []);
    assert.ok(Object.values(controls).every(value => !value));
  });
}

test('地面施工已失败且干地只有一层时，地下备选不能退回同一处搭墙', async () => {
  const {ctx, bot, placed} = campCornerScene('shallow');
  assert.equal(bot.blockAt(new Vec3(53, 63, 139)).name, 'air');
  let digs = 0, trips = 0;
  ctx.breakBlock = async () => { digs++; };
  ctx.travelTo = async () => { trips++; };
  const args = {size: 3, use_ground: true, ground_only: true};
  assert.equal((await survivalSkills.make_shelter.handler(args, ctx)).reason, 'shelter_no_site');
  assert.equal(digs, 0);
  assert.equal(trips, 0);
  assert.deepEqual(placed, []);
});

test('四格内全是沙，只有自主 S5 才能在核验后扩展到八步干地', async () => {
  for (const distance of [5, 8, 9]) {
    const {bot, ctx, controls} = stairWorld(p => p.y >= 64 ? 'air' : p.z >= distance ? 'dirt' : 'sand');
    bot.entity.position = new Vec3(0.5, 64, 0.5);
    bot.inventory.items = () => [{name: 'dirt', count: 1}];
    bot.lookAt = async p => {
      const d = p.minus(bot.entity.position);
      bot.entity.yaw = Math.atan2(-d.x, -d.z);
    };
    let digs = 0;
    Object.assign(ctx, {goalId: 'stage:s5', autonomousGoal: true, sameWorldSession: () => true, nearbyHostiles: () => [],
      breakBlock: async p => {
        assert.equal(p.z, distance);
        digs++;
        throw new Error('到达选址');
      },
      placeBlock: async () => assert.fail('尚未挖完，不得封顶'),
    });
    const run = (extra = {}) => survivalSkills.make_shelter.handler(
      {size: 3, use_ground: true, ground_only: true, wider_search: true, ...extra}, ctx);
    assert.equal((await run({wider_search: false})).reason, 'shelter_no_site');
    ctx.autonomousGoal = false;
    await assert.rejects(run(), /只适用于自主 S5/);
    ctx.autonomousGoal = true;
    bot.entity.metadata = [1];
    await assert.rejects(run(), /世界或生存条件变化/);
    bot.entity.metadata = [0];
    if (distance <= 8) await assert.rejects(run(), /到达选址/);
    else assert.equal((await run()).reason, 'shelter_no_site');
    assert.equal(digs, distance <= 8 ? 1 : 0);
    assert.ok(Object.values(controls).every(v => !v));
  }
});

test('脚进入下一格却没有落地时，不再挖下一层或封顶', async () => {
  const {bot, ctx} = stairWorld(p => p.y < 64 ? 'dirt' : 'air');
  bot.entity.position = new Vec3(0.5, 64, 0.5);
  bot.inventory.items = () => [{name: 'dirt', count: 1}];
  let digs = 0;
  ctx.nearbyHostiles = () => [];
  ctx.breakBlock = async () => {
    digs++;
    bot.entity.position.y = 63.89;
    bot.entity.onGround = false;
  };
  ctx.sleep = async () => {};
  ctx.placeBlock = async () => assert.fail('尚未落地');
  await assert.rejects(survivalSkills.make_shelter.handler({size: 3, use_ground: true, ground_only: true}, ctx),
    /未站稳/);
  assert.equal(digs, 1);
});

test('找到合格选址却走不过去时保留路线失败原因', async () => {
  const {bot, ctx} = stairWorld(p => p.y >= 64 ? 'air' : p.z >= 3 ? 'dirt' : 'sand');
  bot.entity.position = new Vec3(0.5, 64, 0.5);
  bot.inventory.items = () => [{name: 'dirt', count: 1}];
  Object.assign(ctx, {nearbyHostiles: () => [], sleep: async () => {},
    breakBlock: async () => assert.fail('还没到达'), placeBlock: async () => assert.fail('还没到达')});
  const result = await survivalSkills.make_shelter.handler({size: 3, use_ground: true, ground_only: true}, ctx);
  assert.equal(result.status, 'blocked');
  assert.equal(result.reason, 'shelter_route_failed');
});

test('扩大地下选址时不在空中开挖，转向遇险也不前进', async () => {
  const {bot, ctx} = stairWorld(p => p.y >= 64 ? 'air' : 'dirt');
  bot.entity.position = new Vec3(0.2, 64.35, 0.2);
  bot.entity.onGround = false;
  bot.inventory.items = () => [{name: 'dirt', count: 1}];
  bot.setControlState = (_, active) => assert.equal(active, false);
  bot.lookAt = async () => { bot.entity.metadata = [1]; };
  Object.assign(ctx, {goalId: 'stage:s5', autonomousGoal: true, sameWorldSession: () => true,
    nearbyHostiles: () => [], breakBlock: async () => assert.fail('未站稳'), placeBlock: async () => assert.fail('未站稳')});
  const run = () => survivalSkills.make_shelter.handler(
    {size: 3, use_ground: true, ground_only: true, wider_search: true}, ctx);
  await assert.rejects(run(), /未站稳在干地/);
  bot.entity.position.y = 64;
  bot.entity.onGround = true;
  await assert.rejects(run(), /世界或生存条件变化/);
});

function foodEdgeFixture() {
  // 618 号回执。脚中心在矮草上方，身体一角由斜后方草方块承重。
  const fixture = stairWorld(p => {
    if (p.y <= 71 || (p.x <= 29 && p.z <= 85 && p.y === 72)) return 'grass_block';
    return p.x === 30 && p.z === 86 && p.y === 72 ? 'short_grass' : 'air';
  });
  const {bot} = fixture;
  bot.entity.position = new Vec3(30.247818, 73, 86.273938);
  bot.entity.velocity.y = -0.0784;
  bot.entity.yaw = Math.atan2(0.747818, 0.773938);
  return fixture;
}

test('一角仍有干地支撑时走回承重格，未站稳之前不算普通干地', async () => {
  const {ctx, bot, controls} = foodEdgeFixture();
  const target = observedSupportStep(bot);
  assert.equal(dryMiningFooting(bot, bot.entity.position), false);
  assert.deepEqual(target, {x: 29, y: 73, z: 85});
  const tick = ctx.sleep;
  ctx.sleep = async () => { assert.equal(controls.jump, false); await tick(); };
  assert.equal(await returnToSupport(ctx, target, () => true), true);
  for (let i = 0; i < 5; i++) await tick();
  assert.equal(bot.entity.onGround, true);
  assert.ok(bot.entity.position.floored().equals(target));
  assert.ok(dryMiningFooting(bot, bot.entity.position));
  assert.equal(observedSupportStep(bot), null);
  assert.ok(Object.values(controls).every(v => !v));
});

test('踩角时水、断崖、支撑不符、空中和途中打断都拒绝继续走', async () => {
  for (const change of ['water', 'empty', 'air', 'far', 'cancelled', 'hostile', 'damaged', 'world']) {
    const {ctx, bot, controls} = foodEdgeFixture();
    const target = observedSupportStep(bot);
    const read = bot.blockAt, tick = ctx.sleep;
    let allowed = true;
    if (change === 'air') bot.entity.onGround = false;
    if (change === 'far') target.x--;
    if (['water', 'empty'].includes(change)) bot.blockAt = p => p.y === 71
      ? change === 'water' ? {name: 'water', boundingBox: 'empty'} : null : read(p);
    ctx.sleep = async () => {
      await tick();
      if (change === 'cancelled') ctx.interrupted = true;
      if (change === 'hostile') allowed = false;
      if (change === 'damaged') bot.health--;
      if (change === 'world') bot.world = {};
    };
    assert.equal(await returnToSupport(ctx, target, () => allowed), false, change);
    assert.ok(Object.values(controls).every(v => !v));
  }
});

test('寻食回步刚开始就起火，血量未下降也先停步，不能攻击', async () => {
  const {ctx, bot, controls} = foodEdgeFixture();
  bot.health = 9;
  bot.food = 16;
  bot.time = {isDay: true, timeOfDay: 1050};
  bot.entities = {16: {name: 'cow', isValid: true, position: new Vec3(28.5, 73, 85.5)}};
  bot.pathfinder = {movements: {}};
  bot.entity.metadata = [0];
  ctx.nearbyHostiles = () => [];
  ctx.INDEPENDENT = true;
  const tick = ctx.sleep;
  ctx.sleep = async () => { await tick(); bot.entity.metadata[0] = 1; };
  ctx.attackEntity = () => assert.fail('起火后不能攻击');
  const args = {count: 1, nearby_only: true, walk_only: true, min_health: 8, food_support_step: observedSupportStep(bot)};
  await assert.rejects(combatSkills.hunt_animal.handler(args, ctx), /没有确认安全回到承重干地/);
  assert.equal(bot.entity.metadata[0], 1);
  assert.equal(bot.health, 9);
  assert.ok(Object.values(controls).every(v => !v));
});

function surfaceDropFixture({end = 23, ordinary = false} = {}) {
  const fixture = stairWorld(p => {
    const upper = p.x === 0 && (p.z === 0 || (ordinary && p.z >= 0 && p.z <= 20));
    const lower = p.x >= 1 && p.x <= end && Math.abs(p.z) <= 2;
    return p.y <= (upper ? 62 : lower ? 60 : 54) ? 'stone' : 'air';
  });
  const {ctx, bot} = fixture, originalBlockAt = bot.blockAt;
  bot.entity.position = new Vec3(0.5, 63, 0.5);
  bot.pathfinder = {movements: {maxDropDown: 4}};
  bot.blockAt = p => Object.assign(originalBlockAt(p), {skyLight: 15});
  ctx.walkOnce = () => assert.fail('经检查的落差由物理步行完成');
  return fixture;
}

const surfaceDropArgs = {min_distance: 16, connected_route: true, surface_route: true, allow_supported_drop: true};

test('高处无普通干路时才走相邻两格落差，并从落地后继续达到换区距离', async () => {
  const {ctx, bot, controls} = surfaceDropFixture();
  const original = bot.entity.position.clone();
  await assert.rejects(explorationSkills.explore_mining_site.handler(
    {...surfaceDropArgs, allow_supported_drop: false}, ctx), error => {
    assert.deepEqual(error.data.relocation.attempted_positions, []);
    return true;
  });
  assert.deepEqual(bot.entity.position, original);
  const result = await explorationSkills.explore_mining_site.handler(surfaceDropArgs, ctx);
  const relocation = result.data.relocation;
  assert.equal(result.status, 'succeeded');
  assert.equal(relocation.dry_drop.departure.y, 63);
  assert.equal(relocation.dry_drop.landing.y, 61);
  assert.equal(Math.floor(relocation.dry_drop.landing.x), 1);
  assert.ok(relocation.destination.x - relocation.origin.x >= 16);
  assert.equal(bot.entity.onGround, true);
  assert.equal(controls.forward || controls.jump, false);
  assert.equal(bot.pathfinder.movements.maxDropDown, 4);
});

test('同时有普通连地时沿普通路线换区', async () => {
  const {ctx, bot} = surfaceDropFixture({ordinary: true});
  ctx.walkOnce = async (x, y, z) => {
    assert.equal(x, 0);
    assert.equal(y, 63);
    bot.entity.position = new Vec3(x + 0.5, y, z + 0.5);
    return 'reached';
  };
  const {data} = await explorationSkills.explore_mining_site.handler(surfaceDropArgs, ctx);
  assert.equal(data.relocation.dry_drop, undefined);
  assert.ok(data.relocation.destination.z - data.relocation.origin.z >= 16);
});

test('落点未加载或干路走不出原矿区时保留高处脚位', async () => {
  for (const issue of ['unloaded', 'water', 'short']) {
    const {ctx, bot, controls} = surfaceDropFixture({end: issue === 'short' ? 7 : 23});
    const original = bot.entity.position.clone();
    const originalBlockAt = bot.blockAt;
    if (issue !== 'short') bot.blockAt = p => p.x === 1 && p.y === 63 && p.z === 0
      ? issue === 'unloaded' ? null : {name: 'water', boundingBox: 'empty', skyLight: 15}
      : originalBlockAt(p);
    await assert.rejects(explorationSkills.explore_mining_site.handler(surfaceDropArgs, ctx), error => {
      assert.deepEqual(error.data.relocation.attempted_positions, []);
      return true;
    });
    assert.deepEqual(bot.entity.position, original);
    assert.equal(controls.forward || controls.jump, false);
  }
});

test('下降中实际出现近身敌怪时清空输入并保留未完成的换区', async () => {
  const {ctx, bot, controls} = surfaceDropFixture();
  const sleep = ctx.sleep;
  let ticks = 0;
  ctx.sleep = async () => { ticks++; await sleep(); };
  ctx.nearbyHostiles = () => ticks >= 3 ? [{name: 'zombie'}] : [];
  await assert.rejects(explorationSkills.explore_mining_site.handler(surfaceDropArgs, ctx), error => {
    assert.equal(error.data.reason, 'nearby_hostiles');
    assert.equal(error.data.relocation.dry_drop, undefined);
    return true;
  });
  assert.ok(bot.entity.position.x < 1.5);
  assert.equal(controls.forward || controls.jump, false);
});

test('找羊复用实际扫过的脚位，先沿干地进入新观察区块', async () => {
  const {ctx, bot, controls} = stairWorld(p => p.y <= 67 ? 'grass_block' : 'air');
  const start = new Vec3(-72.487, 68, -3.500);
  bot.entity.position = start.clone();
  const blockAt = bot.blockAt;
  bot.blockAt = p => Object.assign(blockAt(p), {skyLight: 15});
  bot.findBlocks = () => [];
  bot.entities = {1: {name: 'cow', isValid: true, position: start.offset(1, 0, 0)}};
  bot.pathfinder = {movements: {maxDropDown: 4}};
  const landed = [], attempted = [];
  ctx.registry = minecraftData('1.21.1');
  ctx.countItem = () => 0;
  ctx.itemLabel = name => name;
  ctx.random = () => 0;
  ctx.nearbyHostiles = () => [];
  ctx.attackEntity = () => assert.fail('牛不能用于收羊毛');
  ctx.walkOnce = async (x, y, z) => { attempted.push({x, y, z}); return 'unreachable'; };
  ctx.log = (message, position) => { if (message === '已沿连通干地到新找羊脚位') landed.push(position); };

  const hunt = combatSkills.hunt_material.handler;
  const args = {item: 'wool', count: 3, radius: 64};
  let checked;
  await assert.rejects(hunt(args, ctx), error => {
    checked = error.data.resource_search.surveyed_positions;
    assert.deepEqual(checked, [{x: start.x, y: start.y, z: start.z}]);
    assert.ok(attempted.length);
    return true;
  });
  const previous = [...checked, {x: -57.52, y: 65, z: 23.5}, {x: -72.5, y: 69, z: -20.31},
    {x: -46.5, y: 65, z: -20.5}];
  await assert.rejects(hunt({...args, surveyed_positions: previous}, ctx), error => {
    assert.equal(error.data.resource_search.no_eligible_sheep, true);
    assert.equal(error.data.resource_search.inventory_count, 0);
    assert.equal(landed.length, 1);
    assert.deepEqual(error.data.resource_search.surveyed_positions.at(-1), landed[0]);
    const chunk = p => [Math.floor(p.x / 16), Math.floor(p.z / 16)].join(',');
    assert.ok(!previous.some(p => chunk(p) === chunk(landed[0])));
    assert.ok(Math.hypot(landed[0].x - start.x, landed[0].z - start.z) >= 8);
    assert.equal(controls.forward || controls.jump, false);
    return true;
  });

  const covered = [];
  for (let x = -6; x <= -4; x++) {
    for (let z = -2; z <= 0; z++) covered.push({x: x * 16 + 0.5, y: 68, z: z * 16 + 0.5});
  }
  bot.entity.position = start.clone();
  bot.entity.velocity.set(0, 0, 0);
  const fallbackCount = attempted.length;
  await assert.rejects(hunt({...args, surveyed_positions: covered}, ctx), /还差 3 个wool/);
  assert.equal(landed.length, 1);
  assert.ok(attempted.length > fallbackCount);
  assert.deepEqual(bot.entity.position, start);
});

test('角色靠近目标中心且仍在落下时不转身，落地后才确认抵达', async () => {
  const {ctx, bot, controls} = stairWorld(p => p.y <= 60 ? 'stone' : 'air');
  bot.entity.position = new Vec3(1.73, 61.12, 0.5);
  bot.entity.velocity.y = -0.2;
  bot.entity.yaw = -Math.PI / 2;
  bot.entity.onGround = false;
  const look = bot.look;
  let turns = 0;
  bot.look = async (...args) => { turns++; await look.apply(bot, args); };

  assert.equal(await walkDryCell(ctx, new Vec3(1, 61, 0), 'overworld'), 'reached');
  assert.equal(turns, 0);
  assert.equal(bot.entity.onGround, true);
  assert.equal(controls.forward, false);
});

test('连通干地沿直线合并路点，仅在转角和终点结束寻路', async () => {
  const {ctx, bot} = stairWorld(p => p.y <= 60 ? 'stone' : 'air');
  const parents = new Map();
  let previous = new Vec3(0, 61, 0);
  for (const [dx, dz, steps] of [[1, 0, 8], [0, 1, 4]]) {
    for (let i = 0; i < steps; i++) {
      const next = previous.offset(dx, 0, dz);
      parents.set(next.toString(), previous);
      previous = next;
    }
  }
  const arrivals = [];
  ctx.walkOnce = async (x, y, z) => {
    arrivals.push([x, y, z]);
    bot.entity.position = new Vec3(x + 0.5, y, z + 0.5);
    return 'reached';
  };

  assert.equal(await followDryGround(ctx, parents, previous, () => {}), 'reached');
  assert.deepEqual(arrivals, [[8, 61, 0], [8, 61, 4]]);
});

test('连通干地换区逐格走过封存复现的三级草坡，平地仍合并寻路', async () => {
  const {ctx, bot} = stairWorld(p => {
    const height = 71 + Math.max(0, Math.min(3, p.x + 3));
    if (p.z !== 67 || p.x < -3 || p.x > 6) return 'stone';
    return p.y < height ? 'dirt' : p.y === height ? 'grass_block' : 'air';
  });
  bot.entity.position = new Vec3(-2.5, 72, 67.5);
  bot.pathfinder = {movements: {}};
  const walked = [];
  ctx.walkOnce = async (x, y, z) => {
    walked.push([x, y, z]);
    assert.equal(bot.entity.position.y, 75);
    assert.equal(bot.entity.onGround, true);
    bot.entity.position = new Vec3(x + 0.5, y, z + 0.5);
    return 'reached';
  };
  const receipt = await explorationSkills.explore_mining_site.handler({
    connected_route: true, min_distance: 8,
  }, ctx);
  assert.equal(receipt.status, 'succeeded');
  assert.deepEqual(walked, [[6, 75, 67]]);
  assert.deepEqual(receipt.data.relocation.destination, {x: 6.5, y: 75, z: 67.5});
});

test('实走连通地形时沿两个一级台阶下坡，不另规划直落两层', async () => {
  const heights = new Map([['0,0', 62], ['0,1', 61], ['1,1', 60], ['1,0', 60]]);
  const {ctx, bot} = stairWorld(p => p.y <= (heights.get(`${p.x},${p.z}`) ?? 66) ? 'stone' : 'air');
  bot.entity.position = new Vec3(0.5, 63, 0.5);
  const target = new Vec3(1, 61, 0);
  const route = await reachableDryGround(ctx, 30, 8);
  assert.ok(route.points.some(p => p.equals(target)));
  const arrivals = [];
  ctx.walkOnce = () => assert.fail('干地台阶不应调用另一个寻路目标');
  assert.equal(await followDryGroundCells(ctx, route.parents, target, () => {},
    (from, to, status) => { if (status === 'reached') arrivals.push(to.toString()); }), 'reached');
  assert.deepEqual(arrivals, ['(0, 62, 1)', '(1, 61, 1)', '(1, 61, 0)']);
  assert.ok(bot.entity.onGround);
});

function creeperSpiderFork(hasSideRoute = true) {
  const {ctx, bot, controls} = stairWorld(p => {
    const corridor = p.z === 0 || (hasSideRoute && p.x === 0 && p.z >= 0);
    return p.y <= 60 || !corridor ? 'stone' : 'air';
  });
  const creeper = {name: 'creeper', position: new Vec3(-7.5, 61, 0.5)};
  const spider = {name: 'spider', position: new Vec3(4.75, 61, 0.5)};
  bot.health = 6;
  bot.food = 20;
  bot.entities = {1: creeper, 2: spider};
  return {ctx, bot, controls, creeper, spider, options: {isSpiderThreat: entity => entity === spider}};
}

test('低血避苦力怕时，优先走同样能避爆且避开蜘蛛跳扑的干地', async () => {
  const {ctx, bot, controls, creeper, spider, options} = creeperSpiderFork();
  const tick = ctx.sleep, observedGaps = [];
  ctx.sleep = async () => {
    await tick();
    observedGaps.push(spider.position.distanceTo(bot.entity.position));
  };
  assert.equal(await takeCreeperDistance(ctx, creeper, options), true);
  const feet = bot.entity.position;
  assert.ok(Math.abs(feet.x - 0.5) < 0.05);
  assert.ok(feet.z > 6.5 && feet.distanceTo(creeper.position) >= 10 && feet.distanceTo(spider.position) > 7);
  assert.ok(observedGaps.length > 0 && observedGaps.every(gap => gap >= 4));
  assert.equal(controls.forward, false);
  assert.equal(controls.sprint, false);
});

test('没有兼顾蜘蛛的干路或苦力怕正在引爆时保留原避爆路线', async () => {
  for (const [sideRoute, fusing] of [[false, false], [true, true]]) {
    const {ctx, bot, creeper, spider, options} = creeperSpiderFork(sideRoute);
    creeper.isIgnited = fusing;
    assert.equal(await takeCreeperDistance(ctx, creeper, options), true);
    const feet = bot.entity.position;
    assert.ok(feet.x > 2.2 && Math.abs(feet.z - 0.5) < 0.05);
    assert.ok(feet.distanceTo(creeper.position) > 9.7 && feet.distanceTo(spider.position) < 4);
  }
});

test('蜘蛛移动到选中的侧路后停止走该路并从真实脚位重新避爆', async () => {
  const {ctx, bot, controls, creeper, spider, options} = creeperSpiderFork();
  const tick = ctx.sleep, logs = [];
  ctx.log = (...details) => logs.push(details);
  let movedSpider = false, sideMaximum = 0.5;
  ctx.sleep = async () => {
    await tick();
    sideMaximum = Math.max(sideMaximum, bot.entity.position.z);
    if (!movedSpider && bot.entity.position.z > 0.55) {
      spider.position = new Vec3(0.5, 61, 2.5);
      movedSpider = true;
    }
  };
  assert.equal(await takeCreeperDistance(ctx, creeper, options), true,
    JSON.stringify({movedSpider, sideMaximum, feet: bot.entity.position, logs}));
  assert.ok(movedSpider && sideMaximum < 1 && bot.entity.position.x > 2.2);
  assert.equal(controls.forward, false);
  assert.equal(controls.sprint, false);
});

test('双怪撤离到达同一反射时限后收键，停止继续避爆', async t => {
  const {ctx, bot, controls, creeper, options} = creeperSpiderFork();
  t.mock.timers.enable({apis: ['Date'], now: 1000});
  const tick = ctx.sleep;
  let ticks = 0;
  ctx.sleep = async ms => {
    await tick();
    ticks++;
    t.mock.timers.tick(ms);
  };
  assert.equal(await takeCreeperDistance(ctx, creeper, {...options, deadline: 1050}), false);
  assert.equal(ticks, 1);
  assert.equal(bot.entity.position.x, 0.5);
  assert.equal(controls.forward, false);
  assert.equal(controls.sprint, false);
});

function spiderStairway(webHeight = null) {
  const floor = new Map([['0,0', 61], ['1,0', 60], ['0,-1', 60], ['0,-2', 59], ['0,-3', 59]]);
  const {ctx, bot, controls} = stairWorld(p => {
    if (p.x === 0 && p.y === webHeight && p.z === -1) return 'cobweb';
    return p.y <= (floor.get(`${p.x},${p.z}`) ?? 63) ? 'deepslate' : 'air';
  });
  bot.entity.position = new Vec3(0.38845, 62, 0.5);
  bot.health = 8;
  const spider = {name: 'spider', position: new Vec3(1.7, 62, 0.7433)};
  const observeThreats = () => [{name: spider.name, entity: spider, distance: spider.position.distanceTo(bot.entity.position)}];
  return {ctx, bot, controls, spider, observeThreats};
}

test('避开近处蜘蛛时沿可落脚的两个台阶跑开，按实际脚位核对距离', async () => {
  const {ctx, bot, spider, observeThreats} = spiderStairway();
  ctx.walkOnce = () => assert.fail('安全短台阶不应重新请求 Pathfinder');
  assert.equal(await takeSpiderDistance(ctx, spider, observeThreats), true);
  assert.ok(bot.entity.position.floored().equals(new Vec3(0, 60, -2)));
  assert.ok(bot.entity.position.distanceTo(spider.position) >= 3);
  assert.equal(bot.entity.onGround, true);
});

test('蜘蛛移动后占住下一步时撤销步行输入并保留未脱险状态', async () => {
  const {ctx, bot, controls, spider, observeThreats} = spiderStairway();
  const tick = ctx.sleep;
  ctx.sleep = async () => {
    await tick();
    spider.position = new Vec3(0.5, 61, -0.5);
  };
  assert.equal(await takeSpiderDistance(ctx, spider, observeThreats), false);
  assert.equal(bot.entity.position.floored().z, 0);
  assert.equal(controls.forward, false);
  assert.equal(controls.jump, false);
});

test('低血时三格间距只算前进，继续沿干地撤离移动的蜘蛛', async () => {
  const {ctx, bot, controls} = stairWorld(p => {
    if (p.z !== 0 || p.x < -2 || p.x > 40) return 'deepslate';
    const floor = p.x <= 1 ? 60 : p.x === 2 ? 59 : 58;
    return p.y <= floor || p.y >= floor + 5 ? 'deepslate' : 'air';
  });
  bot.health = 6;
  bot.food = 20;
  const spider = {name: 'spider', position: new Vec3(-0.85, 61, 0.5)};
  const gap = () => bot.entity.position.distanceTo(spider.position);
  const observeThreats = () => [{name: spider.name, entity: spider, distance: gap()}];
  const tick = ctx.sleep;
  ctx.sleep = async () => {
    await tick();
    const towards = bot.entity.position.minus(spider.position);
    if (towards.norm() > 0.1) spider.position = spider.position.plus(towards.scaled(0.1 / towards.norm()));
  };
  const stages = [];
  const result = await evadeOverworldPursuit(ctx, () => gap() <= 16 ? spider : null, async target => {
    await takeSpiderDistance(ctx, target, observeThreats, {pursuing: true});
    stages.push({position: bot.entity.position.clone(), gap: gap()});
  }, () => false);
  assert.equal(result, 'clear');
  const stillChased = stages.find(stage => stage.gap >= 3 && stage.gap < 16);
  assert.ok(stillChased && bot.entity.position.x > stillChased.position.x + 1);
  assert.ok(gap() > 16 && bot.entity.onGround);
  assert.equal(controls.sprint, false);
  assert.equal(controls.forward, false);
});

test('低血蜘蛛挡住唯一的实地退路时仍然保持未脱险', async () => {
  const {ctx, bot, controls, spider, observeThreats} = spiderStairway();
  bot.food = 20;
  const tick = ctx.sleep;
  ctx.sleep = async () => {
    await tick();
    spider.position = new Vec3(0.5, 61, -0.5);
  };
  const result = await evadeOverworldPursuit(ctx, () => spider, target =>
    takeSpiderDistance(ctx, target, observeThreats, {pursuing: true}), () => false);
  assert.equal(result, 'exposed');
  assert.equal(bot.entity.position.floored().z, 0);
  assert.equal(controls.sprint, false);
  assert.equal(controls.forward, false);
});

test('蜘蛛追击撤离遵守同一个行动截止时间', async () => {
  const {ctx, bot, controls, spider, observeThreats} = spiderStairway();
  const start = bot.entity.position.clone();
  assert.equal(await takeSpiderDistance(ctx, spider, observeThreats, {pursuing: true, deadline: Date.now()}), false);
  assert.ok(bot.entity.position.equals(start));
  assert.equal(controls.forward, false);
});

test('低血持续撤离越过北侧死巷岔口，选择向西连通的退路', async () => {
  const run = async westOpen => {
    const floors = new Map([['1,0', 61], ['0,0', 61], ['0,-1', 60], ['0,-2', 59], ['0,-3', 58],
      ['0,-4', 57], ['0,-5', 56]]);
    if (westOpen) {
      for (let x = -1; x >= -28; x--) floors.set(`${x},-2`, 59 + Math.min(-x, 3));
    }
    const {ctx, bot} = stairWorld(p => {
      const floor = floors.get(`${p.x},${p.z}`);
      return floor === undefined || p.y <= floor || p.y > floor + 4 ? 'deepslate' : 'air';
    });
    bot.entity.position = new Vec3(0.5, 60, -1.52);
    bot.health = 6;
    bot.food = 20;
    const spider = {name: 'spider', position: new Vec3(1.7, 62, 0.7433)};
    const gap = () => bot.entity.position.distanceTo(spider.position);
    const tick = ctx.sleep;
    ctx.sleep = async () => {
      await tick();
      const ray = bot.entity.position.minus(spider.position);
      if (ray.norm() <= 0.1) return;
      const next = spider.position.plus(ray.scaled(0.1 / ray.norm()));
      if (bot.blockAt(next).boundingBox === 'empty') spider.position = next;
    };
    const result = await evadeOverworldPursuit(ctx, () => gap() <= 16 ? spider : null, target =>
      takeSpiderDistance(ctx, target, () => [{name: spider.name, entity: spider, distance: gap()}], {pursuing: true}),
    () => false);
    return {result, feet: bot.entity.position, gap: gap()};
  };
  const deadEnd = await run(false);
  assert.equal(deadEnd.result, 'exposed');
  assert.ok(deadEnd.gap > 3 && deadEnd.feet.z <= -4);
  const west = await run(true);
  assert.equal(west.result, 'clear', JSON.stringify(west));
  assert.ok(west.feet.x < -12 && west.gap > 16);
});

function spiderAlcove({openRoute = true, closeSpider = false} = {}) {
  // 使用已保存洞穴的关键干格，蜘蛛坐标按观测距离重建。
  const floor = new Map([['91,133', -3], ['90,133', -3], ['91,132', -3], ['91,131', -3], ['85,131', -2]]);
  if (openRoute) {
    for (const [column, y] of [['91,130', -3], ['92,130', -3], ['92,129', -2], ['92,128', -2], ['92,127', -2],
      ['92,126', -3], ['92,125', -3]]) floor.set(column, y);
  }
  const {ctx, bot, controls} = stairWorld(p => {
    const feet = floor.get(`${p.x},${p.z}`);
    return feet === undefined || p.y < feet || p.y > feet + 2 ? 'deepslate' : 'air';
  });
  bot.entity.position = new Vec3(91.459, -3, 133.684);
  bot.health = 3.17;
  bot.food = 16;
  const spider = {name: 'spider', position: closeSpider ? new Vec3(90.5, -3, 132.64) : new Vec3(85.2, -2, 131.5)};
  const threats = [{name: spider.name, entity: spider, distance: spider.position.distanceTo(bot.entity.position)}];
  return {ctx, bot, controls, spider, threats};
}

test('深板岩凹位两步短绕弯后有足够远的干路才前进', async () => {
  const {ctx, bot, spider, threats} = spiderAlcove();
  const startGap = bot.entity.position.distanceTo(spider.position);
  assert.ok([new Vec3(90.5, -3, 133.5), new Vec3(91.5, -3, 132.5)]
    .every(foot => foot.distanceTo(spider.position) < startGap));
  assert.equal(await takeSpiderDistance(ctx, spider, () => threats, {pursuing: true}), true);
  assert.ok(bot.entity.onGround);
  assert.ok(bot.entity.position.distanceTo(spider.position) >= startGap + 2);
  assert.ok(bot.entity.position.z < 130);
});

test('绕弯不穿向近身蜘蛛，也不进入弯后无退路的凹位', async () => {
  for (const options of [{closeSpider: true}, {openRoute: false}]) {
    const {ctx, bot, spider, threats, controls} = spiderAlcove(options);
    const start = bot.entity.position.clone();
    if (options.closeSpider) assert.ok(Math.abs(start.distanceTo(spider.position) - 1.42) < 0.03);
    assert.equal(await takeSpiderDistance(ctx, spider, () => threats, {pursuing: true}), false);
    assert.ok(bot.entity.position.equals(start));
    assert.equal(controls.forward, false);
  }
});

test('绕弯途中出现新的威胁或原蜘蛛逼近时松开脚步', async () => {
  for (const newThreat of [true, false]) {
    const {ctx, bot, spider, threats, controls} = spiderAlcove();
    const start = bot.entity.position.clone();
    const tick = ctx.sleep;
    ctx.sleep = async () => {
      await tick();
      if (!newThreat) spider.position = new Vec3(90.5, -3, 132.64);
      else threats.push({name: 'zombie', entity: {position: new Vec3(91.5, -3, 131.5)}});
    };
    assert.equal(await takeSpiderDistance(ctx, spider, () => threats, {pursuing: true}), false);
    assert.ok(bot.entity.position.distanceTo(start) < 0.5);
    assert.equal(controls.forward, false);
    assert.equal(controls.sprint, false);
  }
});

function easternSpiderPocket() {
  const columns = new Map([['102,122', -16], ['101,122', -16], ['100,122', -16], ['102,121', -16], ['101,121', -17],
    ['100,121', -17], ['100,120', -17], ['100,119', -18]]);
  const {ctx, bot, controls} = stairWorld(p => {
    const feet = columns.get(`${p.x},${p.z}`);
    return feet === undefined || p.y < feet || p.y > feet + 2 ? 'deepslate' : 'air';
  });
  bot.entity.position = new Vec3(102.499, -16, 122.475);
  bot.entity.velocity.y = -0.08;
  bot.entity.id = 42;
  bot.health = 3.33;
  bot.food = 16;
  bot.inventory.slots[45] = {name: 'shield', maxDurability: 336, durabilityUsed: 0};
  bot._client = new EventEmitter();
  const shield = {up: 0, down: 0, aim: []};
  bot.lookAt = async point => { shield.aim.push(point.clone()); };
  bot.activateItem = offhand => {
    assert.equal(offhand, true);
    shield.up++;
    bot.usingHeldItem = true;
  };
  bot.deactivateItem = () => { shield.down++; bot.usingHeldItem = false; };
  // 真实试验保存了间距和脚位。移动替身从相容角度逼近停点。
  const spider = {name: 'spider', id: 232, position: new Vec3(101.5, -17, 116.4)};
  return {ctx, bot, controls, shield, spider};
}

test('东侧洞口连续走不动时同一次撤离举盾，格挡回执不算脱险', async () => {
  const {ctx, bot, controls, shield, spider} = easternSpiderPocket();
  const origin = bot.entity.position.clone();
  const logs = [];
  ctx.log = (label, data) => logs.push({label, data});
  let steps = 0, ticks = 0, alone = true;
  let actionDeadline;
  const tick = ctx.sleep;
  ctx.sleep = async () => {
    await tick();
    const towards = bot.entity.position.minus(spider.position);
    if (towards.norm() > 0.17) spider.position = spider.position.plus(towards.scaled(0.17 / towards.norm()));
    ticks++;
    if (ticks === 5) bot._client.emit('entity_status', {entityId: 84, entityStatus: 29});
    if (ticks === 26) bot._client.emit('entity_status', {entityId: bot.entity.id, entityStatus: 29});
    if (ticks === 28) alone = false;
  };
  const result = await evadeOverworldPursuit(ctx, () => spider, (target, deadline) => {
    steps++;
    actionDeadline ??= deadline;
    assert.equal(deadline, actionDeadline);
    return takeSpiderDistance(ctx, target, () => [{name: spider.name, entity: spider, distance: spider.position.distanceTo(origin)}],
      {pursuing: true, deadline});
  }, () => false, {guardWhenStalled: (target, deadline) => {
    assert.equal(deadline, actionDeadline);
    return holdShieldAgainstSpider(ctx, target, deadline, () => alone);
  }});
  assert.equal(result, 'exposed');
  assert.equal(steps, 3);
  assert.ok(bot.entity.position.equals(origin));
  assert.equal(shield.up, 1);
  assert.equal(shield.down, 1);
  assert.ok(shield.aim.length >= 26, JSON.stringify({ticks, looks: shield.aim.length, logs, onGround: bot.entity.onGround}));
  assert.equal(logs.filter(entry => entry.label === '服务端确认副手盾格挡').length, 1);
  assert.equal(bot._client.listenerCount('entity_status'), 0);
  assert.equal(controls.sprint, false);
  assert.equal(controls.forward, false);
});

test('Mineflayer 收到格挡状态清空本地标志后，按服务端副手状态继续同一次持盾', async () => {
  const {ctx, bot, shield, spider} = easternSpiderPocket();
  bot.registry = minecraftData('1.21.1');
  bot.entity.metadata = [];
  const flags = bot.registry.entitiesByName.player.metadataKeys.indexOf('living_entity_flags');
  const block = {entityId: bot.entity.id, entityStatus: 29};
  const logs = [];
  let ticks = 0;
  let onlySpider = true;
  ctx.log = label => logs.push(label);
  ctx.sleep = async () => {
    ticks++;
    if (ticks === 1) bot.entity.metadata[flags] = 3;
    if (ticks === 2) {
      bot.usingHeldItem = false;
      bot._client.emit('entity_status', block);
    }
    if (ticks === 3) bot._client.emit('entity_status', block);
    if (ticks === 4) onlySpider = false;
  };
  await holdShieldAgainstSpider(ctx, spider, Date.now() + 1000, () => onlySpider);
  assert.equal(ticks, 4);
  assert.equal(shield.up, 1);
  assert.equal(shield.down, 1);
  assert.equal(logs.filter(label => label === '服务端确认副手盾格挡').length, 2);
  assert.equal(bot._client.listenerCount('entity_status'), 0);
});

test('服务器已经收起副手物品时退出持盾，即使客户端仍标记正在使用', async () => {
  const {ctx, bot, shield, spider} = easternSpiderPocket();
  bot.registry = minecraftData('1.21.1');
  bot.entity.metadata = [];
  const flags = bot.registry.entitiesByName.player.metadataKeys.indexOf('living_entity_flags');
  let ticks = 0;
  ctx.sleep = async () => {
    ticks++;
    bot.entity.metadata[flags] = ticks === 1 ? 3 : 0;
    if (ticks === 3) ctx.interrupted = true;
  };
  await holdShieldAgainstSpider(ctx, spider, Date.now() + 250, () => true);
  assert.equal(ticks, 2);
  assert.equal(shield.up, 1);
  assert.equal(shield.down, 1);
});

test('脚位不稳、副手盾未知或多威胁时不开始停步防守', async () => {
  for (const problem of ['footing', 'shield', 'crowd']) {
    const {ctx, bot, shield, spider} = easternSpiderPocket();
    if (problem === 'footing') bot.entity.onGround = false;
    if (problem === 'shield') delete bot.inventory.slots[45].durabilityUsed;
    await holdShieldAgainstSpider(ctx, spider, Date.now() + 1000, () => problem !== 'crowd');
    assert.equal(shield.up, 0);
    assert.equal(shield.down, 0);
  }
});

test('停步持盾遇到取消或死亡后放下盾并移除格挡监听', async () => {
  for (const cancelled of [true, false]) {
    const {ctx, bot, shield, spider} = easternSpiderPocket();
    ctx.sleep = async () => {
      if (cancelled) ctx.interrupted = true;
      else bot.health = 0;
    };
    await holdShieldAgainstSpider(ctx, spider, Date.now() + 1000, () => true);
    assert.equal(shield.up, 1);
    assert.equal(shield.down, 1);
    assert.equal(bot._client.listenerCount('entity_status'), 0);
  }
});

for (const y of [61, 63]) {
  test(`蜘蛛逼近时保留对${y === 61 ? '落点' : '跨级头部空间'}内蜘蛛网的保护`, async () => {
    const {ctx, bot, spider, observeThreats} = spiderStairway(y);
    assert.equal(bot.blockAt(new Vec3(0, y, -1)).boundingBox, 'empty');
    const original = bot.entity.position.clone();
    assert.equal(await takeSpiderDistance(ctx, spider, observeThreats), false);
    assert.ok(bot.entity.position.equals(original));
  });
}

test('普通采木用已加载干地走到可见树根并核对实际掉落数', async () => {
  const data = minecraftData('1.21.1');
  const trunk = [61, 62, 63].map(y => new Vec3(11, y, 0));
  const cut = [];
  const {ctx, bot} = stairWorld(p => {
    if (trunk.some(q => q.equals(p)) && !cut.some(q => q.equals(p))) return 'oak_log';
    return p.y <= (p.x === 2 && p.z === 0 ? 58 : 60) ? 'stone' : 'air';
  });
  const originalBlockAt = bot.blockAt;
  bot.blockAt = p => {
    const block = originalBlockAt(p);
    if (block.name === 'air') block.skyLight = 15;
    return block;
  };
  bot.registry = data;
  bot.world = {getBlock: bot.blockAt, raycast: WorldSync.prototype.raycast};
  bot.findBlocks = () => trunk;
  bot.dig = async block => {
    assert.ok(blockInReach(bot, block));
    assert.equal(bot.entity.onGround, true);
    cut.push(block.position);
  };
  let drops = 0;
  ctx.countItem = name => name === 'oak_log' ? drops : 0;
  ctx.equipToolFor = async () => {};
  ctx.collectDrops = async () => { drops = cut.length; };
  ctx.travelToBlock = async () => assert.fail('已有干地站位，不需通用长途寻路');
  const result = await skills.mine_collect.handler({block: 'wood_log', count: 1, range: 64}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(cut, [trunk[0]]);
  assert.equal(drops, 1);
});

function stoneReserveWorld(initial, stoneTargets) {
  const registry = minecraftData('1.21.1');
  const required = [new Vec3(1, 61, 0), new Vec3(0, 61, 1), new Vec3(-1, 61, 0)];
  const stock = new Vec3(2, 61, 2), cap = new Vec3(2, 60, 0), wallAboveWater = new Vec3(2, 61, -2);
  const candidates = stoneTargets ?? (initial ? [stock, wallAboveWater, cap] : [...required, stock, wallAboveWater, cap]);
  const removed = [];
  const {ctx, bot, controls} = stairWorld(p => {
    if (removed.some(q => q.equals(p))) return 'air';
    if (candidates.some(q => q.equals(p))) return 'stone';
    if (p.x === 2 && ((p.z === 0 && p.y <= 59) || (p.z === -2 && p.y <= 60))) return 'water';
    return p.y <= 60 ? 'stone' : 'air';
  });
  let cobblestone = initial;
  bot.registry = registry;
  bot.heldItem = {type: registry.itemsByName.wooden_pickaxe.id};
  bot.entity.isInWater = false;
  bot.findBlocks = () => candidates;
  bot.dig = async block => { removed.push(block.position); };
  ctx.equipToolFor = async () => {};
  ctx.countItem = name => name === 'cobblestone' ? cobblestone : 0;
  ctx.travelToBlock = () => assert.fail('储备采石不应发起通用长距离寻路');
  ctx.pickupItems = () => assert.fail('未确认干地时不可回落到无约束拾取');
  return {ctx, bot, controls, required, stock, cap, wallAboveWater, removed, addDrop: () => { cobblestone++; }};
}

test('先按现有流程实收最低圆石，余量只挖采同层的干石和走连通干地拾取', async () => {
  const {ctx, bot, required, stock, cap, wallAboveWater, removed, addDrop} = stoneReserveWorld(0);
  const pickupOptions = [];
  ctx.collectDrops = async (range, name, options) => {
    assert.equal(name, 'cobblestone');
    pickupOptions.push(options);
    if (options) {
      const dry = {position: stock.offset(0.5, 0, 0.5)};
      assert.equal(range, 6);
      assert.ok(options.accept(dry));
      assert.equal(Boolean(options.accept({position: cap.offset(0.5, -1, 0.5)})), false);
      assert.equal(await options.walkToDrop(dry, () => false), 'reached');
      assert.ok(bot.entity.position.floored().equals(stock));
      assert.equal(bot.entity.isInWater, false);
    }
    addDrop();
  };
  const result = await skills.mine_collect.handler({block: 'stone', count: 32, range: 48, minimum_count: 3}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.minimum_met, true);
  assert.equal(result.data.reserve_met, false);
  assert.equal(result.data.inventory_count, 4);
  assert.deepEqual(pickupOptions.slice(0, 3), [undefined, undefined, undefined]);
  assert.equal(pickupOptions.length, 4);
  assert.ok(required.every(p => removed.some(q => q.equals(p))));
  assert.ok(removed[3].equals(stock));
  for (const p of [cap, wallAboveWater]) assert.equal(bot.blockAt(p).name, 'stone');
});

test('脚边剩余石料只盖着水穴时，保留顶板，不消耗可选拾取时间', async () => {
  const {ctx, bot, cap, wallAboveWater, removed} = stoneReserveWorld(3);
  bot.findBlocks = () => [cap, wallAboveWater];
  ctx.collectDrops = () => assert.fail('不应先挖水穴顶板');
  const result = await skills.mine_collect.handler({block: 'stone', count: 32, range: 48, minimum_count: 3}, ctx);
  assert.deepEqual(removed, []);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.inventory_count, 3);
});

test('可选圆石在拾取途中掉到低处时停止追赶，并保留已有最低入包数', async () => {
  const {ctx, bot, controls, stock, cap} = stoneReserveWorld(3);
  const item = {position: stock.offset(0.5, 0, 0.5)};
  const tick = ctx.sleep;
  ctx.sleep = async () => {
    await tick();
    item.position = cap.offset(0.5, -1, 0.5);
  };
  ctx.collectDrops = async (_range, name, options) => {
    assert.equal(name, 'cobblestone');
    assert.ok(options.accept(item));
    assert.equal(await options.walkToDrop(item, () => false), 'unreachable');
    assert.equal(Boolean(options.accept(item)), false);
  };
  const result = await skills.mine_collect.handler({block: 'stone', count: 32, range: 48, minimum_count: 3}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.inventory_count, 3);
  assert.equal(controls.forward, false);
  assert.equal(controls.jump, false);
  assert.ok(bot.entity.position.floored().equals(new Vec3(0, 61, 0)));
  assert.equal(bot.entity.isInWater, false);
});

test('圆石最低数量达标后连续三次落空才停止，期间实际入包清零', async () => {
  const targets = [];
  for (const z of [-1, 0, 1, 2]) {
    for (const x of [-3, -2, -1, 0, 1]) {
      if (x !== 0 || z !== 0) targets.push(new Vec3(x, 61, z));
    }
  }
  const {ctx, bot, removed, addDrop} = stoneReserveWorld(0, targets);
  const breakStone = bot.dig;
  bot.dig = async block => {
    await breakStone(block);
    if (removed.length === 9) addDrop();
  };
  const reserveAttempts = [];
  ctx.collectDrops = async (_range, name, options) => {
    assert.equal(name, 'cobblestone');
    reserveAttempts.push(Boolean(options));
    if (removed.length >= 4 && removed.length <= 6) addDrop();
  };

  const result = await skills.mine_collect.handler({block: 'stone', count: 32, range: 48, minimum_count: 3}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.inventory_count, 4);
  assert.equal(result.data.reserve_met, false);
  assert.deepEqual(reserveAttempts, [...Array(6).fill(false), ...Array(6).fill(true)]);
  assert.equal(removed.length, 12);
});

function oreWorld(remaining, positions, terrain, {ore = 'coal_ore', item = 'coal', pickaxe = 'stone_pickaxe', owned = 0} = {}) {
  const registry = minecraftData('1.21.1');
  const opened = [];
  const {ctx, bot} = stairWorld(p => {
    if (opened.some(block => block.position.equals(p))) return 'air';
    if (positions.some(q => q.equals(p))) return ore;
    return terrain(p);
  });
  const specification = registry.itemsByName[pickaxe];
  const pick = {name: pickaxe, slot: 36, type: specification.id, maxDurability: specification.maxDurability,
    durabilityUsed: specification.maxDurability - remaining};
  bot.registry = registry;
  bot.inventory = {slots: [], items: () => pick.durabilityUsed < pick.maxDurability ? [pick] : []};
  bot.world = {getBlock: bot.blockAt, raycast: WorldSync.prototype.raycast};
  bot.pathfinder = {movements: {canDig: true}};
  bot.findBlocks = ({useExtraInfo}) => positions.filter(p => !useExtraInfo || useExtraInfo(bot.blockAt(p)));
  bot.equip = async item => { bot.heldItem = item; };
  bot.dig = async block => {
    assert.ok(bot.inventory.items().includes(bot.heldItem));
    opened.push(block);
    bot.heldItem.durabilityUsed++;
  };
  let inventory = owned;
  ctx.countItem = name => name === item ? inventory : 0;
  ctx.collectDrops = async (_radius, name, options) => {
    assert.equal(bot.pathfinder.movements.canDig, false);
    if (name === 'diamond') assert.equal(typeof options?.walkToDrop, 'function');
    if (name === item) inventory++;
  };
  ctx.walkOnce = () => assert.fail('已检查的矿区干地应使用实体脚步');
  ctx.travelToBlock = () => assert.fail('已检查的矿区干地不应用会挖路的全局寻路');
  return {ctx, bot, pick, opened};
}

function coalTunnel(remaining) {
  const cluster = [new Vec3(2, 61, 0), new Vec3(3, 61, 0)], alternate = new Vec3(9, 61, 0);
  const rocks = [new Vec3(1, 61, 0), new Vec3(1, 62, 0)];
  const world = oreWorld(remaining, [...cluster, alternate], p => {
    if (rocks.some(q => q.equals(p))) return 'granite';
    return p.y <= 60 || p.y >= 64 || p.z !== 0 || p.x < 0 || (p.x >= 4 && p.x < 8) ? 'stone' : 'air';
  });
  return {...world, cluster, alternate};
}

test('近处煤矿短通道只用足够耐久的镐，并实收入包后才成功', async () => {
  const {ctx, bot, pick, opened} = coalTunnel(3);
  const result = await skills.mine_collect.handler({block: 'coal_ore', count: 16, minimum_count: 1, range: 48}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.inventory_count, 1);
  assert.equal(opened.at(-1).name, 'coal_ore');
  assert.ok(opened.slice(0, -1).every(block => block.name === 'granite'));
  assert.ok(pick.durabilityUsed <= pick.maxDurability);
  assert.equal(bot.pathfinder.movements.canDig, true);
});

test('同一煤簇路线失败后换片干地，保留最后一点镐耐久直接采新矿面', async () => {
  const {ctx, bot, opened, cluster, alternate} = coalTunnel(1);
  const failed = [];
  ctx.log = (reason, data) => {
    if (reason.includes('路线未验实')) failed.push(data);
  };
  let relocations = 0;
  ctx.exploreResource = async () => {
    relocations++;
    bot.entity.position = new Vec3(8.5, 61, 0.5);
    return 'reached';
  };
  const result = await skills.mine_collect.handler({block: 'coal_ore', count: 16, minimum_count: 1, range: 48}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.inventory_count, 1);
  assert.equal(relocations, 1);
  assert.deepEqual(opened.map(block => block.position), [alternate]);
  assert.equal(failed.filter(entry => entry.target.x === cluster[0].x || entry.target.x === cluster[1].x).length, 1);
});

test('没有能产出煤炭的镐时回报真实工具缺口，不启动路线', async () => {
  const {ctx, bot, opened} = coalTunnel(0);
  bot.findBlocks = () => assert.fail('缺镐时不启动搜索');
  await assert.rejects(skills.mine_collect.handler({block: 'coal_ore', count: 16, minimum_count: 1, range: 48}, ctx),
    error => error.data?.reason === 'coal_pickaxe_missing' && error.data.collected === 0);
  assert.equal(opened.length, 0);
});

test('准星够得到脚下煤块时保留承重，沿干地移开后再采', async () => {
  const target = new Vec3(0, 60, 0);
  const {ctx, bot, opened} = oreWorld(2, [target], p => p.y <= 60 ? 'stone' : 'air');
  const start = bot.entity.position.clone();
  assert.ok(blockInReach(bot, bot.blockAt(target)));
  await assert.rejects(skills.mine_collect.handler({block: 'coal_ore', count: 1, within_reach: true}, ctx));
  assert.ok(bot.entity.position.equals(start));
  assert.equal(opened.length, 0);

  const result = await skills.mine_collect.handler({block: 'coal_ore', count: 1, range: 8}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(opened.length, 1);
  assert.ok(bot.entity.position.floored().distanceTo(start.floored()) >= 1);
});

test('等换镐时被移到煤块上，开挖前重新核对承重', async () => {
  const target = new Vec3(0, 60, 0);
  const {ctx, bot, opened} = oreWorld(2, [target], p => p.y <= 60 ? 'stone' : 'air');
  bot.entity.position = new Vec3(1.5, 61, 0.5);
  const equip = bot.equip;
  bot.equip = async item => {
    bot.entity.position = new Vec3(0.5, 61, 0.5);
    await equip(item);
  };
  await assert.rejects(skills.mine_collect.handler({block: 'coal_ore', count: 1, within_reach: true}, ctx), /落脚点/);
  assert.equal(opened.length, 0);
  assert.equal(ctx.countItem('coal'), 0);
});

function diamondPocket(remaining, {gravel = false, pickaxe = 'iron_pickaxe', owned = 1, loadNear = true} = {}) {
  const near = new Vec3(2, 61, 0);
  const far = [new Vec3(24, 54, 0), new Vec3(24, 54, 1)];
  const cliffCover = new Vec3(1, 63, 0);
  const matches = loadNear ? [near, ...far] : [];
  const world = oreWorld(remaining, matches, p => {
    if (p.equals(cliffCover) && gravel) return 'gravel';
    if (p.x === 1 && p.z === 0 && (p.y === 61 || p.y === 62)) return 'granite';
    return p.y <= 60 || p.y >= 64 || p.z !== 0 || p.x < 0 || p.x >= 4 ? 'stone' : 'air';
  }, {ore: 'deepslate_diamond_ore', item: 'diamond', pickaxe, owned});
  world.ctx.exploreResource = () => assert.fail('局部钻矿耗尽后应交还阶段规划');
  return {...world, near, far};
}

const dryDiamondArgs = {block: 'diamond_ore', count: 6, minimum_count: 3, range: 64, dry_ore_approach: true};

test('局部钻矿用短干通道采到一颗，隔绝钻矿簇不重复全局寻路', async () => {
  const {ctx, opened, near, far} = diamondPocket(6);
  await assert.rejects(skills.mine_collect.handler(dryDiamondArgs, ctx), error => {
    assert.equal(error.data.collected, 1);
    const search = error.data.resource_search;
    assert.equal(search.local_routes_exhausted, true);
    assert.equal(search.resource, 'diamond_ore');
    assert.equal(search.inventory_count, 2);
    assert.equal(search.failed_positions.length, 1);
    assert.equal(search.failed_positions[0].x, far[0].x);
    return true;
  });
  assert.ok(opened.at(-1).position.equals(near));
  assert.ok(opened.slice(0, -1).length <= 4 && opened.slice(0, -1).every(block => block.name === 'granite'));
});

test('局部采钻换过三处干地后不会再走回已试过的同一矿面脚格', async () => {
  // 主种 20261022 的三处矿和落脚格。测试用碰撞通道连接它们，不复刻整块地图。
  const targets = [new Vec3(87, 6, 67), new Vec3(70, 0, 69), new Vec3(65, 3, 59)];
  const stands = new Map();
  for (let x = 69; x <= 82; x++) {
    stands.set(`${x},64`, x < 73 ? 3 : x < 77 ? 4 : x < 80 ? 5 : 6);
  }
  for (let z = 65; z <= 67; z++) stands.set(`70,${z}`, 3);
  const {ctx, bot, opened} = oreWorld(80, targets, p => {
    const stand = stands.get(`${p.x},${p.z}`);
    return stand <= p.y && p.y <= stand + 3 ? 'air' : 'obsidian';
  }, {ore: 'deepslate_diamond_ore', item: 'diamond', pickaxe: 'iron_pickaxe'});
  bot.entity.position = new Vec3(72.5, 3, 64.5);
  ctx.exploreResource = () => assert.fail('已知干地耗尽后应交还阶段规划');

  const approaches = new Map();
  ctx.log = (message, target, _label, stand) => {
    if (!message.startsWith('沿已检查的干地靠近')) return;
    const cell = stand.match(/-?\d+(?:\.\d+)?/g).map(value => Math.floor(Number(value))).join(',');
    const tried = approaches.get(target) ?? new Set();
    assert.ok(!tried.has(cell), `重复前往 ${target} 的 ${cell}`);
    tried.add(cell);
    approaches.set(target, tried);
  };
  await assert.rejects(skills.mine_collect.handler(dryDiamondArgs, ctx), error => {
    assert.equal(error.data?.resource_search?.local_routes_exhausted, true, error.message);
    assert.equal(error.data.resource_search.inventory_count, 0);
    return true;
  });
  assert.ok(approaches.get('(87, 6, 67)').has('82,6,64'));
  assert.ok(approaches.get('(70, 0, 69)').has('70,3,67'));
  assert.ok(approaches.get('(65, 3, 59)').has('69,3,64'));
  assert.ok([...approaches.values()].some(tried => tried.size > 1));
  assert.deepEqual(opened, []);
});

test('短钻矿路线的原落脚格仍可用于后来实际露出的矿面', async () => {
  let covered = true;
  const ore = new Vec3(2, 61, 0);
  const {ctx, bot} = oreWorld(80, [ore], p =>
    p.z === 0 && (p.x === 0 || p.x === 1 && !covered) && p.y >= 61 && p.y <= 62 ? 'air' : 'obsidian',
  {ore: 'deepslate_diamond_ore', item: 'diamond', pickaxe: 'iron_pickaxe'});
  const routes = ironApproaches(ctx, 8);
  const failedStands = new Set([bot.entity.position.floored().toString()]);
  assert.equal(await routes.pathTo(ore, {keepSupport: true, failedStands}), null);
  covered = false;
  routes.terrainChanged();
  assert.deepEqual(await routes.pathTo(ore, {keepSupport: true, failedStands}), []);
  assert.deepEqual((await routes.visiblePath([ore])).path, []);
});

test('短钻矿缺普通镐时不会在两处已试过的原生站位之间反复来回', async () => {
  // 主种 _03 的两处矿、脚格和挡岩，使用碰撞替身复现同一种工具缺口。
  const ores = [new Vec3(-26, -6, 22), new Vec3(-27, -16, 8)];
  const a = new Vec3(-18, -2, 16), b = new Vec3(-17, -8, 8);
  const covers = [new Vec3(-19, -2, 16), new Vec3(-18, -7, 8)];
  const {ctx, bot, pick, opened} = oreWorld(3, ores, p => {
    if (covers.some(cover => p.equals(cover))) return 'deepslate';
    if (p.equals(covers[0].offset(0, 1, 0)) || p.equals(covers[1].offset(0, -1, 0))) return 'air';
    const floor = p.x === a.x && p.z === a.z ? a.y :
      p.x === b.x && p.z >= b.z && p.z <= a.z ? b.y + Math.min(6, p.z - b.z) : Infinity;
    return p.y >= floor && p.y <= floor + 2 ? 'air' : 'obsidian';
  }, {ore: 'deepslate_diamond_ore', item: 'diamond', pickaxe: 'iron_pickaxe'});
  bot.entity.position = a.offset(0.5, 0, 0.5);
  const attempted = new Set();
  ctx.log = (message, ore, _label, stand) => {
    if (!message.startsWith('沿已检查的干地靠近')) return;
    const key = ore + stand.match(/-?\d+(?:\.\d+)?/g).map(n => Math.floor(Number(n))).join(',');
    assert.ok(!attempted.has(key), `工具未变化，重复前往 ${ore} 的 ${stand}`);
    attempted.add(key);
  };
  await assert.rejects(skills.mine_collect.handler(dryDiamondArgs, ctx), error => {
    assert.equal(error.data?.reason, 'diamond_pickaxe_needs_durability', error.message);
    assert.equal(error.data?.inventory_count, 0);
    assert.equal(error.data?.resource_search?.local_routes_exhausted, undefined);
    return true;
  });
  assert.ok(attempted.has('(-26, -6, 22)-18,-2,16'));
  assert.ok(attempted.has('(-27, -16, 8)-17,-8,8'));
  assert.equal(pick.maxDurability - pick.durabilityUsed, 3);
  assert.deepEqual(opened, []);
});

test('同次采钻拿到普通镐后允许重新尝试原来缺工具的脚格', async () => {
  const {ctx, bot, opened, near} = diamondPocket(1, {owned: 0});
  const stone = {name: 'stone_pickaxe', slot: 37, type: bot.registry.itemsByName.stone_pickaxe.id,
    maxDurability: 131, durabilityUsed: 0};
  const items = bot.inventory.items;
  let toolAvailable = false;
  bot.inventory.items = () => toolAvailable ? [...items(), stone] : items();
  ctx.log = message => {
    if (message.includes('路线未验实')) toolAvailable = true;
  };
  const result = await skills.mine_collect.handler({...dryDiamondArgs, count: 1, minimum_count: 1}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('diamond'), 1);
  assert.ok(toolAvailable && stone.durabilityUsed > 0);
  assert.ok(opened.at(-1).position.equals(near));
});

test('局部钻矿保留砂砾下的挡岩，无已加载矿也回报局部耗尽', async () => {
  for (const settings of [{gravel: true}, {loadNear: false}]) {
    const {ctx, opened} = diamondPocket(6, settings);
    await assert.rejects(skills.mine_collect.handler(dryDiamondArgs, ctx), error => {
      assert.equal(error.data.resource_search.local_routes_exhausted, true);
      assert.equal(error.data.resource_search.inventory_count, 1);
      return true;
    });
    assert.deepEqual(opened, []);
  }
});

test('钻矿工具或干地移动能力缺失时回报原因，并保留已有库存', async () => {
  const stone = diamondPocket(6, {pickaxe: 'stone_pickaxe'});
  const fragile = diamondPocket(1);
  const missingControls = diamondPocket(6);
  delete missingControls.bot.look;
  for (const [fixture, reason] of [[stone, 'diamond_pickaxe_missing'], [fragile, 'diamond_pickaxe_needs_durability'],
    [missingControls, 'ore_route_unavailable']]) {
    await assert.rejects(skills.mine_collect.handler(dryDiamondArgs, fixture.ctx), error => {
      assert.equal(error.data.reason, reason);
      assert.equal(error.data.inventory_count, 1);
      assert.equal(error.data.resource_search?.local_routes_exhausted, undefined);
      return true;
    });
    assert.deepEqual(fixture.opened, []);
  }
});

test('主世界短钻矿通道优先用仍可用的石镐或木镐清岩，保留铁镐采矿', async () => {
  for (const name of ['stone_pickaxe', 'wooden_pickaxe']) {
    const {ctx, bot, pick, opened} = diamondPocket(2);
    const specification = bot.registry.itemsByName[name];
    const backup = {name, slot: 37, type: specification.id, maxDurability: specification.maxDurability, durabilityUsed: 0};
    const items = bot.inventory.items;
    bot.inventory.items = () => [...items(), backup];
    const dig = bot.dig, uses = [];
    bot.dig = async block => {
      uses.push([block.name, bot.heldItem.name]);
      await dig(block);
    };
    await assert.rejects(skills.mine_collect.handler(dryDiamondArgs, ctx), error => {
      assert.equal(error.data.resource_search.inventory_count, 2);
      return true;
    });
    assert.ok(opened.length > 1);
    assert.ok(uses.slice(0, -1).every(([block, tool]) => block === 'granite' && tool === name));
    assert.deepEqual(uses.at(-1), ['deepslate_diamond_ore', 'iron_pickaxe']);
    assert.equal(pick.maxDurability - pick.durabilityUsed, 1);
  }
});

for (const floorSafe of [true, false]) test(floorSafe
  ? '钻石落在一格高的矿龛时，站上连通干燥的近处落脚点拾取'
  : '拾取落脚点的支撑变成水时保留原岩面并停止', async () => {
  // 封存原生矿口中的挡岩、待清脚位、矿和实物掉落位置。
  const cover = new Vec3(-17, -11, 10), step = new Vec3(-17, -12, 10), ore = new Vec3(-17, -11, 11);
  const drop = {position: new Vec3(-16.875, -11, 11.875), isValid: true};
  let dropped = false;
  const {ctx, bot, opened, pick} = oreWorld(2, [ore], p => {
    if (dropped && !floorSafe && p.equals(step.offset(0, -1, 0))) return 'water';
    if (p.z === 9 && (p.x === -17 || p.x === -16) &&
        (p.y === -12 || p.y === -11 || p.x === -16 && p.y === -10)) return 'air';
    return 'deepslate';
  }, {ore: 'deepslate_diamond_ore', item: 'diamond', pickaxe: 'iron_pickaxe'});
  bot.entity.position = new Vec3(-16.5, -12, 9.5);
  const wood = bot.registry.itemsByName.wooden_pickaxe;
  const backup = {name: wood.name, slot: 37, type: wood.id, maxDurability: wood.maxDurability, durabilityUsed: 0};
  const items = bot.inventory.items;
  bot.inventory.items = () => [...items(), backup];

  let diamonds = 0;
  const physicsTick = ctx.sleep;
  ctx.countItem = name => name === 'diamond' ? diamonds : 0;
  ctx.sleep = async () => {
    await physicsTick();
    const feet = bot.entity.position;
    // Paper Java 1.21.1 将玩家碰撞箱横向扩大一格拾取。物品和玩家两者半宽合计 0.425 格。
    if (dropped && Math.abs(feet.x - drop.position.x) < 1.425 && Math.abs(feet.z - drop.position.z) < 1.425) {
      diamonds = 1;
      drop.isValid = false;
    }
  };
  ctx.collectDrops = async (_range, item, options) => {
    assert.equal(item, 'diamond');
    assert.equal(dryMiningFooting(bot, drop.position.floored()), false);
    dropped = true;
    if (options.accept(drop)) await options.walkToDrop(drop, () => diamonds > 0);
  };

  const mining = skills.mine_collect.handler({block: 'diamond_ore', count: 1, range: 8, dry_ore_approach: true}, ctx);
  if (!floorSafe) {
    await assert.rejects(mining, error => error.data?.reason === 'resource_uncollected');
    assert.deepEqual(opened.map(block => block.position), [cover, ore]);
    assert.equal(diamonds, 0);
    return;
  }
  const result = await mining;
  assert.equal(result.status, 'succeeded');
  assert.equal(diamonds, 1);
  assert.deepEqual(opened.map(block => block.position), [cover, ore, step]);
  assert.ok(bot.entity.position.floored().equals(step));
  assert.equal(pick.durabilityUsed, pick.maxDurability - 1);
  assert.equal(backup.durabilityUsed, 2);
});

test('服务器还没同步用掉的耐久时，开钻矿通道仍保留待收钻石的镐耐久', async () => {
  const ore = new Vec3(3, 61, 0);
  const {ctx, bot, pick, opened} = oreWorld(3, [ore], p => {
    if (p.z === 0 && p.x >= 1 && p.x <= 2 && (p.y === 61 || p.y === 62)) return 'granite';
    return p.y <= 60 || p.y >= 64 || p.z !== 0 || p.x < 0 ? 'stone' : 'air';
  }, {ore: 'deepslate_diamond_ore', item: 'diamond', pickaxe: 'iron_pickaxe', owned: 1});
  // 模拟本地先确认挖掘结束，服务器尚未送回扣耐久的槽位更新。
  bot.dig = async block => { opened.push(block); };
  await assert.rejects(skills.mine_collect.handler(dryDiamondArgs, ctx), error => {
    assert.equal(error.data.reason, 'diamond_pickaxe_needs_durability');
    assert.equal(error.data.inventory_count, 1);
    assert.equal(error.data.resource_search?.local_routes_exhausted, undefined);
    return true;
  });
  assert.deepEqual(opened.map(block => block.name), ['granite']);
  assert.equal(pick.maxDurability - pick.durabilityUsed, 3);
});

test('只有一点铁镐耐久时仍可直接采已看见的钻矿，以实际入包为准', async () => {
  const position = new Vec3(2, 61, 0);
  const {ctx, opened} = oreWorld(1, [position], p => p.y <= 60 ? 'stone' : 'air',
    {ore: 'deepslate_diamond_ore', item: 'diamond', pickaxe: 'iron_pickaxe', owned: 2});
  const result = await skills.mine_collect.handler(dryDiamondArgs, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.inventory_count, 3);
  assert.deepEqual(opened.map(block => block.position), [position]);
});

test('最后一下已用于可见钻矿时，即使槽位未同步也停止开挖第二块', async () => {
  const ores = [new Vec3(2, 61, 0), new Vec3(0, 61, 2)];
  const {ctx, bot, pick, opened} = oreWorld(1, ores, p => p.y <= 60 ? 'stone' : 'air',
    {ore: 'deepslate_diamond_ore', item: 'diamond', pickaxe: 'iron_pickaxe', owned: 1});
  bot.dig = async block => { opened.push(block); };
  await assert.rejects(skills.mine_collect.handler(dryDiamondArgs, ctx), error => {
    assert.equal(error.data.reason, 'diamond_pickaxe_missing');
    assert.equal(error.data.inventory_count, 2);
    assert.equal(error.data.resource_search?.local_routes_exhausted, undefined);
    return true;
  });
  assert.equal(opened.length, 1);
  assert.equal(pick.maxDurability - pick.durabilityUsed, 1);
});

test('已用尽的铁镐槽仍显示旧值时，用另一把实持铁镐开挖下一块可见钻矿', async () => {
  const ores = [new Vec3(2, 61, 0), new Vec3(0, 61, 2)];
  const {ctx, bot, pick, opened} = oreWorld(1, ores, p => p.y <= 60 ? 'stone' : 'air',
    {ore: 'deepslate_diamond_ore', item: 'diamond', pickaxe: 'iron_pickaxe', owned: 1});
  const backup = {...pick, slot: 37};
  bot.inventory.items = () => [pick, backup];
  const held = [];
  bot.dig = async block => {
    opened.push(block);
    held.push(bot.heldItem);
  };
  const result = await skills.mine_collect.handler(dryDiamondArgs, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.inventory_count, 3);
  assert.equal(opened.length, 2);
  assert.equal(held[0], pick);
  assert.equal(held[1], backup);
});

test('局部钻矿达到最低库存后按实际入包成功，取消有独立回执', async () => {
  const success = diamondPocket(6, {owned: 2});
  const result = await skills.mine_collect.handler(dryDiamondArgs, success.ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.inventory_count, 3);
  const cancelled = diamondPocket(6, {loadNear: false});
  cancelled.bot.findBlocks = () => {
    cancelled.ctx.interrupted = true;
    return [];
  };
  await assert.rejects(skills.mine_collect.handler(dryDiamondArgs, cancelled.ctx), error => {
    assert.match(error.message, /取消/);
    assert.equal(error.data?.resource_search?.local_routes_exhausted, undefined);
    return true;
  });
});

test('钻矿开挖未得到服务端确认，不能用扫完候选证明路线耗尽', async () => {
  const {ctx, bot, opened} = diamondPocket(6);
  bot.dig = async () => { throw new Error('没有收到开挖确认'); };
  await assert.rejects(skills.mine_collect.handler(dryDiamondArgs, ctx), error => {
    assert.equal(error.data.resource_search?.local_routes_exhausted, undefined);
    assert.equal(error.data.resource_search?.inventory_count, 1);
    return true;
  });
  assert.deepEqual(opened, []);
});

function shallowRockPocket(openSurface = true) {
  const dug = [];
  const removed = new Set();
  let surfaceOpen = openSurface;
  const top = (x, z) => {
    if (x === 0 && z === 0) return 60;
    if (x === 1 && z === 0) return 59;
    if (x === 0 && z === 1) return 62;
    if (surfaceOpen && z >= 2) return 62;
    if ((x === -1 && z === 0) || (x === 0 && z === -1)) return 63;
    return 66;
  };
  const {ctx, bot} = stairWorld(p => {
    const height = top(p.x, p.z);
    if (removed.has(p.toString()) || p.y > height) return 'air';
    return p.y === height ? 'grass_block' : p.y >= height - 2 ? 'dirt' : 'stone';
  });
  bot.entity.yaw = Math.PI / 2;
  const original = bot.blockAt;
  bot.blockAt = point => {
    const p = point.floored(), block = original(p);
    let sky = block.boundingBox === 'empty';
    for (let y = p.y + 1; sky && y <= top(p.x, p.z); y++) sky = removed.has(p.offset(0, y - p.y, 0).toString());
    block.skyLight = sky ? 15 : 0;
    return block;
  };
  bot.canDigBlock = () => true;
  bot.heldItem = {type: minecraftData('1.21.1').itemsByName.stone_pickaxe.id};
  bot.dig = async block => {
    const {position} = block;
    removed.add(position.toString());
    dug.push([position.x, position.y, position.z]);
  };
  ctx.equipToolFor = async () => {};
  return {ctx, bot, dug, closeSurface: () => { surfaceOpen = false; }};
}

test('上方都是干地也先验连通，选少挖一块能退出低坑的方向', async () => {
  const defaultRoute = shallowRockPocket();
  const actual = await skills.strip_mine.handler({rise: 1}, defaultRoute.ctx);
  assert.equal(actual.status, 'succeeded');
  assert.ok(defaultRoute.bot.entity.position.floored().equals(new Vec3(-1, 62, 0)));
  assert.deepEqual(defaultRoute.dug, [[-1, 63, 0], [-1, 62, 0]]);
  const deadEnd = await reachableDryGround(defaultRoute.ctx, 180, 12, false, true);
  assert.ok(deadEnd.points.every(p => Math.abs(p.z) < 2));

  const preferred = shallowRockPocket();
  const escaped = await skills.strip_mine.handler({rise: 1, prefer_connected_surface: true}, preferred.ctx);
  assert.equal(escaped.status, 'succeeded');
  assert.deepEqual(escaped.data.surface_ascent.position, {x: 0, y: 62, z: 1});
  assert.ok(escaped.data.surface_ascent.connected_extent >= 8);
  assert.equal(preferred.bot.entity.onGround, true);
  assert.deepEqual(preferred.dug, [[0, 62, 1]]);
});

test('找不到通往连通地表的方向时保留原落点并不盲挖', async () => {
  const {ctx, bot, dug} = shallowRockPocket(false);
  await assert.rejects(skills.strip_mine.handler({rise: 1, prefer_connected_surface: true}, ctx),
    error => error.data?.reason === 'no_connected_surface_ascent');
  assert.ok(bot.entity.position.floored().equals(new Vec3(0, 61, 0)));
  assert.deepEqual(dug, []);
});

test('开口后干地被堵住，已站上台阶也只回报部分完成', async () => {
  const {ctx, bot, dug, closeSurface} = shallowRockPocket();
  const dig = bot.dig;
  bot.dig = async block => {
    await dig(block);
    closeSurface();
  };
  const result = await skills.strip_mine.handler({rise: 1, prefer_connected_surface: true}, ctx);
  assert.equal(result.status, 'partial');
  assert.equal(result.data.reason, 'ascent_surface_not_connected');
  assert.deepEqual(result.data.surface_ascent.position, {x: 0, y: 62, z: 1});
  assert.ok(result.data.surface_ascent.connected_extent < 8);
  assert.equal(bot.entity.onGround, true);
  assert.deepEqual(dug, [[0, 62, 1]]);
});

for (const obstacle of [false, true]) {
  test(obstacle ? '下界直段遇到新挡块时立即松开前进' : '下界满格干地连续走八格，中途不松开前进键', async () => {
    let blocked = false;
    const {ctx, bot, controls} = stairWorld(p =>
      p.y <= 60 || (blocked && p.x === 5 && p.z === 0 && [61, 62].includes(p.y)) ? 'nether_bricks' : 'air');
    bot.game.dimension = 'the_nether';
    const parents = new Map();
    let target = bot.entity.position.floored();
    for (let i = 0; i < 8; i++) {
      const previous = target;
      target = previous.offset(1, 0, 0);
      parents.set(target.toString(), previous);
    }
    const moves = [], looks = [];
    const simulate = ctx.sleep;
    ctx.sleep = async () => {
      moves.push(controls.forward);
      await simulate();
      if (obstacle && bot.entity.position.x > 2.5) blocked = true;
    };
    const look = bot.look;
    bot.look = async (yaw, pitch) => {
      looks.push(Math.abs(yaw - bot.entity.yaw));
      await look.call(bot, yaw, pitch);
    };
    const outcome = await followNetherPath(ctx, parents, target);
    assert.ok(looks.length && looks.every(turn => turn <= Math.PI / 24 + 1e-8));
    assert.equal(controls.forward, false);
    if (obstacle) {
      assert.equal(outcome, 'unreachable');
      assert.ok(bot.entity.position.x < 5);
    } else {
      assert.equal(outcome, 'reached', `${bot.entity.position} after ${moves.length} ticks; onGround=${bot.entity.onGround}`);
      assert.ok(bot.entity.position.floored().equals(target));
      const first = moves.indexOf(true);
      assert.ok(first >= 0);
      assert.ok(moves.slice(first, moves.lastIndexOf(true) + 1).every(Boolean));
    }
  });
}

test('有记录的旧圆石柱旁逐格开可回走的台阶，按 Java 碰撞下到原矿道', async () => {
  const mined = new Set(), exit = {x:0,z:0,low:57,high:65};
  const {ctx,bot} = stairWorld(p => {
    if (mined.has(p.toString()) || p.y >= 65 || p.x === 0 && p.z >= 1 && p.z <= 3 && [57,58].includes(p.y)) return 'air';
    return p.x === 0 && p.z === 0 && p.y >= 57 ? 'cobblestone' : 'stone';
  });
  bot.entity.position = new Vec3(.5,65,.5);
  const target = new Vec3(0,57,2), foot = () => bot.entity.position.floored();
  const plan = planOldPillarStairs(bot,foot(),exit);
  assert.ok(plan && plan.steps.length >= 7);
  bot.pathfinder = {movements:{scafoldingBlocks:[1],maxDropDown:4}};
  ctx.nearbyHostiles = () => [];
  ctx.equipToolFor = async () => {};
  bot.canDigBlock = block => bot.entity.position.offset(0,1.62,0).distanceTo(block.position.offset(.5,.5,.5)) <= 4.5;
  bot.world={getBlock:p=>bot.blockAt(p),raycast:WorldSync.prototype.raycast};
  bot.dig = async block => { assert.ok(!foot().offset(0,-1,0).equals(block.position)); mined.add(block.position.toString()); };
  ctx.walkOnce = async (x,y,z,radius) => {
    assert.equal(bot.pathfinder.movements.maxDropDown,2);
    assert.deepEqual(bot.pathfinder.movements.scafoldingBlocks,[]);
    if (y === target.y && !mined.size) return 'unreachable';
    let stand = new Vec3(x,y,z);
    const {points,parents} = await reachableDryGround(ctx,140,14);
    if (radius) stand = points.find(p=>p.distanceTo(stand)<=radius) || stand;
    const path = [];
    for (let p=stand; parents.has(p.toString()); p=parents.get(p.toString())) path.push(p);
    if (!path.length && !stand.equals(foot())) return 'unreachable';
    for (const p of path.reverse()) if (await walkDryCell(ctx,p,'overworld') !== 'reached') return 'unreachable';
    return 'reached';
  };
  let result;
  try { result = await returnToObsidianFooting(ctx,target,[exit]); }
  catch(error) { assert.fail(`${error.message}，停点 ${foot()}，挖开 ${[...mined].join(' ')}`); }
  assert.match(result, /已沿干地/);
  assert.ok(mined.size >= 7);
  assert.equal(bot.pathfinder.movements.maxDropDown,4);
  assert.deepEqual(bot.pathfinder.movements.scafoldingBlocks,[1]);
  const {points} = await reachableDryGround(ctx,200,16);
  assert.ok(points.some(p=>p.y===65), '原出口仍然可以走回');
});

test('未观察到的旧柱、未知开口和临水的出口不建返程台阶', () => {
  const start = new Vec3(0,65,0), exit = {x:0,z:0,low:57,high:65};
  for (const hazard of ['stone','lava','unloaded']) {
    const {bot} = stairWorld(p => p.y>=65 ? 'air' : p.y === 63 ? hazard === 'unloaded' ? 'stone' : hazard :
      p.x===0 && p.z===0 && hazard!=='stone' ? 'cobblestone' : p.x===0 && p.z===1 && [57,58].includes(p.y) ? 'air' : 'stone');
    const blockAt=bot.blockAt;
    if(hazard==='unloaded')bot.blockAt=p=>p.y===63?null:blockAt(p);
    assert.equal(planOldPillarStairs(bot,start,exit),null);
  }
});

test('远铁沿已连通的弯道下一级台阶，核实铁矿面和背包，禁止通用 A*', async () => {
  const ore = new Vec3(20,60,4), removed = new Set();
  const {ctx,bot} = stairWorld(p => {
    if (removed.has(p.toString())) return 'air';
    if (p.equals(ore)) return 'iron_ore';
    const corridor = p.z === 0 && p.x >= 0 && p.x <= 10 || p.x === 10 && p.z >= 0 && p.z <= 4 ||
      p.z === 4 && p.x >= 10 && p.x < ore.x;
    const floor = p.x < 7 ? 60 : 59;
    return corridor && p.y > floor && p.y <= floor+3 ? 'cave_air' : 'bedrock';
  });
  const data = minecraftData('1.21.1');
  ctx.registry = data;
  bot.world = {getBlock:p=>bot.blockAt(p),raycast:WorldSync.prototype.raycast};
  bot.findBlocks = () => removed.size ? [] : [ore];
  bot.dig = async block => { assert.ok(block.position.equals(ore)); removed.add(ore.toString()); };
  bot.canDigBlock = () => true;
  bot.heldItem = {type:data.itemsByName.stone_pickaxe.id};
  ctx.equipToolFor = async () => {};
  let raw = 0;
  ctx.countItem = name => name === 'raw_iron' ? raw : 0;
  ctx.collectDrops = async () => { assert.ok(removed.has(ore.toString())); raw++; return {}; };
  ctx.walkOnce = ctx.travelToBlock = () => assert.fail('相邻台阶已经测过，不应该启动 A*');
  const result = await skills.mine_collect.handler({block:'iron_ore',count:1,range:32},ctx);
  assert.equal(result.status,'succeeded');
  assert.equal(raw,1);
  assert.equal(bot.entity.position.y,60);
  assert.ok(bot.entity.position.x>15);
});

test('骷髅距九格仍能射击，逐格横移至两格实墙后才算脱险', async () => {
  let wallHeight = 62;
  const {ctx, bot} = stairWorld(p => p.y <= 60 || p.x === 1 && p.z === -1 && p.y <= wallHeight ? 'stone' : 'air');
  const skeleton = {name: 'skeleton', id: 875, isValid: true, position: new Vec3(0.5, 61, -9.1)};
  bot.entities = {875: skeleton};
  bot.world = {raycast(from, direction, length) {
    for (let along=0; along < length; along += 0.05) {
      const block = bot.blockAt(from.plus(direction.scaled(along)));
      if (block.boundingBox === 'block') return block;
    }
    return null;
  }};
  assert.equal(exposedOverworldArcher(bot), skeleton);
  assert.equal(await takeArcherCover(ctx, skeleton), true);
  assert.equal(exposedOverworldArcher(bot), null);
  assert.equal(bot.entity.position.floored().x, 1);
  wallHeight = 61;
  assert.equal(exposedOverworldArcher(bot), skeleton);
});

for (const flanked of [false, true]) test(`持盾沿折返走廊实走，${flanked ? '遭夹击停止并保留来路' : '走进剑距并核实掉落'}`, async t => {
  t.mock.timers.enable({apis:['Date'],now:100000});
  const {ctx,bot}=stairWorld(p=>{
    const bridge=p.x>=0 && p.x<=9 && p.z>=0 && p.z<=10 && (p.x===0 || p.x>=7 || p.z>=9);
    return bridge && p.y<=60 ? 'nether_bricks' : 'air';
  });
  const blaze={id:11,name:'blaze',position:new Vec3(8.5,61,0.5),isValid:true};
  const sword={name:'iron_sword'};
  bot.inventory.slots[45]={name:'shield'};
  bot.inventory.items=()=>[sword];
  bot.game.dimension='the_nether';
  bot.entities={11:blaze};
  bot.heldItem=sword;
  bot.world={raycast:()=>null};
  bot.lookAt=async p=>{ const pos=bot.entity.position; await bot.look(Math.atan2(pos.x-p.x,pos.z-p.z),0); };
  bot.activateItem=()=>{bot.usingHeldItem=true;};
  bot.deactivateItem=()=>{bot.usingHeldItem=false;};
  bot.attack=e=>{
    assert.ok(!bot.usingHeldItem && e.position.distanceTo(bot.entity.position)<3.6);
    bot.emit('entityHurt', e, {...bot.entity});
    bot.emit('entityHurt', e, bot.entity);
    bot.emit('entityDead', e);
    e.isValid=false;
  };
  const tick=ctx.sleep;
  let rods=0, plans=0, furthest=0;
  ctx.sleep=async ms=>{
    t.mock.timers.tick(ms);
    await tick();
    assert.ok(bot.entity.position.y>=61);
    furthest=Math.max(furthest,bot.entity.position.z);
    if (flanked && furthest > 5 && !bot.entities[12]) {
      bot.entities[12] = {id: 12, name: 'blaze', position: bot.entity.position.offset(-7, 2, 4), isValid: true};
    }
  };
  ctx.findRangedWeapon=()=>null;
  ctx.countItem=()=>rods;
  ctx.collectDrops=async()=>{rods++;};
  ctx.retreatFrom=async()=>{ assert.ok(flanked); return false; };
  ctx.log=msg=>{if(msg.includes('通向烈焰人剑距')) plans++;};
  ctx.runSkill=(name, args)=>combatSkills[name].handler(args,ctx);
  const action=netherSkills.collect_blaze_rods.handler({count:1},ctx);
  if (flanked) {
    await assert.rejects(action,error=>{
      const data=error.data, combat=data.blaze_combat;
      assert.equal(data.reason,'fortress_approach_required');
      assert.equal(combat.stop,'crossfire');
      assert.equal(combat.retreat,'unconfirmed');
      assert.ok(combat.visited.length >= 4);
      assert.ok(combat.end.z >= 5);
      assert.ok(data.blaze_evidence.length);
      assert.equal(combat.confirmed_hits,0);
      assert.equal(combat.confirmed_deaths,0);
      assert.deepEqual(combat.hit_target_ids, []);
      assert.deepEqual(combat.death_target_ids, []);
      assert.deepEqual(data.inventory,{blaze_rod:0});
      assert.equal(data.missing,1);
      return true;
    });
    return;
  }
  const result=await action;
  assert.equal(result.status,'succeeded');
  assert.equal(rods,1);
  assert.equal(plans,1);
  assert.ok(furthest>=9);
  const combat = result.data.blaze_combat;
  assert.equal(combat.swings, 1);
  assert.equal(combat.confirmed_hits, 1);
  assert.equal(combat.confirmed_deaths, 1);
  assert.deepEqual(combat.hit_target_ids, [blaze.id]);
  assert.deepEqual(combat.death_target_ids, [blaze.id]);
  assert.equal(combat.retreat, 'not_attempted');
  assert.ok(combat.visited.some(p => p.z >= 9));
  assert.deepEqual(combat.visited.at(-1), combat.end);
  assert.ok(combat.last_approach.distance_after < combat.last_approach.distance_before);
});

for (const outcome of ['入包', '实体消失', '火球来袭', '近敌']) test(`远处目标暂缓交战时辨认真实烈焰棒，拾取结果为${outcome}`, async () => {
  const {ctx, bot} = stairWorld(p => p.y <= 60 ? 'nether_bricks' : 'air');
  const data = minecraftData('1.21.1'), Item = itemFactory('1.21.1'), Entity = entityFactory('1.21.1');
  const blaze = {id: 31, name: 'blaze', position: new Vec3(0.5, 61, -14), isValid: true};
  const drop = new Entity(32);
  drop.name = 'item';
  drop.position = new Vec3(1.5, 61.1, 0.5);
  drop.metadata[data.entitiesByName.item.metadataKeys.indexOf('item')] = Item.toNotch(new Item(data.itemsByName.blaze_rod.id, 1));
  assert.equal(drop.getDroppedItem().name, 'blaze_rod');
  bot.entities = {31: blaze, 32: drop};
  if (outcome === '火球来袭') {
    bot.entities[33] = {name: 'small_fireball', position: new Vec3(0.5, 62, -2), velocity: new Vec3(0, 0, 0.4)};
  }
  if (outcome === '近敌') blaze.position.z = -5;
  bot.inventory.slots[45] = {name: 'shield'};
  bot.inventory.items = () => [];
  bot.game.dimension = 'the_nether';
  bot.world = {raycast: () => null};
  bot.lookAt = async aim => {
    assert.ok(aim.z < bot.entity.position.z);
    const pos = bot.entity.position;
    await bot.look(Math.atan2(pos.x - aim.x, pos.z - aim.z), 0);
  };
  bot.activateItem = () => { bot.usingHeldItem = true; };
  bot.deactivateItem = () => { bot.usingHeldItem = false; };
  let rods = 0;
  const tick = ctx.sleep;
  ctx.sleep = async () => {
    assert.equal(bot.usingHeldItem, true);
    await tick();
    if (bot.entity.position.distanceTo(drop.position) < 0.32) {
      drop.isValid = false;
      if (outcome === '入包') rods = 1;
    }
  };
  ctx.findRangedWeapon = () => null;
  ctx.countItem = () => rods;
  ctx.log = () => {};
  ctx.runSkill = (name, args) => combatSkills[name].handler(args, ctx);
  let retreats = 0;
  ctx.retreatFrom = async () => { retreats++; return false; };
  ctx.travelTo = ctx.collectDrops = bot.attack = () => assert.fail('远处火线前应保持举盾横移');
  deferBlazeMelee(bot, blaze);
  const action = netherSkills.collect_blaze_rods.handler({count: 1}, ctx);
  if (outcome === '入包') {
    const result = await action;
    assert.equal(result.status, 'succeeded');
    assert.match(result.detail, /0 只烈焰人死亡/);
    assert.equal(result.data.inventory.blaze_rod, 1);
    assert.equal(retreats, 0);
  } else {
    await assert.rejects(action, /只拿到 0 根/);
    assert.equal(retreats, 1);
    if (outcome === '实体消失') assert.equal(drop.isValid, false);
    else assert.equal(bot.entity.position.x, 0.5);
  }
});

test('主世界矿道逐格上下台阶，使用 Java 1.21.1 方块和 Prismarine 碰撞', async () => {
  const {ctx, bot, controls} = stairWorld();
  for (const x of [1, 2, 1, 0]) {
    assert.equal(await walkDryCell(ctx, new Vec3(x, 61 + x, 0), 'overworld'), 'reached');
    assert.ok(bot.entity.onGround);
    assert.ok(Object.values(controls).every(value => !value));
  }
});

test('从临崖护墙向要塞内侧下一格，只在宽阔实地放开潜行', async () => {
  const from = new Vec3(0, 61, 0), to = new Vec3(0, 60, 1);
  const floor = p => (p.z === 0 && p.y === 60) ||
    (p.z >= 0 && p.z <= 3 && Math.abs(p.x) <= 2 && p.y <= 59);
  const {ctx, bot, controls} = stairWorld(p => floor(p) ? 'nether_bricks' : 'air');
  bot.game.dimension = 'the_nether';
  bot.getControlState = name => controls[name];
  bot.lookAt = p => bot.look(Math.atan2(bot.entity.position.x - p.x, bot.entity.position.z - p.z), 0);
  bot.usingHeldItem = true;
  controls.sneak = true;
  assert.ok(supportedInwardDescent(bot, from, to));
  assert.equal(supportedInwardDescent(bot, from, from.offset(0, -1, -1)), false);
  const route = await findNetherGroundRoute(ctx, to, p => p.equals(to));
  assert.ok(route.target?.equals(to));
  const landing = await walkDryCell(ctx, to, 'the_nether', true, pos => pos.offset(-8, 1, 1));
  assert.equal(landing, 'reached', bot.entity.position.toString());
  assert.equal(bot.entity.onGround, true);
  assert.ok(bot.entity.position.floored().equals(to));
  assert.equal(controls.sneak, true);
  const narrow = stairWorld(p => floor(p) && !(p.x === 1 && p.z === 1) ? 'nether_bricks' : 'air');
  narrow.bot.game.dimension = 'the_nether';
  assert.equal(supportedInwardDescent(narrow.bot, from, to), false);
  assert.equal(await walkDryCell(narrow.ctx, to, 'the_nether'), 'unreachable');
  assert.ok(narrow.bot.entity.position.floored().equals(from));
});

test('短撤能从居中护墙格下一格回到宽阔砖面，火线阻断时先掩护', async () => {
  const geometry = p => ((p.y === 60 && p.z === 0) || (p.y <= 59 && p.z >= 0 && p.z <= 4 && Math.abs(p.x) <= 2))
    ? 'nether_bricks' : 'air';
  const {ctx, bot} = stairWorld(geometry);
  bot.game.dimension = 'the_nether';
  const target = new Vec3(0,60,2);
  await returnToNetherWaypoint(ctx, target, true, null,
    {exposedAt: () => null, takeCover: () => assert.fail('无火线')});
  assert.ok(bot.entity.position.floored().equals(target));
  const underFire = stairWorld(geometry);
  underFire.bot.game.dimension = 'the_nether';
  let coverAttempts = 0;
  await assert.rejects(returnToNetherWaypoint(underFire.ctx,target,true,null,
    {exposedAt: () => ({name:'blaze'}),takeCover: () => {coverAttempts++;return false;}}), /遮挡/);
  assert.equal(coverAttempts, 1);
  assert.ok(underFire.bot.entity.position.floored().equals(new Vec3(0,61,0)));
});

test('走廊有固定终点时，短撤到掩体后只沿重新确认的干地继续走', async () => {
  for (const targetExposed of [false, true]) {
    const {ctx, bot} = stairWorld(p => p.y <= 60 && Math.abs(p.z) <= 2 ? 'nether_bricks' : 'air');
    bot.game.dimension = 'the_nether';
    const target = new Vec3(8, 61, 0);
    let tookCover = false;
    const guard = {
      exposedAt: p => (!tookCover || (targetExposed && p.x >= 5)) ? {name: 'blaze'} : null,
      takeCover: async () => {
        tookCover = true;
        bot.entity.position = new Vec3(2.5, 61, 0.5);
        return true;
      },
    };
    const route = returnToNetherWaypoint(ctx, target, true, null, guard, true);
    if (targetExposed) {
      await assert.rejects(route, error => error.data?.reason === 'nether_route_stopped_short');
      assert.equal(Math.floor(bot.entity.position.x), 2);
    } else {
      await route;
      assert.ok(bot.entity.position.floored().equals(target));
    }
    assert.ok(tookCover && bot.entity.onGround);
  }
});

test('旧下界存档沿连通干地靠近远处门址，在途中遇到的门前停下', async () => {
  const {ctx, bot} = stairWorld(p => {
    if (p.y <= 60 || p.z !== 0 || p.y > 63) return 'netherrack';
    if (p.x === 14 && p.y <= 62) return 'nether_portal';
    return 'air';
  });
  bot.game.dimension = 'the_nether';
  await returnToNetherWaypoint(ctx, new Vec3(90, 61, 0), true);
  assert.equal(Math.floor(bot.entity.position.x), 13);
  assert.ok(bot.entity.onGround);
});

test('低血量回门时可沿有遮挡的干地先实走一格，火线挡住下一格时停下', async () => {
  const {ctx, bot} = stairWorld(p => p.y <= 60 || p.z !== 0 || p.x < 0 || p.x > 3 || p.y > 63 ? 'netherrack' : 'air');
  bot.health = 4;
  bot.game.dimension = 'the_nether';
  const guard = {exposedAt: feet => feet.x >= 2, takeCover: () => assert.fail('起点已经在掩体里')};
  const target = new Vec3(90, 61, 0);
  await assert.rejects(returnToNetherWaypoint(ctx, target, true), /安全步行路径/);
  await returnToNetherWaypoint(ctx, target, true, null, guard);
  assert.equal(Math.floor(bot.entity.position.x), 1);
  await assert.rejects(returnToNetherWaypoint(ctx, target, true, null, guard), /安全步行路径/);
  assert.ok(bot.entity.onGround);
  assert.equal(Math.floor(bot.entity.position.x), 1);
});

test('向门址走不通时沿已加载干地绕路，避开原地试过的位置', async () => {
  const {ctx, bot} = stairWorld(p => p.y <= 60 || p.z !== 0 || p.x >= 1 || p.y > 63 ? 'netherrack' : 'air');
  bot.game.dimension = 'the_nether';
  const target = new Vec3(90, 61, 0);
  await assert.rejects(returnToNetherWaypoint(ctx, target, true), /安全步行路径/);
  await returnToNetherWaypoint(ctx, target, true, [{x: -6, y: 61, z: 0}]);
  assert.equal(Math.floor(bot.entity.position.x), -12);
});

test('高处原木旁有一级台阶，角色实走到能采到原木的站位', async () => {
  const target = new Vec3(1, 67, 0);
  let mined = false, logs = 0;
  const {ctx, bot} = stairWorld(p => {
    if (!mined && p.equals(target)) return 'oak_log';
    return p.y <= 60 || p.equals(new Vec3(1, 61, 0)) ? 'dirt' : 'air';
  });
  ctx.registry = minecraftData('1.21.1');
  bot.world = {raycast: () => ({...bot.blockAt(target), intersect: target.offset(0.5, 0.5, 0.5)})};
  bot.findBlocks = () => mined ? [] : [target];
  bot.canSeeBlock = () => true;
  bot.dig = async () => {
    assert.ok(bot.entity.onGround);
    assert.equal(bot.entity.position.y, 62);
    mined = true;
  };
  ctx.countItem = name => name === 'oak_log' ? logs : 0;
  ctx.equipToolFor = async () => {};
  ctx.collectDrops = async () => { logs = 1; };
  ctx.travelToBlock = () => assert.fail('不应向悬空树干寻路');
  assert.equal((await skills.mine_collect.handler({block: 'wood_log', count: 1, surface_wood: true}, ctx)).status, 'succeeded');
  assert.ok(mined);
});

test('低血寻食只在已核对的短干路换一次观察点', async () => {
  const {ctx, bot, controls} = stairWorld(p => p.y <= 60 ? 'grass_block' : 'air');
  const at = bot.blockAt;
  bot.blockAt = p => Object.assign(at(p), {skyLight: 15});
  bot.health = 3.666;
  bot.food = 17;
  bot.pathfinder = {movements: {}};
  ctx.countItem = () => 0;
  ctx.nearbyHostiles = () => [];
  ctx.walkOnce = () => assert.fail('低血短程寻食不应交给普通寻路');
  const start = bot.entity.position.clone();
  await assert.rejects(combatSkills.hunt_animal.handler({
    nearby_only: true, short_dry_search: true, walk_only: true, min_health: 2,
  }, ctx), /附近没有可从干地接近的猎物/);
  assert.ok(bot.entity.position.distanceTo(start) >= 7.7);
  assert.ok(bot.entity.position.distanceTo(start) <= 12.5);
  assert.equal(bot.entity.onGround, true);
  assert.ok(Object.values(controls).every(value => !value));
});

test('上方洞穴有苦力怕，先沿已打通的矿道步行撤离', async () => {
  const {ctx, bot, controls} = stairWorld();
  const origin = bot.entity.position.clone();
  const threat = {position: origin.offset(2, 7, 0)};
  ctx.findHostile = radius => bot.entity.position.distanceTo(threat.position) < radius ? threat : null;
  ctx.nearbyHostiles = radius => ctx.findHostile(radius) ? [threat] : [];
  await leaveCoveredMiningSite(ctx, threat, origin, 12, [], true);
  assert.ok(bot.entity.position.x < origin.x - 12);
  assert.equal(bot.entity.position.y, origin.y);
  assert.ok(Object.values(controls).every(value => !value));
});

test('找羊退路看见采矿警戒区外的苦力怕后沿干地背离它', async () => {
  const {ctx, bot, controls} = stairWorld(p => p.y <= 60 || p.y > 63 || p.z !== 0 ? 'stone' : 'air');
  const origin = bot.entity.position.clone();
  const threat = {name: 'creeper', position: origin.offset(11.793, 0, 0)};
  bot.pathfinder = {};
  let checkedAtSearchRadius = false;
  ctx.findHostile = radius => {
    if (radius === 12) checkedAtSearchRadius = true;
    return bot.entity.position.distanceTo(threat.position) <= radius ? threat : null;
  };
  ctx.nearbyHostiles = radius => ctx.findHostile(radius) ? [threat] : [];
  ctx.walkOnce = () => assert.fail('找羊脱险应使用可实走的干地路径');
  assert.deepEqual(ctx.nearbyHostiles(8), []);
  const result = await explorationSkills.explore_mining_site.handler({
    min_distance: 8, avoid_positions: [origin], wool_search_recovery: true,
  }, ctx);
  assert.equal(result.status, 'succeeded');
  assert.ok(checkedAtSearchRadius && bot.entity.position.x < origin.x - 8);
  assert.deepEqual(ctx.nearbyHostiles(12), []);
  assert.ok(bot.entity.onGround && Object.values(controls).every(value => !value));
});

test('开炉范围内有骷髅时，打通一格后沿现成干路撤离', async () => {
  const table = new Vec3(-1, 61, 0);
  const dug = [];
  const {ctx, bot, controls} = stairWorld(p => {
    if (p.equals(table) && !dug.length) return 'crafting_table';
    return p.y <= 60 || p.y > 62 || p.z !== 0 ? 'stone' : 'air';
  });
  const origin = bot.entity.position.clone();
  const threat = {position: origin.offset(11.73, 0, 0)};
  bot.pathfinder = {};
  bot.dig = async block => { dug.push(block.position); };
  ctx.equipToolFor = async () => {};
  ctx.findHostile = radius => bot.entity.position.distanceTo(threat.position) < radius ? threat : null;
  ctx.nearbyHostiles = radius => ctx.findHostile(radius) ? [threat] : [];
  ctx.walkOnce = () => assert.fail('撤离应走已经核实的干燥通道');
  assert.deepEqual(ctx.nearbyHostiles(10), []);
  const result = await explorationSkills.explore_mining_site.handler({
    min_distance: 8, avoid_positions: [origin], furnace_threat_recovery: true,
  }, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(dug, [table]);
  assert.ok(bot.entity.position.x < origin.x - 8 && bot.entity.onGround);
  assert.deepEqual(ctx.nearbyHostiles(12), []);
  assert.ok(Object.values(controls).every(value => !value));
});
