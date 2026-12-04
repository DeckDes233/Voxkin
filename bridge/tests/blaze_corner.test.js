import assert from 'node:assert/strict';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import physicsModule from 'prismarine-physics';
import WorldSync from 'prismarine-world/src/worldsync.js';
import {Vec3} from 'vec3';
import {behindBlazeScreen, insideBlazeShieldAngle, shelteredBlazeApproach, turnBlazeCorner} from '../blaze_doorway.js';
import {blazeBehindCover} from '../combat_encounter.js';
import {netherRouteExclusion} from '../dry_footing.js';
import {retreatFromBlaze, skills} from '../skills/combat.js';

const registry = minecraftData('1.21.1');
const Block = blockFactory('1.21.1');

test('贴身烈焰堵住 _13 墙角时不穿地火，邻格恢复后走干地到掩体', async () => {
  // _13 保存的 x258–267、z262–268 地形。烈焰人只用已观察距离重建于西侧。
  const layers = [
    ['#....##...', '#.........', '#.........', '#..f......', '#....##...', '########..', 'nnn#####..'],
    ['#....##...', '#.........', '#.........', '#.........', '.....##...', '#+#+####..', 'nnn#####..'],
    ['#....##...', '#.........', '#.........', '..........', '.....##...', '#+#+####..', 'nnn#####..'],
  ];
  const names = {'#': 'nether_bricks', '.': 'air', f: 'fire', n: 'netherrack', '+': 'nether_brick_fence'};
  const blocks = new Map();
  layers.forEach((rows, layer) => rows.forEach((row, z) => {
    [...row].forEach((cell, x) => blocks.set(new Vec3(258 + x, 56 + layer, 262 + z).toString(), names[cell]));
  }));
  const {bot, ctx, controls} = courtyard(0.2, () => {}, blocks);
  const log = [];
  ctx.log = (...args) => log.push(args);
  const start = new Vec3(262.47797213696344, 56, 266.64728850755046);
  bot.entity.position = start.clone();
  bot.health = 14;
  const target = {id: 241, position: start.offset(-1.2996317590255713, 0, 0), name: 'blaze', isValid: true};
  bot.entities = {241: target};
  bot.inventory.slots[45] = {name: 'shield'};
  bot.inventory.items = () => [];
  bot.activateItem = () => { bot.usingHeldItem = true; };
  bot.deactivateItem = () => { bot.usingHeldItem = false; };
  const tick = ctx.sleep;
  ctx.sleep = async ms => {
    for (let elapsed = 0; elapsed < ms; elapsed += 50) await tick(50);
  };
  for (const stand of [new Vec3(261, 56, 266), new Vec3(262, 56, 265)]) {
    assert.equal(netherRouteExclusion(bot, {position: stand}), 1000);
  }
  assert.equal(await retreatFromBlaze(ctx, target), false);
  assert.ok(bot.entity.position.equals(start));
  assert.equal(bot.usingHeldItem, true);
  assert.ok(!Object.values(controls).some(Boolean));

  // 下一次观察时真读到火已熄灭，并以实机曾出现的 3.37 格间距重新检查。
  blocks.set(new Vec3(261, 56, 265).toString(), 'air');
  target.position = start.offset(-Math.sqrt(3.37 ** 2 - 0.15 ** 2), 0, 0.15);
  assert.equal(await retreatFromBlaze(ctx, target), false);
  assert.ok(bot.entity.position.distanceTo(target.position) > 5);
  assert.equal(blazeBehindCover(bot, target), false);
  assert.equal(await retreatFromBlaze(ctx, target), true, JSON.stringify({position: bot.entity.position, log}));
  assert.ok(!bot.entity.position.floored().equals(start.floored()));
  assert.equal(bot.entity.onGround, true);
  assert.ok(blazeBehindCover(bot, target));
  assert.ok(!Object.values(controls).some(Boolean));
});

