import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import pathfinder from 'mineflayer-pathfinder';
import physicsModule from 'prismarine-physics';
import {Vec3} from 'vec3';
import {pathfinderGoalPosition, travelCompletionGoals} from '../pathfinder_control.js';
import {navigationPathfinderPlugin, navigationViewSnapshot, runNavigationGoal} from '../navigation_session.js';

const registry = minecraftData('1.21.1');
const Block = blockFactory('1.21.1');
function terrainFixture(blockAt, {dimension = 'overworld', start = new Vec3(0.5, 64, 0.5), yaw = -Math.PI / 2,
  plugin = pathfinder.pathfinder} = {}) {
  const controls = {forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false};
  const world = {getBlock(position) {
    const cell = position.floored();
    const name = blockAt(cell);
    const block = name ? Block.fromStateId(registry.blocksByName[name].defaultState, 0) : null;
    if (block) block.position = cell;
    return block;
  }};
  const bot = Object.assign(new EventEmitter(), {
    version: '1.21.1', game: {dimension, minY: dimension === 'the_nether' ? 0 : -64}, registry, world,
    entities: {}, inventory: {items: () => [], slots: []},
    health: 20, food: 20, controlState: controls, jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0,
    entity: {position: start, velocity: new Vec3(0, 0, 0), yaw, pitch: 0, onGround: true,
      effects: {}, attributes: {}, eyeHeight: 1.62, height: 1.8},
    physics: physicsModule.Physics(registry, world),
    blockAt: p => world.getBlock(p),
    async look(yaw, pitch) { Object.assign(this.entity, {yaw, pitch}); },
    setControlState(key, value) {controls[key] = value;},
    clearControlStates() {for (const key of Object.keys(controls)) controls[key] = false;},
  });
  let elapsed = 0;
  navigationPathfinderPlugin(plugin, {now: () => elapsed})(bot);
  Object.assign(bot.pathfinder.movements, {canDig: false, allowParkour: false, allowSprinting: false,
    allow1by1towers: false, maxDropDown: 2, infiniteLiquidDropdownDistance: false});
  const observed = [];
  const pathUpdates = [];
  const reported = [];
  bot.on('path_update', result => pathUpdates.push({status: result.status, path: result.path.map(p => [p.x, p.y, p.z])}));
  bot.on('goal_reached', () => reported.push({position: bot.entity.position.clone(), onGround: bot.entity.onGround}));
  const frame = (afterPhysics = () => {}) => {
    elapsed += 50;
    bot.physics.simulatePlayer(new physicsModule.PlayerState(bot, controls), world).apply(bot);
    afterPhysics();
    bot.emit('physicsTick');
    observed.push({position: bot.entity.position.clone(), onGround: bot.entity.onGround});
  };
  async function reach(target, {beforeFrame = () => {}, afterPhysics, afterRoute, token} = {}) {
    const goal = travelCompletionGoals(...target, 0, false, bot)[0];
    const verify = () => goal.isEnd(pathfinderGoalPosition(bot, goal));
    let finished = false;
    const outcome = runNavigationGoal(bot, goal, 800, {verify, token}).then(() => 'reached', error => error)
      .finally(() => {finished = true;});
    for (let i = 0; i < 240 && bot.pathfinder.goal; i++) {
      beforeFrame();
      frame(afterPhysics);
    }
    afterRoute?.();
    for (let i = 0; i < 8 && !finished; i++) {
      await new Promise(resolve => setTimeout(resolve, 0));
      if (!finished) frame();
    }
    return outcome;
  }
  return {bot, controls, observed, pathUpdates, reported, reach};
}

test('实际寻路沿平地走过 90 度弯道，并以真实脚位结束', async () => {
  const fixture = terrainFixture(({x, y, z}) => y <= 63 && (x >= 0 && x <= 5 && z >= -1 && z <= 1 ||
    x >= 3 && x <= 5 && z >= 0 && z <= 5) ? 'stone' : 'air');
  assert.equal(await fixture.reach([4, 64, 4]), 'reached');
  assert.ok(fixture.observed.some(({position}) => position.x >= 2.5 && position.z <= 1.5),
    JSON.stringify(fixture.pathUpdates));
  assert.ok(fixture.observed.every(({position}) => position.y >= 63.99));
  assert.ok(fixture.bot.entity.onGround);
});

