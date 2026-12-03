import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import physics from 'prismarine-physics';
import WorldSync from 'prismarine-world/src/worldsync.js';
import {Vec3} from 'vec3';
import {
  blazeMeleeAim, currentBlazeGallery, findBlazeGallery, ghastBehindGalleryCover, prepareBlazeGallery, skeletonBehindGalleryCover,
} from '../blaze_gallery.js';
import {deferBlazeMelee} from '../blaze_doorway.js';
import {skills as combat} from '../skills/combat.js';
import {skills as nether} from '../skills/nether.js';

function gallery(t) {
  t.mock.timers.enable({apis:['Date'],now:100000});
  const data=minecraftData('1.21.1'), Block=blockFactory('1.21.1');
  const blocks=new Map(), dug=[], swings=[];
  const spawner=new Vec3(0,59,2), hole=spawner.offset(0,-1,-2);
  const blaze={id:1,name:'blaze',width:.6,height:1.8,isValid:true,position:new Vec3(.971,59,.457),metadata:[]};
  const controls={forward:false,back:false,left:false,right:false,jump:false,sprint:false,sneak:false};
  function blockName(p) {
    if (blocks.has(p.toString())) return blocks.get(p.toString());
    if (p.equals(spawner)) return 'spawner';
    if (p.z>=0 && Math.abs(p.x)<=3) return p.y<=58?'nether_bricks':'air';
    if (p.z===-1 && Math.abs(p.x)<=3 && p.y>=56 && p.y<=58) return 'air';
    if (p.z<=-3 && p.y>=55 && p.y<=57) return 'air';
    return 'netherrack';
  }
  const world={raycast:WorldSync.prototype.raycast,getBlock(point) {
    const p=point.floored(), b=Block.fromStateId(data.blocksByName[blockName(p)].defaultState,0);
    b.position=p;
    return b;
  }};
  const sword={name:'iron_sword'}, pick={name:'diamond_pickaxe'};
  let aimed, rods=0;
  const bot=Object.assign(new EventEmitter(),{version:'1.21.1',registry:data,game:{dimension:'the_nether'},
    world,health:20,food:20,inventory:{slots:[],items:()=>[sword,pick]},heldItem:sword,entities:{1:blaze},
    entity:{position:new Vec3(.551,55,-2.3),velocity:new Vec3(0,0,0),yaw:0,pitch:0,onGround:true,
      height:1.8,eyeHeight:1.62,effects:{},attributes:{}},jumpTicks:0,jumpQueued:false,fireworkRocketDuration:0,
    blockAt:p=>world.getBlock(p), findBlocks:({matching})=>[matching].flat().includes(data.blocksByName.spawner.id)?[spawner]:[],
    setControlState(key,value) {controls[key]=value;},
    async look(yaw,pitch) {this.entity.yaw=yaw; this.entity.pitch=pitch;},
    async lookAt(p) {aimed=p; const d=p.minus(this.entity.position.offset(0,1.62,0)); await this.look(Math.atan2(-d.x,-d.z),Math.atan2(d.y,Math.hypot(d.x,d.z)));},
    async equip(item) {this.heldItem=item;},activateItem() {this.usingHeldItem=true;},deactivateItem() {this.usingHeldItem=false;},
    canDigBlock:b=>b.diggable && b.position.distanceTo(bot.entity.position)<4.5,
    digTime:b=>b.digTime(data.itemsByName.diamond_pickaxe.id,false,false,false,[],{}),
    async dig(b,_look,mode) {
      const eye=this.entity.position.offset(0,1.62,0), center=b.position.offset(.5,.5,.5), d=eye.minus(center);
      assert.ok(['x','y','z'].some(axis=>{
        if(Math.abs(d[axis])<=.5) return false;
        if(mode!=='raycast' && mode[axis]!==Math.sign(d[axis])) return false;
        const face=center.clone(); face[axis]+=.5*Math.sign(d[axis]);
        const ray=face.minus(eye), length=ray.norm();
        return this.world.raycast(eye,ray.scaled(1/length),length+.03)?.position?.equals(b.position);
      }));
      await ctx.sleep(this.digTime(b));
      dug.push(b.position);
      blocks.set(b.position.toString(),'air');
    }});
  bot.inventory.slots[45]={name:'shield'};
  const engine=physics.Physics(data,world);
  const ctx={bot,countItem:n=>n==='blaze_rod'?rods:Number(n==='shield'||n==='iron_sword'),
    findRangedWeapon:()=>null,equipToolFor:()=>bot.equip(pick),log(){},
    sleep:async ms=>{for(let n=0;n<ms;n+=50) {
      t.mock.timers.tick(50);
      engine.simulatePlayer(new physics.PlayerState(bot,controls),world).apply(bot);
    }},runSkill:(name,args)=>combat[name].handler(args,ctx),collectDrops:async()=>{rods++;},
    retreatFrom:async()=>false};
  bot.attack=e=>{
    assert.equal(e,blaze);
    const eye=bot.entity.position.offset(0,1.62,0), ray=aimed.minus(eye), length=ray.norm();
    assert.ok(!bot.usingHeldItem && length<=3 && !world.raycast(eye,ray.scaled(1/length),length));
    swings.push(aimed);
  };
  return {ctx,bot,blaze,dug,swings,spawner,hole,blocks};
}