for (const outcome of ['cooldown','continuous','refused']) test(`要塞五只射手夹击时用可见支撑面筑墙与撤回，${outcome}`, async t => {
  t.mock.timers.enable({apis:['Date'],now:100000});
  // _19 的阶梯侧面和东侧走廊已有地火，原来向西上阶的路线被封住。
  const blocks = new Map([[new Vec3(258,56,250).toString(),'air']]);
  for (const p of [[257,56,250],[260,56,251],[255,58,250],[254,59,250],[254,59,252]]) blocks.set(new Vec3(...p).toString(),'fire');
  for (const x of [254,255]) for (const z of [249,253]) blocks.set(new Vec3(x,59,z).toString(),'nether_bricks');
  const {bot,ctx,blazes,controls} = courtyard(1, () => {}, blocks);
  const start = new Vec3(256.6176564116551,57,251.4496488377605);
  bot.entity.position = start;
  const positions = [[253.088,59,253.202],[252.781,60,251.459],[252.549,59,249.769],
    [252.178,60,251.299],[265.67,56,252.572]];
  const flag = registry.entitiesByName.blaze.metadataKeys.indexOf('flags');
  blazes.forEach((e,i) => { e.position = new Vec3(...positions[i]); e.metadata[flag] = 1; });
  assert.ok(blazes.every(e => !behindBlazeScreen(bot,e,start)));
  assert.equal(shelteredBlazeApproach(bot,new Vec3(257,56,251),start.floored(),blazes),false);
  const stone = {name:'cobblestone',count:162}, sword = {name:'iron_sword',count:1};
  bot.inventory.slots[45]={name:'shield'};
  bot.inventory.items=()=>[stone,sword];
  bot.heldItem=sword;
  bot.equip=async item=>{bot.heldItem=item;};
  bot.activateItem=()=>{bot.usingHeldItem=true;};
  bot.deactivateItem=()=>{bot.usingHeldItem=false;};
  const placements = [];
  let acknowledge;
  bot.placeBlock=async (support,face)=>{
    assert.equal(bot.usingHeldItem,false);
    assert.equal(bot.heldItem,stone);
    assert.ok(blazes.every(e => !e.metadata[flag]));
    const p=support.position.plus(face);
    const eye=bot.entity.position.offset(0,1.62,0), center=support.position.offset(.5,.5,.5).plus(face.scaled(.5));
    const vector=center.minus(eye), length=vector.norm();
    assert.ok(length<=4.5 && eye.minus(center).dot(face)>0);
    assert.deepEqual(bot.world.raycast(eye,vector.scaled(1/length),length+.03).position,support.position);
    placements.push(p);
    return new Promise(resolve => {
      acknowledge = () => {
        assert.ok(bot.usingHeldItem);
        if(outcome!=='refused') {
          blocks.set(p.toString(),stone.name);
          stone.count--;
        }
        resolve();
      };
    });
  };
  bot._placeBlockWithOptions = (reference,face,options) => {
    assert.equal(options.forceLook,'ignore');
    return bot.placeBlock(reference,face);
  };
  const tick=ctx.sleep;
  let ticks=0;
  ctx.sleep=async ms=>{
    for(let delay=0;delay<ms;delay+=50) {
      t.mock.timers.tick(50);
      await tick(50);
      if(acknowledge) { acknowledge(); acknowledge=null; }
      if(++ticks === 18 && outcome !== 'continuous') blazes.forEach(e=>{ e.metadata[flag]=0; });
    }
  };
  const logs=[];
  ctx.log=msg=>logs.push(msg);
  ctx.retreatFrom=e=>retreatFromBlaze(ctx,e);
  ctx.findRangedWeapon=()=>null;
  ctx.countItem=()=>0;
  await assert.rejects(skills.fight_blaze.handler({count:1,timeout_s:18},ctx),error=>{
    assert.equal(error.data.blaze_combat.confirmed_deaths,0);
    assert.equal(error.data.blaze_combat.retreat,outcome==='cooldown'?'confirmed':'unconfirmed');
    return true;
  });
  assert.ok(bot.entity.onGround && !Object.values(controls).some(Boolean));
  if(outcome==='cooldown') {
    assert.ok(placements.length>0 && placements.length<=5 && stone.count===162-placements.length);
    assert.ok(start.distanceTo(bot.entity.position)>0.1 && start.floored().equals(bot.entity.position.floored()));
    assert.ok(blazes.every(e=>behindBlazeScreen(bot,e,bot.entity.position)));
    assert.ok(logs.includes('已在火线间实放遮挡方块'));
  } else {
    assert.equal(stone.count,162);
    assert.ok(outcome==='continuous' ? !placements.length : placements.length>0);
    assert.equal(new Set(placements.map(p=>p.toString())).size,placements.length);
    assert.ok(!logs.includes('已在火线间实放遮挡方块'));
  }
});

// _16 西向两级地狱砖阶，向东的上下两条射线都在 (258,59,251) 碰到下界岩。
function courtyardBlock({x, y, z}) {
  if (y >= 62 || (x >= 258 && y >= 59)) return 'netherrack';
  if (y === 56 && z === 250 && x === 258) return 'fire';
  if (y <= 55 || (y <= 58 && (z === 249 || z === 253))) return 'nether_bricks';
  if ((y === 56 && x <= 256) || (y === 57 && x <= 255) || (y === 58 && x <= 254)) return 'nether_bricks';
  return 'air';
}

function reach(feet, blaze) {
  const eye = feet.offset(0, 1.62, 0), p = blaze.position;
  return Math.hypot(Math.max(0, Math.abs(eye.x - p.x) - blaze.width / 2),
    Math.max(0, p.y - eye.y, eye.y - p.y - blaze.height),
    Math.max(0, Math.abs(eye.z - p.z) - blaze.width / 2));
}

