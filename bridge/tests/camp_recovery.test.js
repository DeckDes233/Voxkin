import assert from 'node:assert/strict';
import test from 'node:test';
import {EventEmitter} from 'node:events';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import physicsModule from 'prismarine-physics';
import WorldSync from 'prismarine-world/src/worldsync.js';
import {Vec3} from 'vec3';
import {bindFloodedCamp, leaveBuriedCamp, matchesFloodedCamp, repairFloodedCamp, returnableRoof} from '../camp_recovery.js';
import {playerOverlapsBlock} from '../placement.js';
import {navigationPathfinderPlugin} from '../navigation_session.js';
import {onConnectedBank, sameWaterStall, touchesWater, waterEscapeSite, waterRecoveryCanRelease} from '../water_escape.js';

const version = '1.21.1';
const registry = minecraftData(version);
const Block = blockFactory(version);
const {Physics, PlayerState} = physicsModule;
const floor = new Vec3(-45, 59, 8);
const roof = floor.offset(0, 3, 0);
const lower = new Vec3(-44, 61, 8);
const upper = lower.offset(0, 1, 0);

// run12 闭档的局部截面。行从 z=6 开始，列从 x=-49 开始。
const layers = [
  ['sDSSSSggg', 'DGSSSSggg', 'GGGSSSggg', 'GGGSSSggg', 'GGGSSSggg'],
  ['ssssssggg', 'sssssgggg', 'ssss8gggg', 'sDDDgSggg', 'DDDDSSggg'],
  ['ssssssgpp', 'sssssgg00', 'ssss18800', 'sDDDggg00', 'DDDDDggg0'],
  ['00ssssk00', '0ssssg000', 'ssssL1000', 'sTTTgg000', 'TTTTDg000'],
  ['.........', '.........', '.........', '.....g...', '....Tg...'],
];
const names = {S: 'stone', G: 'granite', D: 'dirt', T: 'grass_block',
  s: 'sand', g: 'gravel', L: 'oak_log', p: 'seagrass', k: 'kelp', '.': 'air'};

