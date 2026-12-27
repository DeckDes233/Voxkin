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
