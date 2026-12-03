import assert from 'node:assert/strict';
import test from 'node:test';

import { connectedSurvey, fortressStair, observedFortressFloor, skills, surveyNetherBridge, surveyNetherGap, surveyPassage } from '../skills/nether.js';
import { skills as movementSkills } from '../skills/movement.js';
import { Vec3 } from 'vec3';
import { dryFootCell, dryMiningFooting, returnToNetherWaypoint, reachableNetherGround, walkNetherCell } from '../dry_footing.js';

test('下界薄台下方的岩浆和未知地形都保留脚下支撑，有实地才逐格垫脚', async () => {
  for (const ground of ['lava', null, 'basalt']) {
    const bot = {game: {dimension: 'the_nether'}, entity: {position: new Vec3(0.5, 86, 0.5), yaw: 0, onGround: true}};
    const placed = new Set();
    bot.blockAt = p => {
      const name = placed.has(p.toString()) ? 'cobblestone' : p.y === 85 ? 'basalt' : p.y === 75 ? ground : 'air';
      return name && {name, position: p, boundingBox: ['air', 'lava'].includes(name) ? 'empty' : 'block'};
    };
    const ctx = {bot, countItem: () => 5, sleep: async () => {},
      placeBlock: async p => placed.add(new Vec3(p.x, p.y, p.z).toString()),
      breakBlock: async () => { assert.equal(placed.size, 1); bot.entity.position.y = 85; }};
    const act = movementSkills.safe_descend.handler({targetY: 85, maxLayers: 1, fill: true, detour: false}, ctx);
    if (ground === 'basalt') assert.equal((await act).status, 'succeeded');
    else {
      await assert.rejects(act, /安全实地/);
      assert.equal(placed.size, 0);
      assert.equal(bot.entity.position.y, 86);
    }
  }
});