function campScene({dry = false, drain = true, intact = false, dirtCount = 9, simulateWet = false} = {}) {
  const changes = new Map();
  const controls = {forward: false, back: false, right: false, left: false, jump: false, sneak: false, sprint: false};
  const placements = [];
  const digs = [];
  const ticks = [];
  const stimulus = {look: null, tick: null, sameWorld: true, hostile: false};
  const inventory = [{name: 'dirt', count: dirtCount}];

  function getBlock(point) {
    const p = point.floored();
    const edited = changes.get(p.toString());
    if (edited) return edited;
    const cell = layers[p.y - 59]?.[p.z - 6]?.[p.x + 49] ?? (p.y < 63 ? 'S' : '.');
    const block = names[cell] ? Block.fromProperties(names[cell], {}, 0)
      : Block.fromProperties('water', {level: Number(cell)}, 0);
    return Object.assign(block, {position: p, skyLight: p.y >= 63 ? 15 : 0});
  }

  function setBlock(p, name, properties = {}) {
    const block = Block.fromProperties(name, properties, 0);
    changes.set(p.toString(), Object.assign(block, {position: p, skyLight: p.y >= 63 ? 15 : 0}));
  }

  function clearInterior() {
    setBlock(floor.offset(0, 1, 0), 'air');
    setBlock(floor.offset(0, 2, 0), 'air');
  }

  if (dry) {
    clearInterior();
    setBlock(upper, intact ? 'gravel' : 'dirt');
    setBlock(lower, intact ? 'gravel' : 'dirt');
    if (intact) setBlock(lower.offset(1, 0, 0), 'gravel');
  }

  const world = {getBlock, raycast: WorldSync.prototype.raycast};
  const bot = Object.assign(new EventEmitter(), {
    version, registry, world, blockAt: getBlock, game: {dimension: 'overworld', minY: -64, height: 384},
    time: {isDay: true, timeOfDay: 700, age: 0},
    health: 20, food: 12, oxygenLevel: 20,
    entity: {
      position: new Vec3(-44.7, dry ? 60 : 60.017943333903, 8.518622995320131),
      velocity: new Vec3(0, dry ? -0.0784000015258789 : -0.05300000357627887, 0),
      width: 0.6, height: 1.8, eyeHeight: 1.62, yaw: 0, pitch: 0, onGround: dry, isInWater: !dry,
      effects: {}, attributes: {},
    },
    jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0, inventory: {slots: [], items: () => inventory},
    entities: {}, heldItem: null,
    async equip(item) { this.heldItem = item; },
    setControlState(name, value) { controls[name] = value; },
    getControlState(name) { return controls[name]; },
    clearControlStates() { for (const key of Object.keys(controls)) controls[key] = false; },
    async lookAt(point) {
      const vector = point.minus(this.entity.position.offset(0, this.entity.eyeHeight, 0));
      this.entity.yaw = Math.atan2(-vector.x, -vector.z);
      this.entity.pitch = Math.atan2(vector.y, Math.hypot(vector.x, vector.z));
      await stimulus.look?.(point);
    },
    async _placeBlockWithOptions(reference, face, {delta} = {}) {
      const target = reference.position.plus(face);
      const before = getBlock(target).name;
      const anchor = reference.position.plus(delta ?? new Vec3(0.5 + face.x / 2, 0.5 + face.y / 2, 0.5 + face.z / 2));
      const eye = this.entity.position.offset(0, this.entity.eyeHeight, 0);
      const direction = anchor.minus(eye);
      const distance = direction.norm();
      const hit = world.raycast(eye, direction.scaled(1 / distance), distance + 0.02);
      placements.push({target, anchor, before, oxygen: this.oxygenLevel, wet: touchesWater(this),
        feet: this.entity.position.clone(), onGround: this.entity.onGround});
      assert.equal(this.heldItem?.name, 'dirt');
      assert.ok(this.heldItem.count > 0);
      assert.ok(distance < 4.5);
      assert.ok(hit?.position.equals(reference.position));
      assert.ok(hit.intersect.distanceTo(anchor) < 0.005);
      assert.equal(playerOverlapsBlock(this.entity, target), false);
      this.heldItem.count -= 1;
      setBlock(target, 'dirt');
    },
  });
  bot.placeBlock = (reference, face) => bot._placeBlockWithOptions(reference, face);
  let drainTicks = 0;
  const physics = Physics(registry, world);
  const ctx = {
    bot, interrupted: false, goalId: 'stage:s5', autonomousGoal: true,
    getRememberedShelter: () => ({position: {x: -45, y: 59, z: 8}, size: 3, dimension: 'overworld'}),
    sameWorldSession: () => stimulus.sameWorld,
    nearbyHostiles: () => stimulus.hostile ? [{name: 'creeper'}] : [],
    countItem: name => inventory.find(item => item.name === name)?.count ?? 0,
    async breakBlock({x, y, z}) {
      const target = new Vec3(x, y, z);
      digs.push(target);
      assert.ok(target.equals(roof));
      assert.equal(getBlock(target).name, 'oak_log');
      assert.equal(touchesWater(bot), false);
      setBlock(target, 'air');
    },
    async sleep(ms = 50) {
      for (let elapsed = 0; elapsed < ms; elapsed += 50) {
        bot.time.age += 1;
        assert.ok(bot.time.age <= (bot.oxygenLevel == null ? 330 : 120), '内存场景超过有界物理步数');
        // 退水由替身推进。退水后由 Prismarine 物理计算落地和起跳。
        if (drain && changes.has(upper.toString()) && changes.has(lower.toString()) && touchesWater(bot)) {
          drainTicks += 1;
          if (drainTicks === 3) {
            clearInterior();
            bot.entity.onGround = false;
            bot.entity.isInWater = false;
          }
        }
        if (simulateWet || !touchesWater(bot)) physics.simulatePlayer(new PlayerState(bot, controls), world).apply(bot);
        ticks.push({feet: bot.entity.position.clone(), landed: bot.entity.onGround, jump: controls.jump});
        await stimulus.tick?.();
      }
    },
  };
  return {ctx, bot, world, controls, placements, digs, ticks, stimulus, setBlock};
}

async function assertStopped(action, ctx) {
  let result;
  try {
    result = await action(ctx);
  } catch (error) {
    if (error.code === 'ERR_ASSERTION') throw error;
    return;
  }
  assert.ok(result === false || result === null, '中止不能返回成功');
}