function stairBlocks({x, y, z}) {
  const height = x === 1 ? 64 : x === 2 ? 65 : x >= 3 ? 64 : 63;
  return x >= 0 && x <= 4 && z === 0 && y <= height ? 'stone' : 'air';
}

function lowRoofStairs({x, y, z}) {
  const tread = 66 - z;
  return x === 0 && z >= 0 && z <= 2 && y >= tread && y <= tread + 2 ? 'air' : 'stone';
}

function n07StairFixture(blockAt = lowRoofStairs) {
  return terrainFixture(blockAt, {start: new Vec3(0.499819, 64, 2.7), yaw: Math.PI});
}

function retimeFirstLanding(bot) {
  bot.entity.position.set(0.50064, 65, 1.77594);
  bot.entity.velocity.set(0, 0, 0);
}

function stairEvents(bot) {
  return navigationViewSnapshot(bot).view_events.filter(({event}) => event.startsWith('stair_center'));
}

test('普通精确寻路从低顶板下的实际脚位居中，再通过第二级台阶', async () => {
  const fixture = n07StairFixture();
  let retimed = false;
  const result = await fixture.reach([0, 66, 0], {afterPhysics() {
    const {position, onGround} = fixture.bot.entity;
    if (!retimed && onGround && position.y === 65 && Math.floor(position.z) === 1) {
      retimeFirstLanding(fixture.bot);
      retimed = true;
    }
  }});
  assert.equal(retimed, true);
  assert.equal(result, 'reached', JSON.stringify({result, path: fixture.pathUpdates}));
  assert.deepEqual(stairEvents(fixture.bot).map(({event}) => event), ['stair_centering', 'stair_centered']);
  assert.deepEqual(fixture.pathUpdates.map(({status}) => status), ['success']);
  assert.deepEqual(fixture.bot.entity.position.floored(), new Vec3(0, 66, 0));
  assert.equal(fixture.bot.entity.onGround, true);
});

test('在第一阶居中期间失去第二阶支撑时保留真实脚位', async () => {
  let removed = false;
  const fixture = n07StairFixture(p => removed && p.x === 0 && p.y === 65 && p.z === 0 ? 'air' : lowRoofStairs(p));
  const result = await fixture.reach([0, 66, 0], {afterPhysics() {
    if (!removed && stairEvents(fixture.bot).some(({event}) => event === 'stair_centering')) removed = true;
  }});
  assert.equal(removed, true);
  assert.equal(result.code, 'navigation_no_path');
  assert.equal(fixture.bot.entity.position.y, 65);
  assert.equal(fixture.bot.entity.position.floored().z, 1);
  assert.equal(fixture.controls.forward || fixture.controls.jump, false);
  assert.deepEqual(stairEvents(fixture.bot).map(({event}) => event), ['stair_centering']);
});

test('服务端反复留在同脚位时居中耗尽帧数并停止', async () => {
  const fixture = n07StairFixture();
  let stalledFrames = 0;
  let retimed = false;
  const result = await fixture.reach([0, 66, 0], {afterPhysics() {
    const {position, onGround} = fixture.bot.entity;
    if (!retimed && onGround && position.y === 65 && Math.floor(position.z) === 1) retimed = true;
    if (retimed && !fixture.pathUpdates.some(({status}) => status === 'noPath')) {
      retimeFirstLanding(fixture.bot);
      stalledFrames++;
    }
  }});
  assert.equal(result.code, 'navigation_no_path');
  assert.ok(stalledFrames > 0 && stalledFrames < 30, String(stalledFrames));
  assert.equal(fixture.bot.entity.position.y, 65);
  assert.equal(fixture.controls.forward || fixture.controls.jump, false);
  assert.deepEqual(stairEvents(fixture.bot).map(({event}) => event), ['stair_centering']);
});

