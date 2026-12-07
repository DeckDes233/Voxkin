import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import pathfinder from 'mineflayer-pathfinder';
import genericPlace from 'mineflayer/lib/plugins/generic_place.js';
import physicsModule from 'prismarine-physics';
import WorldSync from 'prismarine-world/src/worldsync.js';
import {Vec3} from 'vec3';
import {setImmediate as nextFrame} from 'node:timers/promises';
import {currentOwner, guardActionWrites, runWithOwner, stopOwnedWrites} from '../action_ownership.js';
import {inspectNavigationEdge} from '../navigation_risk.js';
import {navigationPathfinderPlugin, navigationViewSnapshot, runNavigationGoal, shortestViewTurn, turnView} from '../navigation_session.js';
import {travelCompletionGoals} from '../pathfinder_control.js';
import {skills as exploration} from '../skills/exploration.js';
import {performJump, skills} from '../skills/movement.js';
import {seekCover} from '../skills/survival.js';

const registry = minecraftData('1.21.1');
const Block = blockFactory('1.21.1');

function fixture(blockName = p => p.y < 64 ? 'stone' : 'air') {
  const controls = {forward:false, back:false, left:false, right:false, jump:false, sprint:false, sneak:false};
  const world = {raycast: WorldSync.prototype.raycast, getBlock(point) {
    const p = point.floored();
    const name = blockName(p);
    if (!name) return null;
    const block = Block.fromStateId(registry.blocksByName[name].defaultState, 0);
    block.position = p;
    return block;
  }};
  const bot = Object.assign(new EventEmitter(), {world, registry, version:'1.21.1', game:{dimension:'overworld'},
    entity:{position:new Vec3(0.5, 64, 0.5), velocity:new Vec3(0,0,0), yaw:0, pitch:0, onGround:true,
      eyeHeight:1.62, effects:{}, attributes:{}},
    entities:{}, health:20, food:20, inventory:{items:() => [], slots:[]}, physics:{}, controlState:controls,
    jumpTicks:0, jumpQueued:false, fireworkRocketDuration:0,
    blockAt:p => world.getBlock(p), setControlState(name, value) {controls[name] = value;},
    clearControlStates() {for (const name of Object.keys(controls)) controls[name] = false;},
    async look(yaw, pitch) {Object.assign(bot.entity, {yaw, pitch});},
  });
  bot.physics = physicsModule.Physics(registry, world);
  const frame = () => bot.physics.simulatePlayer(new physicsModule.PlayerState(bot, controls), world).apply(bot);
  return {bot, controls, frame};
}

test('F02 safe travel refuses failed final segment, failed routes, and wrong height', async () => {
  for (const mode of ['last_fails', 'all_fail', 'wrong_height']) {
    const {bot} = fixture();
    const calls = [];
    const result = await skills.safe_travel.handler({x:24, y:70, z:0, radius:1}, {bot,
      async walkOnce(x,y,z,radius,ms,horizontalOnly) {
        calls.push({x,y,z,horizontalOnly,from:bot.entity.position.clone()});
        if (mode === 'all_fail' || (mode === 'last_fails' && calls.length > 1)) return 'unreachable';
        bot.entity.position = new Vec3(x + 0.5, 64, z + 0.5);
        return 'reached';
      }});
    assert.equal(result.status, mode === 'all_fail' ? 'blocked' : 'partial', mode);
    assert.equal(result.observed.position.y, 64);
    assert.equal(calls[0].horizontalOnly, true);
    assert.ok(calls.length >= 2);
    if (mode === 'last_fails') assert.equal(calls[1].from.x, calls[0].x + 0.5);
  }
});

test('F04 cover resolves Vec3 positions and verifies body and eye occlusion at arrival', async () => {
  const {bot} = fixture(p => p.y < 64 || (p.x === 2 && p.z === 0 && p.y < 66) ? 'stone' : 'air');
  const source = {position:new Vec3(-1.5,64,0.5), height:1.8};
  bot.findBlocks = () => [new Vec3(2,64,0)];
  const missed = await seekCover({bot, travelTo:async () => {}}, source);
  assert.equal(missed.reason, 'cover_unreachable');
  const result = await seekCover({bot, async travelTo(x,y,z) {bot.entity.position = new Vec3(x,y,z);}}, source);
  assert.equal(result.reached, true);
  assert.ok(bot.entity.position.x > 3);
  bot.entity.position = new Vec3(0.5,64,0.5);
  bot.findBlocks = () => [];
  assert.equal((await seekCover({bot}, source)).reason, 'cover_unavailable');
});