test('进水地堡从屋内先封上口再封下口并验实退水', async () => {
  const {ctx, bot, placements, digs} = campScene();
  assert.equal(touchesWater(bot), true);
  assert.equal(await repairFloodedCamp(ctx), true);
  assert.deepEqual(placements.map(({target}) => target), [upper, lower]);
  assert.equal(placements[0].before, 'water');
  assert.equal(placements[0].wet, true);
  assert.equal(placements[0].oxygen, 20);
  assert.ok(placements[0].anchor.y < upper.y + 0.5, '面心被原木遮挡，必须使用低沿');
  assert.equal(placements[1].before, 'water');
  assert.equal(touchesWater(bot), false);
  assert.equal(waterRecoveryCanRelease(bot), true);
  assert.equal(bot.blockAt(roof).name, 'oak_log');
  assert.equal(ctx.countItem('dirt'), 7);
  assert.deepEqual(digs, []);
});

test('封水后沿原竖井三次跳垫并实证站回连通干地', async () => {
  const {ctx, bot, placements, digs, controls, ticks} = campScene();
  assert.equal(await repairFloodedCamp(ctx), true);
  assert.equal(await leaveBuriedCamp(ctx), true);
  assert.deepEqual(digs, [roof]);
  const pillars = placements.slice(2);
  assert.deepEqual(pillars.map(({target}) => target), [1, 2, 3].map(y => floor.offset(0, y, 0)));
  for (const {target, feet, onGround, before} of pillars) {
    assert.equal(before, 'air');
    assert.equal(onGround, false);
    assert.ok(feet.y >= target.y + 1);
    assert.ok(ticks.some(tick => tick.landed && Math.abs(tick.feet.y - target.y - 1) < 0.01));
  }
  assert.equal(bot.entity.position.y, 63);
  assert.equal(bot.entity.onGround, true);
  assert.equal(onConnectedBank(bot), true);
  assert.equal(ctx.countItem('dirt'), 4);
  assert.ok(Object.values(controls).every(value => !value));
});

test('未开墙的干地堡直接开顶并以三块泥土走回干岸', async () => {
  const {ctx, bot, placements, digs} = campScene({dry: true, intact: true});
  assert.equal(await repairFloodedCamp(ctx), false);
  assert.equal(await leaveBuriedCamp(ctx), true);
  assert.deepEqual(digs, [roof]);
  assert.deepEqual(placements.map(({target}) => target), [1, 2, 3].map(y => floor.offset(0, y, 0)));
  assert.equal(bot.blockAt(upper).name, 'gravel');
  assert.equal(bot.blockAt(lower).name, 'gravel');
  assert.equal(ctx.countItem('dirt'), 6);
  assert.equal(onConnectedBank(bot), true);
});

test('封水转向时收到撤销不会放方块', async () => {
  const {ctx, placements, stimulus} = campScene();
  let cancelled = false;
  stimulus.look = () => { cancelled = ctx.interrupted = true; };
  await assertStopped(repairFloodedCamp, ctx);
  assert.equal(cancelled, true);
  assert.deepEqual(placements, []);
});

test('封水转向时上口变成源水停止施工', async () => {
  const {ctx, bot, placements, setBlock, stimulus} = campScene();
  stimulus.look = () => setBlock(upper, 'water', {level: 0});
  await assertStopped(repairFloodedCamp, ctx);
  assert.equal(Number(bot.blockAt(upper).getProperties().level), 0);
  assert.deepEqual(placements, []);
});

test('封水没有命中可靠附着面时不会试放', async () => {
  const {ctx, world, placements} = campScene();
  world.raycast = () => null;
  await assertStopped(repairFloodedCamp, ctx);
  assert.deepEqual(placements, []);
});

test('封水低氧时不开始施工', async () => {
  const {ctx, bot, placements} = campScene();
  bot.oxygenLevel = 8;
  await assertStopped(repairFloodedCamp, ctx);
  assert.deepEqual(placements, []);
});

test('瞄准上格期间氧气降到临界值时停止放置', async () => {
  const {ctx, bot, placements, stimulus} = campScene();
  stimulus.look = () => { bot.oxygenLevel = 9; };
  await assertStopped(repairFloodedCamp, ctx);
  assert.equal(bot.oxygenLevel, 9);
  assert.deepEqual(placements, []);
});

test('离开记忆地堡的安全脚位后不继续封水', async () => {
  const {ctx, bot, placements, stimulus} = campScene();
  stimulus.look = () => { bot.entity.position = new Vec3(-43.5, 61, 8.5); };
  await assertStopped(repairFloodedCamp, ctx);
  assert.equal(bot.entity.position.floored().x, -44);
  assert.deepEqual(placements, []);
});