test('长时间导航的居中记忆只保留最近 24 条边', () => {
  // 保持同一个动态目标，用简化的寻路器请求一系列实际有支撑的边。
  const {bot} = terrainFixture(p => lowRoofStairs({...p, x: p.x % 4}), {plugin(actor) {
    actor.pathfinder = {
      movements: {exclusionAreasStep: []},
      setGoal(goal) {this.goal = goal;},
      setMovements() {actor.emit('path_reset', 'movements_updated');},
    };
    actor.on('physicsTick', () => actor.setControlState('forward', true));
  }});
  const goal = {};
  bot.pathfinder.setGoal(goal, true);
  function tryEdge(index) {
    const x = 4 * index + 0.5;
    const sequence = navigationViewSnapshot(bot).view_events.at(-1).sequence;
    bot.entity.position.set(x, 65, 1.77594);
    bot.emit('path_update', {status: 'success', path: [new Vec3(x, 66, 0.5)]});
    bot.emit('physicsTick');
    const centered = navigationViewSnapshot(bot, {afterEvent: sequence}).view_events.some(({event}) => event === 'stair_centering');
    if (centered) {
      bot.entity.position.set(x, 65, 1.5);
      bot.emit('physicsTick');
    }
    return centered;
  }
  for (let index = 0; index < 25; index++) assert.equal(tryEdge(index), true);
  assert.equal(tryEdge(24), false);
  assert.equal(tryEdge(0), true);
  assert.equal(tryEdge(23), false);
  assert.equal(bot.pathfinder.goal, goal);
});

test('取消居中后旧寻路停止，下一动作可以继续', async () => {
  const fixture = n07StairFixture();
  const controller = new AbortController();
  const token = {signal: controller.signal, isCurrent: () => !token.cancelled};
  const result = await fixture.reach([0, 66, 0], {token, afterPhysics() {
    if (!token.cancelled && stairEvents(fixture.bot).some(({event}) => event === 'stair_centering')) {
      token.cancelled = true;
      controller.abort();
    }
  }});
  assert.equal(result.code, 'navigation_cancelled');
  assert.equal(fixture.controls.forward || fixture.controls.jump, false);
  assert.equal(fixture.bot.entity.position.y, 65);
  assert.equal(await fixture.reach([0, 66, 0]), 'reached');
  assert.equal(fixture.bot.entity.onGround, true);
});

test('实际寻路跳上两级台阶，插件先回报结束，再确认真正落稳', async () => {
  const fixture = terrainFixture(stairBlocks);
  const result = await fixture.reach([3, 65, 0]);
  assert.equal(result, 'reached', JSON.stringify({paths: fixture.pathUpdates, last: fixture.observed.at(-1),
    events: navigationViewSnapshot(fixture.bot).view_events.filter(event => event.event !== 'view')}));
  assert.ok(fixture.observed.some(({position, onGround}) => onGround && Math.abs(position.y - 66) < 1e-4));
  assert.equal(fixture.reported.at(-1).onGround, false);
  assert.ok(fixture.reported.at(-1).position.y > 65.8);
  assert.equal(fixture.bot.entity.position.y, 65);
});

for (const [support, expected] of [['stone_slab', 63.5], ['soul_sand', 63.875]]) {
  test(`实际寻路经过 ${support}，以物理碰撞面确认脚位 ${expected}`, async () => {
    const fixture = terrainFixture(({x, y, z}) => {
      if (y > 63 || z !== 0 || x < 0 || x > 8) return 'air';
      return y === 63 && x >= 2 && x <= 6 ? support : 'stone';
    });
    assert.equal(await fixture.reach([5, 64, 0]), 'reached');
    assert.ok(fixture.observed.some(({position, onGround}) =>
      onGround && position.x >= 3 && Math.abs(position.y - expected) < 1e-4));
    assert.equal(fixture.bot.entity.position.y, expected);
    assert.ok(fixture.bot.entity.onGround);
    assert.equal(await fixture.reach([7, 64, 0]), 'reached');
    assert.equal(fixture.bot.entity.position.y, 64);
  });
}

