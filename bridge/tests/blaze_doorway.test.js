import assert from 'node:assert/strict';
import test from 'node:test';
import {EventEmitter} from 'node:events';
import {Vec3} from 'vec3';
import {blazeDoorway, blazeMeleeDeferred, completeBlazeDoorway, deferBlazeMelee} from '../blaze_doorway.js';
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