test('F05 turns 90 degrees before jumping and physically lands on the checked step', async () => {
  const {bot, controls, frame} = fixture(p => p.y < 64 || (p.x >= 1 && p.y === 64) ? 'stone' : 'air');
  const yaw = -Math.PI / 2;
  const originalSetControlState = bot.setControlState;
  let firstJumpYaw;
  bot.setControlState = (control, value) => {
    if (control === 'jump' && value && firstJumpYaw === undefined) firstJumpYaw = bot.entity.yaw;
    originalSetControlState(control, value);
  };
  const result = await performJump({bot, sleep:async () => frame()}, yaw);
  assert.ok(Math.abs(shortestViewTurn(firstJumpYaw, yaw)) <= 0.035);
  assert.equal(result?.jump, true);
  assert.equal(bot.entity.onGround, true);
  assert.ok(bot.entity.position.x > 1);
  assert.equal(controls.jump || controls.forward, false);
});

test('real pathfinder owns turning while its goal is active and releases it on goal handoff', async () => {
  const {bot, controls, frame} = fixture();
  let elapsed = 0;
  const token = {actionId:'navigate', isCurrent:() => true, assertCurrent() {}, ownsExecutor:() => true};
  bot._client = {write() {}};
  navigationPathfinderPlugin(pathfinder.pathfinder, {now:() => elapsed, currentOwner, runWithOwner})(bot);
  guardActionWrites(bot);
  const moves = bot.pathfinder.movements;
  Object.assign(moves, {canDig:false, allowParkour:false, allowSprinting:false});
  bot.entity.yaw = Math.PI - 0.05;
  const goal = new pathfinder.goals.GoalBlock(3,64,0);
  const arrived = runWithOwner(token, () => runNavigationGoal(bot, goal, 1000,
    {verify:() => bot.entity.position.floored().equals(new Vec3(3,64,0))}));
  for (const delta of [20, 50, 30, 20]) {
    elapsed += delta;
    bot.emit('physicsTick');
    assert.equal(controls.forward, false);
  }
  assert.equal(await turnView(bot, 0, 0, {source:'other_action'}), false);
  for (let i = 0; i < 100 && bot.pathfinder.goal; i++) {
    elapsed += 50;
    frame();
    bot.emit('physicsTick');
  }
  await arrived;
  const result = navigationViewSnapshot(bot);
  assert.equal(result.view_owner, null);
  const view = result.view_events.filter(event => event.event === 'view');
  assert.ok(view[0].continuous_yaw_rad > Math.PI - 0.05);
  assert.ok(view.every(value => Math.abs(value.yaw_velocity_rad_s) <= 150 * Math.PI / 180 + 1e-6));
  assert.equal(bot.listenerCount('goal_reached'), 1);
  assert.equal(result.view.owner, token.actionId);
});

test('actual coordinate goal continues past the integer boundary to an in-range foothold', async () => {
  const {bot, frame} = fixture(p => p.y < 64 || p.x >= 1 && p.y === 64 ? 'stone' : 'air');
  let elapsed = 0;
  navigationPathfinderPlugin(pathfinder.pathfinder, {now:() => elapsed})(bot);
  Object.assign(bot.pathfinder.movements, {canDig:false, allowParkour:false, allowSprinting:false});
  const coords = [0.95,66,0.75,2,false];
  const [legacy] = travelCompletionGoals(...coords);
  const [goal] = travelCompletionGoals(...coords, bot);
  const verify = () => goal.isEnd(bot.entity.position.floored());
  assert.equal(legacy.isEnd(bot.entity.position.floored()), true);
  assert.equal(verify(), false);
  const arrived = runNavigationGoal(bot, goal, 1000, {verify});
  for (let i = 0; i < 120 && bot.pathfinder.goal; i++) {
    elapsed += 50;
    frame();
    bot.emit('physicsTick');
  }
  await arrived;
  assert.ok(bot.entity.onGround && bot.entity.position.distanceTo(new Vec3(0.95,66,0.75)) <= 2);
});

test('shared geometry rejects unknown, waterlogged and unsupported edges while accepting real dry partial surfaces', () => {
  for (const [name, allowed] of [['stone',true], ['stone_slab',true], ['soul_sand',true], ['water',false], ['air',false], [null,false]]) {
    const {bot} = fixture(p => p.y < 63 ? 'stone' : p.y > 63 ? 'air' : p.x < 1 ? 'stone' : name);
    const y = name === 'stone_slab' ? 63.5 : name === 'soul_sand' ? 63.875 : 64;
    const end = new Vec3(1.5,y,0.5);
    assert.equal(inspectNavigationEdge(bot, bot.entity.position, end).allowed, allowed, String(name));
  }
});