test('在下界走完一格宽的连续窄桥，全程有支撑', async () => {
  const fixture = terrainFixture(({x, y, z}) => x >= 0 && x <= 6 && y === 63 && z === 0 ? 'nether_bricks' : 'air',
    {dimension: 'the_nether'});
  assert.equal(await fixture.reach([6, 64, 0]), 'reached');
  const unsupported = fixture.observed.filter(({position}) => Math.abs(position.y - 64) > 1e-4 || Math.abs(position.z - 0.5) >= 0.05);
  assert.deepEqual(unsupported, []);
  assert.ok(fixture.bot.entity.onGround);
});

test('窄桥支撑在途中消失后安全停步，未落下悬崖', async () => {
  let removed = false;
  const fixture = terrainFixture(({x, y, z}) => y === 63 && z === 0 && x >= 0 && x <= 6 && !(removed && x === 3)
    ? 'stone' : 'air');
  const support = new Vec3(3, 63, 0);
  const outcome = await fixture.reach([6, 64, 0], {beforeFrame() {
    if (removed || fixture.bot.entity.position.x < 1.3) return;
    const old = fixture.bot.blockAt(support);
    removed = true;
    fixture.bot.emit('blockUpdate', old, fixture.bot.blockAt(support));
  }});
  assert.equal(removed, true);
  assert.ok(outcome instanceof Error, String(outcome));
  assert.ok(fixture.observed.every(({position}) => position.y >= 63.99 && position.x < 3));
  assert.equal(fixture.controls.forward || fixture.controls.jump, false);
  assert.ok(fixture.bot.entity.onGround);
});

test('插件回报结束后落脚台面被移除，悬空状态不算抵达', async () => {
  let removed = false;
  const fixture = terrainFixture(p => removed && p.x >= 3 ? 'air' : stairBlocks(p));
  const outcome = await fixture.reach([3, 65, 0], {afterRoute() {removed = true;}});
  assert.equal(fixture.reported.at(-1).onGround, false);
  assert.equal(outcome.code, 'arrival_unverified');
  assert.equal(fixture.controls.forward || fixture.controls.jump, false);
});

test('上一物理帧仍标记落地时，移除支撑也不能报到达', async () => {
  let removed = false;
  const fixture = terrainFixture(({x, y}) => y <= 63 && !(removed && x === 3) ? 'stone' : 'air');
  const outcome = await fixture.reach([3, 64, 0], {afterRoute() {removed = true;}});
  assert.equal(fixture.reported.at(-1).onGround, true);
  assert.equal(outcome.code, 'arrival_unverified');
  assert.equal(fixture.controls.forward || fixture.controls.jump, false);
});

test('等待物理落地时动作被取消，不交付已抵达回执', async () => {
  const fixture = terrainFixture(stairBlocks);
  const controller = new AbortController();
  const token = {signal: controller.signal, isCurrent: () => !token.cancelled};
  const outcome = await fixture.reach([3, 65, 0], {token, afterRoute() {
    fixture.bot.prependOnceListener('physicsTick', () => {
      token.cancelled = true;
      controller.abort();
    });
  }});
  assert.equal(fixture.reported.at(-1).onGround, false);
  assert.equal(outcome.code, 'navigation_cancelled');
  assert.equal(fixture.controls.forward || fixture.controls.jump, false);
});

test('等待物理落地时世界切换，即使坐标相同也不算抵达', async () => {
  const fixture = terrainFixture(stairBlocks);
  const outcome = await fixture.reach([3, 65, 0], {afterRoute() {
    fixture.bot.prependOnceListener('physicsTick', () => {fixture.bot.game.dimension = 'the_nether';});
  }});
  assert.equal(fixture.reported.at(-1).onGround, false);
  assert.equal(outcome.code, 'navigation_world_changed');
  assert.equal(fixture.bot.listenerCount('physicsTick'), 1);
});