for (const ending of ['sword', 'crossfire', 'deadline']) test(`保留刷怪笼当前等待窗口并处理 ${ending}`, async t => {
  const {ctx, bot, blaze: near, dug, swings, spawner, blocks} = gallery(t);
  for (let x = -3; x <= 3; x++) for (let z = -10; z <= 4; z++) for (let y = 58; y <= 62; y++) {
    const point = new Vec3(x, y, z);
    const wall = x === 1 && z === -3 && y <= 60;
    blocks.set(String(point), point.equals(spawner) ? 'spawner' : wall || y === 58 ? 'nether_bricks' : 'air');
  }
  const start = new Vec3(0.5, 59, -3.5);
  bot.entity.position = start.clone();
  bot.entities = {};
  const far = {...near, id: 105, position: new Vec3(0.5, 59, 0.95)};
  const flank = {...near, id: 106, position: new Vec3(0.5, 59, -7.25)};
  near.id = 110;
  near.position = new Vec3(0.5, 59, -2.15);
  let started, retreats = 0;
  ctx.log = (message) => {
    if (message.includes('触发距离内等待一轮生成')) started = Date.now();
  };
  ctx.retreatFrom = async () => {
    assert.equal(ending, 'crossfire');
    assert.ok(bot.usingHeldItem);
    retreats++;
    return true;
  };
  const simulate = ctx.sleep;
  ctx.sleep = async ms => {
    await simulate(ms);
    assert.ok(started !== undefined);
    assert.deepEqual(bot.entity.position, start);
    const elapsed = Date.now() - started;
    if (!bot.entities[105]) {
      bot.entities[105] = far;
      deferBlazeMelee(bot, far);
    }
    if (elapsed < 2200) return;
    assert.ok(bot.usingHeldItem || near.isValid === false);
    if (ending === 'sword' && near.isValid !== false) bot.entities[110] = near;
    if (ending === 'crossfire') bot.entities[106] = flank;
  };
  const attack = bot.attack;
  const drop = {id: 200, name: 'item', position: start.offset(0, 0, 1), getDroppedItem: () => ({name: 'blaze_rod'})};
  bot.attack = target => {
    assert.equal(ending, 'sword');
    assert.ok(Date.now() - started >= 2200);
    attack(target);
    bot.emit('entityHurt', target, bot.entity);
    bot.emit('entityDead', target);
    target.isValid = false;
    far.isValid = false;
    bot.entities[200] = drop;
    bot.emit('itemDrop', drop);
  };
  const collect = ctx.collectDrops;
  ctx.collectDrops = async (radius, name) => {
    assert.equal(name, 'blaze_rod');
    assert.equal(bot.entities[200], drop);
    bot.emit('playerCollect', bot.entity, drop);
    delete bot.entities[200];
    await collect(radius, name);
  };
  const action = nether.collect_blaze_rods.handler({count: 1, radius: 24, timeout_s: 90}, ctx);
  if (ending === 'sword') {
    const {data} = await action;
    assert.equal(data.inventory.blaze_rod, 1);
    assert.deepEqual(data.blaze_combat.hit_target_ids, [110]);
    assert.deepEqual(data.blaze_combat.death_target_ids, [110]);
    assert.equal(data.blaze_combat.rod_drops.inventory_delta, 1);
  } else {
    await assert.rejects(action, error => {
      const {inventory, blaze_combat: fight, reason} = error.data;
      assert.equal(inventory.blaze_rod, 0);
      assert.equal(fight.swings, 0);
      assert.ok(fight.spawner_hold.samples > 1);
      if (ending === 'deadline') {
        assert.equal(reason, 'fortress_camp_no_rod');
        assert.equal(fight.stop, 'spawner_hold_complete');
        assert.equal(Date.now() - started, 45000);
      } else {
        assert.equal(reason, 'fortress_approach_required');
        assert.equal(fight.stop, 'spawner_hold_unsafe');
        assert.equal(fight.retreat, 'confirmed');
        assert.ok(Date.now() - started < 3000);
      }
      return true;
    });
  }
  assert.equal(retreats, Number(ending === 'crossfire'));
  assert.equal(swings.length, Number(ending === 'sword'));
  assert.equal(dug.length, 0);
});

