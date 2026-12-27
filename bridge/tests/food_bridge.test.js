import test from 'node:test';
import assert from 'node:assert/strict';
import { Vec3 } from 'vec3';
import { skills } from '../skills/exploration.js';
import { returnableRoof } from '../camp_recovery.js';

function channel({depth = 1, width = 7, planks = 8, flow = false, ice = false, cave = false, fail, interrupt, threat} = {}) {
  const blocks = new Map(), controls = {}, items = [{name:'dirt', count:4},{name:'oak_planks', count:planks}];
  const actor = {position:new Vec3(0.5,64,0.5), onGround:true, yaw:0,pitch:0};
  const movements = {allowSprinting:true};
  const bot = {game:{dimension:'overworld'}, health:20, food:4, entity:actor,
    pathfinder:{movements}, time:{isDay:true,timeOfDay:6200}, inventory:{items:() => items},
    blockAt(position) {
      const p=position.floored();
      if (p.x < -1 || p.x>30 || Math.abs(p.z)>12) return null;
      const water = p.x > 1 && p.x <= 1 + width;
      const name = blocks.get(p.toString()) ?? (p.y < 64 ? (water && p.y>=64-depth ?
        (ice?'ice':'water'):'stone') : (cave && p.x===4 && p.y===65 ? 'stone':'air'));
      const solid = !['water','air'].includes(name);
      return {position:p, name, skyLight:15, metadata:flow?1:0, boundingBox:solid?'block':'empty',
        shapes:solid?[[0,0,0,1,1,1]]:[]};
    },
    async equip(item) { bot.heldItem=item; },
    async look(yaw,pitch) { actor.yaw=yaw;actor.pitch=pitch; },
    async lookAt() { if (interrupt) ctx.interrupted=true; },
    getControlState:key=>controls[key], setControlState:(key,on)=>{controls[key]=on;},
    world:{raycast(eye,dir,len) { return bot.blockAt(eye.plus(dir.scaled(len))); }},
    async _placeBlockWithOptions(ref,face) {
      assert.equal(face.y,1);
      const target=ref.position.plus(face);
      assert.equal(bot.blockAt(target).name,'water');
      assert.equal(movements.allowSprinting,false);
      if (fail) return;
      blocks.set(target.toString(),bot.heldItem.name);
      bot.heldItem.count--;
    },
  };
  const ctx={bot, INDEPENDENT:true, autonomousGoal:true, goalId:'stage:s5', interrupted:false,
    countItem:name=>items.find(x=>x.name===name)?.count??0,
    nearbyHostiles:()=>threat && blocks.size ? [{}] : [],isThunderstorm:()=>false,
    walkOnce:async()=>assert.fail('不能转交未检查的路线'),
    sleep:async()=>{
      if (controls.forward) actor.position=actor.position.offset(-Math.sin(actor.yaw)*0.2,0,-Math.cos(actor.yaw)*0.2);
      assert.equal(bot.blockAt(actor.position.offset(0,-1,0)).boundingBox,'block');
    }};
  const run=()=>skills.explore_mining_site.handler({min_distance:8,connected_route:true,
    surface_route:true,food_bridge:true,search_surface_bank:false,avoid_positions:[]},ctx);
  return {ctx,bot,items,controls,blocks,movements,run};
}

test('S5 浅水寻食只走已确认的新桥面，留下四格过夜材料',async()=>{
  const {bot,items,blocks,movements,run}=channel();
  const {data,status}=await run();
  assert.equal(status,'succeeded');
  assert.equal(blocks.size,7);
  assert.equal(data.food_bridge.blocks,7);
  assert.equal(Math.floor(bot.entity.position.x),9);
  assert.deepEqual(items.map(x=>x.count),[4,1]);
  assert.equal(movements.allowSprinting,true);
});

test('拒绝深水、流水、冰、跨度过大、材料不足和低顶',async()=>{
  for (const options of [{depth:2},{flow:true},{ice:true},{width:9},{planks:6},{cave:true}]) {
    const {run,blocks}=channel(options);
    await assert.rejects(run(),/浅水干路/);
    assert.equal(blocks.size,0);
  }
});

test('缺回执、操作打断或警戒变化时不能跨上下一格',async()=>{
  for (const options of [{fail:true},{interrupt:true},{threat:true}]) {
    const {run,blocks,bot,movements}=channel(options);
    await assert.rejects(run());
    assert.equal(blocks.size,options.threat?1:0);
    assert.ok(bot.entity.position.x < 2);
    assert.equal(movements.allowSprinting,true);
  }
});

test('不向玩家指令或其他目标开放自动架桥，接近黄昏或着火时停止',async()=>{
  for (const update of [({ctx})=>ctx.goalId='stage:s2',({ctx})=>ctx.autonomousGoal=false,
    ({bot})=>bot.time.timeOfDay=9600,({bot})=>bot.entity.metadata=[1],({bot})=>bot.health=12]) {
    const scene=channel();
    update(scene);
    await assert.rejects(scene.run());
    assert.equal(scene.blocks.size,0);
  }
});

