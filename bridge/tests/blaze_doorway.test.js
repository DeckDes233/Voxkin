import assert from 'node:assert/strict';
import test from 'node:test';
import {EventEmitter} from 'node:events';
import {Vec3} from 'vec3';
import {blazeDoorway, blazeMeleeDeferred, completeBlazeDoorway, deferBlazeMelee} from '../blaze_doorway.js';
import {blazeMeleeAim} from '../blaze_gallery.js';
import {blazeBehindCover} from '../combat_encounter.js';
import {dryMiningFooting} from '../dry_footing.js';
import {skills} from '../skills/combat.js';

function room() {
  const blocks = new Map(), placements = [];
  const floor = {name:'nether_bricks', boundingBox:'block', shapes:[[0,0,0,1,1,1]]};
  const air = {name:'air', boundingBox:'empty', shapes:[]};
  const cobble = {name:'cobblestone', count:12};
  const target = {name:'blaze', id:1, position:new Vec3(0.5,64,-7.5), metadata:[0], isValid:true};
  const bot = Object.assign(new EventEmitter(), {entity:{position:new Vec3(0.5,64,0.5),onGround:true}, game:{dimension:'the_nether'}, health:20,
    entities:{1:target}, registry:{entitiesByName:{blaze:{metadataKeys:['flags']}}},
    inventory:{slots:{45:{name:'shield'}}, items:()=>[cobble]},
    blockAt(p) {
      const supported = p.y < 64 && Math.abs(p.x) < 7 && p.z > -4 && p.z < 7;
      return {...(blocks.get(p.floored().toString()) || (supported ? floor : air)),position:p.floored()};
    },
    world:{raycast(from, direction, distance) {
      for (let d=0.01; d<distance; d+=0.02) {
        const b=bot.blockAt(from.plus(direction.scaled(d)));
        if (b.boundingBox === 'block') return b;
      }
      return null;
    }},
    async lookAt() {}, activateItem() {this.usingHeldItem=true;}, deactivateItem() {this.usingHeldItem=false;},
  });
  const ctx = {bot, log() {}, findRangedWeapon:()=>null, countItem:()=>0, async sleep() {},
    async placeBlock({x,y,z,block}) {
      const p=new Vec3(x,y,z);
      assert.equal(block, cobble.name);
      assert.ok(cobble.count > 0 && bot.entity.position.distanceTo(p) <= 4);
      placements.push(p);
      cobble.count--;
      blocks.set(p.toString(), {...floor,name:block});
    }};
  return {bot,ctx,cobble,target,placements,blocks};
}

test('利用真实库存补齐门边，保留可通行的门洞、侧面和背后退路', async () => {
  const {bot,ctx,target,cobble,placements} = room();
  const plan=blazeDoorway(bot,target);
  assert.equal(plan.missing.length,7);
  bot.equip=async()=>{};
  let jump = false;
  bot.setControlState=(_key,value)=>{ jump=value; };
  ctx.sleep=async()=>{
    bot.entity.position.y = jump ? 64.65 : 64;
    bot.entity.onGround = !jump;
  };
  bot.placeBlock=(reference,face) => {
    const target=reference.position.plus(face);
    return ctx.placeBlock({block:'cobblestone',x:target.x,y:target.y,z:target.z});
  };
  await completeBlazeDoorway(ctx,plan,()=>true);
  assert.equal(cobble.count,5);
  assert.equal(placements.length,7);
  assert.equal(blazeDoorway(bot,target).missing.length,0);
  assert.equal(bot.blockAt(plan.opening).name,'air');
  assert.equal(bot.blockAt(plan.opening.offset(0,1,0)).name,'air');
  assert.equal(bot.blockAt(plan.opening.offset(0,2,0)).name,'cobblestone');
  assert.equal(bot.blockAt(plan.peek).name,'air');
  assert.ok(await completeBlazeDoorway(ctx,blazeDoorway(bot,target),()=>false));
  assert.equal(cobble.count,5);
});

test('新火球、取消、服务器未落块都阻止继续搭建', async () => {
  for (const reason of ['fire','cancel','missing']) {
    const {bot,ctx,target,placements}=room(), plan=blazeDoorway(bot,target);
    if (reason === 'cancel') ctx.interrupted=true;
    if (reason === 'missing') ctx.placeBlock=async()=>{};
    assert.equal(await completeBlazeDoorway(ctx,plan,()=>reason !== 'fire' || !placements.length),false);
    assert.equal(placements.length,reason === 'fire' ? 1 : 0);
  }
});