for (const [terrain, observe] of [
  ['wall', p => p.y < 64 || p.x === 2 && Math.abs(p.z) <= 2 && p.y < 67 ? 'stone' : 'air'],
  ['mountain', p => p.y < 64 || p.x >= 2 && p.x <= 4 && Math.abs(p.z) <= 2 && p.y < 71 - Math.abs(p.x - 3) ? 'stone' : 'air'],
  ['river', p => p.y < 64 ? 'stone' : p.y === 64 && p.x >= 2 && p.x <= 3 && Math.abs(p.z) <= 2 ? 'water' : 'air'],
]) test(`directional segment goes around the ${terrain} and records actual positions`, async () => {
  const {bot, frame} = fixture(observe);
  let elapsed = 0;
  navigationPathfinderPlugin(pathfinder.pathfinder, {now:() => elapsed})(bot);
  const ctx = {bot, async walkOnce(x,y,z,_radius,timeout) {
    const goal = new pathfinder.goals.GoalBlock(x,y,z);
    try {
      await runNavigationGoal(bot, goal, timeout, {verify:() => bot.entity.position.floored().equals(new Vec3(x,y,z))});
      return 'reached';
    } catch {
      return 'unreachable';
    }
  }};
  const move = {direction:{x:1,z:0}, distance:5, risk_policy:'survival'};
  const blocked = await exploration.explore_segment.handler({...move,allow_detours:false}, ctx);
  assert.equal(blocked.status, 'blocked');
  assert.deepEqual(blocked.effects.visited_cells, []);
  let finished = false;
  const moved = exploration.explore_segment.handler(move, ctx).finally(() => {finished = true;});
  for (let i = 0; !finished && i < 10000; i++) {
    await nextFrame();
    if (!bot.pathfinder.goal) continue;
    elapsed += 50;
    frame();
    bot.emit('physicsTick');
  }
  const result = await moved;
  assert.equal(result.status, 'succeeded', JSON.stringify(result));
  assert.ok(result.effects.visited_cells.some(point => Math.abs(point.z) >= 3));
  assert.ok(result.observed.direction_projection >= 5);
});

test('a delayed pathfinder write cannot change controls after its goal handed off', async () => {
  const {bot, controls} = fixture();
  let deferred;
  const owner = {isCurrent:() => true, assertCurrent() {}, ownsExecutor:() => true};
  bot._client = {write() {}};
  navigationPathfinderPlugin(actor => {
    actor.pathfinder = {goal:null, movements:{exclusionAreasStep:[]}, setGoal(goal) {this.goal = goal;}};
    actor.on('physicsTick', () => {
      deferred = nextFrame().then(() => actor.setControlState('forward', true));
    });
  }, {currentOwner, runWithOwner})(bot);
  guardActionWrites(bot);
  runWithOwner(owner, () => bot.pathfinder.setGoal({}));
  bot.emit('physicsTick');
  stopOwnedWrites(owner, () => bot.pathfinder.setGoal(null));
  await assert.rejects(deferred, {code:'STALE_ACTION_OWNER'});
  assert.equal(controls.forward, false);
});

test('G1 mining relocation takes a bounded shared dry route after ring sampling finds no candidate', async () => {
  const {bot} = fixture(p => p.y === 63 && p.x >= 0 && p.x <= 9 && p.z === 0 ? 'stone' : 'air');
  bot.pathfinder = {movements:{exclusionAreasStep:[]}};
  const walks = [];
  const result = await exploration.explore_mining_site.handler({min_distance:8, toward:{x:10,y:64,z:0.5}}, {
    bot,
    async walkOnce(x,y,z) {
      walks.push({x,y,z});
      const target = new Vec3(x + 0.5,y,z + 0.5);
      while (target.distanceTo(bot.entity.position) > 0.4) {
        bot.entity.position = bot.entity.position.plus(target.minus(bot.entity.position).normalize().scaled(0.3));
        bot.emit('physicsTick');
      }
      bot.entity.position = target;
      bot.emit('physicsTick');
      return 'reached';
    },
  });
  assert.equal(result.status, 'succeeded');
  assert.match(result.detail, /沿连通干地/);
  assert.ok(result.data.relocation.destination.x - result.data.relocation.origin.x >= 8);
  assert.ok(walks.every(point => point.z === 0));
});

test('native pathfinder placement sends its packet after the checked view reaches the physics frame', async () => {
  const {bot} = fixture();
  bot.heldItem = {name:'stone'};
  bot.supportFeature = name => name === 'blockPlaceHasInsideBlock';
  let elapsed = 0;
  let packet;
  bot._client = {write(name) {if (name === 'block_place') packet = {yaw:bot.entity.yaw, pitch:bot.entity.pitch};}};
  genericPlace(bot);
  bot.placeBlock = (support, face) => bot._genericPlace(support, face, {});
  let operation;
  navigationPathfinderPlugin(actor => {
    actor.pathfinder = {goal:null, movements:{exclusionAreasStep:[]}, setGoal(goal) {this.goal = goal;}};
    actor.on('physicsTick', () => {
      operation ??= actor.placeBlock(actor.blockAt(new Vec3(1,63,0)), new Vec3(0,1,0));
    });
  }, {now:() => elapsed})(bot);
  bot.pathfinder.setGoal({});
  for (let i = 0; !packet && i < 30; i++) {
    elapsed += 50;
    bot.emit('physicsTick');
    assert.equal(packet, undefined);
    await new Promise(resolve => setTimeout(resolve, 28));
  }
  await operation;
  assert.ok(Math.abs(shortestViewTurn(packet.yaw, -Math.PI / 2)) <= 0.035);
  assert.ok(Math.abs(packet.pitch - Math.atan2(-1.62, 1)) <= 0.035);
});