test('入水或接到威胁后不从铺路动作发起游泳或撤离',async()=>{
  for (const update of [ctx=>ctx.findHostile=()=>({}),ctx=>ctx.bot.entity.isInWater=true]) {
    const {ctx,run}=channel();
    let moved=false;
    ctx.retreatFrom=ctx.swimToShore=async()=>{moved=true;};
    update(ctx);
    await assert.rejects(run());
    assert.equal(moved,false);
  }
});

test('混合库存先留四块同料再铺，缺少同料储备时拒绝',async()=>{
  const {run,items,bot}=channel({planks:7});
  items[0].count=2;
  items.push({name:'cobblestone',count:2});
  assert.equal((await run()).status,'succeeded');
  assert.equal(returnableRoof(bot)?.name,'oak_planks');
  assert.equal(items[1].count,4);
  const noReserve=channel({planks:3});
  noReserve.items[0].count=3;
  noReserve.items.push({name:'cobblestone',count:3},{name:'birch_planks',count:2});
  await assert.rejects(noReserve.run(),/浅水干路/);
  assert.equal(noReserve.blocks.size,0);
});

test('只在已知干岸观察，区块补齐后重新验证所有桥格',async()=>{
  const {ctx,run,bot,blocks}=channel();
  let loaded = false, waits = 0;
  const read = bot.blockAt, sleep = ctx.sleep;
  bot.blockAt = p => !loaded && p.x >= 6 ? null : read(p);
  ctx.sleep = async ms => {
    if (ms === 1200) { waits++; assert.equal(blocks.size,0); loaded = true; }
    await sleep(ms);
  };
  const {data,status} = await run();
  assert.equal(status,'succeeded');
  const scans = data.relocation.bridge_scans;
  assert.equal(waits,1);
  assert.equal(scans.length,2);
  assert.ok(scans[0].unknown > 0);
  assert.equal(scans[0].inland,0);
  assert.equal(scans[1].reserve,'dirt');
  assert.ok(scans[1].inland >= 64 && scans[1].span >= 10);
  assert.equal(blocks.size,7);
});

test('数据不全最多靠近一次已知岸，未过桥时报告搜索证据，不放块也不报到达',async()=>{
  const {ctx,run,bot,blocks}=channel();
  const read=bot.blockAt, sleep=ctx.sleep;
  let waits=0;
  bot.entity.position = new Vec3(-3.5,64,.5);
  bot.blockAt = p => p.x >= 6 ? null : read(p.x < -1 ? new Vec3(-1,p.y,p.z) : p);
  ctx.sleep=async ms=>{ if (ms === 1200) waits++; await sleep(ms); };
  await assert.rejects(run(),e=>{
    const result=e.data.relocation;
    assert.deepEqual(result.attempted_positions,[]);
    assert.equal(result.destination,undefined);
    assert.ok(result.bridge_scans.every(s=>s.unknown > 0 && s.available===8));
    assert.equal(result.bridge_scans.length,3);
    assert.ok(result.bridge_scans[1].approach);
    return true;
  });
  assert.equal(waits,2);
  assert.equal(blocks.size,0);
  assert.ok(bot.entity.position.x<2);
});

test('补图期间换会话、受伤、被打断或出现敌怪都禁止继续', async()=>{
  for (const change of [ctx=>ctx.sameWorldSession=()=>false, ctx=>ctx.bot.health=18,
    ctx=>ctx.interrupted=true, ctx=>ctx.nearbyHostiles=()=>[{}]]) {
    const {ctx,run,bot,blocks}=channel();
    const read=bot.blockAt;
    bot.blockAt=p=>p.x>=6 ? null:read(p);
    ctx.sleep=async()=>{bot.blockAt=read;change(ctx);};
    await assert.rejects(run());
    assert.equal(blocks.size,0);
    assert.ok(bot.entity.position.equals(new Vec3(.5,64,.5)));
  }
});

test('选好路线之后干岸途中变暗或失去光照，靠近岸边和实际过桥都要在出发前停下',async()=>{
  for (const missing of [true,false]) for (const skyLight of [0,undefined]) {
    const {ctx,run,bot,blocks}=channel();
    const read=bot.blockAt;
    let changed=false;
    bot.entity.position = new Vec3(-3.5,64,.5);
    bot.blockAt=p=>{
      if (missing && p.x>=6) return null;
      const b=read(p.x < -1 ? new Vec3(-1,p.y,p.z) : p);
      return b && changed ? {...b,skyLight} : b;
    };
    ctx.reportProgress=()=>{ changed=true; };
    await assert.rejects(run());
    assert.equal(changed,true);
    assert.equal(blocks.size,0);
    assert.equal(bot.entity.position.x,-3.5);
  }
});