for(const confirmed of [false,true]) test(`从已观察的刷怪笼台下开侧孔，挥剑后${confirmed?'收到击杀及入包':'被打断且背包不变'}`,async t=>{
  const {ctx,bot,blaze,dug,swings,spawner,hole}=gallery(t);
  assert.equal(blazeMeleeAim(bot,blaze),null);
  assert.deepEqual(findBlazeGallery(bot,spawner).hole,hole);
  const swing=bot.attack;
  bot.attack=e=>{
    swing(e);
    if(!confirmed) {ctx.interrupted=true;return;}
    bot.emit('entityHurt',e,bot.entity);
    bot.emit('entityDead',e);
    e.isValid=false;
  };
  const action=nether.collect_blaze_rods.handler({count:1,radius:24,timeout_s:30},ctx);
  if(confirmed) {
    const receipt=await action;
    assert.equal(receipt.data.blaze_combat.confirmed_deaths,1);
    assert.equal(receipt.data.inventory.blaze_rod,1);
  } else await assert.rejects(action,error=>error.data.inventory.blaze_rod===0 && error.data.blaze_combat.confirmed_deaths===0);
  assert.equal(swings.length,1);
  assert.equal(dug.length,3);
  assert.deepEqual(dug.at(-1),hole);
  assert.equal(bot.blockAt(spawner).name,'spawner');
  assert.equal(bot.blockAt(hole.offset(0,-1,0)).name,'nether_bricks');
  assert.deepEqual(bot.entity.position.floored(),new Vec3(0,56,-1));
  if (confirmed) {
    assert.equal(await prepareBlazeGallery(ctx,spawner),'ready');
    assert.equal(dug.length,3);
  }
});

test('孔边有岩浆时保留平台砖',async t=>{
  const {ctx,bot,hole,spawner,blocks}=gallery(t);
  blocks.set(hole.offset(1,0,0).toString(),'lava');
  assert.equal(await prepareBlazeGallery(ctx,spawner),false);
  assert.equal(bot.blockAt(hole).name,'nether_bricks');
});

test('先遇烈焰人再退回掩体时仍重新观察附近的刷怪笼', async t => {
  const {ctx, bot, blaze, dug, spawner, hole} = gallery(t);
  const shelteredTarget = blaze.position.clone();
  blaze.position = new Vec3(0.55, 55, -5.5);
  const fight = ctx.runSkill;
  let firstFight = true;
  ctx.runSkill = (name, args) => {
    if (!firstFight) return fight(name, args);
    firstFight = false;
    assert.equal(name, 'fight_blaze');
    assert.equal(dug.length, 0);
    blaze.position = shelteredTarget;
    const error = new Error('已退到掩体，剑够不到');
    error.data = {blaze_combat: {stop: 'no_melee_position', retreat: 'confirmed', swings: 0, shots: 0}};
    throw error;
  };
  const swing = bot.attack;
  bot.attack = entity => {
    swing(entity);
    bot.emit('entityHurt', entity, bot.entity);
    bot.emit('entityDead', entity);
    entity.isValid = false;
  };
  const receipt = await nether.collect_blaze_rods.handler({count: 1, radius: 24, timeout_s: 30}, ctx);
  assert.equal(firstFight, false);
  assert.deepEqual(dug.at(-1), hole);
  assert.equal(bot.blockAt(spawner).name, 'spawner');
  assert.equal(receipt.data.inventory.blaze_rod, 1);
});

