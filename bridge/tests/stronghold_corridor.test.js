import assert from 'node:assert/strict';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import physicsModule from 'prismarine-physics';
import WorldSync from 'prismarine-world/src/worldsync.js';
import { Vec3 } from 'vec3';
import { exploreStrongholdCorridor, validCorridor } from '../stronghold_corridor.js';
import { skills } from '../skills/end.js';

const data = minecraftData('1.21.1');
const Block = blockFactory('1.21.1');
const noFrames = () => ({fresh:true, stable:true, line_of_sight:true, frames:[]});

function worldWith(blockAt) {
  const controls = {forward:false,back:false,left:false,right:false,jump:false,sprint:false,sneak:false};
  const world = {getBlock(position) {
    const p = position.floored();
    const [name, props] = [blockAt(p)].flat();
    if (!name) return null;
    const block = props ? Block.fromProperties(name,props,0) : Block.fromStateId(data.blocksByName[name].defaultState,0);
    block.position = p;
    return block;
  }, raycast:WorldSync.prototype.raycast};
  const bot = {
    version:'1.21.1',world,game:{dimension:'overworld'},health:20,inventory:{slots:[]},
    entity:{position:new Vec3(.5,64,.5),velocity:new Vec3(0,0,0),yaw:0,pitch:0,onGround:true,height:1.8,
      eyeHeight:1.62,effects:{},attributes:{}},jumpTicks:0,jumpQueued:false,fireworkRocketDuration:0,
    blockAt:p=>world.getBlock(p),setControlState:(name,value)=>{controls[name]=value;},
    async look(yaw,pitch) { this.entity.yaw=yaw; this.entity.pitch=pitch; },
    canSeeBlock(block) {
      const eye = this.entity.position.offset(0,this.entity.eyeHeight,0);
      const ray = block.position.offset(.5,.5,.5).minus(eye);
      return Boolean(world.raycast(eye,ray.scaled(1/ray.norm()),eye.distanceTo(block.position),
        (b,scan)=>Boolean(scan.intersect(b.shapes,b.position)) || b.position.equals(block.position))?.position.equals(block.position));
    },
  };
  const physics = physicsModule.Physics(data,world);
  const ctx = {bot, findHostile:()=>null, async sleep() { physics.simulatePlayer(new physicsModule.PlayerState(bot,controls),world).apply(bot); }};
  return {bot,ctx,controls};
}

test('已投过的眼保留下探账，走过半砖并等待真实门态后才探索下一段', async () => {
  const clicks = [], progress = [];
  let opened = false;
  const {bot,ctx} = worldWith(p => {
    if (p.x === 3 && p.z === 0 && [63,64].includes(p.y)) {
      return ['oak_door',{half:p.y===63?'lower':'upper',facing:'west',hinge:'right',open:String(opened),powered:'false'}];
    }
    if (p.x === 1 && p.z === 0 && p.y === 63) return ['smooth_stone_slab',{type:'bottom',waterlogged:'false'}];
    if (p.z === 0 && p.x >= 0 && p.x <= 35 && p.y >= (p.x === 0 ? 64 : 63) && p.y <= 67) return 'cave_air';
    return 'stone_bricks';
  });
  bot.findBlocks = () => [];
  bot.activateBlock = async block => { clicks.push(block.position.x); opened=true; };
  ctx.runSkill = () => assert.fail('进入可见走廊后不竖挖');
  ctx.reportProgress = (phase,detail,value,{stronghold_search}) => progress.push({phase,stronghold_search});
  const search = {schema_version:1,search_id:'same-eye',phase:'descend',estimate:null,
    evidence:{kind:'eye_overhead',throw_origin:{x:.5,y:70,z:.5},eye_position:{x:1,y:64,z:0},horizontal_distance:1},
    eye_accounting:{throws_completed:1,inventory_after:2},position:{x:.5,y:64,z:.5},
    descent:{layers_completed:6,max_layers:96,segment_layers:8},
    scan:{fresh:true,stable:true,dimension:'overworld',radius:64,frames:[]}};
  const first = await skills.throw_eye.handler({resume_search:search},ctx);
  const state = first.data.stronghold_search;
  assert.equal(state.phase,'descend');
  assert.deepEqual(clicks,[3]);
  assert.equal(state.corridor.steps,12);
  assert.equal(state.corridor_trail.length,13);
  assert.deepEqual(state.corridor.visited[1],{x:1,y:63.5,z:0});
  assert.equal(state.eye_accounting.throws_completed,1);
  assert.deepEqual(progress[0].stronghold_search.corridor.parents,[null]);
  assert.equal(progress[0].phase,'corridor_observed');
  const next = await skills.throw_eye.handler({resume_search:state},ctx);
  assert.equal(next.data.stronghold_search.corridor.steps,24);
  assert.equal(next.data.stronghold_search.corridor_trail[0].x,12);
  assert.deepEqual(next.data.stronghold_search.scan.frames,[]);
});

test('先走完近处分支，再经原路抵达第二圈，回程不增加已见站位', async () => {
  const {ctx} = worldWith(p => p.z === 0 && p.x >= 0 && p.x < 36 && p.y >= 64 && p.y < 67 ? 'cave_air' : 'stone_bricks');
  let saved;
  const travels = [];
  const scan = () => ctx.bot.entity.position.x > 30 ? {...noFrames(),frames:[{x:34,y:64,z:0}]} : noFrames();
  for (let i = 0; i < 8; i++) {
    const result = await exploreStrongholdCorridor(ctx,saved,state=>travels.push(state.path.at(-1).x),scan);
    assert.ok(result && !result.stop);
    saved = result.state;
    if (result.scan?.frames.length) break;
  }
  assert.equal(saved.radius,48);
  assert.ok(saved.steps > saved.visited.length - 1);
  assert.ok(travels.lastIndexOf(0) > travels.indexOf(24));
  assert.ok(saved.path.at(-1).x >= 30);
  assert.ok(validCorridor(saved));
});

test('水面和实体打断不会获得捏造的落脚点', async () => {
  for (const threat of [false,true]) {
    const {ctx,controls} = worldWith(p => p.z === 0 && p.x === 0 && p.y >= 64 && p.y < 67 ? 'cave_air'
      : p.z === 0 && p.x === 1 && p.y === 64 ? 'water' : 'stone_bricks');
    ctx.findHostile = () => threat ? {name:'silverfish'} : null;
    const result = await exploreStrongholdCorridor(ctx,undefined,()=>{},noFrames);
    assert.equal(result.stop,threat?'corridor_unsafe':'corridor_exhausted');
    assert.equal(result.state.steps,0);
    assert.equal(controls.forward,false);
    assert.equal(controls.jump,false);
  }
});