test('封上缺口却没有实际退水时不能报告恢复', async () => {
  const {ctx, bot, placements, digs} = campScene({drain: false});
  await assertStopped(repairFloodedCamp, ctx);
  assert.deepEqual(placements.map(({target}) => target), [upper, lower]);
  assert.equal(touchesWater(bot), true);
  assert.ok(bot.time.age <= 120);
  assert.deepEqual(digs, []);
});

test('封住下口但顶侧仍在流水时保护原木屋顶', async () => {
  const {ctx, bot, digs, placements, setBlock} = campScene({dry: true});
  setBlock(upper, 'water', {level: 1});
  await assertStopped(leaveBuriedCamp, ctx);
  assert.equal(bot.blockAt(roof).name, 'oak_log');
  assert.deepEqual(digs, []);
  assert.deepEqual(placements, []);
});

test('开顶后首次起跳发现敌对生物即释放跳键并停止垫高', async () => {
  const {ctx, controls, placements, digs, stimulus} = campScene({dry: true});
  stimulus.tick = () => { if (controls.jump) stimulus.hostile = true; };
  await assertStopped(leaveBuriedCamp, ctx);
  assert.equal(stimulus.hostile, true);
  assert.deepEqual(digs, [roof]);
  assert.deepEqual(placements, []);
  assert.ok(Object.values(controls).every(value => !value));
});

test('封水瞄准期间切换世界时不在新世界放置', async () => {
  const {ctx, placements, stimulus} = campScene();
  stimulus.look = () => { stimulus.sameWorld = false; };
  await assertStopped(repairFloodedCamp, ctx);
  assert.equal(stimulus.sameWorld, false);
  assert.deepEqual(placements, []);
});

test('夜间保留干燥地堡的原木屋顶', async () => {
  const {ctx, bot, digs, placements} = campScene({dry: true});
  Object.assign(bot.time, {isDay: false, timeOfDay: 18000});
  await assertStopped(leaveBuriedCamp, ctx);
  assert.equal(bot.blockAt(roof).name, 'oak_log');
  assert.deepEqual(digs, []);
  assert.deepEqual(placements, []);
});

test('垫脚材料不足三块时不开地堡屋顶', async () => {
  const {ctx, bot, digs, placements} = campScene({dry: true, dirtCount: 2});
  await assertStopped(leaveBuriedCamp, ctx);
  assert.equal(bot.blockAt(roof).name, 'oak_log');
  assert.deepEqual(digs, []);
  assert.deepEqual(placements, []);
});

test('没有已记忆地堡时沿竖井撤离返回不适用', async () => {
  const {ctx, digs, placements} = campScene({dry: true});
  ctx.getRememberedShelter = () => null;
  assert.equal(await leaveBuriedCamp(ctx), null);
  assert.deepEqual(digs, []);
  assert.deepEqual(placements, []);
});

test('等待满氧包缺失时以连续干燥眼位的服务器刻确认，眼位未露出不施工', async () => {
  const room = campScene();
  room.bot.oxygenLevel = undefined;
  room.bot.entity.position.y = 60.2;
  assert.equal(await repairFloodedCamp(room.ctx), true);
  assert.ok(room.ctx.campDryTicks >= 100 && room.bot.time.age >= 200);
  assert.equal(room.bot.oxygenLevel, undefined);
  const low = campScene();
  low.bot.oxygenLevel = undefined;
  await assertStopped(repairFloodedCamp, low.ctx);
  assert.equal(low.placements.length, 0);
  assert.ok(!low.controls.jump);
});

test('水锁只记住相同身体和地形的无进展，紧急缺氧立即重新处理', () => {
  const {bot, setBlock} = campScene();
  const failed = waterEscapeSite(bot);
  assert.ok(sameWaterStall(bot, failed));
  bot.oxygenLevel = 6;
  assert.ok(!sameWaterStall(bot, failed));
  bot.oxygenLevel = 20;
  setBlock(upper, 'dirt');
  assert.ok(!sameWaterStall(bot, failed));
  const changed = waterEscapeSite(bot);
  bot.entity = {...bot.entity};
  assert.ok(!sameWaterStall(bot, changed));
});