test('逐层下降等角色站稳后才回报目标高度', async () => {
  const entity = {position: new Vec3(0.5, 52, 0.5), yaw: 0, onGround: true};
  let slept = 0;
  const ctx = {
    bot: {game: {dimension: 'overworld'}, entity, blockAt(p) {
      return p.y <= 51 ? {name: 'stone', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'};
    }},
    async breakBlock() {
      entity.position.y = 51.92;
      entity.onGround = false;
    },
    async sleep() {
      slept++;
      entity.position.y = 51;
      entity.onGround = true;
    },
  };
  const result = await movementSkills.safe_descend.handler({targetY: 51, maxLayers: 1, fill: false, detour: false}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(slept, 1);
  assert.equal(entity.position.y, 51);
});

test('要塞侦察沿可步行地面选点，排除隔着深沟的远处平台', async () => {
  const origin = new Vec3(0, 80, 0);
  const bot = {game: {dimension: 'the_nether'}, entity: {position: origin}, blockAt(p) {
    const floor = p.y <= 79 && (p.x >= -2 && p.x <= 2 && p.z >= -1 && p.z <= 10 || p.x >= 7);
    return floor ? {name: 'basalt', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'};
  }};
  const {target, launches} = await connectedSurvey({bot}, {surveyed: [origin], walkMisses: []});
  assert.ok(target.z >= 8 && Math.abs(target.x) <= 1);
  assert.ok(launches.every(p => p.x < 7));
  await assert.rejects(returnToNetherWaypoint({bot}, new Vec3(9, 80, 0)), /安全步行路径/);
});

test('灵魂沙上 7/8 格高的脚步与目标网格一致', async () => {
  const here = new Vec3(0.5, 47.875, 0.5);
  const bot = {game: {dimension: 'the_nether'}, entity: {position: here}, blockAt(p) {
    if (p.y === 47) return {name: 'soul_sand', boundingBox: 'block'};
    return {name: 'air', boundingBox: 'empty'};
  }};
  assert.equal(dryFootCell(bot, here).y, 48);
  assert.equal(dryMiningFooting(bot, here), true);
  const ground = await reachableNetherGround({bot}, 20, 3);
  assert.equal(ground.here.y, 48);
  assert.ok(ground.points.some(point => point.y === 48 && point.x > 0));
});

test('岩浆怪逼近时退路允许仍在警戒圈内但离怪更远的第一步', async () => {
  const here = new Vec3(0.5, 80, 0.5);
  const cube = {name: 'magma_cube', position: new Vec3(4.5, 80, 0.5)};
  const bot = {game: {dimension: 'the_nether'}, entity: {position: here}, entities: {1: cube},
    blockAt: p => p.y < 80 ? {name: 'basalt', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'}};
  assert.equal((await reachableNetherGround({bot}, 100, 5)).points.length, 0);
  const retreat = await reachableNetherGround({bot}, 100, 5, undefined, true);
  assert.ok(retreat.points.some(p => p.x <= -3 && p.z === 0));
  assert.ok(!retreat.points.some(p => p.x > 0 && p.z === 0));
});

test('下界单格岩台用潜行逐格确认支撑，动作结束恢复控制状态', async () => {
  const here = new Vec3(0.5, 80, 0.5);
  const controls = {};
  const events = [];
  const bot = {
    health: 20, game: {dimension: 'the_nether'}, entity: {position: here, onGround: true},
    blockAt: p => p.y === 79 && p.z === 0 && p.x >= 0 && p.x <= 4
      ? {name: 'basalt', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'},
    async look() {},
    getControlState: name => controls[name],
    setControlState(name, on) { controls[name] = on; events.push([name, on]); },
  };
  const ctx = {bot, async sleep() {
    assert.equal(controls.sneak, true);
    assert.equal(controls.forward, true);
    bot.entity.position = here.offset(1, 0, 0);
  }};
  assert.ok((await reachableNetherGround(ctx, 100, 5)).points.some(p => p.x === 3));
  assert.equal(await walkNetherCell(ctx, new Vec3(1, 80, 0)), 'reached');
  assert.ok(events.some(([name, on]) => name === 'sneak' && on));
  assert.equal(controls.sneak, false);
  assert.equal(await walkNetherCell(ctx, new Vec3(1, 79, 1)), 'unreachable');
});

test('下界举盾向右挪一格时仍看向正面的敌人', async () => {
  const start = new Vec3(0.5, 80, 0.5);
  const aim = start.offset(0, 1, -5);
  const controls = {};
  const bot = {
    health: 20, usingHeldItem: true, game: {dimension: 'the_nether'},
    entity: {position: start, onGround: true},
    blockAt: p => p.y === 79 ? {name: 'basalt', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'},
    async lookAt(target) { assert.equal(target, aim); },
    setControlState(name, on) { controls[name] = on; },
  };
  const ctx = {bot, async sleep() {
    assert.equal(controls.right, true);
    assert.equal(controls.forward, false);
    bot.entity.position = start.offset(1, 0, 0);
  }};
  assert.equal(await walkNetherCell(ctx, new Vec3(1, 80, 0), false, () => aim), 'reached');
  assert.equal(controls.right, false);
});

test('一格踏板只跨到已观察的对岸，岩浆和未加载支撑都排除', () => {
  const start = new Vec3(0, 80, 0);
  const route = {surveyed: [start]};
  const bot = {game: {dimension: 'the_nether'}, blockAt(p) {
    return p.y === 79 && p.z === 0 && [0, 2].includes(p.x)
      ? {name: 'basalt', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'};
  }};
  assert.ok(surveyNetherGap(bot, route, [start]).end.equals(new Vec3(2, 80, 0)));
  const read = bot.blockAt;
  for (const obstruction of [null, {name: 'lava', boundingBox: 'empty'}]) {
    bot.blockAt = p => p.equals(new Vec3(1, 79, 0)) ? obstruction : read(p);
    assert.equal(surveyNetherGap(bot, route, [start]), undefined);
  }
});

test('玄武岩小岛用库存能铺完整的桥，可转弯到有后路的实地', async () => {
  const start = new Vec3(0, 90, 0);
  const bot = {game: {dimension: 'the_nether'}, entities: {}, health: 20, entity: {position: start}};
  let missing = false;
  bot.blockAt = p => {
    if (Math.abs(p.x) > 12 || Math.abs(p.z) > 12 || missing && p.z === 2) return null;
    const bank = p.x >= 3 && p.z >= 4;
    const name = p.y === 89 && (p.x === 0 && p.z === 0 || bank) ? 'basalt' : 'air';
    return {name, boundingBox: name === 'air' ? 'empty' : 'block'};
  };
  const route = {surveyed: [start]}, local = {launches: [start], parents: new Map()};
  assert.equal(await surveyNetherBridge({bot}, route, local, 5), undefined);
  const bridge = await surveyNetherBridge({bot}, route, local, 6);
  assert.equal(bridge.tiles.length, 6);
  assert.ok(bridge.end.equals(new Vec3(3, 90, 4)));
  let previous = start;
  for (const p of [...bridge.tiles, bridge.end]) {
    assert.equal(previous.distanceTo(p), 1);
    previous = p;
  }
  missing = true;
  assert.equal(await surveyNetherBridge({bot}, route, local, 12), undefined);
});

test('多条可搭的桥中选择有新路可走的对岸，跳过已连通的旧岩台', async () => {
  const start = new Vec3(0, 90, 0);
  const bot = {game: {dimension: 'the_nether'}, entities: {}, health: 20, entity: {position: start}, blockAt(p) {
    const ground = p.x === 0 && p.z === 0 || p.x === 2 && Math.abs(p.z) <= 2 || p.x >= 8;
    const name = p.y === 89 && ground ? 'basalt' : 'air';
    return {name, boundingBox: name === 'air' ? 'empty' : 'block'};
  }};
  const route = {surveyed: [start]}, local = {launches: [start], parents: new Map()};
  assert.equal((await surveyNetherBridge({bot}, route, local, 12)).end.x, 8);
  local.parents.set(new Vec3(2, 90, 0).toString(), start);
  assert.equal(await surveyNetherBridge({bot}, route, local, 1), undefined);
});

test('堡垒侦察对封路的岩浆怪有界观察，出口重新安全才铺桥', async t => {
  t.mock.timers.enable({apis: ['Date'], now: 100000});
  for (const condition of ['moves', 'stays', 'cancelled', 'no_bank']) {
    const start = new Vec3(0.5, 80, 0.5), cube = {name: 'magma_cube', position: new Vec3(3.5, 80, 0.5)};
    const filled = new Set(), bot = {game: {dimension: 'the_nether'}, health: 20, entity: {position: start, onGround: true},
      entities: {cube}, pathfinder: {movements: {exclusionAreasStep: []}}, setControlState() {},
      async look(yaw) { this.entity.yaw = yaw; },
      blockAt(p) {
        const placed = filled.has(p.toString());
        const bank = p.y === 79 && p.z === 0 && (p.x === 0 || condition !== 'no_bank' && p.x >= 2);
        return {name: placed ? 'cobblestone' : bank ? 'basalt' : 'air', boundingBox: placed || bank ? 'block' : 'empty'};
      }};
    let waited = 0, landed = false;
    const ctx = {bot, walkOnce: assert.fail, countItem: name => Number(name === 'cobblestone' && !filled.size),
      async placeBlock({x, y, z}) {
        assert.ok(cube.position.distanceTo(bot.entity.position) > 9.5);
        filled.add(new Vec3(x, y, z).toString());
      },
      async sleep(ms) {
        t.mock.timers.tick(ms);
        if (ms === 250) {
          assert.equal(filled.size, 0);
          waited += ms;
          if (condition === 'moves' && waited === 500) cube.position = start.offset(0, 0, 30);
          if (condition === 'cancelled') ctx.interrupted = true;
        } else if (ms === 50) {
          bot.entity.position = bot.entity.position.offset(-Math.sin(bot.entity.yaw), 0, -Math.cos(bot.entity.yaw));
        }
      },
      log(event) {
        if (event === '下界桥面与对岸落脚均已确认') {
          landed = true;
          t.mock.timers.tick(12000);
        }
      }};
    await assert.rejects(skills.raid_fortress.handler({scout_only: true, surveyed: [start.floored()], timeout_s: 10}, ctx), error => {
      if (condition === 'no_bank') {
        const {route} = error.data.fortress_evidence;
        assert.equal(route.terrain_exhausted, true);
        assert.equal(route.blocked_by, undefined);
        return true;
      }
      if (condition === 'moves') {
        const {crossings, visited} = error.data.fortress_evidence.route;
        assert.equal(crossings.length, 1);
        assert.deepEqual(crossings[0].supports, [[1, 79, 0, 'cobblestone']]);
        assert.deepEqual(crossings[0].departure[0], [0, 80, 0]);
        assert.deepEqual(crossings[0].arrival[0], [2, 80, 0]);
        assert.deepEqual(crossings[0].landed, visited.at(-1));
        return true;
      }
      if (condition !== 'stays') return /打断/.test(error.message);
      const {route} = error.data.fortress_evidence;
      assert.equal(route.blocked_by, 'magma_cube');
      assert.equal(route.terrain_exhausted, undefined);
      assert.equal(route.hazard_wait_ms, waited);
      assert.equal(route.attempted_waypoints, 0);
      return true;
    });
    assert.equal(waited, {moves: 500, stays: 5000, cancelled: 250, no_bank: 0}[condition]);
    assert.equal(landed, condition === 'moves');
    assert.equal(filled.size, Number(landed));
  }
});

test('已观察的要塞在低层时挑可回走的实岩台阶，岩浆和薄岩台禁止开挖', () => {
  const here = new Vec3(0, 90, 0), target = new Vec3(16, 58, 0);
  for (const terrain of ['rock', 'thin', 'lava']) {
    const bot = {game: {dimension: 'the_nether'}, entity: {position: here}, blockAt(p) {
      let name = p.y < 90 && (terrain !== 'thin' || p.y === 89) ? 'basalt' : 'air';
      if (terrain === 'lava' && p.y === 88) name = 'lava';
      return {name, boundingBox: name === 'basalt' ? 'block' : 'empty'};
    }};
    const stair = fortressStair(bot, [here], target);
    if (terrain === 'rock') {
      assert.equal(stair.direction, 'east');
      assert.equal(stair.length, 6);
    } else assert.equal(stair, undefined);
  }
});

test('隔墙看到桥墩只算发现结构，实际可走的砖面需要相邻落脚地、净空和支撑', async () => {
  const marker = new Vec3(1, 64, 0);
  const bot = {entity: {position: new Vec3(0.5, 68, 0.5)}, game: {dimension: 'the_nether'}};
  let obstruction = 'basalt';
  bot.blockAt = p => {
    const corridor = p.x >= 4 && p.x <= 8 && Math.abs(p.z) <= 2;
    const name = p.equals(marker) || corridor && p.y === 63 ? 'nether_bricks'
      : corridor && p.y >= 64 && p.y <= 65 ? (p.x === 4 && p.y === 65 ? obstruction : 'air') : 'basalt';
    return name && {name, boundingBox: ['air', 'lava'].includes(name) ? 'empty' : 'block'};
  };
  for (obstruction of ['basalt', 'lava', null]) {
    const floor = await observedFortressFloor({bot}, marker);
    assert.ok(floor.equals(new Vec3(5, 64, 0)));
  }
  obstruction = 'air';
  assert.ok((await observedFortressFloor({bot}, marker)).equals(new Vec3(4, 64, 0)));
  bot.blockAt = () => ({name: 'nether_bricks', boundingBox: 'block'});
  assert.equal(await observedFortressFloor({bot}, marker), undefined);
});

test('a bounded fortress tunnel needs solid support and a dry wall along the entire passage', () => {
  const origin = new Vec3(0, 90, 0);
  const bot = { game: { dimension: 'the_nether' }, entity: { position: origin }, blockAt(p) {
    if (p.y < 90 || p.x > 0 && p.x <= 6 && p.z === 0 && p.y <= 92) return { name: 'netherrack', boundingBox: 'block' };
    return { name: 'air', boundingBox: 'empty' };
  } };
  const route = { surveyed: [origin] };
  assert.equal(surveyPassage(bot, route).direction, 'east');
  const baseline = bot.blockAt;
  bot.blockAt = p => p.x > 0 && p.x <= 6 && p.z === 0 && p.y >= 90 && p.y <= 92
    ? {name: 'soul_sand', boundingBox: 'block'} : baseline(p);
  assert.equal(surveyPassage(bot, route).direction, 'east');
  bot.blockAt = p => p.x === 4 && p.z === 1 && p.y === 92 ? { name: 'lava', boundingBox: 'empty' } : baseline(p);
  assert.equal(surveyPassage(bot, route).direction, 'east');
  const covered = bot.blockAt;
  bot.blockAt = p => p.x === 4 && p.z === 0 && p.y === 92 ? { name: 'air', boundingBox: 'empty' } : covered(p);
  assert.equal(surveyPassage(bot, route), undefined);
  bot.blockAt = p => p.x === 5 && p.z === 0 && p.y < 90 ? null : baseline(p);
  assert.equal(surveyPassage(bot, route), undefined);
});

test('下界连通侦察优先向外，受阻后可选另一段未侦察的干地', async () => {
  const here = new Vec3(10, 80, 0);
  const bot = {
    game: {dimension: 'the_nether'}, entity: {position: here},
    blockAt(p) {
      const ground = p.y <= 79 && p.x >= 0 && p.x <= 11 && Math.abs(p.z) <= 1;
      return ground ? {name: 'basalt', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'};
    },
  };
  const route = {anchor: {x: 0, z: 0}, surveyed: [here], walkMisses: []};
  const {target, launches} = await connectedSurvey({bot}, route);
  assert.equal(target, null);
  assert.ok(launches.some(p => p.x < 6));
  const alternate = await connectedSurvey({bot}, {...route, allowBranchChange: true});
  assert.ok(alternate.target.x <= 4);
  const visited = await connectedSurvey({bot}, {
    ...route, allowBranchChange: true, surveyed: [here, alternate.target],
  });
  assert.equal(visited.target, null);
  const otherLevel = await connectedSurvey({bot}, {
    ...route, allowBranchChange: true, surveyed: [here, alternate.target.offset(0, 8, 0)],
  });
  assert.ok(otherLevel.target && otherLevel.target.x <= 4 && otherLevel.target.y === alternate.target.y);
  const legacy = await connectedSurvey({bot}, {
    ...route, allowBranchChange: true, surveyed: [here, {x: alternate.target.x, z: alternate.target.z}],
  });
  assert.equal(legacy.target, null);
});

test('新到的高层侦察不会沿低层路径折回旧区', async () => {
  const here = new Vec3(0, 84, 0);
  const bot = {game: {dimension: 'the_nether'}, entity: {position: here}, blockAt(p) {
    const surface = p.x <= 0 ? 83 : 82;
    const supported = p.x >= -1 && p.x <= 10 && Math.abs(p.z) <= 1 && p.y <= surface;
    return supported ? {name: 'basalt', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'};
  }};
  const route = {surveyed: [here], walkMisses: []};
  assert.equal((await connectedSurvey({bot}, route)).target.y, 83);
  assert.equal((await connectedSurvey({bot}, {...route, minimumY: 84})).target, null);
});

test('要塞侦察在已有隧道上从前端开巷', () => {
  const here = new Vec3(0, 58, -115);
  const rear = here.offset(0, 0, 15);
  const anchor = {x: 0, z: 0};
  const rock = {name: 'netherrack', boundingBox: 'block'};
  const air = {name: 'air', boundingBox: 'empty'};
  const bot = {game: {dimension: 'the_nether'}, entity: {position: here}, blockAt(p) {
    return p.y < 58 || p.x > 0 && p.x <= 6 && [here.z, rear.z].includes(p.z) && p.y <= 60 ? rock : air;
  }};
  const route = {anchor, surveyed: [anchor, here, rear]};
  assert.equal(surveyPassage(bot, route, here).direction, 'east');
  assert.equal(surveyPassage(bot, route, rear), undefined);
});

class Position {
  constructor(x = 0, y = 64, z = 0) {
    this.x = x;
    this.y = y;
    this.z = z;
  }

  distanceTo(other) {
    return Math.hypot(this.x - other.x, this.y - other.y, this.z - other.z);
  }
}

function makeContext(dimension = 'minecraft:the_nether', position = new Position()) {
  const liveBlocks = new Map();
  const keyOf = (position) => `${Math.floor(position.x)},${Math.floor(position.y)},${Math.floor(position.z)}`;
  const bot = {
    game: { dimension },
    entity: { position },
    entities: {},
    registry: { blocksByName: {} },
    findBlocks: () => [],
    blockAt: (position) => liveBlocks.get(keyOf(position)) || null,
  };
  const ctx = {
    bot,
    interrupted: false,
    countItem: () => 0,
    nearbyBlock: () => null,
    async travelTo(x, y, z) {
      bot.entity.position = new Position(x, y, z);
    },
    async walkOnce() {},
    async sleep() {},
    log() {},
  };
  return {
    bot,
    ctx,
    setBlock(name, position) {
      liveBlocks.set(keyOf(position), { name, position: { ...position } });
    },
  };
}

async function withFakeClock(run) {
  const originalNow = Date.now;
  let now = 1_000_000;
  Date.now = () => now;
  try {
    await run({
      sleep: async (ms) => {
        now += ms;
      },
    });
  } finally {
    Date.now = originalNow;
  }
}

test('nether_travel records observed source portal and actual destination arrival, then rescans before exit', async () => {
  const entry = makeContext('minecraft:overworld', new Position(0, 64, 0));
  const entryPortal = { x: 2, y: 64, z: 3 };
  entry.setBlock('nether_portal', entryPortal);
  entry.ctx.nearbyBlock = () => ({ position: entryPortal });
  entry.ctx.sleep = async () => {
    assert.equal(entry.bot.blockAt(entry.bot.entity.position).name, 'nether_portal');
    entry.bot.game.dimension = 'minecraft:the_nether';
    entry.bot.entity.position = new Position(121, 71, -249);
  };

  const entered = await skills.nether_travel.handler({ mode: 'enter' }, entry.ctx);
  assert.equal(entered.status, 'succeeded');
  assert.deepEqual(entered.data.portal_transition.source, {
    dimension: 'minecraft:overworld',
    position: entryPortal,
    observed: 'nether_portal_block',
  });
  assert.deepEqual(entered.data.portal_transition.target, {
    dimension: 'minecraft:the_nether',
    position: { x: 121, y: 71, z: -249 },
    observed: 'arrival_checkpoint',
  });
  assert.equal(entered.checkpoint.dimension, 'minecraft:the_nether');

  const exit = makeContext('minecraft:the_nether', new Position(500, 70, 500));
  const travelTargets = [];
  let portalReads = 0;
  const exitPortal = { x: 123, y: 71, z: -249 };
  exit.setBlock('nether_portal', exitPortal);
  exit.ctx.nearbyBlock = () => {
    portalReads += 1;
    if (portalReads === 2) return { position: exitPortal };
    return null;
  };
  exit.ctx.travelTo = async (x, y, z) => {
    travelTargets.push({ x, y, z });
    exit.bot.entity.position = new Position(x, y, z);
  };
  exit.ctx.sleep = async () => {
    assert.equal(exit.bot.blockAt(exit.bot.entity.position).name, 'nether_portal');
    exit.bot.game.dimension = 'minecraft:overworld';
    exit.bot.entity.position = new Position(22, 65, 33);
  };

  const returned = await skills.nether_travel.handler({ mode: 'exit' }, exit.ctx);
  assert.equal(returned.status, 'succeeded');
  assert.deepEqual(travelTargets.slice(0, 2), [
    { x: 121, y: 71, z: -249 },
    { x: 123, y: 71, z: -249 },
  ]);
  assert.deepEqual(returned.data.portal_transition.source, {
    dimension: 'minecraft:the_nether',
    position: { x: 123, y: 71, z: -249 },
    observed: 'nether_portal_block',
  });
  assert.deepEqual(returned.data.portal_transition.target, {
    dimension: 'minecraft:overworld',
    position: { x: 22, y: 65, z: 33 },
    observed: 'arrival_checkpoint',
  });
});

test('靠着下界门侧柱时先对准门洞，踏入后停步等维度回执', async () => {
  for (const axis of ['x', 'z']) {
    for (const ground of ['grass_block', 'lava']) {
      const point = (along, y, across) => axis === 'x' ? new Vec3(along, y, across) : new Vec3(across, y, along);
      const portal = point(0, 65, 0);
      const {bot, ctx} = makeContext('overworld', point(-0.27, 65, 1.30));
      bot.entity.onGround = true;
      bot.blockAt = p => {
        const at = p.floored(), along = at[axis], across = axis === 'x' ? at.z : at.x;
        const frame = along === -1 || along === 2;
        let name = 'air';
        if (at.y === 64) name = across === 0 ? 'obsidian' : ground;
        else if (at.y >= 65 && at.y <= 67 && across === 0 && along >= -1 && along <= 2) name = frame ? 'obsidian' : 'nether_portal';
        return {name, position: at, boundingBox: ['air', 'nether_portal', 'lava'].includes(name) ? 'empty' : 'block', getProperties: () => ({axis})};
      };
      let yaw = 0, forward = false, waiting = 0;
      bot.look = async angle => { yaw = angle; };
      bot.setControlState = (control, value) => { if (control === 'forward') forward = value; };
      ctx.nearbyBlock = () => ({position: portal});
      ctx.walkOnce = async () => assert.fail('门框旁一步可达，无需寻路');
      ctx.travelTo = async () => assert.fail('门洞不能作为远程寻路终点');
      ctx.sleep = async ms => {
        if (forward) {
          const dest = bot.entity.position.offset(-0.15 * Math.sin(yaw), 0, -0.15 * Math.cos(yaw));
          assert.notEqual(bot.blockAt(dest).name, 'obsidian');
          bot.entity.position = dest;
        } else if (bot.blockAt(bot.entity.position).name === 'nether_portal') {
          waiting += ms;
          if (waiting >= 4000) bot.game.dimension = 'the_nether';
        }
      };
      const attempt = skills.nether_travel.handler({mode: 'enter', timeout_s: 10}, ctx);
      if (ground === 'grass_block') {
        const result = await attempt;
        assert.equal(result.data.portal_transition.target.dimension, 'minecraft:the_nether');
        assert.ok(waiting >= 4000);
      } else {
        await assert.rejects(attempt, error => error.data.portal_transition.target === null);
        assert.equal(waiting, 0);
      }
      assert.equal(forward, false);
    }
  }
});

test('a cached arrival point is never accepted as a portal without a fresh block scan', async () => {
  const { bot, ctx } = makeContext('minecraft:the_nether', new Position(800, 70, 800));
  const travelTargets = [];
  let walks = 0;
  let portalScans = 0;
  ctx.nearbyBlock = () => {
    portalScans += 1;
    // arrival checkpoint 邻格报告候选门，但 blockAt 不确认门块。
    return portalScans === 2 ? { position: { x: 123, y: 71, z: -249 } } : null;
  };
  ctx.travelTo = async (x, y, z) => {
    travelTargets.push({ x, y, z });
    bot.entity.position = new Position(x, y, z);
  };
  ctx.walkOnce = async () => {
    walks += 1;
  };

  await assert.rejects(
    skills.nether_travel.handler({
      mode: 'exit',
      portal_hint: {
        source: {
          dimension: 'minecraft:overworld',
          position: { x: 2, y: 64, z: 3 },
          observed: 'nether_portal_block',
        },
        target: {
          dimension: 'minecraft:the_nether',
          position: { x: 123, y: 71, z: -249 },
          observed: 'arrival_checkpoint',
        },
      },
    }, ctx),
    /附近 32 格内没有下界门/,
  );
  assert.deepEqual(travelTargets, [{ x: 123, y: 71, z: -249 }]);
  assert.ok(portalScans >= 2);
  assert.equal(walks, 0);
});

test('a restored portal hint is only a search anchor and exact vanilla dimensions are required', async () => {
  const { bot, ctx, setBlock } = makeContext('the_nether', new Position(800, 70, 800));
  const anchor = { x: 300, y: 71, z: 300 };
  const portal = { x: 302, y: 71, z: 300 };
  const travelTargets = [];
  let scans = 0;
  setBlock('nether_portal', portal);
  ctx.nearbyBlock = () => {
    scans += 1;
    return scans === 2 ? { position: portal } : null;
  };
  ctx.travelTo = async (x, y, z) => {
    travelTargets.push({ x, y, z });
    bot.entity.position = new Position(x, y, z);
  };
  ctx.sleep = async () => {
    bot.game.dimension = 'minecraft:overworld';
    bot.entity.position = new Position(10, 64, 10);
  };

  const result = await skills.nether_travel.handler({
    mode: 'exit',
    portal_hint: {
      source: {
        dimension: 'minecraft:overworld',
        position: { x: 2400, y: 64, z: 2400 },
        observed: 'nether_portal_block',
      },
      target: {
        dimension: 'minecraft:the_nether',
        position: anchor,
        observed: 'arrival_checkpoint',
      },
    },
  }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.deepEqual(travelTargets[0], anchor);
  assert.ok(scans >= 2);
  assert.equal(bot.game.dimension, 'minecraft:overworld');
});

test('dimension helpers reject custom, partial, and unknown dimension names', async () => {
  const { isEndDimension, isNetherDimension, isOverworldDimension } = await import('../skills/nether.js');
  assert.equal(isNetherDimension('minecraft:the_nether'), true);
  assert.equal(isNetherDimension('the_nether'), true);
  assert.equal(isOverworldDimension('minecraft:overworld'), true);
  assert.equal(isOverworldDimension('overworld'), true);
  assert.equal(isEndDimension('minecraft:the_end'), true);
  assert.equal(isEndDimension('the_end'), true);
  assert.equal(isNetherDimension('custom:nether_realm'), false);
  assert.equal(isOverworldDimension('custom:overworld'), false);
  assert.equal(isEndDimension('my_end_dimension'), false);
  assert.equal(isOverworldDimension(''), false);
  const custom = makeContext('custom:nether_realm');
  await assert.rejects(
    skills.nether_travel.handler({ mode: 'exit' }, custom.ctx),
    /不是可验证的原版主世界或下界/,
  );
});

test('nether_travel stops after one unexpected or unknown dimension transition', async () => {
  for (const nextDimension of ['minecraft:the_end', '']) {
    const { bot, ctx, setBlock } = makeContext('minecraft:the_nether');
    let walks = 0;
    const portal = { x: 1, y: 64, z: 0 };
    setBlock('nether_portal', portal);
    ctx.travelTo = async () => {};
    ctx.nearbyBlock = () => ({ position: portal });
    ctx.walkOnce = async (x, y, z, radius) => {
      assert.deepEqual([x, y, z, radius], [1, 64, 0, 0]);
      walks += 1;
      bot.game.dimension = nextDimension;
    };

    await assert.rejects(
      skills.nether_travel.handler({ mode: 'exit', timeout_s: 5 }, ctx),
      (error) => {
        assert.equal(error.data.observed_dimension, nextDimension);
        assert.equal(error.data.portal_transition.target, null);
        return /停止重复穿门动作/.test(error.message);
      },
    );
    assert.equal(walks, 1);
  }
});

test('raid_fortress keeps one fixed origin and stops at its route budget regardless of scan radius', async () => {
  const { bot, ctx } = makeContext('minecraft:the_nether', new Position(100, 64, 200));
  const travelTargets = [];
  bot.registry.blocksByName = {};
  bot.entities = {};
  ctx.travelTo = async (x, y, z) => {
    travelTargets.push({ x, y, z });
    bot.entity.position = new Position(x, y, z);
  };

  await withFakeClock(async ({ sleep }) => {
    ctx.sleep = sleep;
    await assert.rejects(
      skills.raid_fortress.handler({ radius: 32, timeout_s: 600 }, ctx),
      (error) => {
        const route = error.data.fortress_evidence.route;
        assert.equal(route.scan_radius, 32);
        assert.equal(route.route_budget_waypoints, 16);
        assert.equal(route.attempted_waypoints, 16);
        assert.equal(route.origin.x, 100);
        assert.equal(route.origin.z, 200);
        return /路线预算/.test(error.message);
      },
    );
  });

  assert.equal(travelTargets.length, 16);
  assert.deepEqual(travelTargets.slice(0, 4), [
    { x: 116, y: 64, z: 200 },
    { x: 116, y: 64, z: 216 },
    { x: 100, y: 64, z: 216 },
    { x: 84, y: 64, z: 216 },
  ]);
});

test('raid_fortress returns only actually scanned fortress block coordinates', async () => {
  const fortress = { x: 10, y: 64, z: 0 };
  const { bot, ctx } = makeContext('minecraft:the_nether', new Position(0, 64, 0));
  const travelTargets = [];
  bot.registry.blocksByName = { nether_bricks: { id: 41 } };
  bot.findBlocks = ({ matching, maxDistance }) => {
    if (matching !== 41) return [];
    const origin = bot.entity.position;
    return origin.distanceTo(fortress) <= maxDistance ? [fortress] : [];
  };
  ctx.travelTo = async (x, y, z) => {
    travelTargets.push({ x, y, z });
    bot.entity.position = new Position(x, y, z);
  };

  await withFakeClock(async ({ sleep }) => {
    ctx.sleep = sleep;
    await assert.rejects(
      skills.raid_fortress.handler({ radius: 16, timeout_s: 600 }, ctx),
      (error) => {
        const evidence = error.data.fortress_evidence;
        assert.equal(evidence.dimension, 'minecraft:the_nether');
        assert.deepEqual(evidence.observed_blocks, [{
          dimension: 'minecraft:the_nether',
          block: 'nether_bricks',
          position: fortress,
        }]);
        return true;
      },
    );
  });

  assert.deepEqual(travelTargets[0], fortress);
});

test('a scout skips a previously unreachable approach and records the next unreachable target', async () => {
  const { bot, ctx } = makeContext('minecraft:the_nether', new Vec3(0, 64, 0));
  bot.pathfinder = { movements: { exclusionAreasStep: [] }, setMovements() {} };
  bot.blockAt = p => p.y < 64 ? { name: 'netherrack', boundingBox: 'block' } : { name: 'air', boundingBox: 'empty' };
  const previous = { from: {x: 0, y: 64, z: 0}, to: {x: 24, y: 64, z: 0} };
  const attempts = [];
  ctx.walkOnce = async (x, y, z) => { attempts.push({x, y, z}); return 'unreachable'; };
  await withFakeClock(async ({sleep}) => {
    ctx.sleep = sleep;
    await assert.rejects(skills.raid_fortress.handler({scout_only: true, walk_misses: [previous]}, ctx), error => {
      assert.ok(error.data, error.stack);
      const misses = error.data.fortress_evidence.route.walk_misses;
      assert.ok(attempts.length > 0);
      assert.ok(!attempts.some(p => Math.hypot(p.x - 24, p.z) <= 2));
      assert.deepEqual(misses.at(-1).to, attempts.at(-1));
      return true;
    });
  });
});

test('scouting records a live blaze without initiating combat', async () => {
  const { bot, ctx } = makeContext();
  bot.entities = { blaze: { name: 'blaze', position: new Position(2, 64, 0) } };
  ctx.runSkill = () => assert.fail('scouting initiated combat');
  const result = await skills.raid_fortress.handler({ scout_only: true }, ctx);
  assert.deepEqual(result.data.events, ['fortress_route_found']);
  assert.deepEqual(result.data.blaze_evidence.position, { x: 2, y: 64, z: 0 });
});

test('原地要塞侦察只读干地和掩体，遇见火线或悬空时停下', async () => {
  const feet = new Vec3(0.5, 56, 0.5);
  const bot = {
    game: {dimension: 'the_nether'},
    entity: {position: feet, onGround: true},
    entities: {},
    blockAt(p) {
      return p.y <= 55 ? {name: 'nether_bricks', boundingBox: 'block'} : {name: 'air', boundingBox: 'empty'};
    },
  };
  const forbidden = () => assert.fail('观察掩体不能移动、改方块或攻击');
  const ctx = {bot, walkOnce: forbidden, travelTo: forbidden, runSkill: forbidden, placeBlock: forbidden, breakBlock: forbidden};
  const survey = () => skills.raid_fortress.handler({recovery_survey_only: true}, ctx);
  const reply = await survey();
  assert.equal(reply.status, 'succeeded');
  assert.deepEqual(reply.data.events, ['fortress_recovery_surveyed']);
  assert.deepEqual(reply.data.fortress_recovery.origin, {x: 0, y: 56, z: 0});
  assert.ok(reply.data.fortress_recovery.targets.length > 0);
  assert.ok(reply.data.fortress_recovery.targets.every(p => p.fortress_floor));
  assert.deepEqual(bot.entity.position, feet);

  bot.entities[1] = {name: 'blaze', id: 1, position: feet.offset(2, 1, 0)};
  await assert.rejects(survey(), error => error.data?.reason === 'fortress_fireline_blocked');
  bot.entity.onGround = false;
  await assert.rejects(survey(), /实踩的下界干地/);
});

test('墙后近处的烈焰人不能证明已经走进要塞', async () => {
  const {bot, ctx} = makeContext('minecraft:the_nether', new Vec3(0, 64, 0));
  bot.entities = {blaze: {name: 'blaze', position: new Vec3(3, 64, 0)}};
  bot.world = {raycast: () => ({name: 'nether_bricks'})};
  await withFakeClock(async ({sleep}) => {
    ctx.sleep = sleep;
    await assert.rejects(skills.raid_fortress.handler({scout_only: true, timeout_s: 10}, ctx));
  });
});

test('远处看见烈焰人时继续侦察，不提前回报路线已到达', async () => {
  const { bot, ctx } = makeContext();
  bot.entities = { blaze: { name: 'blaze', position: new Position(59, 64, 0) } };
  ctx.runSkill = () => assert.fail('侦察不应启动战斗');
  await withFakeClock(async ({sleep}) => {
    ctx.sleep = sleep;
    await assert.rejects(skills.raid_fortress.handler({scout_only: true, radius: 64, timeout_s: 10}, ctx));
  });
});

test('烈焰棒收集与战斗使用相同的背包总目标', async () => {
  const { bot, ctx } = makeContext();
  const blazePosition = new Position(2, 64, 0);
  bot.entities = {
    blaze: { name: 'blaze', position: blazePosition },
  };
  let rods = 5;
  let requested = 0;
  ctx.countItem = () => rods;
  ctx.fightBlaze = async (options) => {
    requested = options.count;
    assert.ok(options.timeout_s > 0 && options.timeout_s <= 10);
    rods = options.count;
    return { status: 'succeeded', detail: '战斗完成' };
  };

  const result = await skills.collect_blaze_rods.handler({ count: 12, timeout_s: 10 }, ctx);
  assert.equal(requested, 12);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(result.data.inventory, { blaze_rod: 12 });
  assert.equal(result.data.target, 12);
  assert.equal(result.data.missing, 0);
});

test('collect_blaze_rods propagates combat retreat instead of reporting success', async () => {
  const { bot, ctx } = makeContext();
  bot.entities = {
    blaze: { name: 'blaze', position: new Position(2, 64, 0), isValid: true },
  };
  const nested = Object.assign(new Error('还差目标；群怪威胁过高，已拉开距离，停止打烈焰人'), {
    data: {reason: 'fortress_approach_required', blaze_combat: {stop: 'crossfire', retreat: 'confirmed', confirmed_hits: 1}},
  });
  ctx.fightBlaze = async () => { throw nested; };

  await assert.rejects(
    skills.collect_blaze_rods.handler({ count: 1, timeout_s: 10 }, ctx),
    error => {
      assert.equal(error, nested);
      assert.equal(error.data.blaze_combat.confirmed_hits, 1);
      assert.equal(error.data.blaze_combat.retreat, 'confirmed');
      assert.equal(error.data.reason, 'fortress_approach_required');
      assert.deepEqual(error.data.inventory, {blaze_rod: 0});
      assert.equal(error.data.missing, 1);
      assert.equal(error.data.patrol.attempted, 0);
      assert.deepEqual(error.data.blaze_evidence, [{dimension:'minecraft:the_nether', position:{x:2,y:64,z:0}}]);
      return true;
    },
  );
  assert.equal(ctx.countItem('blaze_rod'), 0);
});

test('collect_blaze_rods rejects a cached fortress coordinate without a fresh matching block', async () => {
  const { bot, ctx } = makeContext('minecraft:the_nether', new Position(0, 64, 0));
  const fortress = {x: 10, y: 64, z: 0};
  bot.registry.blocksByName = {nether_bricks: {id: 41}};
  bot.findBlocks = ({matching}) => matching === 41 ? [fortress] : [];
  await withFakeClock(async ({sleep}) => {
    ctx.sleep = sleep;
    await assert.rejects(skills.collect_blaze_rods.handler({count: 12, timeout_s: 10}, ctx), error => {
      assert.deepEqual(error.data.fortress_evidence.observed_blocks[0].position, fortress);
      return true;
    });
  });
  const travelTargets = [];
  bot.registry.blocksByName = {};
  bot.findBlocks = () => [];
  bot.blockAt = () => null;
  ctx.travelTo = async (x, y, z) => {
    travelTargets.push({ x, y, z });
    bot.entity.position = new Position(x, y, z);
  };

  await withFakeClock(async ({ sleep }) => {
    ctx.sleep = sleep;
    await assert.rejects(
      skills.collect_blaze_rods.handler({ count: 12, timeout_s: 10 }, ctx),
      (error) => {
        assert.equal(error.data.fortress_evidence.observed_blocks.length, 0);
        assert.equal(error.data.patrol.attempted, 1);
        return /还差 12 根/.test(error.message);
      },
    );
  });
  assert.deepEqual(travelTargets, []);
});

test('collect_blaze_rods visits a recorded fortress only through a verified safe spot', async () => {
  const fortress = { x: 10, y: 64, z: 0 };
  const { bot, ctx } = makeContext('minecraft:the_nether', new Position(0, 64, 0));
  const travelTargets = [];
  bot.registry.blocksByName = { nether_bricks: { id: 41 } };
  bot.findBlocks = ({ matching, maxDistance }) => {
    if (matching !== 41) return [];
    const origin = bot.entity.position;
    return origin.distanceTo(fortress) <= maxDistance ? [fortress] : [];
  };
  bot.blockAt = (position) => {
    if (position.y === 64) return { name: 'nether_bricks', boundingBox: 'block' };
    if (position.y === 65) return { name: 'air', boundingBox: 'empty' };
    return null;
  };
  ctx.travelTo = async (x, y, z) => {
    travelTargets.push({ x, y, z });
    bot.entity.position = new Position(x, y, z);
  };

  await withFakeClock(async ({ sleep }) => {
    ctx.sleep = sleep;
    await assert.rejects(
      skills.collect_blaze_rods.handler({ count: 12, radius: 48, timeout_s: 10 }, ctx),
      (error) => {
        assert.equal(error.data.missing, 12);
        assert.equal(error.data.patrol.budget, 8);
        assert.equal(error.data.patrol.attempted, 1);
        return /还差 12 根/.test(error.message);
      },
    );
  });

  assert.deepEqual(travelTargets, [{ x: 11, y: 65, z: 0 }]);
  assert.notDeepEqual(travelTargets[0], fortress);
});

test('collect_blaze_rods honors cancellation before patrol movement', async () => {
  const { ctx } = makeContext();
  let travels = 0;
  ctx.interrupted = true;
  ctx.travelTo = async () => {
    travels += 1;
  };

  await assert.rejects(
    skills.collect_blaze_rods.handler({ count: 12, timeout_s: 10 }, ctx),
    /被新的指令打断/,
  );
  assert.equal(travels, 0);
});