for (const obstructed of [false, true]) test(`洞口承托砖挡住砖心时，${obstructed ? '侧面也被岩石遮住就停工' : '从实际可见的砖面开孔'}`, async t => {
  const {ctx, bot, blocks, spawner, hole, dug} = gallery(t);
  const stand = hole.offset(0, -2, -1);
  bot.entity.position = stand.offset(0.594, 0, 0.681);
  // 只保留这个砖台边缘作为候选，复现从通道落脚后实际能点到的砖面。
  for (let x = -2; x <= 2; x++) for (let z = -2; z <= 2; z++) {
    const lip = spawner.offset(x, -1, z);
    if (!lip.equals(hole)) blocks.set(lip.toString(), 'netherrack');
  }
  const eye = bot.entity.position.offset(0, 1.62, 0);
  const center = hole.offset(0.5, 0.5, 0.5).minus(eye);
  assert.deepEqual(bot.world.raycast(eye, center.normalize(), center.norm()).position, hole.offset(0, -1, 0));
  if (obstructed) blocks.set(stand.offset(0, 2, 0).toString(), 'netherrack');
  assert.equal(await prepareBlazeGallery(ctx, spawner), obstructed ? false : 'opened');
  assert.deepEqual(dug, obstructed ? [] : [hole]);
  assert.equal(bot.blockAt(hole.offset(0, -1, 0)).name, 'nether_bricks');
});

test('远处骷髅有射界时停工，两层不可挖到的掩体隔开后才开孔', async t => {
  const {ctx, bot, spawner, blocks, dug} = gallery(t);
  const skeleton = {id: 2, name: 'skeleton', position: new Vec3(23.5, 55, -3.5)};
  bot.entities[2] = skeleton;
  function wall(x, name) {
    for (let y = 54; y <= 60; y++) for (let z = -6; z <= 0; z++) {
      blocks.set(new Vec3(x, y, z).toString(), name);
    }
  }
  const rejected = [];
  assert.equal(await prepareBlazeGallery(ctx, spawner, decision => rejected.push(decision)), false);
  assert.equal(rejected.length, 1);
  assert.equal(rejected[0].reason, 'hostile');
  assert.equal(rejected[0].mob, 'skeleton');
  assert.deepEqual(rejected[0].position, bot.entity.position);
  wall(2, 'netherrack');
  wall(3, 'netherrack');
  assert.equal(skeletonBehindGalleryCover(bot, skeleton), false);
  wall(13, 'netherrack');
  assert.equal(skeletonBehindGalleryCover(bot, skeleton), false);
  assert.equal(dug.length, 0);
  wall(14, 'netherrack');
  assert.equal(skeletonBehindGalleryCover(bot, skeleton), true);
  assert.equal(await prepareBlazeGallery(ctx, spawner), 'opened');
  assert.equal(dug.length, 3);
  skeleton.position = bot.entity.position.offset(8, 0, 0);
  assert.equal(skeletonBehindGalleryCover(bot, skeleton), false);
});

test('先核对恶魂到身体和眼睛的两层掩护，再检查施工是否会打通火线', async t => {
  const {ctx, bot, spawner, blocks, dug} = gallery(t);
  const ghast = {id: 2, name: 'ghast', position: new Vec3(41.5, 55, -3.5)};
  bot.entities[2] = ghast;
  const rejected = [];
  const run = () => prepareBlazeGallery(ctx, spawner, reason => rejected.push(reason));
  assert.equal(await run(), false);
  assert.equal(rejected.at(-1).mob, 'ghast');
  const secondWall = [];
  for (const x of [9, 10]) for (let y = 54; y <= 63; y++) for (let z = -6; z <= 0; z++) {
    const p = new Vec3(x, y, z);
    blocks.set(String(p), 'netherrack');
    if (x === 9) secondWall.push(p);
  }
  assert.equal(ghastBehindGalleryCover(bot, ghast), true);
  assert.equal(ghastBehindGalleryCover(bot, ghast, [bot.entity.position], secondWall), false);
  bot.entities[3] = {id: 3, name: 'fireball', position: new Vec3(27.5, 56, -2.3),
    velocity: new Vec3(-0.75, 0, 0)};
  assert.equal(await run(), false);
  assert.equal(rejected.at(-1).reason, 'incoming_fireball');
  assert.equal(dug.length, 0);
  delete bot.entities[3];
  assert.equal(await run(), 'opened');
  assert.equal(bot.listenerCount('physicsTick'), 0);
});

