import assert from 'node:assert/strict';
import test from 'node:test';
import { Vec3 } from 'vec3';
import WorldSync from 'prismarine-world/src/worldsync.js';

import { directionFromYaw, findGravelWorksite, findObsidianMold, gatherRouteOres, observeNetherPassages, skills, surfaceWoodRoute } from '../skills/gather.js';
import { facingFromYaw } from '../skills/nether.js';
import { scanSurfaceLogs } from '../surface_wood_scan.js';
import { reachableDryGround } from '../dry_footing.js';

test('采矿和建门方向与 Mineflayer lookAt 的四个方位一致', () => {
  for (const [x, z, name] of [[0, -1, 'north'], [-1, 0, 'west'], [0, 1, 'south'], [1, 0, 'east']]) {
    const yaw = Math.atan2(-x, -z);
    assert.deepEqual(directionFromYaw(yaw), {x, z, name});
    assert.deepEqual(facingFromYaw(yaw), {x, z});
  }
});

test('下界巷道止步回执从脚下实测可开挖长度，遇未知地基就停止', () => {
  const bot = {game: {dimension: 'the_nether'}, entity: {position: new Vec3(0.5, 58, 0.5)}, blockAt(p) {
    if (p.x === 3 && p.y === 57 && p.z === 0) return null;
    return {name: 'basalt', boundingBox: 'block'};
  }};
  assert.deepEqual(observeNetherPassages(bot), {origin: {x: 0, y: 58, z: 0}, lengths: {south: 4, west: 4, north: 4, east: 1}});
});

test('远处补木绕过水湾并选择与角色陆地连通的树', async () => {
  const bot = {entity: {position: new Vec3(0, 64, 0)}, blockAt(p) {
    if (p.y !== 63) return {name: 'air', boundingBox: 'empty', skyLight: 15};
    const water = p.x < -8 && p.x > -26 || p.x >= 12 && p.x <= 18 && p.z < 16;
    return water ? {name: 'water', boundingBox: 'empty'} : {name: 'grass_block', boundingBox: 'block'};
  }};
  const far = new Vec3(42, 64, 0);
  const route = await surfaceWoodRoute({bot}, [new Vec3(-34, 64, 0), far]);
  assert.deepEqual(route.target, far);
  assert.ok(route.path.some(p => p.z >= 16));
});

function makeContext({ position = { x: 0, y: 10, z: 0 }, health = 20, blocks = new Map() } = {}) {
  const inventory = {};
  const digs = [];
  const botPosition = new Vec3(position.x, position.y, position.z);
  const bot = {
    entity: { position: botPosition, yaw: 0 },
    health,
    registry: {
      blocksByName: {
        iron_ore: { id: 1, drops: [2] },
        gravel: { id: 6, drops: [7] },
        diamond_ore: { id: 3, drops: [4] },
        deepslate_diamond_ore: { id: 5, drops: [4] },
      },
      items: {
        2: { id: 2, name: 'raw_iron' },
        7: { id: 7, name: 'gravel' },
        8: { id: 8, name: 'flint' },
        4: { id: 4, name: 'diamond' },
      },
    },
    blockAt(point) {
      return blocks.get(`${point.x},${point.y},${point.z}`) || {
        name: 'stone',
        boundingBox: 'block',
        position: new Vec3(point.x, point.y, point.z),
      };
    },
    findBlocks() {
      return [];
    },
    canDigBlock: () => true,
    async dig(block) {
      digs.push({ x: block.position.x, y: block.position.y, z: block.position.z });
      blocks.set(`${block.position.x},${block.position.y},${block.position.z}`, {
        name: 'air',
        boundingBox: 'empty',
        position: block.position,
      });
    },
  };
  const ctx = {
    bot,
    digs,
    inventory,
    blocks,
    registry: bot.registry,
    interrupted: false,
    countItem: (name) => inventory[name] || 0,
    async equipToolFor() {},
    async sleep() {},
    async collectDrops() {
      return { missed: [] };
    },
    async walkOnce(x, y, z) {
      bot.entity.position.x = x;
      bot.entity.position.y = y;
      bot.entity.position.z = z;
      return 'reached';
    },
  };
  return ctx;
}

test('缺粮时在下界按干地约束走到实测蘑菇，随后恢复原寻路设置', async () => {
  const ctx = makeContext({health: 3});
  const target = new Vec3(8, 10, 0);
  const movements = {canDig: true, allowSprinting: true, exclusionAreasStep: []};
  ctx.bot.game = {dimension: 'the_nether'};
  ctx.bot.pathfinder = {movements};
  ctx.registry.blocksByName.red_mushroom = {id: 12, drops: [13]};
  ctx.registry.items[13] = {id: 13, name: 'red_mushroom'};
  ctx.blocks.set('8,10,0', {name: 'red_mushroom', position: target, boundingBox: 'empty'});
  ctx.bot.findBlocks = () => [target];
  ctx.travelToBlock = async point => {
    assert.equal(point, target);
    assert.equal(movements.canDig, false);
    assert.equal(movements.allowSprinting, false);
    ctx.bot.entity.position = new Vec3(7, 10, 0);
    return 'reached';
  };
  ctx.collectDrops = async () => { ctx.inventory.red_mushroom = 1; };
  assert.equal((await skills.mine_collect.handler({block: 'red_mushroom', count: 1}, ctx)).status, 'succeeded');
  assert.equal(movements.canDig, true);
  assert.equal(movements.allowSprinting, true);
});

test('近处埋藏铁矿按支撑面逐步开巷并核对掉落，不走远程寻路', async () => {
  const ctx = makeContext({position: {x: 0.5, y: 10, z: 0.5}});
  const target = new Vec3(8, 10, 0);
  for (const p of [new Vec3(0, 10, 0), new Vec3(0, 11, 0)]) {
    ctx.blocks.set([p.x,p.y,p.z].join(','), {name: 'air', boundingBox: 'empty', position: p});
  }
  ctx.blocks.set('8,10,0', {name: 'iron_ore', boundingBox: 'block', position: target});
  ctx.bot.findBlocks = () => [target];
  ctx.bot.world = {raycast(eye, direction, length) {
    for (let d = 0; d <= length; d += 0.05) {
      const cell = ctx.bot.blockAt(eye.plus(direction.scaled(d)).floored());
      if (cell.boundingBox === 'block') return cell;
    }
    return null;
  }};
  ctx.walkOnce = async (x, y, z) => {
    ctx.bot.entity.position = new Vec3(x + 0.5, y, z + 0.5);
    return 'reached';
  };
  ctx.collectDrops = async () => { ctx.inventory.raw_iron = 1; };
  assert.equal((await skills.mine_collect.handler({block: 'iron_ore', count: 1}, ctx)).status, 'succeeded');
  assert.ok(ctx.bot.entity.position.x > 3);
  assert.deepEqual(ctx.digs.at(-1), {x: 8, y: 10, z: 0});
});

function observedIronWorld(ctx, nameAt) {
  ctx.bot.game = {dimension:'overworld'};
  ctx.bot.blockAt = point => {
    const p=point.floored(), known=ctx.blocks.get([p.x,p.y,p.z].join(','));
    const name=known?.name || nameAt(p);
    if (!name) return null;
    const empty=['air','cave_air','water'].includes(name);
    return {name,position:p,boundingBox:empty?'empty':'block',shapes:empty?[]:[[0,0,0,1,1,1]]};
  };
  ctx.bot.world={raycast:WorldSync.prototype.raycast,getBlock:p=>ctx.bot.blockAt(p)};
}

test('S3 八个远处铁矿共用一份已加载干地，不逐块对着岩壁启动 A*', async () => {
  const ctx=makeContext({position:{x:-33.5,y:54,z:121.5}});
  const points=[[-48,58,135],[-49,59,135],[-48,58,136],[-49,59,136],[-25,66,105],[-24,66,105],[-50,47,130],[-50,47,131]]
    .map(([x,y,z])=>new Vec3(x,y,z));
  const ores=new Set(points.map(p=>p.toString()));
  observedIronWorld(ctx,p=>ores.has(p.toString())?'iron_ore':
    p.x===-34 && p.z===121 && [54,55].includes(p.y)?'cave_air':'bedrock');
  ctx.inventory.raw_iron=3;
  ctx.bot.findBlocks=()=>points;
  ctx.travelToBlock=()=>assert.fail('没有连通立足点，不应发起远程寻路');
  ctx.exploreResource=()=>assert.fail('应把矿区阻塞交还给 S3');
  await assert.rejects(skills.mine_collect.handler({block:'iron_ore',count:24,minimum_count:9,range:64},ctx), e=>{
    assert.equal(e.data.reason,'ore_route_stalled');
    assert.equal(e.data.resource_search.route_scans,1);
    assert.equal(e.data.resource_search.failed_positions.length,8);
    assert.equal(e.data.resource_search.inventory_count,3);
    return true;
  });
  assert.equal(ctx.digs.length,0);
});

test('远处铁矿优先走矿壁旁真实干路，逐步靠近可见面再挖取入包', async () => {
  const ctx=makeContext({position:{x:.5,y:10,z:.5}}), target=new Vec3(24,10,0);
  observedIronWorld(ctx,p=>p.equals(target)?'iron_ore':
    p.z===0 && p.x>=0 && p.x<24 && p.y>=10 && p.y<=12?'cave_air':'stone');
  ctx.bot.findBlocks=()=>ctx.bot.blockAt(target).name==='iron_ore'?[target]:[];
  ctx.travelToBlock=()=>assert.fail('应走已确认的巷道');
  let walked=0;
  ctx.walkOnce=async(x,y,z)=>{
    const at=new Vec3(x,y,z);
    assert.equal(at.distanceTo(ctx.bot.entity.position.floored()),1);
    assert.equal(ctx.bot.blockAt(at).name,'cave_air');
    ctx.bot.entity.position=at.offset(.5,0,.5);
    walked++;
    return 'reached';
  };
  ctx.collectDrops=async()=>{assert.deepEqual(ctx.digs,[{x:24,y:10,z:0}]);ctx.inventory.raw_iron=1;return {};};
  assert.equal((await skills.mine_collect.handler({block:'iron_ore',count:1,range:64},ctx)).status,'succeeded');
  assert.ok(walked>=20);
});

test('bulk iron accepts the explicit minimum after a finite search, while the strict target still fails', async () => {
  for (const soft of [true, false]) {
    const ctx = makeContext();
    const position = new Vec3(1, 10, 0);
    ctx.blocks.set('1,10,0', { name: 'iron_ore', position, boundingBox: 'block' });
    ctx.bot.findBlocks = () => ctx.blocks.get('1,10,0').name === 'iron_ore' ? [position] : [];
    ctx.collectDrops = async () => { ctx.inventory.raw_iron = 1; };
    const call = skills.mine_collect.handler({ block: 'iron_ore', count: 8, ...(soft ? { minimum_count: 1 } : {}) }, ctx);
    if (soft) {
      const result = await call;
      assert.equal(result.status, 'succeeded');
      assert.equal(result.data.reserve_met, false);
      assert.equal(result.data.inventory_count, 1);
    } else await assert.rejects(call, /还差/);
  }
});

test('粗铁达到最低库存后顺手挖近矿，不再为储备远行', async () => {
  const ctx = makeContext();
  ctx.inventory.raw_iron = 8;
  const veins = [1, 2, 24].map(x => new Vec3(x, 10, 0));
  for (const position of veins) {
    ctx.blocks.set(`${position.x},10,0`, { name: 'iron_ore', position, boundingBox: 'block' });
  }
  ctx.bot.findBlocks = () => veins.filter(p => ctx.bot.blockAt(p).name === 'iron_ore');
  ctx.collectDrops = async () => { ctx.inventory.raw_iron++; };
  ctx.travelToBlock = async () => assert.fail('满足最低库存后不应向远处矿点寻路');
  ctx.exploreResource = async () => assert.fail('满足最低库存后不应换区');
  const args = { block: 'iron_ore', count: 24, minimum_count: 9 };
  for (let attempt = 0; attempt < 2; attempt++) {
    const result = await skills.mine_collect.handler(args, ctx);
    assert.equal(result.status, 'succeeded');
    assert.equal(result.data.inventory_count, 10);
    assert.equal(result.data.reserve_met, false);
  }
  assert.deepEqual(ctx.digs.map(p => p.x), [1, 2]);
});

