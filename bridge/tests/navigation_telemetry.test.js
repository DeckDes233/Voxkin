import assert from 'node:assert/strict';
import test from 'node:test';
import {EventEmitter} from 'node:events';
import {Vec3} from 'vec3';
import {installNavigationTelemetry, navigationActive, navigationSnapshot} from '../navigation_telemetry.js';
import {navigationPathfinderPlugin} from '../navigation_session.js';

function fixture() {
  const bot = Object.assign(new EventEmitter(), {
    game: {dimension: 'overworld'},
    world: {},
    entity: {position: new Vec3(0.5, 64, 0.5), yaw: 2 * Math.PI + 0.01, pitch: 0},
    pathfinder: {goal: null},
  });
  const trace = [];
  let now = 1000;
  installNavigationTelemetry(bot, {now: () => now, trace: sample => trace.push(sample)});
  const tick = (x = bot.entity.position.x, y = 64, z = 0.5) => {
    bot.entity.position = new Vec3(x, y, z);
    bot.emit('physicsTick');
    now += 50;
  };
  const goal = target => {
    bot.pathfinder.goal = target;
    bot.emit('goal_updated', target);
  };
  tick();
  return {bot, tick, goal, trace};
}

test('导航区分角度、已走轨迹、路径计划和路径事件', () => {
  const {bot, tick, goal, trace} = fixture();
  assert.equal(navigationActive(bot), false);
  assert.ok(Math.abs(navigationSnapshot(bot).yaw_rad - 0.01) < 1e-8);
  assert.equal(navigationSnapshot(bot).travel_yaw_rad, null);

  goal({x: 5, y: 64, z: 0});
  const path = [{x: 1.5, y: 64, z: 0.5}, {x: 2.5, y: 64, z: 0.5}];
  const planned = structuredClone(path);
  bot.emit('path_update', {status: 'success', path});
  path.shift();
  tick(0.8);
  let state = navigationSnapshot(bot);
  assert.equal(navigationActive(bot), true);
  assert.deepEqual(state.path, planned);
  assert.equal(state.travel_yaw_rad, -Math.PI / 2);
  assert.equal(state.position.x, 0.8);
  assert.equal(state.recent_positions.at(-1).x, 0.5);
  assert.ok(state.distance_walked > 0);
  tick(1.2);
  assert.deepEqual(navigationSnapshot(bot).path, planned.slice(1));
  assert.equal(trace.length, 2);
  bot.emit('path_reset', 'block_updated');
  bot.emit('path_update', {status: 'noPath', path: []});
  tick();
  state = navigationSnapshot(bot);
  assert.equal(state.replans, 1);
  assert.equal(state.failures, 1);
  assert.equal(state.path_reset_reason, 'block_updated');
  assert.equal(state.travel_yaw_rad, null);
});

test('只在活动路线标记 A–B–A–B，服务器修正不计步行', () => {
  const {bot, tick, goal} = fixture();
  goal({x: 4, y: 64, z: 0});
  tick(0.8);
  tick(1.2);
  tick(0.8);
  tick(1.2);
  const loop = navigationSnapshot(bot);
  assert.equal(loop.livelock, true);
  assert.equal(loop.revisits, 2);
  assert.ok(loop.first_livelock_at_ms);
  bot.emit('forcedMove');
  tick(200);
  const moved = navigationSnapshot(bot);
  assert.equal(moved.livelock, false);
  assert.equal(moved.travel_yaw_rad, null);
  assert.equal(moved.distance_walked, loop.distance_walked);
  assert.equal(moved.position_discontinuities, 1);
  goal(null);
  tick();
  assert.equal(navigationSnapshot(bot).mode, 'idle');
  assert.equal(navigationSnapshot(bot).target, null);
});

test('路径和轨迹保留固定数量，换维度后不连成一条线', () => {
  const {bot, tick, goal} = fixture();
  goal({x: 300, y: 64, z: 0});
  bot.emit('path_update', {status: 'partial', path: Array.from({length: 150},
    (_, i) => ({x: i + 300.5, y: 64, z: 0.5}))});
  for (let i = 1; i < 300; i++) tick(i * 0.01);
  let state = navigationSnapshot(bot);
  assert.equal(state.path.length, 48);
  assert.equal(state.recent_positions.length, 64);
  bot.game.dimension = 'the_nether';
  tick(-100);
  state = navigationSnapshot(bot);
  assert.equal(state.recent_positions.length, 1);
  assert.equal(state.travel_yaw_rad, null);
});

test('磁盘每帧只写新增视角事件，Studio 保留最近 32 个事件', () => {
  const {bot, tick, trace} = fixture();
  bot.setControlState = () => {};
  navigationPathfinderPlugin(actor => {
    actor.pathfinder.setGoal = goal => { actor.pathfinder.goal = goal; };
  })(bot);
  bot.pathfinder.setGoal({});
  tick();
  tick();
  assert.equal(trace.at(-1).view_owner, 'pathfinder');
  assert.deepEqual(trace.at(-1).view_events.map(event => event.sequence), [1]);
  tick();
  tick();
  assert.deepEqual(trace.at(-1).view_events, []);
  assert.deepEqual(navigationSnapshot(bot).view_events.map(event => event.sequence), [1]);
  for (let i = 0; i < 40; i++) bot.pathfinder.setGoal({});
  tick();
  tick();
  assert.equal(trace.at(-1).view_events_dropped, 8);
  assert.equal(trace.at(-1).view_events.length, 32);
  assert.equal(trace.at(-1).view_events[0].sequence, 10);
  assert.equal(navigationSnapshot(bot).view_events.length, 32);
});