test('冷启动的封水权限绑定会话、世界、角色和当前室内位置', () => {
  const {bot, ctx} = campScene();
  Object.assign(ctx,{sessionId:'session',worldId:'world'});
  const info = {session_id: 'session', world_id: 'world', goal_id: 'stage:s5'};
  const request = {shelter: ctx.getRememberedShelter(), camp_recovery: info};
  const binding = bindFloodedCamp(bot, request, 'session', 'world');
  assert.equal(matchesFloodedCamp(binding, ctx), true);
  for (const change of [{session_id:'past'}, {world_id:'remote'}, {goal_id:'stage:s4'}]) {
    assert.equal(bindFloodedCamp(bot, {...request, camp_recovery:{...info,...change}}, 'session', 'world'), null);
  }
  assert.equal(bindFloodedCamp(bot, {shelter:request.shelter}, 'session', 'world'), null);
  bot.entity = {...bot.entity};
  assert.equal(matchesFloodedCamp(binding, ctx), false);
  bot.entity.position = new Vec3(0,0,0);
  assert.equal(bindFloodedCamp(bot, request, 'session', 'world'), null);
});

test('封顶只选择可安全回收的方块并从现有库存另留三块垫脚', () => {
  const {bot} = campScene();
  const stock = [{name:'clay',count:1}, {name:'dirt',count:3}];
  bot.inventory.items = () => stock;
  assert.equal(returnableRoof(bot), undefined);
  stock[1].count += 1;
  assert.equal(returnableRoof(bot).name,'dirt');
  stock[1].count -= 1;
  stock.unshift({name:'oak_log',count:1});
  assert.equal(returnableRoof(bot).name,'oak_log');
});

test('无氧气包且装备与瞄准各等待两刻时，在水流中维持眼位直到封口完成', async () => {
  const room = campScene({simulateWet: true});
  room.bot.oxygenLevel = undefined;
  const equip = room.bot.equip.bind(room.bot);
  room.bot.equip = async item => {
    await room.ctx.sleep(100);
    await equip(item);
  };
  room.stimulus.look = async () => room.ctx.sleep(100);
  assert.equal(await repairFloodedCamp(room.ctx), true);
  assert.equal(room.placements.length, 2);
  assert.ok(room.placements.every(p => p.feet.y > 60.18));
  assert.equal(room.controls.jump, false);
  assert.equal(room.bot.entity.onGround, true);
});

test('已开顶的营地从朝上开始，使用生产转向限速，在地面完成大角度转身后再逐层起跳', async () => {
  const {ctx, bot, setBlock, digs, placements, ticks} = campScene({dry:true, dirtCount:7});
  setBlock(roof, 'air');
  bot.entity.pitch = 1.34;
  bot.entity.yaw = 4.804;
  let now = 0;
  bot.look = (yaw, pitch) => {
    bot.entity.yaw = yaw;
    bot.entity.pitch = pitch;
  };
  navigationPathfinderPlugin(actor => {
    actor.pathfinder = {goal:null, setGoal() {}, movements:{exclusionAreasStep:[]}};
  }, {now: () => (now += 25)})(bot);
  const sleep = ctx.sleep;
  const jumps = [];
  ctx.sleep = async ms => {
    if (bot.getControlState('jump') && bot.entity.onGround) jumps.push(bot.entity.pitch);
    await sleep(ms);
  };
  assert.equal(await leaveBuriedCamp(ctx, true), true);
  assert.deepEqual(digs, []);
  assert.equal(jumps.length, 3);
  assert.ok(jumps.every(angle => angle < -1.35));
  assert.equal(placements.length, 3);
  assert.equal(ctx.countItem('dirt'), 4);
  assert.equal(bot.entity.position.y, 63);
  assert.equal(bot.entity.onGround, true);
  assert.ok(ticks.some(t => t.feet.y > 63));
});

test('仅续接已开竖井时不破坏新顶盖，预瞄期间取消或转向失败都不能起跳', async () => {
  for (const reason of ['lid','cancel','turn','block']) {
    const room = campScene({dry:true, dirtCount:7});
    if (reason !== 'lid') room.setBlock(roof, 'air');
    if (reason === 'cancel') room.stimulus.look = () => { room.ctx.interrupted = true; };
    if (reason === 'turn') room.bot.lookAt = async () => false;
    if (reason === 'block') room.stimulus.look = () => room.setBlock(roof, 'gravel');
    await assert.rejects(leaveBuriedCamp(room.ctx, true));
    assert.equal(room.controls.jump, false);
    assert.equal(room.ticks.length, 0);
    assert.deepEqual(room.digs, []);
    assert.deepEqual(room.placements, []);
  }
});