test('换区采矿排除之前低氧的矿点，继续采集其他候选', async () => {
  const ctx = makeContext({ position: { x: 20, y: 10, z: 0 } });
  const dangerous = new Vec3(0, 10, 0), safe = new Vec3(21, 10, 0);
  for (const position of [dangerous, safe]) ctx.blocks.set(`${position.x},10,0`, { name: 'iron_ore', position, boundingBox: 'block' });
  ctx.bot.findBlocks = () => [dangerous, safe];
  ctx.collectDrops = async () => { ctx.inventory.raw_iron = 1; };
  const result = await skills.mine_collect.handler({ block: 'iron_ore', count: 1, avoid_positions: [{ x: 0, y: 10, z: 0 }] }, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(ctx.digs, [{ x: 21, y: 10, z: 0 }]);
});

test('wood_log collects mixed available species and verifies their combined actual drops', async () => {
  const ctx = makeContext();
  for (const [index, name] of ['spruce_log', 'birch_log'].entries()) {
    ctx.registry.blocksByName[name] = { id: 20 + index, name, drops: [40 + index] };
    ctx.registry.items[40 + index] = { id: 40 + index, name };
    ctx.blocks.set(`${index},10,0`, { name, position: new Vec3(index, 10, 0), boundingBox: 'block' });
  }
  ctx.bot.findBlocks = ({ matching, maxDistance }) => {
    assert.deepEqual(matching, [20, 21]);
    assert.equal(maxDistance, 128);
    return [new Vec3(0, 10, 0), new Vec3(1, 10, 0)];
  };
  ctx.collectDrops = async (_range, name) => { ctx.inventory[name] = (ctx.inventory[name] || 0) + 1; };
  const result = await skills.mine_collect.handler({ block: 'wood_log', count: 2, range: 128 }, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(ctx.inventory, { spruce_log: 1, birch_log: 1 });
  assert.equal(ctx.digs.length, 2);
});

test('普通采木绕过已走不到的树干，不再对同一棵树的每层发起寻路', async () => {
  const ctx = makeContext({position: {x: 0.5, y: 10, z: 0.5}});
  ctx.registry.blocksByName.oak_log = {id: 20, name: 'oak_log', drops: [40]};
  ctx.registry.items[40] = {id: 40, name: 'oak_log'};
  const trunk = [10, 11, 12].map(y => new Vec3(8, y, 0));
  const next = new Vec3(12, 10, 0);
  const positions = [...trunk, next];
  for (const p of positions) ctx.blocks.set(`${p.x},${p.y},${p.z}`, {name: 'oak_log', position: p, boundingBox: 'block'});
  ctx.bot.findBlocks = () => positions;
  const attempted = [];
  ctx.travelToBlock = async p => {
    attempted.push(p);
    if (p.x === trunk[0].x) return 'unreachable';
    ctx.bot.entity.position = p.offset(0.5, 0, 1.5);
    return 'reached';
  };
  ctx.collectDrops = async () => { ctx.inventory.oak_log = 1; };
  const result = await skills.mine_collect.handler({block: 'wood_log', count: 1, range: 64}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(attempted, [trunk[0], next]);
  assert.deepEqual(ctx.digs, [{x: 12, y: 10, z: 0}]);
});

test('iron search accepts deepslate iron even above zero and counts raw iron', async () => {
  const ctx = makeContext();
  ctx.registry.blocksByName.deepslate_iron_ore = { id: 20, drops: [2] };
  ctx.blocks.set('0,10,0', { name: 'deepslate_iron_ore', position: new Vec3(0, 10, 0), boundingBox: 'block' });
  ctx.bot.findBlocks = ({ matching }) => { assert.deepEqual(matching, [1, 20]); return [new Vec3(0, 10, 0)]; };
  ctx.collectDrops = async (_range, name) => { assert.equal(name, 'raw_iron'); ctx.inventory.raw_iron = 1; };
  assert.equal((await skills.mine_collect.handler({ block: 'iron_ore', count: 1 }, ctx)).status, 'succeeded');
});

test('脚底五格以上的近处树干可从眼高触及，不为采木寻找悬空站位', async () => {
  const ctx = makeContext({position: {x: 0.5, y: 65, z: 0.5}});
  const position = new Vec3(0, 70, 0);
  ctx.registry.blocksByName.oak_log = {id: 20, name: 'oak_log', drops: [40]};
  ctx.registry.items[40] = {id: 40, name: 'oak_log'};
  ctx.blocks.set('0,70,0', {name: 'oak_log', position, boundingBox: 'block'});
  ctx.bot.findBlocks = () => [position];
  ctx.bot.canSeeBlock = () => true;
  ctx.travelToBlock = async () => assert.fail('已经够到树干，不需要寻路');
  ctx.collectDrops = async () => { ctx.inventory.oak_log = 1; };
  const result = await skills.mine_collect.handler({block: 'wood_log', count: 1, surface_wood: true}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(ctx.digs, [{x: 0, y: 70, z: 0}]);
});

test('地表原木拾取禁止垫高，任何退出方式都恢复寻路设置', async () => {
  for (const outcome of ['picked', 'unreachable', 'cancelled', 'error']) {
    const ctx = makeContext({position: {x: 0.5, y: 65, z: 0.5}});
    const trunk = new Vec3(0, 70, 0);
    ctx.registry.blocksByName.oak_log = {id: 20, name: 'oak_log', drops: [40]};
    ctx.registry.items[40] = {id: 40, name: 'oak_log'};
    ctx.blocks.set('0,70,0', {name: 'oak_log', position: trunk, boundingBox: 'block'});
    ctx.bot.findBlocks = () => [trunk];
    ctx.bot.canSeeBlock = () => true;
    const original = {canDig: true, allow1by1towers: true, allowParkour: true,
      maxDropDown: 4, infiniteLiquidDropdownDistance: true, exclusionAreasStep: [], scafoldingBlocks: [1, 2]};
    const movements = {...original};
    ctx.bot.pathfinder = {movements, tickTimeout: 40};
    ctx.collectDrops = async (_range, name) => {
      assert.equal(name, 'oak_log');
      assert.equal(movements.allow1by1towers, false);
      assert.equal(movements.canDig, false);
      assert.equal(movements.allowParkour, false);
      assert.deepEqual(movements.scafoldingBlocks, []);
      if (outcome === 'picked') ctx.inventory.oak_log = 1;
      if (outcome === 'cancelled') ctx.interrupted = true;
      if (outcome === 'error') throw new Error('掉落物拾取异常');
      return {missed: outcome === 'picked' ? [] : ['oak_log']};
    };

    const action = skills.mine_collect.handler({block: 'wood_log', count: 1, surface_wood: true}, ctx);
    if (outcome === 'picked') {
      assert.equal((await action).status, 'succeeded');
      assert.equal(ctx.inventory.oak_log, 1);
    } else if (outcome === 'unreachable') {
      await assert.rejects(action, error => error.data?.reason === 'resource_uncollected' &&
        error.data.resource_search.inventory_count === 0);
    } else if (outcome === 'cancelled') {
      await assert.rejects(action, /挖矿被取消/);
    } else {
      await assert.rejects(action, /掉落物拾取异常/);
    }
    assert.deepEqual(movements, original);
    assert.equal(movements.scafoldingBlocks, original.scafoldingBlocks);
    assert.equal(ctx.bot.pathfinder.tickTimeout, 40);
  }
});

for (const [firstX, range] of [[6, 64], [6, 128], [30, 128]]) test(`地表原木搜索 ${range} 格，起点距树 ${firstX} 格时三次无进展只扫描一次`, async () => {
  const ctx = makeContext({position: {x: 0.5, y: 64, z: 0.5}});
  ctx.registry.blocksByName.oak_log = {id: 20, name: 'oak_log', drops: [40]};
  ctx.registry.items[40] = {id: 40, name: 'oak_log'};
  const trees = Array.from({length: 8}, (_, i) => new Vec3(firstX + i, 64, 0));
  for (const p of trees) {
    ctx.blocks.set([p.x,p.y,p.z].join(','), {name: 'oak_log', position: p, boundingBox: 'block', skyLight: 15});
    ctx.blocks.set([p.x,p.y,p.z + 1].join(','), {name: 'air', boundingBox: 'empty', skyLight: 15});
  }
  let scans = 0;
  ctx.bot.findBlocks = () => { scans++; return trees; };
  const progress = [];
  ctx.reportProgress = (phase, detail, value, data) => progress.push({phase, data});
  ctx.travelToBlock = async () => {
    assert.ok(firstX < 24, '远处干路已确认不通，不应再长途直走');
    return 'unreachable';
  };
  await assert.rejects(skills.mine_collect.handler({block: 'wood_log', count: 1, range, surface_wood: true}, ctx),
    error => {
      assert.match(error.message, /试了 3 个目标/);
      assert.equal(error.data.reason, 'surface_route_stalled');
      const failed = trees.slice(0, 3).map(({x, y, z}) => ({x, y, z}));
      assert.deepEqual(error.data.resource_search, {resource: 'wood_log', origin: {x: 0.5, y: 64, z: 0.5},
        range, attempted: 3, failed_positions: failed, inventory_count: 0});
      assert.deepEqual(error.data.surface_trunk, failed.at(-1));
      return true;
    });
  assert.equal(scans, 1);
  const stalled = progress.filter(e => e.phase === 'search_stalled');
  assert.deepEqual(stalled.map(e => e.data), range === 64 ? [{resource:'wood_log', failed_targets:2}] : []);
  if (stalled.length) assert.equal(progress.slice(0, progress.indexOf(stalled[0])).filter(e => e.phase === 'searching').length, 2);
  assert.deepEqual(ctx.digs, []);
});

test('无地表候选时回报本次搜索范围与原点', async () => {
  const origin = {x: 9.5, y: 64, z: 18.5};
  const ctx = makeContext({position: origin});
  ctx.registry.blocksByName.oak_log = {id: 20, name: 'oak_log', drops: [40]};
  ctx.registry.items[40] = {id: 40, name: 'oak_log'};
  await assert.rejects(skills.mine_collect.handler({block: 'wood_log', count: 1, range: 64, surface_wood: true}, ctx),
    error => {
      assert.deepEqual(error.data, {reason: 'resource_not_found', resource_search: {
        resource: 'wood_log', origin, range: 64, attempted: 0, failed_positions: [], inventory_count: 0,
      }});
      return true;
    });
});

test('地表补木先过滤深层和无天空光的原木，同一不可达树干只走一次', async () => {
  const ctx = makeContext({ position: { x: 0, y: 68, z: 0 } });
  ctx.registry.blocksByName.oak_log = { id: 20, name: 'oak_log', drops: [40] };
  ctx.registry.items[40] = { id: 40, name: 'oak_log' };
  const logs = [[0, -1], [1, 67], [12, 69], [12, 70], [93, 63]].map(([x, y]) => {
    const position = new Vec3(x, y, 0);
    const log = { name: 'oak_log', position, boundingBox: 'block' };
    ctx.blocks.set(`${x},${y},0`, log);
    ctx.blocks.set(`${x},${y},1`, { skyLight: x === 1 ? 0 : 14 });
    return log;
  });
  const islandTree = { name: 'oak_log', position: new Vec3(0, 68, 60), boundingBox: 'block' };
  logs.push(islandTree);
  ctx.blocks.set('0,68,60', islandTree);
  ctx.blocks.set('0,68,61', { skyLight: 15 });
  ctx.bot.findBlocks = ({ useExtraInfo }) => logs.filter(useExtraInfo).map(block => block.position);
  const visits = [];
  const waypoints = [];
  for (const x of [16, 24, 32, 36, 48, 60, 64, 72, 80, 84]) {
    for (const y of [68, 69]) {
      ctx.blocks.set(`${x},${y},0`, { name: 'air', boundingBox: 'empty', skyLight: 15, position: new Vec3(x, y, 0) });
    }
  }
  const walk = ctx.walkOnce;
  ctx.walkOnce = async (...args) => { waypoints.push(args[0]); return walk(...args); };
  ctx.travelToBlock = async position => {
    visits.push(position.x);
    if (position.x !== 93) return 'unreachable';
    ctx.bot.entity.position = position.offset(0, 0, 1);
    return 'reached';
  };
  ctx.collectDrops = async () => { ctx.inventory.oak_log = 1; };
  const result = await skills.mine_collect.handler({ block: 'wood_log', count: 1, range: 128, surface_wood: true }, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(visits, [12, 93]);
  assert.deepEqual(waypoints, [16, 32, 48, 64, 80]);
  assert.equal(ctx.inventory.oak_log, 1);
});

test('移动后重新扫描原木，在同一立足点跳过批次里已经消失的原木', async () => {
  const ctx = makeContext({position: {x: 0.5, y: 64, z: 0.5}});
  ctx.registry.blocksByName.oak_log = {id: 20, name: 'oak_log', drops: [40]};
  ctx.registry.items[40] = {id: 40, name: 'oak_log'};
  const logs = [1, 2, 41, 42, 43].map(x => new Vec3(x, 64, 0));
  for (const p of logs) {
    ctx.blocks.set(`${p.x},64,0`, {name: 'oak_log', position: p, boundingBox: 'block'});
    ctx.blocks.set(`${p.x},64,1`, {name: 'air', skyLight: 15, boundingBox: 'empty'});
  }
  const scans = [];
  ctx.bot.findBlocks = () => {
    const x = ctx.bot.entity.position.x;
    scans.push(x);
    return logs.filter(p => Math.abs(p.x - x) < 8 && ctx.bot.blockAt(p).name === 'oak_log');
  };
  ctx.collectDrops = async () => {
    ctx.inventory.oak_log = (ctx.inventory.oak_log || 0) + 1;
    if (ctx.inventory.oak_log === 1) ctx.bot.entity.position.x = 40.5;
    if (ctx.inventory.oak_log === 2) ctx.blocks.set('42,64,0', {name: 'air', boundingBox: 'empty'});
  };
  const result = await skills.mine_collect.handler({block: 'wood_log', count: 3, range: 128, surface_wood: true}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(scans, [0.5, 40.5]);
  assert.deepEqual(ctx.digs.map(p => p.x), [1, 41, 43]);
  assert.equal(ctx.inventory.oak_log, 3);
});

test('分批搜索只从已加载区块取符合半径与高度的原木', async () => {
  const Chunk = (await import('prismarine-chunk')).default('1.21.1');
  const registry = (await import('prismarine-registry')).default('1.21.1');
  const column = new Chunk();
  const oak = registry.blocksByName.oak_log;
  for (const y of [30, 64, 67, 69, 120]) column.setBlockStateId(new Vec3(15, y, 0), oak.minStateId);
  const bot = { entity: { position: new Vec3(0, 68, 0) }, world: {
    getColumn: (x, z) => x === -1 && z === 0 ? column : null,
  } };
  const found = await scanSurfaceLogs(bot, [oak], 64, 1, 68, p => p.y < 69, () => {});
  assert.deepEqual(found, [new Vec3(-1, 67, 0)]);
  assert.deepEqual(await scanSurfaceLogs(bot, [oak], 2, 10, 68, () => true, () => {}), [
    new Vec3(-1, 67, 0), new Vec3(-1, 69, 0),
  ]);
});

test('128 格扫描找到足量原木后只访问仍可能有更近原木的区块', async () => {
  const Chunk = (await import('prismarine-chunk')).default('1.21.1');
  const oak = (await import('prismarine-registry')).default('1.21.1').blocksByName.oak_log;
  const column = new Chunk();
  const nearby = new Vec3(8, 64, 9);
  column.setBlockStateId(nearby, oak.minStateId);
  const seen = [];
  const bot = {entity: {position: new Vec3(8, 64, 8)}, world: {getColumn(x, z) {
    seen.push([x, z]);
    return x === 0 && z === 0 ? column : null;
  }}};
  const logs = await scanSurfaceLogs(bot, [oak], 128, 1, 64, () => true, () => {});
  assert.deepEqual(logs, [nearby]);
  assert.deepEqual(seen, [[0, 0]]);
});

test('地表宽搜落空时只报告已加载的远树方向，保留零采集结果', async () => {
  const Chunk = (await import('prismarine-chunk')).default('1.21.1');
  const registry = (await import('prismarine-registry')).default('1.21.1');
  const ctx = makeContext({position: {x: 0.5, y: 64, z: 0.5}});
  const column = new Chunk();
  const oak = registry.blocksByName.oak_log;
  ctx.registry.blocksByName.oak_log = oak;
  ctx.bot.game = {dimension: 'overworld'};
  ctx.bot.time = {isDay: true};
  ctx.bot.world = {getColumn: (x, z) => x === 8 && z === 0 ? column : null};
  column.setBlockStateId(new Vec3(3, 64, 0), oak.minStateId);
  ctx.blocks.set('131,64,1', {name: 'air', skyLight: 15, boundingBox: 'empty'});

  const args = {block: 'wood_log', count: 1, range: 128, surface_wood: true};
  await assert.rejects(skills.mine_collect.handler(args, ctx), error => {
    assert.equal(error.data.reason, 'resource_not_found');
    assert.deepEqual(error.data.resource_search.frontier_trunk, {x: 131, y: 64, z: 0});
    assert.equal(error.data.resource_search.inventory_count, 0);
    return true;
  });
  ctx.bot.time.isDay = false;
  await assert.rejects(skills.mine_collect.handler(args, ctx), error => {
    assert.equal(error.data.resource_search.frontier_trunk, undefined);
    return true;
  });
  assert.deepEqual(ctx.digs, []);
});

test('密集原木搜索期间事件循环可接收取消', async () => {
  const section = { palette: [1], get: () => 1 };
  const column = { minY: -64, sections: Array(24).fill(section) };
  const bot = { entity: { position: new Vec3(0, 68, 0) }, world: { getColumn: () => column } };
  let cancelled = false;
  const cancel = setImmediate(() => { cancelled = true; });
  try {
    const search = scanSurfaceLogs(bot, [{ minStateId: 1, maxStateId: 1 }], 128, 16, 68,
      () => false, () => { if (cancelled) throw new Error('已取消'); });
    await assert.rejects(search, /已取消/);
  } finally {
    clearImmediate(cancel);
  }
});

test('无原木的已加载区块和空区块扫描期间也能处理事件，并返回完整空结果', async () => {
  const section = {palette:[0], get() { assert.fail('无匹配调色板无需逐块解码'); }};
  const column = {minY:-64, sections:Array(24).fill(section)};
  let firstQueryAt = null, visited = 0;
  const bot = {entity:{position:new Vec3(8, 64, 8)}, world:{getColumn(x, z) {
    visited++;
    return (x + z) % 2 === 0 ? column : null;
  }}};
  const query = setImmediate(() => { firstQueryAt = visited; });
  try {
    const found = await scanSurfaceLogs(bot, [{minStateId:1,maxStateId:1}], 64, 128, 64, () => true, () => {});
    assert.deepEqual(found, []);
    assert.ok(firstQueryAt > 0 && firstQueryAt <= 16 && firstQueryAt < visited);
  } finally {
    clearImmediate(query);
  }
});

test('mining does not destroy ore when held tool cannot harvest its drop', async () => {
  const ctx = makeContext();
  ctx.blocks.set('0,10,0', { name: 'iron_ore', position: new Vec3(0, 10, 0), boundingBox: 'block', canHarvest: () => false });
  ctx.bot.findBlocks = () => [new Vec3(0, 10, 0)];
  await assert.rejects(skills.mine_collect.handler({ block: 'iron_ore', count: 1 }, ctx), /工具不能采得/);
  assert.equal(ctx.digs.length, 0);
});

test('徒手清普通石头能开出逃生台阶并确认高度', async () => {
  const ctx = makeContext();
  const read = ctx.bot.blockAt;
  ctx.bot.blockAt = p => ({...read(p), canHarvest: () => false});
  const result = await skills.strip_mine.handler({rise: 1, direction: 'east', clear_by_hand: true}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.bot.entity.position.y, 11);
  assert.ok(ctx.digs.length > 0);
});

test('水平开巷保留挡住上方含水层的顶板', async () => {
  const ctx = makeContext({position: {x: 91, y: 52, z: 23}});
  ctx.blocks.set('91,55,23', {name: 'water', position: new Vec3(91, 55, 23), boundingBox: 'empty'});
  await assert.rejects(skills.strip_mine.handler({direction: 'west', length: 8, branches: 0, torchInterval: 0}, ctx), /开挖会暴露/);
  assert.ok(!ctx.digs.some(p => p.x === 91 && p.y === 54 && p.z === 23));
  assert.equal(ctx.bot.entity.position.y, 52);
});

test('低顶横移能从含水顶板下通过，逐格确认干地', async () => {
  const ctx = makeContext({position: {x: 91, y: 52, z: 23}});
  ctx.bot.game = {dimension: 'overworld'};
  for (const y of [52, 53]) {
    ctx.blocks.set(`91,${y},23`, {name: 'air', position: new Vec3(91, y, 23), boundingBox: 'empty'});
  }
  ctx.blocks.set('91,55,23', {name: 'water', position: new Vec3(91, 55, 23), boundingBox: 'empty'});
  const action = {direction: 'west', length: 2, branches: 0, torchInterval: 0, keep_roof: true};
  assert.equal((await skills.strip_mine.handler(action, ctx)).status, 'succeeded');
  assert.deepEqual(ctx.bot.entity.position, new Vec3(89, 52, 23));
  assert.ok(ctx.digs.every(p => p.y < 54));
  ctx.blocks.set('88,51,23', {name: 'air', position: new Vec3(88, 51, 23), boundingBox: 'empty'});
  await assert.rejects(skills.strip_mine.handler(action, ctx), /缺少安全支撑/);
  assert.deepEqual(ctx.bot.entity.position, new Vec3(89, 52, 23));
});

test('下界开巷保留岩浆下的顶板，接触开口的岩浆仍会阻止前进', async () => {
  const ctx = makeContext();
  ctx.bot.game = {dimension: 'the_nether'};
  const blockAt = ctx.bot.blockAt;
  ctx.bot.blockAt = point => {
    const block = blockAt(point);
    return block.name === 'stone' ? {...block, name: 'basalt', canHarvest: () => false} : block;
  };
  for (const y of [10, 11]) {
    ctx.blocks.set(`0,${y},0`, {name: 'air', position: new Vec3(0, y, 0), boundingBox: 'empty'});
  }
  ctx.blocks.set('1,13,0', {name: 'lava', position: new Vec3(1, 13, 0), boundingBox: 'empty'});
  const action = {direction: 'east', length: 1, branches: 0, torchInterval: 0};
  await assert.rejects(skills.strip_mine.handler(action, ctx), /工具不能采得/);
  assert.equal((await skills.strip_mine.handler({...action, clear_by_hand: true}, ctx)).status, 'succeeded');
  assert.deepEqual(ctx.bot.entity.position, new Vec3(1, 10, 0));
  assert.ok(ctx.digs.every(p => p.y < 12));
  ctx.blocks.set('2,12,0', {name: 'lava', position: new Vec3(2, 12, 0), boundingBox: 'empty'});
  await assert.rejects(skills.strip_mine.handler(action, ctx), /缺少安全支撑或开挖会暴露危险/);
  assert.deepEqual(ctx.bot.entity.position, new Vec3(1, 10, 0));
});

test('用石镐开台阶，把唯一的铁镐留给确实需要铁镐的矿石', async () => {
  const ctx = makeContext();
  const iron = {name: 'iron_pickaxe', type: 81, slot: 36, maxDurability: 250, durabilityUsed: 127};
  const stone = {name: 'stone_pickaxe', type: 80, slot: 37};
  ctx.bot.heldItem = iron;
  ctx.bot.inventory = {items: () => [iron, stone]};
  ctx.bot.equip = async item => { ctx.bot.heldItem = item; };
  ctx.equipToolFor = async () => { ctx.bot.heldItem = iron; };
  const read = ctx.bot.blockAt, dig = ctx.bot.dig;
  ctx.bot.blockAt = p => ({...read(p), canHarvest: type => type === iron.type || type === stone.type});
  const used = [];
  ctx.bot.dig = async b => { used.push([b.name, ctx.bot.heldItem.name]); await dig(b); };
  ctx.blocks.set('1,12,0', {name: 'diamond_ore', position: new Vec3(1, 12, 0), boundingBox: 'block'});
  assert.equal((await skills.strip_mine.handler({rise: 1, direction: 'east'}, ctx)).status, 'succeeded');
  assert.ok(used.some(([name, tool]) => name === 'diamond_ore' && tool === 'iron_pickaxe'));
  assert.ok(used.some(([name]) => name === 'stone'));
  assert.ok(used.every(([name, tool]) => name !== 'stone' || tool === 'stone_pickaxe'));
});

test('下界狭窄台阶先垫实有掉落风险的侧边，再确认上行', async () => {
  const ctx = makeContext();
  ctx.bot.game = {dimension: 'the_nether'};
  ctx.inventory.cobblestone = 4;
  for (const y of [8, 9, 10, 11]) {
    ctx.blocks.set(`1,${y},-1`, {name: 'air', position: new Vec3(1, y, -1), boundingBox: 'empty'});
  }
  const placed = [];
  ctx.placeBlock = async ({x, y, z, block}) => {
    placed.push([x, y, z]);
    ctx.inventory.cobblestone--;
    ctx.blocks.set(`${x},${y},${z}`, {name: block, position: new Vec3(x, y, z), boundingBox: 'block'});
  };
  assert.equal((await skills.strip_mine.handler({rise: 1, direction: 'east', fill_gaps: true}, ctx)).status, 'succeeded');
  assert.deepEqual(placed, [[1, 10, -1]]);
  assert.deepEqual(ctx.bot.entity.position, new Vec3(1, 11, 0));
});

test('下界下探前没有观察到低处干地时保留脚下支撑', async () => {
  const ctx = makeContext();
  ctx.bot.game = {dimension: 'the_nether'};
  await assert.rejects(skills.strip_mine.handler({shaft: 6, require_exit_bank: true}, ctx),
    error => error.data?.reason === 'no_exit_bank');
  assert.equal(ctx.digs.length, 0);
  assert.equal(ctx.bot.entity.position.y, 10);
});

test('上行台阶逐层验证站位，头顶有沙砾时不挖', async () => {
  const ctx = makeContext();
  const result = await skills.strip_mine.handler({rise: 3, direction: 'east'}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(ctx.bot.entity.position, new Vec3(3, 13, 0));
  const detour = makeContext();
  detour.blocks.set('0,13,0', {name: 'gravel', position: new Vec3(0, 13, 0), boundingBox: 'block'});
  assert.equal((await skills.strip_mine.handler({rise: 1, direction: 'east'}, detour)).status, 'succeeded');
  assert.deepEqual(detour.bot.entity.position, new Vec3(2, 11, 0));
  assert.ok(!detour.digs.some(p => p.x === 0 && p.y === 12 && p.z === 0));
  const blocked = makeContext();
  blocked.blocks.set('0,13,0', {name: 'gravel', position: new Vec3(0, 13, 0), boundingBox: 'block'});
  for (const [x, z] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
    blocked.blocks.set(`${x},9,${z}`, {name: 'air', position: new Vec3(x, 9, z), boundingBox: 'empty'});
  }
  await assert.rejects(skills.strip_mine.handler({rise: 1, direction: 'east'}, blocked), error => {
    assert.match(error.message, /未找到有支撑/);
    assert.equal(error.data.reason, 'no_safe_ascent');
    assert.equal(error.data.phase, 'safe_stop');
    return true;
  });
  assert.equal(blocked.digs.length, 0);
});

test('分两段下矿，转身后仍能沿有净空的原台阶步行返回', async () => {
  const ctx = makeContext();
  const start = ctx.bot.entity.position.clone();
  for (const dy of [0, 1]) {
    const p = start.offset(0, dy, 0);
    ctx.blocks.set([p.x, p.y, p.z].join(','), {name: 'air', boundingBox: 'empty', position: p});
  }
  for (const yaw of [0, Math.PI]) {
    ctx.bot.entity.yaw = yaw;
    const result = await skills.strip_mine.handler({shaft: 3, length: 0, torchInterval: 0}, ctx);
    assert.equal(result.status, 'succeeded');
  }
  assert.equal(ctx.bot.entity.position.y, start.y - 6);
  const {points} = await reachableDryGround(ctx, 150, 12);
  assert.ok(points.some(p => p.equals(start)));
});

test('上行先查可走出的方向，转向后保留整片含水顶板', async () => {
  const ctx = makeContext();
  ctx.bot.game = {dimension: 'overworld'};
  for (let x = -8; x <= 1; x++) {
    for (let z = -8; z <= 8; z++) {
      const p = new Vec3(x, 13, z);
      ctx.blocks.set([p.x, p.y, p.z].join(','), {name: 'water', boundingBox: 'empty', position: p});
    }
  }
  const outcome = await skills.strip_mine.handler({rise: 1, direction: 'west'}, ctx);
  assert.equal(outcome.status, 'succeeded');
  assert.ok(ctx.bot.entity.position.x >= 2 && ctx.bot.entity.position.y === 11);
  assert.ok(ctx.digs.every(p => p.y < 12 || p.x >= 2));
});

test('补圆石时保留支撑沙砾的普通石头', async () => {
  const ctx = makeContext();
  const stone = new Vec3(1, 10, 0);
  ctx.registry.blocksByName.stone = {id: 9, drops: [10]};
  ctx.registry.items[10] = {id: 10, name: 'cobblestone'};
  ctx.blocks.set('1,11,0', {name: 'gravel', position: stone.offset(0, 1, 0), boundingBox: 'block'});
  ctx.bot.findBlocks = () => [stone];
  await assert.rejects(skills.mine_collect.handler({block: 'stone', count: 3}, ctx), /不稳定顶板/);
  assert.deepEqual(ctx.digs, []);
});

test('采矿不挖悬空的脚下支撑，结束后还原寻路落差设置', async () => {
  const ctx = makeContext();
  const ore = new Vec3(0, 9, 0);
  ctx.blocks.set('0,9,0', {name: 'iron_ore', position: ore, boundingBox: 'block'});
  ctx.blocks.set('0,8,0', {name: 'cave_air', position: ore.offset(0,-1,0), boundingBox: 'empty'});
  const movements = {maxDropDown: 4, infiniteLiquidDropdownDistance: true, allowParkour: true};
  ctx.bot.pathfinder = {movements};
  ctx.bot.findBlocks = () => {
    assert.equal(movements.maxDropDown, 2);
    assert.equal(movements.infiniteLiquidDropdownDistance, false);
    assert.equal(movements.allowParkour, false);
    return [ore];
  };
  await assert.rejects(skills.mine_collect.handler({block: 'iron_ore', count: 1}, ctx), /脚下支撑/);
  assert.deepEqual(ctx.digs, []);
  assert.equal(movements.maxDropDown, 4);
  assert.equal(movements.infiniteLiquidDropdownDistance, true);
  assert.equal(movements.allowParkour, true);
});

test('铁镐损坏后保留已采钻石，直接返回补镐而不再走向远矿', async () => {
  const ctx = makeContext();
  ctx.inventory.diamond = 2;
  const near = new Vec3(1, 10, 0), far = new Vec3(12, 10, 0);
  for (const position of [near, far]) {
    ctx.blocks.set(`${position.x},10,0`, {name: 'deepslate_diamond_ore', position, canHarvest: () => false});
  }
  ctx.bot.findBlocks = () => [near, far];
  ctx.travelToBlock = async () => assert.fail('缺少采钻石工具时不应前往另一处矿点');
  await assert.rejects(skills.mine_collect.handler({block: 'diamond_ore', count: 3}, ctx), /工具不能采得/);
  assert.equal(ctx.countItem('diamond'), 2);
  assert.equal(ctx.digs.length, 0);
});

test('mine_collect stops after a dig is interrupted and does not continue collection', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const orePosition = new Vec3(0, 0, 0);
  ctx.bot.findBlocks = () => [orePosition];
  ctx.blocks.set('0,0,0', {
    name: 'iron_ore',
    boundingBox: 'block',
    position: orePosition,
  });
  ctx.bot.dig = async (block) => {
    ctx.digs.push({ x: block.position.x, y: block.position.y, z: block.position.z });
    ctx.interrupted = true;
  };

  await assert.rejects(
    skills.mine_collect.handler({ block: 'iron_ore', count: 1 }, ctx),
    /挖矿被取消/,
  );
  assert.equal(ctx.digs.length, 1);
  assert.equal(ctx.countItem('raw_iron'), 0);
});

test('mine_collect reports success only after the requested drops enter inventory', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const orePosition = new Vec3(0, 0, 0);
  ctx.bot.findBlocks = () => [orePosition];
  ctx.blocks.set('0,0,0', {
    name: 'iron_ore',
    boundingBox: 'block',
    position: orePosition,
  });
  ctx.collectDrops = async () => {
    ctx.inventory.raw_iron = (ctx.inventory.raw_iron || 0) + 1;
    return { missed: [] };
  };

  const result = await skills.mine_collect.handler({ block: 'iron_ore', count: 1 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('raw_iron'), 1);
  assert.match(result.detail, /获得 1 个/);
});

test('mine_collect searches from a new position when the first area has no ore', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const orePosition = new Vec3(10, 0, 0);
  ctx.blocks.set('10,0,0', { name: 'iron_ore', boundingBox: 'block', position: orePosition });
  let explorationSteps = 0;
  ctx.bot.findBlocks = () => explorationSteps ? [orePosition] : [];
  ctx.exploreResource = async () => {
    explorationSteps += 1;
    ctx.bot.entity.position.x = 10;
    return 'reached';
  };
  ctx.collectDrops = async () => {
    ctx.inventory.raw_iron = 1;
    return { missed: [] };
  };

  const result = await skills.mine_collect.handler({ block: 'iron_ore', count: 1 }, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(explorationSteps, 1);
  assert.equal(ctx.countItem('raw_iron'), 1);
});

test('mine_collect skips unreachable ore and explores for a replacement in the same action', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const blocked = new Vec3(8, 0, 0);
  const found = new Vec3(20, 0, 0);
  for (const p of [blocked, found]) ctx.blocks.set(`${p.x},0,0`, { name: 'iron_ore', boundingBox: 'block', position: p });
  let moved = 0;
  let approaches = 0;
  ctx.bot.findBlocks = () => moved ? [blocked, found] : [blocked];
  ctx.travelToBlock = async () => { approaches += 1; return 'unreachable'; };
  ctx.exploreResource = async () => { moved += 1; ctx.bot.entity.position.x = 20; return 'reached'; };
  ctx.collectDrops = async () => { ctx.inventory.raw_iron = 1; return {}; };
  const result = await skills.mine_collect.handler({ block: 'iron_ore', count: 1 }, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(approaches, 1);
  assert.equal(moved, 1);
  assert.deepEqual(ctx.digs, [{ x: 20, y: 0, z: 0 }]);
});

test('mine_collect continues searching when one deposit is exhausted before the inventory target', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const first = new Vec3(0, 0, 0);
  const next = new Vec3(20, 0, 0);
  for (const p of [first, next]) ctx.blocks.set(`${p.x},0,0`, { name: 'iron_ore', boundingBox: 'block', position: p });
  let moved = 0;
  ctx.bot.findBlocks = () => moved ? [next] : [first];
  ctx.exploreResource = async () => { moved += 1; ctx.bot.entity.position.x = 20; return 'reached'; };
  ctx.collectDrops = async () => { ctx.inventory.raw_iron = (ctx.inventory.raw_iron || 0) + 1; return {}; };
  const result = await skills.mine_collect.handler({ block: 'iron_ore', count: 2 }, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('raw_iron'), 2);
  assert.equal(moved, 1);
  assert.equal(ctx.digs.length, 2);
});

test('mine_collect mines adjacent ore before traveling to a distant deposit', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const vein = [new Vec3(0, 0, 0), new Vec3(1, 0, 0)];
  const distant = new Vec3(12, 0, 0);
  for (const position of [...vein, distant]) {
    ctx.blocks.set(`${position.x},${position.y},${position.z}`, { name: 'iron_ore', boundingBox: 'block', position });
  }
  ctx.bot.findBlocks = () => [...vein, distant].filter((position) => ctx.blocks.get(`${position.x},${position.y},${position.z}`)?.name === 'iron_ore');
  ctx.collectDrops = async () => { ctx.inventory.raw_iron = (ctx.inventory.raw_iron || 0) + 1; return {}; };

  const result = await skills.mine_collect.handler({ block: 'iron_ore', count: 2 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.deepEqual(ctx.digs, [{ x: 0, y: 0, z: 0 }, { x: 1, y: 0, z: 0 }]);
});

test('mine_collect does not explore after an explicit path stop or dig after losing health', async () => {
  for (const stopped of [true, false]) {
    const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
    const ore = new Vec3(8, 0, 0);
    ctx.blocks.set('8,0,0', { name: 'iron_ore', boundingBox: 'block', position: ore });
    ctx.bot.findBlocks = () => [ore];
    ctx.travelToBlock = async () => { ctx.bot.health = 4; return stopped ? 'stopped' : 'reached'; };
    ctx.exploreResource = async () => { assert.fail('中止后不能继续探索'); };
    await assert.rejects(skills.mine_collect.handler({ block: 'iron_ore', count: 1 }, ctx), /取消|血量不足/);
    assert.equal(ctx.digs.length, 0);
  }
});

test('mine_collect refuses to dig when a hostile is already nearby', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const orePosition = new Vec3(0, 0, 0);
  ctx.bot.findBlocks = () => [orePosition];
  ctx.blocks.set('0,0,0', {
    name: 'iron_ore',
    boundingBox: 'block',
    position: orePosition,
  });
  ctx.nearbyHostiles = (radius) => {
    assert.equal(radius, 8);
    return [{ name: '骷髅' }];
  };

  await assert.rejects(
    skills.mine_collect.handler({ block: 'iron_ore', count: 1 }, ctx),
    /附近 8 格内有敌对生物（骷髅），停止采矿/,
  );
  assert.equal(ctx.digs.length, 0);
});

test('mine_collect rechecks hostile mobs after approaching a block', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const orePosition = new Vec3(8, 0, 0);
  ctx.bot.entity.position.x = -8;
  ctx.bot.findBlocks = () => [orePosition];
  ctx.blocks.set('8,0,0', {
    name: 'iron_ore',
    boundingBox: 'block',
    position: orePosition,
  });
  ctx.travelToBlock = async () => {
    ctx.bot.entity.position.x = 4;
    ctx.nearbyHostiles = () => [{ name: '骷髅' }];
    return 'reached';
  };

  await assert.rejects(
    skills.mine_collect.handler({ block: 'iron_ore', count: 1 }, ctx),
    /附近 8 格内有敌对生物（骷髅），停止采矿/,
  );
  assert.equal(ctx.digs.length, 0);
});

test('collect_flint mines only as much gravel as needed and verifies flint inventory', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const positions = [0, 1, 2, 3].map((x) => new Vec3(x, 0, 0));
  for (const position of positions) {
    ctx.blocks.set(`${position.x},${position.y},${position.z}`, {
      name: 'gravel',
      boundingBox: 'block',
      position,
    });
  }
  ctx.bot.findBlocks = () => positions;
  let pickups = 0;
  ctx.collectDrops = async () => {
    pickups += 1;
    if (pickups === 3) ctx.inventory.flint = 1;
    return { missed: [] };
  };

  const result = await skills.collect_flint.handler({ count: 1, range: 16 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('flint'), 1);
  assert.equal(ctx.digs.length, 3);
  assert.match(result.detail, /挖了 3 块砂砾，获得 1 个燧石/);
});

function gravelStaircase() {
  const ctx = makeContext({position: {x: 0.5, y: 10, z: 0.5}});
  ctx.inventory.gravel = 3;
  const set = (x, y, z, name) => ctx.blocks.set([x, y, z].join(','), {
    position: new Vec3(x, y, z), name, boundingBox: ['air', 'cave_air'].includes(name) ? 'empty' : 'block',
  });
  for (let z = -2; z <= 2; z++) {
    set(0, 10 - z, z, 'cave_air');
    set(0, 11 - z, z, 'cave_air');
  }
  set(1, 11, 0, 'diamond_ore');
  ctx.bot.world = {raycast: WorldSync.prototype.raycast, getBlock(point) {
    const block = ctx.bot.blockAt(point.floored());
    if (!block) return null;
    return {...block, shapes: block.boundingBox === 'empty' ? [] : [[0, 0, 0, 1, 1, 1]]};
  }};
  return {ctx, set};
}

test('窄矿阶只挖一格侧壁并复用石架，普通放置与挖掘后等到燧石入包', async () => {
  const {ctx, set} = gravelStaircase();
  let rolls = 0, waiting = false;
  ctx.placeBlock = async ({block, x, y, z}) => {
    assert.deepEqual([x, y, z], [-1, 11, 0]);
    assert.equal(findGravelWorksite(ctx.bot).kind, 'shelf');
    assert.equal(ctx.bot.blockAt(new Vec3(x, y - 1, z)).name, 'stone');
    ctx.inventory.gravel--;
    set(x, y, z, block);
    waiting = true;
  };
  ctx.sleep = async () => {
    if (!waiting) return;
    waiting = false;
    if (++rolls === 3) ctx.inventory.flint = 1;
    else ctx.inventory.gravel++;
  };
  const result = await skills.collect_flint.handler({count: 1}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.gravel_search.worksite.kind, 'sidewall');
  assert.equal(result.data.gravel_search.broken, 3);
  assert.equal(ctx.digs.length, 4);
  assert.ok(ctx.digs.every(({x,y,z}) => x === -1 && y === 11 && z === 0));
  assert.equal(ctx.countItem('flint'), 1);
  assert.equal(ctx.countItem('gravel'), 2);
});

test('矿阶的矿石、危险面、未知邻格、无视线和被占的原有壁龛都不作为砂砾工作位', async () => {
  for (const unsafe of ['lava', 'waterlogged', 'gravel', 'unloaded', 'ore', 'occupied', 'blind']) {
    const {ctx, set} = gravelStaircase();
    if (unsafe === 'lava') set(-1, 11, 1, 'lava');
    if (unsafe === 'waterlogged') ctx.blocks.set('-1,11,1', {name: 'oak_stairs', getProperties: () => ({waterlogged: true})});
    if (unsafe === 'gravel') set(-1, 12, 0, 'gravel');
    if (unsafe === 'ore') set(-1, 11, 0, 'iron_ore');
    if (unsafe === 'unloaded') {
      const blockAt = ctx.bot.blockAt;
      ctx.bot.blockAt = p => p.equals(new Vec3(-1, 11, 1)) ? null : blockAt(p);
    }
    if (unsafe === 'occupied') {
      set(-1, 11, 0, 'cave_air');
      ctx.bot.entities = {7: {type: 'player', position: new Vec3(-0.5, 11, 0.5)}};
    }
    if (unsafe === 'blind') ctx.bot.world.raycast = () => null;
    ctx.placeBlock = () => assert.fail('不应放置砂砾');
    assert.equal(findGravelWorksite(ctx.bot), null, unsafe);
    await assert.rejects(skills.collect_flint.handler({count: 1}, ctx),
      e => e.data?.reason === 'gravel_no_dry_worksite' && !e.data.gravel_search.broken);
    assert.equal(ctx.digs.length, 0);
  }
});

test('放置后方块没变为砂砾，不挖第二块围岩或报告燧石', async () => {
  const {ctx} = gravelStaircase();
  ctx.placeBlock = async () => {};
  await assert.rejects(skills.collect_flint.handler({count: 1}, ctx), e => e.data.gravel_search.broken === 0);
  assert.equal(ctx.digs.length, 1);
  assert.equal(ctx.countItem('flint'), 0);
});

test('从矿阶落稳才开始工作，铜矿顶板保持原样，取消后不落砂砾', async () => {
  const {ctx, set} = gravelStaircase();
  set(-1, 12, 0, 'copper_ore');
  ctx.bot.entity.onGround = false;
  assert.equal(findGravelWorksite(ctx.bot), null);
  let ticks = 0;
  ctx.sleep = async () => { if (++ticks === 3) ctx.bot.entity.onGround = true; };
  const dig = ctx.bot.dig;
  ctx.bot.dig = async block => {
    assert.ok(ctx.bot.entity.onGround);
    assert.equal(block.name, 'stone');
    await dig(block);
    ctx.interrupted = true;
  };
  ctx.placeBlock = () => assert.fail('取消后不能继续放置');
  await assert.rejects(skills.collect_flint.handler({count: 1}, ctx), /取消/);
  assert.equal(ticks, 3);
  assert.equal(ctx.bot.blockAt(new Vec3(-1, 12, 0)).name, 'copper_ore');
});

test('平坦空地实际能绕行临时砂砾，经过洞穴空气的单宽通道不能摆放', () => {
  const {ctx, set} = gravelStaircase();
  for (let x = -2; x <= 2; x++) for (let z = -2; z <= 2; z++) {
    set(x, 9, z, 'dirt');
    set(x, 10, z, 'cave_air');
    set(x, 11, z, 'cave_air');
  }
  assert.equal(findGravelWorksite(ctx.bot).kind, 'open_ground');
  for (const x of [-1, 1]) for (let z = -2; z <= 2; z++) {
    set(x, 10, z, 'iron_ore');
    set(x, 11, z, 'iron_ore');
  }
  assert.equal(findGravelWorksite(ctx.bot), null);
});

test('collect_flint fails when the bounded gravel search yields no flint', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const positions = [0, 1].map((x) => new Vec3(x, 0, 0));
  for (const position of positions) {
    ctx.blocks.set(`${position.x},${position.y},${position.z}`, {
      name: 'gravel',
      boundingBox: 'block',
      position,
    });
  }
  ctx.bot.findBlocks = () => positions;

  await assert.rejects(
    skills.collect_flint.handler({ count: 1, range: 16 }, ctx),
    /只获得 0 个燧石，还差 1 个/,
  );
  assert.equal(ctx.digs.length, 2);
});

test('collect_flint expands its bounded search for a 16-flint batch', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const positions = Array.from({ length: 180 }, (_, index) => {
    const x = (index % 18) - 9;
    const z = Math.floor(index / 18) - 5;
    const position = new Vec3(x, 0, z);
    ctx.blocks.set(`${position.x},${position.y},${position.z}`, {
      name: 'gravel',
      boundingBox: 'block',
      position,
    });
    return position;
  });
  let requested = 0;
  ctx.bot.findBlocks = (options) => {
    requested = options.count;
    return positions;
  };
  ctx.travelToBlock = async (position) => {
    ctx.bot.entity.position.x = position.x;
    ctx.bot.entity.position.y = position.y;
    ctx.bot.entity.position.z = position.z;
    return 'reached';
  };
  let pickups = 0;
  ctx.collectDrops = async () => {
    pickups += 1;
    if (pickups % 10 === 0) ctx.inventory.flint = (ctx.inventory.flint || 0) + 1;
    return { missed: [] };
  };

  const result = await skills.collect_flint.handler({ count: 16, range: 32 }, ctx);

  assert.equal(requested, 256);
  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('flint'), 16);
  assert.equal(ctx.digs.length, 160);
});

test('collect_flint does not mine when the requested amount is already carried', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  ctx.inventory.flint = 2;
  let searches = 0;
  ctx.bot.findBlocks = () => {
    searches += 1;
    return [];
  };

  const result = await skills.collect_flint.handler({ count: 2 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.digs.length, 0);
  assert.equal(searches, 0);
});

function makeBucketContext({ flowingWater = false } = {}) {
  const inventory = { bucket: 1, water_bucket: 1, diamond_pickaxe: 1, obsidian: 0 };
  const blocks = new Map();
  const sourceWater = new Vec3(2, 1, 0);
  const lavaSource = new Vec3(4, 1, 0);
  const positionKey = (position) => `${position.x},${position.y},${position.z}`;
  const makeBlock = (name, position, level = 0) => ({
    name,
    metadata: level,
    position: new Vec3(position.x, position.y, position.z),
    boundingBox: name === 'air' || name === 'water' || name === 'lava' ? 'empty' : 'block',
    getProperties: () => ({ level }),
  });
  blocks.set(positionKey(sourceWater), makeBlock('water', sourceWater, flowingWater ? 1 : 0));
  blocks.set(positionKey(lavaSource), makeBlock('lava', lavaSource));
  blocks.set('4,0,0', makeBlock('stone', { x: 4, y: 0, z: 0 }));
  blocks.set('4,2,0', makeBlock('air', { x: 4, y: 2, z: 0 }));
  blocks.set('4,3,0', makeBlock('stone', { x: 4, y: 3, z: 0 }));
  let heldItem = null;
  const items = () => Object.entries(inventory)
    .filter(([, count]) => count > 0)
    .map(([name, count], index) => ({ name, count, type: index + 1 }));
  const bot = {
    entity: { position: new Vec3(0.5, 1, 0.5), yaw: 0 },
    game: { dimension: 'minecraft:overworld' },
    health: 20,
    registry: {
      blocksByName: {
        water: { id: 1, drops: [] },
        lava: { id: 2, drops: [] },
        obsidian: { id: 3, drops: [4] },
      },
      items: { 4: { id: 4, name: 'obsidian' } },
    },
    inventory: { items },
    async equip(item) { heldItem = item.name; },
    async activateBlock(block, face) {
      if (heldItem === 'bucket' && block.name === 'water') {
        inventory.bucket -= 1;
        inventory.water_bucket += 1;
        blocks.set(positionKey(block.position), makeBlock('air', block.position));
        return;
      }
      if (heldItem === 'water_bucket' && block.position.x === 4 && face?.y === -1) {
        inventory.water_bucket -= 1;
        inventory.bucket += 1;
        blocks.set('4,2,0', makeBlock('water', { x: 4, y: 2, z: 0 }));
        blocks.set('4,1,0', makeBlock('obsidian', { x: 4, y: 1, z: 0 }));
        return;
      }
      if (heldItem === 'bucket' && block.position.x === 4 && block.position.y === 2) {
        inventory.bucket -= 1;
        inventory.water_bucket += 1;
        blocks.set('4,2,0', makeBlock('air', { x: 4, y: 2, z: 0 }));
      }
    },
    blockAt(position) {
      return blocks.get(positionKey(position)) || makeBlock('air', position);
    },
    findBlocks({ matching, maxDistance }) {
      return [...blocks.values()]
        .filter((block) => bot.registry.blocksByName[block.name]?.id === matching)
        .filter((block) => block.position.distanceTo(bot.entity.position) <= maxDistance)
        .map((block) => block.position);
    },
    async waitForChunksToLoad() {},
    canDigBlock: () => true,
    async dig(block) {
      blocks.set(positionKey(block.position), makeBlock('air', block.position));
    },
  };
  const ctx = {
    bot,
    registry: bot.registry,
    interrupted: false,
    inventory,
    countItem: (name) => inventory[name] || 0,
    async equipToolFor() {},
    async syncInventory() {},
    async sleep() {},
    nearbyHostiles: () => [],
    async travelToBlock() { return 'unreachable'; },
    async collectDrops() {
      inventory.obsidian += 1;
      return { missed: [] };
    },
  };
  return { ctx, blocks, inventory, sourceWater, lavaSource };
}

test('fill_water_bucket rejects flowing water instead of claiming a filled bucket', async () => {
  const { ctx } = makeBucketContext({ flowingWater: true });
  ctx.inventory.bucket = 1;
  ctx.inventory.water_bucket = 0;

  await assert.rejects(
    skills.fill_water_bucket.handler({ range: 16 }, ctx),
    /没有已加载的静止水源/,
  );
  assert.equal(ctx.countItem('bucket'), 1);
  assert.equal(ctx.countItem('water_bucket'), 0);
});

test('fill_water_bucket verifies the inventory change after using a still source', async () => {
  const { ctx } = makeBucketContext();
  ctx.inventory.bucket = 1;
  ctx.inventory.water_bucket = 0;

  const result = await skills.fill_water_bucket.handler({ range: 16 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('water_bucket'), 1);
  assert.equal(ctx.countItem('bucket'), 0);
});

test('fill_water_bucket explores again after the first still source is unreachable', async () => {
  const { ctx, blocks } = makeBucketContext();
  ctx.inventory.bucket = 1;
  ctx.inventory.water_bucket = 0;
  blocks.delete('2,1,0');
  const distantWater = (x) => ({
    name: 'water',
    metadata: 0,
    position: new Vec3(x, 1, 0),
    boundingBox: 'empty',
    getProperties: () => ({ level: 0 }),
  });
  blocks.set('8,1,0', distantWater(8));
  const attempts = [];
  let explorations = 0;
  let explorationState;
  ctx.travelToBlock = async (position) => {
    attempts.push(position.x);
    if (position.x === 8) return 'unreachable';
    ctx.bot.entity.position.x = position.x - 2;
    return 'reached';
  };
  ctx.exploreResource = async (step, _heading, search) => {
    assert.ok(search.visited instanceof Set);
    explorationState = search;
    search.visited.add(`fluid-search-${step}`);
    explorations += 1;
    if (explorations === 1) {
      blocks.set('12,1,0', distantWater(12));
      return 'reached';
    }
    return 'no_target';
  };

  const result = await skills.fill_water_bucket.handler({ range: 16 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.deepEqual(attempts, [8, 12]);
  assert.equal(explorations, 1);
  assert.ok(explorationState.visited.has('fluid-search-0'));
  assert.equal(ctx.countItem('water_bucket'), 1);
});

test('bucket collection walks onto a dry bank and uses the item toward the water source', async () => {
  const { ctx, blocks, inventory } = makeBucketContext();
  inventory.water_bucket = 0;
  const source = new Vec3(8, 1, 0);
  blocks.delete('2,1,0');
  blocks.set('8,1,0', { name: 'water', position: source, boundingBox: 'empty', metadata: 0 });
  const ground = new Vec3(7, 0, 0);
  blocks.set('7,0,0', { name: 'stone', position: ground, boundingBox: 'block' });
  ctx.bot.pathfinder = { movements: {} };
  let aim;
  ctx.bot.lookAt = async (point) => { aim = point; };
  ctx.walkOnce = async (x, y, z, radius) => {
    assert.deepEqual([x, y, z, radius], [7, 1, 0, 0]);
    ctx.bot.entity.position = new Vec3(x + 0.5, y, z + 0.5);
    return 'reached';
  };
  ctx.bot.activateItem = () => {
    assert.deepEqual(aim, source.offset(0.5, 0.5, 0.5));
    inventory.bucket--;
    inventory.water_bucket++;
  };
  await skills.fill_water_bucket.handler({ range: 16 }, ctx);
  assert.equal(inventory.water_bucket, 1);
});

test('collect_obsidian casts one still lava source, reclaims water, and verifies the mined drop', async () => {
  const { ctx, blocks } = makeBucketContext();
  ctx.inventory.water_bucket = 0;
  ctx.bot.world = { raycast(_eye, direction, reach) {
    assert.ok(Math.abs(direction.norm() - 1) < 1e-6);
    return reach > 3 ? blocks.get('4,3,0') : null;
  } };

  const result = await skills.collect_obsidian.handler({ count: 1, range: 16 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('obsidian'), 1);
  assert.equal(ctx.countItem('water_bucket'), 1);
  assert.equal(ctx.countItem('bucket'), 0);
  assert.equal(blocks.get('4,1,0').name, 'air');
  assert.match(result.detail, /安全浇铸后采集/);
});

test('a swept caster later reclaims the exact roof-covered source from a connected dry bank', async () => {
  const {ctx, blocks, inventory} = makeBucketContext();
  blocks.delete('2,1,0');
  ctx.bot.world = {raycast() { return blocks.get('4,3,0'); }};
  const interact = ctx.bot.activateBlock.bind(ctx.bot);
  let reclaimed = 0;
  ctx.bot.activateBlock = async (block, face) => {
    if (block.name === 'water') reclaimed++;
    await interact(block, face);
    if (face?.y === -1) ctx.bot.entity.position = new Vec3(-1.4, 1, 0.5);
  };
  await assert.rejects(skills.collect_obsidian.handler({count: 1, range: 16}, ctx), error => {
    assert.deepEqual(error.data.source, {x: 4, y: 2, z: 0});
    return error.data.reason === 'casting_water_not_reclaimed';
  });
  assert.equal(inventory.water_bucket, 0);
  assert.equal(reclaimed, 0);
  assert.equal(blocks.get('4,3,0').name, 'stone');
  assert.equal(blocks.get('4,2,0').name, 'water');

  // 与存档一致，靠岸后最邻近的干地能看见水源近侧，但水源中心超出 4.5 格。
  ctx.bot.entity.position = new Vec3(1.5, 2, 4.5);
  for (const x of [1, 2]) {
    blocks.set(`${x},1,4`, {name: 'stone', position: new Vec3(x, 1, 4), boundingBox: 'block'});
  }
  ctx.bot.pathfinder = {movements: {}};
  ctx.bot.world.raycast = () => null;
  let aim;
  ctx.bot.lookAt = async (point) => { aim = point; };
  ctx.bot.activateItem = () => {
    assert.ok(aim.distanceTo(new Vec3(4.1, 2.55, 0.9)) < 0.001);
    assert.ok(aim.distanceTo(ctx.bot.entity.position.offset(0, 1.62, 0)) <= 4.5);
    reclaimed++;
    return interact(blocks.get('4,2,0'));
  };
  const walked = [];
  ctx.walkOnce = async (x, y, z) => {
    assert.equal(ctx.bot.pathfinder.movements.canDig, false);
    walked.push([x, y, z]);
    ctx.bot.entity.position = new Vec3(x + 0.5, y, z + 0.5);
    return 'reached';
  };
  const result = await skills.fill_water_bucket.handler({range: 16}, ctx);
  assert.match(result.detail, /收回先前放下的浇铸水源/);
  assert.deepEqual(walked, [[2, 2, 4]]);
  assert.equal(reclaimed, 1);
  assert.equal(inventory.water_bucket, 1);
  assert.equal(blocks.get('4,2,0').name, 'air');
});

test('collect_obsidian explores again after its initial lava source cannot be reached', async () => {
  const { ctx, blocks, inventory } = makeBucketContext();
  ctx.inventory.water_bucket = 0;
  blocks.delete('4,1,0');
  const makeBlock = (name, position) => ({
    name,
    metadata: 0,
    position: new Vec3(position.x, position.y, position.z),
    boundingBox: name === 'air' || name === 'water' || name === 'lava' ? 'empty' : 'block',
    getProperties: () => ({ level: 0 }),
  });
  blocks.set('8,1,0', makeBlock('lava', { x: 8, y: 1, z: 0 }));
  blocks.set('8,0,0', makeBlock('stone', { x: 8, y: 0, z: 0 }));
  const activateBlock = ctx.bot.activateBlock;
  ctx.bot.activateBlock = async (block, face) => {
    if (block.position.x === 12 && face?.y === -1) {
      inventory.water_bucket -= 1;
      inventory.bucket += 1;
      blocks.set('12,2,0', makeBlock('water', { x: 12, y: 2, z: 0 }));
      blocks.set('12,1,0', makeBlock('obsidian', { x: 12, y: 1, z: 0 }));
      return;
    }
    if (block.position.x === 12 && block.position.y === 2 && block.name === 'water') {
      inventory.bucket -= 1;
      inventory.water_bucket += 1;
      blocks.set('12,2,0', makeBlock('air', { x: 12, y: 2, z: 0 }));
      return;
    }
    return activateBlock(block, face);
  };
  const attempts = [];
  let inLavaSearch = false;
  let lavaExplorations = 0;
  ctx.travelToBlock = async (position) => {
    attempts.push(position.x);
    if (position.x === 8) {
      inLavaSearch = true;
      return 'unreachable';
    }
    ctx.bot.entity.position.x = position.x - 2;
    return 'reached';
  };
  ctx.exploreResource = async () => {
    if (!inLavaSearch) return 'no_target';
    lavaExplorations += 1;
    if (lavaExplorations === 1) {
      blocks.set('12,1,0', makeBlock('lava', { x: 12, y: 1, z: 0 }));
      blocks.set('12,0,0', makeBlock('stone', { x: 12, y: 0, z: 0 }));
      blocks.set('12,2,0', makeBlock('air', { x: 12, y: 2, z: 0 }));
      blocks.set('12,3,0', makeBlock('stone', { x: 12, y: 3, z: 0 }));
      return 'reached';
    }
    return 'no_target';
  };

  const result = await skills.collect_obsidian.handler({ count: 1, range: 16 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.deepEqual(attempts, [8, 12]);
  assert.equal(lavaExplorations, 1);
  assert.equal(ctx.countItem('obsidian'), 1);
  assert.equal(ctx.countItem('water_bucket'), 1);
});

test('地下岩浆扫描找不到已加载的岩浆时保留原地', async () => {
  const { ctx, blocks, inventory } = makeBucketContext();
  inventory.water_bucket = 1;
  blocks.delete('4,1,0');
  let explored = false;
  ctx.exploreResource = async () => { explored = true; return 'no_target'; };
  await assert.rejects(
    skills.collect_obsidian.handler({count: 1, range: 16, loaded_lava_only: true}, ctx),
    /静止岩浆源耗尽/,
  );
  assert.equal(explored, false);
});

test('黑曜石浇铸保留装满的水桶，跳过脚下仍有熔岩的双层矿点', async () => {
  const {ctx, blocks, lavaSource} = makeBucketContext();
  blocks.set('4,0,0', {...blocks.get('4,1,0'), position: lavaSource.offset(0, -1, 0)});
  ctx.bot.activateBlock = async () => assert.fail('不能为不可安全拾取的双层岩浆放水');
  ctx.travelToBlock = async () => assert.fail('无需靠近没有实底的矿点');
  await assert.rejects(skills.collect_obsidian.handler({count: 1, range: 16, loaded_lava_only: true}, ctx),
    /静止岩浆源耗尽/);
  assert.equal(ctx.countItem('water_bucket'), 1);
  assert.equal(ctx.countItem('obsidian'), 0);
});

test('已有黑曜石有实底时先从目标顶面移到干燥侧台，再开采和核验拾取', async () => {
  const {ctx, blocks, lavaSource} = makeBucketContext();
  blocks.set('4,1,0', {...blocks.get('4,1,0'), name: 'obsidian'});
  blocks.delete('4,3,0');
  blocks.set('3,1,0', {...blocks.get('4,0,0'), position: new Vec3(3, 1, 0)});
  ctx.bot.pathfinder = {movements: {}};
  ctx.bot.entity.position = new Vec3(4.5, 2, 0.5);
  const walked = [];
  ctx.walkOnce = async (x, y, z) => {
    walked.push([x, y, z]);
    ctx.bot.entity.position = new Vec3(x + 0.5, y, z + 0.5);
    return 'reached';
  };
  const dig = ctx.bot.dig;
  ctx.bot.dig = async block => {
    assert.ok(!ctx.bot.entity.position.floored().equals(lavaSource.offset(0, 1, 0)));
    await dig(block);
  };
  const result = await skills.collect_obsidian.handler({count: 1, range: 16}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(walked, [[3, 2, 0]]);
  assert.equal(ctx.countItem('obsidian'), 1);
});

test('collect_obsidian 对可够到却临深坑的矿面也会先检查落脚地形和敌情', async () => {
  const {ctx, blocks, inventory, lavaSource} = makeBucketContext();
  blocks.set('4,1,0', {...blocks.get('4,1,0'), name: 'obsidian'});
  ctx.bot.pathfinder = {movements: {}};
  ctx.bot.entity.position = new Vec3(4.5, 2, 0.5);
  ctx.bot.entity.onGround = true;
  ctx.bot.setControlState = () => assert.fail('不应移动到未经确认的落脚点');
  ctx.bot.look = () => assert.fail('不应瞄准危险采集位');
  ctx.walkOnce = () => assert.fail('不应交给普通寻路');
  ctx.nearbyHostiles = radius => radius >= 12 ? [{name: 'skeleton'}] : [];
  await assert.rejects(skills.collect_obsidian.handler({count: 1, range: 16}, ctx), error =>
    error.data?.reason === 'nearby_hostiles');
  ctx.nearbyHostiles = () => [];
  inventory.water_bucket = 0;
  inventory.bucket = 0;
  await assert.rejects(skills.collect_obsidian.handler({count: 1, range: 16}, ctx), /需要一个空桶/);
  assert.equal(ctx.bot.blockAt(lavaSource).name, 'obsidian');
});

test('collect_obsidian water_only 装满桶即停止，无需钻石镐或搜索岩浆', async () => {
  const {ctx} = makeBucketContext();
  ctx.inventory.diamond_pickaxe = 0;
  ctx.inventory.water_bucket = 0;
  const findBlocks = ctx.bot.findBlocks;
  ctx.bot.findBlocks = args => {
    assert.equal(args.matching, ctx.bot.registry.blocksByName.water.id);
    return findBlocks(args);
  };
  const result = await skills.collect_obsidian.handler({water_only: true, range: 16}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('water_bucket'), 1);
  assert.equal(ctx.countItem('bucket'), 0);
});

function makeDeepLavaContext({level = 0, cancelAfterWater = false, cancelAfterLava = false, collect = true} = {}) {
  const {ctx, blocks, inventory} = makeBucketContext();
  blocks.clear();
  inventory.bucket = 0;
  const set = (position, name, level = 0) => {
    const shapes = ['air', 'water', 'lava'].includes(name) ? [] : [[0, 0, 0, 1, 1, 1]];
    blocks.set(`${position.x},${position.y},${position.z}`, {
      name, position, shapes, boundingBox: shapes.length ? 'block' : 'empty', getProperties: () => ({level}),
    });
  };
  for (let x = -5; x <= 5; x++) for (let z = -4; z <= 4; z++) {
    for (let y = -1; y <= 4; y++) set(new Vec3(x,y,z), y <= 0 ? 'deepslate' : 'air');
  }
  const source = new Vec3(3, 0, 0);
  set(source, 'lava', level);
  set(source.offset(0,-1,0), 'lava');
  ctx.bot.world = {getBlock: p => blocks.get(`${Math.floor(p.x)},${Math.floor(p.y)},${Math.floor(p.z)}`), raycast: WorldSync.prototype.raycast};
  ctx.bot.dig = async block => set(block.position, 'air');
  ctx.bot.entity.position = new Vec3(0.5, 1, 0.5);
  const mold = findObsidianMold(ctx.bot);
  assert.ok(mold);
  const events = [];
  let held, aim;
  ctx.bot.equip = async item => { held = item.name; };
  ctx.bot.lookAt = async point => { aim = point; };
  ctx.bot.activateItem = () => {
    const at = aim.floored();
    events.push(held);
    if (held === 'water_bucket') {
      assert.ok(at.equals(mold.water));
      set(at, 'water');
      set(mold.cast, 'water', 1);
      inventory.water_bucket--;
      inventory.bucket++;
      if (cancelAfterWater) ctx.interrupted = true;
    } else if (held === 'bucket' && at.equals(source)) {
      assert.equal(ctx.bot.blockAt(at).getProperties().level, 0);
      set(at, 'air');
      inventory.bucket--;
      inventory.lava_bucket = 1;
      if (cancelAfterLava) ctx.interrupted = true;
    } else if (held === 'lava_bucket') {
      assert.ok(at.equals(mold.cast));
      assert.equal(ctx.bot.blockAt(mold.water).name, 'water');
      set(at, 'obsidian');
      inventory.lava_bucket--;
      inventory.bucket++;
    } else {
      assert.equal(held, 'bucket');
      assert.ok(at.equals(mold.water));
      set(at, 'air');
      inventory.bucket--;
      inventory.water_bucket++;
    }
  };
  if (!collect) ctx.collectDrops = async () => ({missed: ['obsidian']});
  return {ctx, events, mold, source};
}

test('搬运深池静止源进围挡，回收原水，再核验黑曜石入包', async () => {
  const {ctx, events, source, mold} = makeDeepLavaContext();
  const result = await skills.collect_obsidian.handler({count: 1, range: 16, loaded_lava_only: true}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(events, ['water_bucket', 'bucket', 'lava_bucket', 'bucket']);
  assert.equal(ctx.countItem('water_bucket'), 1);
  assert.equal(ctx.countItem('obsidian'), 1);
  assert.equal(ctx.bot.blockAt(source.offset(0,-1,0)).name, 'lava');
  assert.equal(ctx.bot.blockAt(mold.cast).name, 'air');
});

test('搬运浇铸拒绝流动源，缺少拾取回执也不能通过', async () => {
  const flowing = makeDeepLavaContext({level: 1});
  await assert.rejects(skills.collect_obsidian.handler({count: 1, range: 16, loaded_lava_only: true}, flowing.ctx));
  assert.deepEqual(flowing.events, []);
  const missing = makeDeepLavaContext({collect: false});
  await assert.rejects(skills.collect_obsidian.handler({count: 1, range: 16, loaded_lava_only: true}, missing.ctx));
  assert.equal(missing.ctx.countItem('obsidian'), 0);
  assert.equal(missing.ctx.countItem('water_bucket'), 1);
});

test('搬运浇铸取消后停在围挡，下一条正常补水可收回原水', async () => {
  const {ctx, events, mold} = makeDeepLavaContext({cancelAfterWater: true});
  await assert.rejects(skills.collect_obsidian.handler({count: 1, range: 16, loaded_lava_only: true}, ctx), /取消/);
  assert.deepEqual(events, ['water_bucket']);
  assert.equal(ctx.bot.blockAt(mold.water).name, 'water');
  ctx.interrupted = false;
  const result = await skills.fill_water_bucket.handler({range: 16}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(events, ['water_bucket', 'bucket']);
  assert.equal(ctx.countItem('water_bucket'), 1);
});

test('已装岩浆后被取消，复做动作把保留的岩浆桶浇进原围挡', async () => {
  const {ctx, events} = makeDeepLavaContext({cancelAfterLava: true});
  const collect = () => skills.collect_obsidian.handler({count: 1, range: 16, loaded_lava_only: true}, ctx);
  await assert.rejects(collect(), /取消/);
  assert.equal(ctx.countItem('lava_bucket'), 1);
  assert.deepEqual(events, ['water_bucket', 'bucket']);
  ctx.interrupted = false;
  assert.equal((await collect()).status, 'succeeded');
  assert.deepEqual(events, ['water_bucket', 'bucket', 'lava_bucket', 'bucket']);
  assert.equal(ctx.countItem('obsidian'), 1);
  assert.equal(ctx.countItem('water_bucket'), 1);
});

test('从干地打开岩浆源上方的岩顶后浇水，保留隔离岩浆的侧壁', async () => {
  const { ctx, blocks, inventory } = makeBucketContext();
  inventory.water_bucket = 1;
  const roof = {name: 'stone', boundingBox: 'block', position: new Vec3(4, 2, 0)};
  const bank = {name: 'stone', boundingBox: 'block', position: new Vec3(0, 0, 0)};
  blocks.set('4,2,0', roof);
  blocks.set('0,0,0', bank);
  ctx.bot.canSeeBlock = () => true;
  const digs = [];
  const dig = ctx.bot.dig;
  ctx.bot.dig = async block => { digs.push(block.name); await dig(block); };
  const result = await skills.collect_obsidian.handler({count: 1, range: 16, loaded_lava_only: true}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(digs, ['stone', 'obsidian']);
  assert.equal(ctx.countItem('water_bucket'), 1);
});

test('collect_obsidian refuses to approach lava with low health', async () => {
  const { ctx } = makeBucketContext();
  ctx.bot.health = 10;

  await assert.rejects(
    skills.collect_obsidian.handler({ count: 1, range: 16 }, ctx),
    /血量不足/,
  );
  assert.equal(ctx.countItem('obsidian'), 0);
});

test('collect_obsidian rechecks hostile mobs after approaching lava', async () => {
  const { ctx, blocks } = makeBucketContext();
  ctx.inventory.water_bucket = 0;
  ctx.bot.entity.position.x = -2;
  ctx.travelToBlock = async (position) => {
    ctx.bot.entity.position.x = position.x - 2;
    ctx.bot.entity.position.y = position.y;
    ctx.bot.entity.position.z = position.z;
    ctx.nearbyHostiles = () => [{ name: 'zombie' }];
    return 'reached';
  };

  await assert.rejects(
    skills.collect_obsidian.handler({ count: 1, range: 16 }, ctx),
    error => {
      assert.match(error.message, /靠近岩浆后发现敌对生物/);
      assert.equal(error.data.reason, 'nearby_hostiles');
      assert.deepEqual(error.data.hostiles, [{ name: 'zombie' }]);
      return true;
    },
  );
  assert.equal(blocks.get('4,1,0').name, 'lava');
  assert.equal(ctx.countItem('water_bucket'), 1);
  assert.equal(ctx.countItem('obsidian'), 0);
});

test('collect_obsidian does not try another lava source after health drops while approaching', async () => {
  const { ctx, blocks } = makeBucketContext();
  ctx.inventory.water_bucket = 0;
  ctx.bot.entity.position.x = -2;
  const secondLava = new Vec3(8, 1, 0);
  blocks.set('8,1,0', {
    ...blocks.get('4,1,0'),
    position: secondLava,
  });
  const attemptedLava = [];
  ctx.travelToBlock = async (position) => {
    attemptedLava.push(position.x);
    if (position.x === 4) {
      ctx.bot.health = 10;
      return 'unreachable';
    }
    return 'reached';
  };

  await assert.rejects(
    skills.collect_obsidian.handler({ count: 1, range: 16 }, ctx),
    /血量不足/,
  );
  assert.deepEqual(attemptedLava, [4]);
  assert.equal(blocks.get('4,1,0').name, 'lava');
  assert.equal(blocks.get('8,1,0').name, 'lava');
  assert.equal(ctx.countItem('obsidian'), 0);
});

test('collect_obsidian does not try another lava source after a cancelled approach', async () => {
  const { ctx, blocks } = makeBucketContext();
  ctx.inventory.water_bucket = 0;
  ctx.bot.entity.position.x = -2;
  const secondLava = new Vec3(8, 1, 0);
  blocks.set('8,1,0', {
    ...blocks.get('4,1,0'),
    position: secondLava,
  });
  const attemptedLava = [];
  ctx.travelToBlock = async (position) => {
    attemptedLava.push(position.x);
    return position.x === 4 ? 'cancelled' : 'reached';
  };

  await assert.rejects(
    skills.collect_obsidian.handler({ count: 1, range: 16 }, ctx),
    /被取消/,
  );
  assert.deepEqual(attemptedLava, [4]);
  assert.equal(blocks.get('4,1,0').name, 'lava');
  assert.equal(blocks.get('8,1,0').name, 'lava');
  assert.equal(ctx.countItem('obsidian'), 0);
});

test('deep_mine applies its low-health threshold before entering a vertical shaft', async () => {
  const ctx = makeContext({ position: { x: 0, y: 2, z: 0 }, health: 9 });

  await assert.rejects(
    skills.deep_mine.handler({ y: -56, lowHealth: 10, length: 1, branches: 0 }, ctx),
    /血量不足/,
  );
  assert.equal(ctx.digs.length, 0);
});

test('deep_mine descends by a supported stair instead of stepping into a cave opening', async () => {
  const ctx = makeContext({ position: { x: 0, y: 2, z: 0 } });
  ctx.blocks.set('0,0,0', {
    name: 'air',
    boundingBox: 'empty',
    position: new Vec3(0, 0, 0),
  });

  const result = await skills.deep_mine.handler({
    y: 0,
    length: 1,
    branches: 0,
    direction: 'east',
  }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.deepEqual(ctx.digs.slice(0, 2).map(({ x, y, z }) => [x, y, z]), [[0, 2, -1], [0, 1, -1]]);
  assert.equal(ctx.bot.entity.position.y, 0);
});

test('deep_mine refuses to descend when no adjacent stair has solid support', async () => {
  const ctx = makeContext({ position: { x: 0, y: 2, z: 0 } });
  const blockAt = ctx.bot.blockAt;
  let walks = 0;
  ctx.bot.blockAt = (point) => {
    if (point.y === 0) {
      return { name: 'air', boundingBox: 'empty', position: new Vec3(point.x, point.y, point.z) };
    }
    return blockAt(point);
  };
  ctx.walkOnce = async () => {
    walks += 1;
    return 'reached';
  };

  let error;
  await assert.rejects(
    skills.deep_mine.handler({ y: 0, length: 1, branches: 0 }, ctx),
    (caught) => {
      error = caught;
      return /没有安全的阶梯落点/.test(caught.message);
    },
  );
  assert.equal(ctx.digs.length, 0);
  assert.equal(walks, 0);
  assert.equal(ctx.bot.entity.position.y, 2);
  assert.equal(error.data.phase, 'safe_stop');
  assert.equal(error.data.reason, 'no_safe_stair');
  assert.deepEqual(error.data.position, { x: 0, y: 2, z: 0 });
  assert.equal(error.data.target_y, 0);
  assert.equal(error.data.candidates.length, 4);
  assert.ok(error.data.candidates.every((candidate) =>
    candidate.reason === 'unsupported' &&
    candidate.loaded === true &&
    candidate.name === 'air' &&
    candidate.bounding_box === 'empty' &&
    candidate.ground_position.y === 0,
  ));
});

test('deep_mine rejects an actual pathfinding landing in fluid or an unloaded cell', async (t) => {
  const cases = [
    {
      name: 'water at the feet',
      position: '1,1,1',
      block: { name: 'water', boundingBox: 'empty' },
    },
    {
      name: 'lava at the head',
      position: '1,2,1',
      block: { name: 'lava', boundingBox: 'empty' },
    },
    {
      name: 'unloaded support',
      position: '1,0,1',
      block: null,
    },
  ];

  for (const scenario of cases) {
    await t.test(scenario.name, async () => {
      const ctx = makeContext({ position: { x: 0, y: 2, z: 0 } });
      const blockAt = ctx.bot.blockAt;
      ctx.bot.blockAt = (point) => {
        const key = `${point.x},${point.y},${point.z}`;
        if (key === scenario.position) {
          return scenario.block && {
            ...scenario.block,
            position: new Vec3(point.x, point.y, point.z),
          };
        }
        return blockAt(point);
      };
      ctx.walkOnce = async (x, y) => {
        ctx.bot.entity.position.x = 1;
        ctx.bot.entity.position.y = y;
        ctx.bot.entity.position.z = 1;
        return 'reached';
      };

      await assert.rejects(
        skills.deep_mine.handler({ y: 1, length: 1, branches: 0 }, ctx),
        /挖阶梯后落点未确认安全/,
      );
      assert.equal(ctx.digs.length, 2);
    });
  }
});

test('mine_collect treats regular and deepslate diamond ore as interchangeable targets', async () => {
  const ctx = makeContext({ position: { x: 0, y: -56, z: 0 } });
  const regular = new Vec3(0, -56, 0);
  const deepslate = new Vec3(1, -56, 0);
  ctx.blocks.set('0,-56,0', { name: 'diamond_ore', position: regular });
  ctx.blocks.set('1,-56,0', { name: 'deepslate_diamond_ore', position: deepslate });
  ctx.bot.findBlocks = ({ matching }) => {
    assert.deepEqual(matching, [3, 5]);
    return [regular, deepslate];
  };
  ctx.collectDrops = async () => {
    ctx.inventory.diamond = (ctx.inventory.diamond || 0) + 1;
    return { missed: [] };
  };

  const result = await skills.mine_collect.handler({ block: 'deepslate_diamond_ore', count: 2 }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.equal(ctx.countItem('diamond'), 2);
  assert.equal(ctx.digs.length, 2);
});

test('deep_mine completes its requested tunnel length at the target depth', async () => {
  const ctx = makeContext({ position: { x: 0, y: -56, z: 0 } });
  const walk = ctx.walkOnce;
  ctx.walkOnce = async (x, y, z, radius, timeout) => {
    assert.equal(radius, 0, '相邻格不能算作已经走进挖开的巷道');
    return walk(x, y, z, radius, timeout);
  };
  ctx.bot.blockAt = (point) => {
    const key = `${point.x},${point.y},${point.z}`;
    if (ctx.blocks.has(key)) return ctx.blocks.get(key);
    return point.y > -56
      ? { name: 'air', boundingBox: 'empty', position: new Vec3(point.x, point.y, point.z) }
      : { name: 'stone', boundingBox: 'block', position: new Vec3(point.x, point.y, point.z) };
  };

  const result = await skills.deep_mine.handler({
    y: -56,
    length: 1,
    branches: 0,
    direction: 'east',
  }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.match(result.detail, /Y=-56/);
  assert.match(result.detail, /挖了 1 格长度/);
});

test('strip_mine does not continue after its safe-path capability is unavailable', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  delete ctx.walkOnce;

  await assert.rejects(
    skills.strip_mine.handler({
      length: 1,
      branches: 0,
      direction: 'east',
      torchInterval: 0,
    }, ctx),
    /位置未确认/,
  );
});

test('strip_mine aborts when a branch cannot return to the main tunnel', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  const mainPath = [];
  ctx.bot.blockAt = (point) => {
    const key = `${point.x},${point.y},${point.z}`;
    if (point.y > 0) return { name: 'air', boundingBox: 'empty', position: new Vec3(point.x, point.y, point.z) };
    if (ctx.blocks.has(key)) return ctx.blocks.get(key);
    return { name: 'stone', boundingBox: 'block', position: new Vec3(point.x, point.y, point.z) };
  };
  ctx.walkOnce = async (x, y, z) => {
    if (x === 2 && z === 0 && ctx.digs.some((dig) => dig.x === 2 && dig.z === 1)) {
      return 'unreachable';
    }
    ctx.bot.entity.position.x = x;
    ctx.bot.entity.position.y = y;
    ctx.bot.entity.position.z = z;
    if (z === 0) mainPath.push(x);
    return 'reached';
  };

  await assert.rejects(
    skills.strip_mine.handler({
      length: 4,
      branches: 1,
      branchLength: 1,
      direction: 'east',
      torchInterval: 0,
    }, ctx),
    /支巷没能返回主巷/,
  );
  assert.deepEqual(mainPath, [1, 2]);
  assert.equal(ctx.digs.some((dig) => dig.x === 3 && dig.z === 0), false);
});

test('strip_mine does not claim success when movement prevents the requested length', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  ctx.walkOnce = async () => 'unreachable';

  await assert.rejects(
    skills.strip_mine.handler({
      length: 1,
      branches: 0,
      direction: 'east',
      torchInterval: 0,
    }, ctx),
    /位置未确认/,
  );
});

test('strip_mine reports success after reaching the full requested length', async () => {
  const ctx = makeContext({ position: { x: 0, y: 0, z: 0 } });
  ctx.blocks.set('1,0,0', {name: 'air', boundingBox: 'empty', position: new Vec3(1, 0, 0)});
  ctx.bot.canDigBlock = block => block.name !== 'air';
  ctx.bot.blockAt = (point) => {
    const key = `${point.x},${point.y},${point.z}`;
    if (ctx.blocks.has(key)) return ctx.blocks.get(key);
    return point.y > 0
      ? { name: 'air', boundingBox: 'empty', position: new Vec3(point.x, point.y, point.z) }
      : { name: 'stone', boundingBox: 'block', position: new Vec3(point.x, point.y, point.z) };
  };

  const result = await skills.strip_mine.handler({
    length: 2,
    branches: 0,
    direction: 'east',
    torchInterval: 0,
  }, ctx);

  assert.equal(result.status, 'succeeded');
  assert.match(result.detail, /挖了 2 格长度/);
});

test('find_diamond excludes stale positions that no longer contain diamond ore', async () => {
  const ctx = makeContext({ position: { x: 0, y: -56, z: 0 } });
  const stale = new Vec3(1, -56, 0);
  const valid = new Vec3(2, -56, 0);
  ctx.bot.findBlocks = () => [stale, valid];
  ctx.blocks.set('1,-56,0', {
    name: 'stone',
    boundingBox: 'block',
    position: stale,
  });
  ctx.blocks.set('2,-56,0', {
    name: 'deepslate_diamond_ore',
    boundingBox: 'block',
    position: valid,
  });

  const result = await skills.find_diamond.handler({ yMin: -59, yMax: -54 }, ctx);

  assert.match(result.detail, /deepslate_diamond_ore \(2, -56, 0\)/);
  assert.doesNotMatch(result.detail, /\(1, -56, 0\)/);
});
test('mine_collect 的总库存目标跨越 64 堆叠边界', async () => {
  const ctx = makeContext();
  const position = new Vec3(1,10,0);
  ctx.registry.blocksByName.dirt = {id: 31, name:'dirt', drops:[32]};
  ctx.registry.items[32] = {id:32,name:'dirt'};
  ctx.inventory.dirt = 64;
  ctx.blocks.set('1,10,0',{name:'dirt',position,boundingBox:'block'});
  ctx.bot.findBlocks = () => ctx.blocks.get('1,10,0').name === 'dirt' ? [position] : [];
  ctx.collectDrops = async () => {ctx.inventory.dirt += 1;};
  const result = await skills.mine_collect.handler({block:'dirt',count:65},ctx);
  assert.equal(result.status,'succeeded'); assert.equal(ctx.inventory.dirt,65); assert.equal(ctx.digs.length,1);
  await skills.mine_collect.handler({block:'dirt',count:65},ctx);
  assert.equal(ctx.digs.length,1);
  await assert.rejects(skills.mine_collect.handler({block:'dirt',count:2305},ctx), /1-2304/);
});

test('通用采集复用当前区域候选，方块变化或换位后仍核对实际目标和库存', async () => {
  const ctx = makeContext();
  ctx.registry.blocksByName.dirt = {id: 31, name: 'dirt', drops: [32]};
  ctx.registry.items[32] = {id: 32, name: 'dirt'};
  const positions = [new Vec3(1,10,0), new Vec3(2,10,0), new Vec3(3,10,0), new Vec3(6,10,0)];
  for (const position of positions) ctx.blocks.set(`${position.x},10,0`, {name: 'dirt', position, boundingBox: 'block'});
  const origins = [];
  ctx.bot.findBlocks = () => {
    origins.push(ctx.bot.entity.position.x);
    return positions.filter(p => ctx.blocks.get(`${p.x},10,0`)?.name === 'dirt');
  };
  ctx.collectDrops = async () => {
    const next = (ctx.inventory.dirt || 0) + 1;
    ctx.inventory.dirt = next;
    if (next === 1) ctx.blocks.set('2,10,0', {name: 'lava', position: positions[1], boundingBox: 'empty'});
    if (next === 2) ctx.bot.entity.position = new Vec3(5,10,0);
  };
  const result = await skills.mine_collect.handler({block: 'dirt', count: 3, range: 16}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(origins, [0, 5]);
  assert.equal(ctx.blocks.get('2,10,0').name, 'lava');
  assert.equal(ctx.digs.length, 3);
  assert.equal(ctx.inventory.dirt, 3);
});
test('mine_collect 拒绝越界最低门槛且未达门槛不报成功', async () => {
  const ctx = makeContext();
  await assert.rejects(skills.mine_collect.handler({block:'iron_ore',count:2,minimum_count:3},ctx), /minimum_count/);
  const position = new Vec3(1,10,0);
  ctx.blocks.set('1,10,0',{name:'iron_ore',position,boundingBox:'block'});
  ctx.bot.findBlocks = () => ctx.blocks.get('1,10,0').name === 'iron_ore' ? [position] : [];
  ctx.collectDrops = async () => {ctx.inventory.raw_iron = 1;};
  await assert.rejects(skills.mine_collect.handler({block:'iron_ore',count:4,minimum_count:2},ctx), /还差/);
});

test('within_reach cannot explore to satisfy a missing minimum', async () => {
  const ctx = makeContext();
  ctx.bot.findBlocks = () => [new Vec3(12, 10, 0)];
  ctx.exploreResource = () => assert.fail('left the local search');
  ctx.travelToBlock = () => assert.fail('walked to distant ore');
  await assert.rejects(skills.mine_collect.handler({
    block: 'iron_ore', count: 16, minimum_count: 1, within_reach: true,
  }, ctx), /没有/);
  assert.equal(ctx.digs.length, 0);
});

test('开巷道顺手采露出的铁矿并捡入背包，隐藏矿、脚下支撑和工具不匹配的钻矿保留', async () => {
  const ctx = makeContext({position: {x: .5, y: 10, z: .5}});
  const first = new Vec3(0, 11, 1), second = new Vec3(0, 11, 2);
  const hidden = new Vec3(-2, 11, 0), diamond = new Vec3(2, 11, 0), support = new Vec3(0, 9, 0);
  const ores = [first, second, hidden, diamond, support];
  observedIronWorld(ctx, p => {
    if (p.equals(diamond)) return 'diamond_ore';
    if (ores.some(ore => p.equals(ore))) return 'iron_ore';
    if (([0, 1].includes(p.x) && p.z === 0 && [10, 11, 12].includes(p.y)) ||
        (p.x === 0 && [1, 2].includes(p.z) && p.y === 10)) return 'cave_air';
    return p.x === -1 && p.y === 9 && p.z === 1 ? 'water' : 'stone';
  });
  const blockAt = ctx.bot.blockAt;
  ctx.bot.blockAt = p => {
    const block = blockAt(p);
    if (block.name.endsWith('_ore')) block.canHarvest = type => type >= (block.name === 'diamond_ore' ? 2 : 1);
    return block;
  };
  ctx.bot.heldItem = {type: 1};
  ctx.bot.inventory = {items: () => [ctx.bot.heldItem]};
  for (const entry of Object.values(ctx.bot.registry.blocksByName)) entry.minStateId = entry.maxStateId = entry.id;
  ctx.bot.world.getColumn = (cx, cz) => ({minY: 0, sections: [{palette: [1, 3], get({x, y, z}) {
    const block = ctx.bot.blockAt(new Vec3(cx * 16 + x, y, cz * 16 + z));
    return ctx.bot.registry.blocksByName[block.name]?.id ?? 0;
  }}]});
  ctx.bot.findBlocks = () => assert.fail('应通过已加载区块状态扫描本地候选');
  const pickupLocations = [new Vec3(.5, 10, 1.5), new Vec3(.5, 10, 2.5)];
  const wet = new Vec3(-.2, 10, 1.2), walked = [];
  ctx.collectDrops = async (range, name, {accept, exact}) => {
    assert.equal(range, 3);
    assert.equal(name, 'raw_iron');
    assert.equal(exact, true);
    assert.equal(accept({position: wet}), false);
    const position = pickupLocations.shift();
    assert.equal(accept({position}), true);
    ctx.bot.entity.position = position.clone();
    ctx.inventory.raw_iron = ctx.countItem('raw_iron') + 1;
  };
  ctx.walkOnce = async (x, y, z) => {
    walked.push([x, y, z]);
    ctx.bot.entity.position = new Vec3(x + .5, y, z + .5);
    return 'reached';
  };
  const result = await skills.strip_mine.handler({length: 1, branches: 0, direction: 'east', torchInterval: 0}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(result.data.ore_pickup, {picked: {raw_iron: 2}, missed: []});
  assert.deepEqual(ctx.digs, [{x: 0, y: 11, z: 1}, {x: 0, y: 11, z: 2}]);
  assert.deepEqual(walked, [[0, 10, 0], [1, 10, 0]]);
  assert.equal(ctx.countItem('raw_iron'), 2);
});

for (const mode of ['iron', 'diamond', 'wrong_pick', 'full', 'fall', 'lava']) {
  test(`换矿区顺路开采须核实镐、容量、落点和真实掉落 (${mode})`, async () => {
    const ctx = makeContext({position: {x: .5, y: 10, z: .5}});
    const p = new Vec3(1, 10, 0);
    const name = ['diamond', 'wrong_pick'].includes(mode) ? 'diamond_ore' : 'iron_ore';
    observedIronWorld(ctx, cell => {
      if (cell.equals(p)) return name;
      if (cell.equals(p.offset(0, -1, 0)) && mode === 'fall') return 'air';
      if (cell.equals(p.offset(0, -1, 0)) && mode === 'lava') return 'lava';
      return [10, 11].includes(cell.y) ? 'air' : 'stone';
    });
    const previousBlockAt = ctx.bot.blockAt;
    ctx.bot.blockAt = position => {
      const block = previousBlockAt(position);
      if (block.name === name) block.canHarvest = type => type >= (name === 'diamond_ore' ? 2 : 1);
      return block;
    };
    ctx.bot.entity.onGround = true;
    const tool = {type: mode === 'diamond' ? 2 : 1, slot: 36, maxDurability: 100, durabilityUsed: 0};
    ctx.bot.inventory = {items: () => [tool], emptySlotCount: () => mode === 'full' ? 0 : 1};
    ctx.bot.equip = async held => { ctx.bot.heldItem = held; };
    ctx.bot.findBlocks = () => ctx.bot.blockAt(p).name === name ? [p] : [];
    ctx.collectDrops = async (range, item, {accept, exact}) => {
      assert.equal(range, 3);
      assert.equal(exact, true);
      assert.ok(accept({position: p.offset(.5, .1, .5)}));
      ctx.inventory[item] = 1;
      ctx.bot.entity.position = p.offset(.5, 0, .5);
    };
    const state = {mined: 0};
    await gatherRouteOres(ctx, state);
    if (['iron', 'diamond'].includes(mode)) {
      assert.deepEqual(ctx.digs, [{x: 1, y: 10, z: 0}]);
      assert.ok(ctx.bot.entity.position.floored().equals(new Vec3(0, 10, 0)));
      assert.deepEqual(state.orePickup, {picked: {[mode === 'iron' ? 'raw_iron' : 'diamond']: 1}, missed: []});
    } else {
      assert.deepEqual(ctx.digs, []);
      assert.equal(state.orePickup, undefined);
    }
  });
}

test('下阶梯碰到钻矿会尝试拾取，只按实际新增背包数量核对', async () => {
  const ctx = makeContext({position: {x: .5, y: 10, z: .5}});
  const ore = new Vec3(0, 9, 1);
  observedIronWorld(ctx, p => {
    if (p.equals(ore)) return 'deepslate_diamond_ore';
    return p.x === 0 && p.z === 0 && [10, 11, 12].includes(p.y) ? 'air' : 'deepslate';
  });
  ctx.bot.findBlocks = () => ctx.bot.blockAt(ore).name === 'deepslate_diamond_ore' ? [ore] : [];
  ctx.inventory.diamond = 3;
  let attempted = false;
  ctx.collectDrops = async (_range, name, {accept}) => {
    assert.equal(name, 'diamond');
    assert.equal(accept({position: new Vec3(.5, 9, 1.5)}), true);
    attempted = true;
    return {picked: {diamond: 1}};
  };
  const result = await skills.strip_mine.handler({length: 0, shaft: 1, direction: 'south'}, ctx);
  assert.equal(attempted, true);
  assert.deepEqual(result.data.ore_pickup, {picked: {}, missed: [{item: 'diamond', broken: 1, picked: 0, positions: [{x: 0, y: 9, z: 1}]}]});
  assert.equal(ctx.countItem('diamond'), 3);
  assert.equal(ctx.bot.entity.position.y, 9);
});

test('燧石近身模式略过记住的砂砾，只采干地旁可见的一块并等到实际入包', async () => {
  const ctx = makeContext({position: {x: .5, y: 10, z: .5}});
  const old = new Vec3(-1, 10, 0), fresh = new Vec3(1, 10, 0), distant = new Vec3(4, 10, 0);
  const gravels = [old, fresh, distant];
  observedIronWorld(ctx, p => {
    if (gravels.some(gravel => p.equals(gravel))) return 'gravel';
    return p.z === 0 && ((p.x === 0 && p.y === 10) || p.y === 11) ? 'air' : 'stone';
  });
  ctx.bot.findBlocks = () => gravels.filter(p => ctx.bot.blockAt(p).name === 'gravel');
  ctx.travelToBlock = () => assert.fail('近身模式不能启动寻路');
  ctx.exploreResource = () => assert.fail('近身模式不能扩大探索');
  ctx.collectDrops = () => assert.fail('近身模式只等自动拾取');
  let ticks = 0;
  ctx.sleep = async () => { if (++ticks === 5) ctx.inventory.flint = 1; };
  const result = await skills.collect_flint.handler({nearby_only: true, avoid_positions: [old]}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(ctx.digs, [{x: 1, y: 10, z: 0}]);
  assert.equal(ticks, 5);
});

test('燧石回执给出真实候选的受阻坐标，排除项不重复寻路', async () => {
  const ctx = makeContext();
  const old = new Vec3(6, 10, 0), blocked = new Vec3(7, 10, 1);
  for (const p of [old, blocked]) ctx.blocks.set(`${p.x},${p.y},${p.z}`, {name: 'gravel', position: p});
  ctx.bot.findBlocks = () => [old, blocked];
  ctx.travelToBlock = async p => {
    assert.ok(p.equals(blocked));
    return 'unreachable';
  };
  await assert.rejects(skills.collect_flint.handler({avoid_positions: [old]}, ctx), error => {
    assert.equal(error.data.reason, 'gravel_no_reachable_face');
    assert.deepEqual(error.data.gravel_search.blocked_positions, [{x: 7, y: 10, z: 1}]);
    return true;
  });
});

test('燧石沿相连干岸接近砂砾，并核对安全拾取的真实掉落', async () => {
  const ctx = makeContext({position: {x: .5, y: 63, z: .5}});
  const gravel = new Vec3(4, 62, 1);
  const water = new Vec3(4, 61, 2);
  observedIronWorld(ctx, p => {
    if (p.equals(gravel)) return 'gravel';
    if (p.equals(water)) return 'water';
    return p.y >= 63 && p.x >= 0 && p.x <= 4 && (p.z === 0 || p.x === 4 && p.z === 1) ? 'air' : 'stone';
  });
  const blockAt = ctx.bot.blockAt;
  ctx.bot.blockAt = p => ({...blockAt(p), skyLight: 15});
  const originalDig = ctx.bot.dig;
  const entity = {name: 'item', position: gravel.offset(.5, .15, .5), getDroppedItem: () => ({name: 'flint'})};
  ctx.bot.dig = async block => {
    await originalDig(block);
    ctx.bot.entities = {1: entity};
  };
  const walked = [];
  ctx.walkOnce = async (x, y, z) => {
    walked.push([x, y, z]);
    ctx.bot.entity.position = new Vec3(x + .5, y, z + .5);
    return 'reached';
  };
  ctx.exploreResource = () => assert.fail('河岸采集不得向未验证地形展开通用探索');
  ctx.travelToBlock = () => assert.fail('需要沿实测干地接近砂砾');
  ctx.collectDrops = async (range, name, {accept, exact}) => {
    assert.equal(range, 2);
    assert.equal(name, 'flint');
    assert.equal(exact, true);
    assert.equal(accept(entity), true);
    assert.equal(accept({position: water.offset(.5, .1, .5)}), false);
    ctx.inventory.flint = 1;
  };
  const result = await skills.collect_flint.handler({riverbank_only: true}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.equal(result.data.gravel_search.broken, 1);
  assert.deepEqual(walked, [[4, 63, 0]]);
  assert.deepEqual(ctx.digs, [{x: 4, y: 62, z: 1}]);
});

test('河岸模式略过水下、开挖进水和没有天光的砂砾', async () => {
  const ctx = makeContext({position: {x: .5, y: 63, z: .5}});
  const flooded = new Vec3(2, 62, 1), submerged = new Vec3(3, 61, 1), cave = new Vec3(4, 62, 1);
  observedIronWorld(ctx, p => {
    if ([flooded, submerged, cave].some(target => p.equals(target))) return 'gravel';
    if (p.equals(new Vec3(3, 62, 1)) || (p.x === 4 && p.y === 61 && p.z === 2)) return 'water';
    return ((p.x >= 0 && p.x <= 4 && p.z === 0) || p.z === 1) && p.y >= 63 ? 'air' : 'stone';
  });
  const blockAt = ctx.bot.blockAt;
  ctx.bot.blockAt = p => ({...blockAt(p), skyLight: p.x >= 4 ? 0 : 15});
  ctx.exploreResource = () => assert.fail('不应回退到通用探索');
  ctx.walkOnce = () => assert.fail('没有合格候选时留在干地');
  await assert.rejects(skills.collect_flint.handler({riverbank_only: true}, ctx), e => e.data.reason === 'gravel_no_reachable_bank');
  assert.equal(ctx.digs.length, 0);
});

test('仅在遮挡下开巷时发现前方直射天光会原地停止', async () => {
  const ctx = makeContext({position: {x: .5, y: 10, z: .5}});
  observedIronWorld(ctx, p => p.x === 0 && p.z === 0 && [10, 11].includes(p.y) ? 'air' : 'stone');
  const blockAt = ctx.bot.blockAt;
  ctx.bot.blockAt = p => ({...blockAt(p), skyLight: p.x === 1 && p.y === 12 ? 15 : 0});
  ctx.walkOnce = () => assert.fail('不能进入无遮盖的区块');
  await assert.rejects(skills.strip_mine.handler({length: 1, branches: 0, direction: 'east', torchInterval: 0, covered_only: true}, ctx),
    error => error.data.reason === 'hazard' && /遮挡/.test(error.message));
  assert.equal(ctx.digs.length, 0);
});

test('近矿短通道缺少安全落脚点时保留矿壁，不换区或转入远程寻路', async () => {
  const ctx = makeContext();
  const position = new Vec3(10, 10, 0);
  ctx.blocks.set('10,10,0', {name: 'iron_ore', position, boundingBox: 'block'});
  ctx.bot.findBlocks = ({maxDistance}) => { assert.ok(maxDistance <= 16); return [position]; };
  ctx.exploreResource = () => assert.fail('近矿寻找越出区域');
  ctx.travelToBlock = () => assert.fail('缺少干燥路线时不应向矿点移动');
  await assert.rejects(skills.mine_collect.handler({block: 'iron_ore', count: 1, range: 48, local_vein: true}, ctx), /没有拿到/);
  assert.deepEqual(ctx.digs, []);
});