test('无法接近的敌人移动或角色换巡点后立即解除暂避', () => {
  const {bot,target}=room();
  deferBlazeMelee(bot,target);
  assert.equal(blazeMeleeDeferred(bot,target),true);
  target.position.y-=2;
  assert.equal(blazeMeleeDeferred(bot,target),false);
  deferBlazeMelee(bot,target);
  bot.entity.position.x+=5;
  assert.equal(blazeMeleeDeferred(bot,target),false);
});

for (const approaches of [false, true]) test(`火球过后才搭门，烈焰人${approaches ? '靠近就从门边出剑' : '不靠近就换巡点'}`, async t => {
  t.mock.timers.enable({apis:['Date'],now:100000});
  const {bot,ctx,target,placements}=room();
  const controls = {};
  let rods = 0;
  bot.setControlState = (key,value) => { controls[key] = value; };
  bot.attack = enemy => {
    assert.equal(enemy,target);
    assert.ok(!bot.usingHeldItem && bot.entity.position.x >= 1.2);
    bot.emit('entityDead',enemy);
    enemy.isValid=false;
  };
  ctx.collectDrops=async()=>{ rods++; };
  ctx.countItem=()=>rods;
  const fire={name:'small_fireball',id:2,position:new Vec3(0.5,65,-1),velocity:new Vec3(0,0,0.3)};
  ctx.sleep=async ms=>{
    t.mock.timers.tick(ms);
    const active=Date.now()>=100300 && Date.now()<101200;
    target.metadata[0]=active ? 1 : 0;
    if(active) bot.entities[2]=fire;
    else delete bot.entities[2];
    if (approaches && placements.length === 7) {
      target.position = new Vec3(1.5,64,-1.75);
      if (ms === 50 && controls.right) bot.entity.position.x += 0.25;
    }
  };
  const place=ctx.placeBlock;
  ctx.placeBlock=async args=>{
    assert.ok(Date.now()>=101200 && !bot.usingHeldItem);
    await place(args);
  };
  ctx.retreatFrom=async()=>false;
  const action=skills.fight_blaze.handler({count:1},ctx);
  if (approaches) assert.equal((await action).status,'succeeded');
  else await assert.rejects(action,/还差/);
  assert.equal(placements.length,7);
  assert.equal(rods,Number(approaches));
  assert.equal(blazeMeleeDeferred(bot,target),!approaches);
});