function courtyard(inputScale, afterTick = () => {}, blocks = new Map()) {
  const world = {raycast: WorldSync.prototype.raycast, getBlock(point) {
    const p = point.floored();
    const b = Block.fromStateId(registry.blocksByName[blocks.get(p.toString()) || courtyardBlock(p)].defaultState, 0);
    b.position = p;
    return b;
  }};
  // 干地回执中的站位和关服实体快照。目标是回执中的 111 号烈焰人。
  const positions = [[252.791,59,253.599], [252.781,60,251.459], [252.185,59.204,249.816],
    [251.741,60.153,251.554], [265.848,56,252.577]];
  const blazes = positions.map((p, id) => ({id, name: 'blaze', position: new Vec3(...p),
    width: 0.6, height: 1.8, metadata: [], isValid: true}));
  const target = blazes[1], rear = blazes[4], trace = [];
  const controls = {forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false};
  const bot = {registry, version: '1.21.1', world, blockAt: point => world.getBlock(point),
    game: {dimension: 'the_nether'}, health: 20, usingHeldItem: true, inventory: {slots: []},
    entity: {position: new Vec3(256.4190188701916,57,251.4431436638883), velocity: new Vec3(0,0,0), yaw: 0, pitch: 0,
      eyeHeight: 1.62, onGround: true, effects: {}, attributes: {}},
    entities: Object.fromEntries(blazes.map(e => [e.id, e])),
    jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0,
    setControlState(key, value) { controls[key] = value; },
    async lookAt(point) {
      const p = this.entity.position;
      this.entity.yaw = Math.atan2(p.x - point.x, p.z - point.z);
    }};
  const physics = physicsModule.Physics(registry, world);
  const ctx = {bot, async sleep(ms) {
    assert.equal(ms, 50);
    const inputs = {...controls};
    // Mineflayer 的物理包未处理举盾减速；Java 1.21.1 使用物品时两轴输入均乘 0.2。
    for (const key of ['forward', 'back', 'left', 'right']) inputs[key] *= inputScale;
    physics.simulatePlayer(new physicsModule.PlayerState(bot, inputs), world).apply(bot);
    const {position: p, yaw, onGround} = bot.entity;
    const shield = p.offset(-Math.sin(yaw), 0, -Math.cos(yaw));
    assert.ok(bot.usingHeldItem);
    trace.push({y: p.y, onGround, eastVisible: !blazeBehindCover(bot, rear), jump: controls.jump,
      guardsTarget: insideBlazeShieldAngle(p, shield, target.position), guardsRear: insideBlazeShieldAngle(p, shield, rear.position)});
    afterTick(trace.at(-1), rear, target);
  }};
  return {bot, ctx, target, rear, controls, trace, blazes,
    turn: () => turnBlazeCorner(ctx, target, () => null, (p, e) => reach(p, e) <= 3)};
}

for (const scale of [1, 0.2]) test(`被五道火线夹击时举盾上两阶，移动输入乘 ${scale}`, async () => {
  const {bot, target, rear, trace, blazes, controls, turn} = courtyard(scale);
  assert.ok(blazes.every(e => !blazeBehindCover(bot, e)));
  assert.ok(reach(bot.entity.position, target) > 3);
  assert.equal(await turn(), true);
  const feet = bot.entity.position;
  assert.deepEqual(feet.floored(), new Vec3(254,59,251));
  assert.ok(bot.entity.onGround && reach(feet, target) <= 3);
  assert.ok(blazeBehindCover(bot, rear));
  assert.ok(blazes.slice(0,4).every(e => !blazeBehindCover(bot, e) && insideBlazeShieldAngle(feet, target.position, e.position)));
  assert.ok(trace.some(t => t.onGround && t.y === 58 && t.eastVisible));
  assert.ok(trace.every(t => t.guardsTarget));
  assert.ok(trace.length < 120 && !Object.values(controls).some(Boolean));
});

test('登上第一级时前后两侧同时蓄火，当帧停止继续上阶', async () => {
  const flags = registry.entitiesByName.blaze.metadataKeys.indexOf('flags');
  const {bot, controls, trace, turn} = courtyard(1, (state, rear, target) => {
    if (state.onGround && state.y === 58 && state.eastVisible) {
      rear.metadata[flags] = 1;
      target.metadata[flags] = 1;
    }
  });
  assert.equal(await turn(), false);
  assert.equal(trace.filter(t => t.jump).length, 1);
  assert.ok(bot.entity.onGround && bot.entity.position.y === 58);
  assert.ok(!Object.values(controls).some(Boolean));
});

test('只有后方射手蓄火时举盾倒走，上阶遮住它后转向前方', async () => {
  const flags = registry.entitiesByName.blaze.metadataKeys.indexOf('flags');
  const {rear, trace, turn} = courtyard(0.2);
  rear.metadata[flags] = 1;
  assert.equal(await turn(), true);
  assert.ok(trace.some(t => t.eastVisible && t.guardsRear));
  assert.ok(trace.at(-1).guardsTarget);
});