test('开孔期间服务端出现恶魂火球时立刻停下当前挖掘', async t => {
  const {ctx, bot, spawner, hole, dug} = gallery(t);
  bot.entity.position = hole.offset(0.5, -2, -0.5);
  let stopped = false;
  bot.stopDigging = () => { stopped = true; };
  bot.dig = async block => {
    assert.ok(block.position.equals(hole));
    bot.targetDigBlock = block;
    bot.entities[4] = {id: 4, name: 'fireball', position: bot.entity.position.offset(5, 2, 0)};
    bot.emit('physicsTick');
    assert.equal(stopped, true);
    throw new Error('挖掘中止');
  };
  assert.equal(await prepareBlazeGallery(ctx, spawner), false);
  assert.equal(dug.length, 0);
  assert.equal(bot.blockAt(hole).name, 'nether_bricks');
  assert.equal(bot.listenerCount('physicsTick'), 0);
});

test('直线最近的要塞地板高四格时，沿实测低层通路返回另一片砖面',async t=>{
  const {ctx,bot,blocks}=gallery(t);
  bot.entities={};
  bot.pathfinder={movements:{exclusionAreasStep:[]}};
  const marker=new Vec3(0,58,0);
  bot.findBlocks=({matching})=>[matching].flat().includes(bot.registry.blocksByName.nether_bricks.id)?[marker]:[];
  for (const x of [6,7,8]) for (const z of [-3,-4]) blocks.set(new Vec3(x,54,z).toString(),'nether_bricks');
  ctx.walkOnce=ctx.travelTo=()=>assert.fail('存在实测通路，不应冲向头顶的砖面');
  const result=await nether.raid_fortress.handler({scout_only:true,surveyed:[{x:0,y:55,z:-3}],timeout_s:20},ctx);
  assert.equal(result.status,'succeeded');
  const floor=bot.entity.position.floored();
  assert.equal(floor.y,55);
  assert.ok(floor.x>=6);
  assert.equal(bot.blockAt(floor.offset(0,-1,0)).name,'nether_bricks');
  assert.ok(result.data.fortress_evidence.route.visited.length>=6);
  assert.equal(result.data.fortress_evidence.route.gallery_rejection.reason, 'no_nearby_spawner');
});

test('侦察开孔见敌再交给收棒，命中后敌人退远仍守住交接位置',async t=>{
  const {ctx,bot,blaze,dug,swings,spawner,hole,blocks}=gallery(t);
  bot.pathfinder={movements:{exclusionAreasStep:[]}};
  bot.findBlocks=({matching})=>{
    const ids=[matching].flat();
    if(ids.includes(bot.registry.blocksByName.spawner.id)) return [spawner];
    if(ids.includes(bot.registry.blocksByName.nether_bricks.id)) return [hole];
    return [];
  };
  ctx.walkOnce=ctx.travelTo=ctx.retreatFrom=()=>assert.fail('只有正面火线，已有射孔和真实接敌位置');
  const raid=await nether.raid_fortress.handler({scout_only:true,surveyed:[{x:0,y:55,z:-3}],timeout_s:25},ctx);
  const at=bot.entity.position.clone();
  assert.equal(raid.status,'succeeded');
  assert.ok(raid.data.blaze_evidence && raid.data.events.includes('fortress_route_found'));
  assert.deepEqual(raid.data.fortress_gallery.stand,at.floored());
  assert.equal(swings.length,0);
  assert.equal(dug.length,3);
  const swing=bot.attack;
  bot.attack=e=>{
    swing(e);
    bot.emit('entityHurt',e,bot.entity);
    e.position=new Vec3(.735,60,2.51);
    assert.equal(blazeMeleeAim(bot,blaze),null);
  };
  await assert.rejects(nether.collect_blaze_rods.handler({count:2,timeout_s:24},ctx),error=>{
    assert.equal(error.data.reason,'fortress_camp_no_rod');
    assert.equal(error.data.blaze_combat.stop,'gallery_wait');
    assert.equal(error.data.blaze_combat.confirmed_hits,1);
    assert.equal(error.data.blaze_combat.confirmed_deaths,0);
    assert.equal(error.data.inventory.blaze_rod,0);
    assert.deepEqual(error.data.blaze_combat.visited,[]);
    return true;
  });
  assert.deepEqual(bot.entity.position.floored(),at.floored());
  assert.equal(swings.length,1);
  assert.equal(dug.length,3);
  blocks.set(hole.toString(),'nether_bricks');
  assert.equal(currentBlazeGallery(bot),null);
});