const openingScenarios = [
  {name: '可持盾抵达剑距', stepSize: 0.36, hits: 1},
  {name: '落点仍差剑距就退回', stepSize: 0.24, hits: 0},
  {name: '途中封闭就退回', stepSize: 0.36, hits: 0, blocked: true},
  {name: '出现夹击就交回撤退', stepSize: 0.36, hits: 0, crossfire: true},
];
for (const {name, stepSize, hits, blocked, crossfire} of openingScenarios) test(`实测门框的第二格${name}`, async t => {
  t.mock.timers.enable({apis: ['Date'], now: 100000});
  const {bot, ctx, target, blocks} = room();
  const home = new Vec3(315, 56, 250), peek = home.offset(0, 0, 1), opening = home.offset(1, 0, 1);
  const localBlockAt = bot.blockAt;
  const inRoom = point => point.minus(home).offset(0, 64, 0);
  bot.blockAt = point => ({...localBlockAt(inRoom(point)), position: point.floored()});
  const brick = bot.blockAt(home.offset(0, -1, 0));
  // _09 关服保存的门框和第二次真实战斗中实体 141 的脚位。
  const frame = [[1, 0, 0, 'blackstone'], [1, 1, 0, 'cobblestone'], [1, 2, 0, 'cobblestone'],
    [1, 0, 2, 'cobbled_deepslate'], [1, 1, 2, 'netherrack'], [1, 2, 2, 'blackstone'], [1, 2, 1, 'blackstone']];
  for (const [x, y, z, name] of frame) blocks.set(new Vec3(x, y + 64, z).toString(), {...brick, name});
  bot.entity.position = new Vec3(315.6058543659141, 56, 250.52824031399606);
  Object.assign(target, {id: 141, width: 0.6, height: 1.8, position: new Vec3(315.5, 56, 254.8)});
  delete bot.entities[1];
  bot.entities[target.id] = target;
  const recordedTarget = new Vec3(319.64592216195746, 56, 252.42635784192962);
  const recorded = {...target, position: recordedTarget};
  assert.equal(blazeBehindCover(bot, target), false);
  assert.equal(blazeBehindCover(bot, recorded), true);
  assert.equal(blazeMeleeAim(bot, recorded, peek.offset(0.5, 0, 0.5)), null);
  assert.ok(blazeMeleeAim(bot, recorded, opening.offset(0.5, 0, 0.5)));

  const controls = {}, visits = [home];
  let targetMoved = false, pathChanged = false, doorSince, reachedSwordRange = false, retreatRequested = false;
  bot.setControlState = (key, value) => { controls[key] = value; };
  bot.lookAt = async aim => {
    const feet = bot.entity.position;
    bot.entity.yaw = Math.atan2(feet.x - aim.x, feet.z - aim.z);
  };
  bot.attack = entity => {
    assert.equal(entity, target);
    assert.ok(!bot.usingHeldItem && bot.entity.position.floored().equals(opening));
    bot.emit('entityHurt', entity, bot.entity);
    entity.isValid = false;
  };
  ctx.log = message => {
    if (message === '在实测两格高门口侧面等待烈焰人') doorSince = Date.now();
    if (message === '已持盾走到烈焰人门洞剑距') reachedSwordRange = true;
  };
  ctx.retreatFrom = async () => {
    retreatRequested = true;
    return false;
  };
  ctx.sleep = async ms => {
    t.mock.timers.tick(ms);
    if (!targetMoved && bot.usingHeldItem) {
      targetMoved = true;
      target.position = recordedTarget;
    }
    const forward = Number(Boolean(controls.forward)) - Number(Boolean(controls.back));
    const right = Number(Boolean(controls.right)) - Number(Boolean(controls.left));
    if (!forward && !right) return;
    assert.ok(bot.usingHeldItem);
    const yaw = bot.entity.yaw;
    // 模拟服务器在格内不同位置确认落脚，借此区分已经到格和实际进入剑距。
    const stride = stepSize / Math.hypot(forward, right);
    const next = bot.entity.position.offset(stride * (Math.cos(yaw) * right - Math.sin(yaw) * forward), 0,
      stride * (-Math.sin(yaw) * right - Math.cos(yaw) * forward));
    assert.ok(dryMiningFooting(bot, next));
    bot.entity.position = next;
    const foot = next.floored();
    if (!visits.at(-1).equals(foot)) visits.push(foot);
    if (!pathChanged && foot.equals(peek) && (blocked || crossfire)) {
      pathChanged = true;
      if (blocked) blocks.set(inRoom(opening).toString(), brick);
      if (crossfire) bot.entities[142] = {...target, id: 142, position: new Vec3(312.5, 56, 251.5)};
    }
  };

  await assert.rejects(skills.fight_blaze.handler({count: 1}, ctx), error => {
    const combat = error.data.blaze_combat;
    assert.equal(combat.swings, hits, error.message);
    assert.equal(combat.confirmed_hits, hits);
    assert.equal(combat.confirmed_deaths, 0);
    assert.equal(error.data.inventory.blaze_rod, 0);
    if (!hits) {
      assert.equal(combat.retreat, crossfire ? 'unconfirmed' : 'already_sheltered', error.message);
      assert.equal(combat.stop, 'no_melee_position');
    }
    return true;
  });
  assert.ok(Number.isFinite(doorSince));
  assert.equal(reachedSwordRange, hits > 0);
  assert.equal(retreatRequested, Boolean(crossfire));
  if (crossfire) assert.deepEqual(visits, [home, peek]);
  else if (blocked) assert.deepEqual(visits, [home, peek, home]);
  else if (hits) assert.deepEqual(visits, [home, peek, opening]);
  else assert.deepEqual(visits, [home, peek, opening, peek, home]);
  if (!hits) assert.ok(Date.now() - doorSince < 4800);
});
