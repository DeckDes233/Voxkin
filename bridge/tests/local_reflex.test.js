import assert from 'node:assert/strict';
import test from 'node:test';
import {EventEmitter} from 'node:events';
import {Vec3} from 'vec3';

import { ExecutionController } from '../execution_controller.js';
import { CloseThreatWatch, canRunLocalSafety, consumeOutsideArcherFire, continuingSafeRetreat, digEmergencyPit, evadeOverworldPursuit, isOverworldSpiderThreat, LocalReflexScheduler, listenForMiningArrowHits, retreatFromMiningArrow, shouldInterruptForHunger } from '../local_reflex.js';
import { validateActionState } from '../action_response.js';
import { touchesWater } from '../water_escape.js';

test('持续可见的苦力怕在三次反射结束后仍持有执行权，下一次确实脱险才交还', async () => {
  const watch = new CloseThreatWatch();
  let release, i = 0, clears = 0;
  const finished = [];
  const executor = new ExecutionController({onChange: ({reason}) => {
    if (reason === 'finished') finished.push({active: executor.safetyActive, held: watch.blocked});
  }});
  const reflex = new LocalReflexScheduler({executor, idFactory: () => 'creeper-' + ++i,
    run: () => new Promise(resolve => { release = () => resolve({status: 'succeeded'}); })});
  let target = {id: 4357};
  const poll = now => watch.poll(now, () => target, () => reflex.dispatch('hostile_nearby'), () => { clears++; });
  for (const [now, revision] of [[0, 591], [3600, 595], [7300, 600]]) {
    poll(now);
    assert.equal(executor.safetyActive, true);
    release();
    await new Promise(resolve => setImmediate(resolve));
    assert.deepEqual(finished.at(-1), {active: false, held: true});
    const current = {sessionId: 'world', revision, ready: !watch.blocked, safetyBlocked: watch.blocked};
    for (const request of [revision - 1, revision]) {
      assert.equal(validateActionState({session_id: 'world', state_revision: request}, current).data.admission.reason, 'safety_active');
    }
  }
  target = null;
  poll(7500);
  assert.equal(clears, 1);
  const current = {sessionId: 'world', revision: 604, ready: !watch.blocked, safetyBlocked: watch.blocked};
  assert.equal(validateActionState({session_id: 'world', state_revision: 600}, current).data.admission.reason, 'stale_observation');
  assert.equal(validateActionState({session_id: 'world', state_revision: 604}, current), null);
});

test('采棒的真实贴身伤害在三次反射间仍由本地避险接管', async () => {
  const watch = new CloseThreatWatch();
  const body = {position: new Vec3(262.478, 56, 266.647), onGround: true};
  const source = {id: 241, name: 'blaze', position: body.position.offset(-1.300, 0, 0)};
  const bot = {game: {dimension: 'the_nether'}, health: 20, entity: body, entities: {241: source},
    blockAt: p => ({name: p.y === 55 ? 'nether_bricks' : 'air', boundingBox: p.y === 55 ? 'block' : 'empty'})};
  let covered = false;
  const poll = (now, onThreat = () => {}) =>
    watch.poll(now, () => watch.blazeRetreatTarget(bot, 'nether-session', () => covered), onThreat, () => {});

  // _13 的主动采棒可以运行，开始近身受伤才保留避险所有权。
  watch.rememberBlazeHit(bot, 'nether-session', source, 'raid_fortress');
  watch.rememberBlazeHit(bot, 'nether-session', {...source}, 'collect_blaze_rods');
  assert.equal(watch.blocked, false);
  watch.rememberBlazeHit(bot, 'nether-session', source, 'collect_blaze_rods');
  assert.equal(watch.blocked, true);

  const attempts = [];
  const executor = new ExecutionController();
  const reflex = new LocalReflexScheduler({executor, run: async event => {
    attempts.push(event);
    return {status: 'partial', detail: '原火线还在，未到达掩体'};
  }});
  const settle = () => new Promise(resolve => setImmediate(resolve));
  const stillHeld = revision => {
    assert.equal(executor.safetyActive, false);
    const current = {sessionId: 'nether-session', revision, ready: !watch.blocked, safetyBlocked: watch.blocked};
    assert.equal(validateActionState({session_id: 'nether-session', state_revision: revision}, current).data.admission.reason,
      'safety_active');
  };
  // 第一次交还时仍在一格内，随后暂被拉到 3.37 格，再贴身两次。
  reflex.dispatch('damage', {source_id: 241});
  await settle();
  stillHeld(77);
  body.position = new Vec3(262.7, 56, 266.647);
  source.position = body.position.offset(-3.37, 0, 0);
  poll(1600, target => reflex.dispatch('hostile_nearby', {entity_id: target.id}));
  await settle();
  assert.deepEqual(attempts, ['damage', 'hostile_nearby']);
  stillHeld(81);
  source.position = body.position.offset(-1, 5, 0);
  poll(1700);
  stillHeld(82);
  source.position = body.position.offset(-6, 0, 0);
  poll(1900);
  stillHeld(83);
  for (const [now, health, gap, revision] of [[12900, 14, 0.653, 105], [15920, 2, 1.245, 115]]) {
    bot.health = health;
    source.position = body.position.offset(-gap, 0, 0);
    reflex.dispatch('damage', {source_id: 241});
    await settle();
    poll(now);
    stillHeld(revision);
  }
  covered = true;
  body.onGround = false;
  poll(16100);
  assert.equal(watch.blocked, true);
  body.onGround = true;
  poll(16300);
  assert.equal(watch.blocked, false);

  covered = false;
  watch.rememberBlazeHit(bot, 'nether-session', source, 'collect_blaze_rods');
  bot.entities[241] = {...source};
  poll(16500);
  assert.equal(watch.blocked, false);
});

test('矿工自己的伤害包必须匹配骷髅和直接命中的箭，普通回调前才走掩体策略', () => {
  const client = new EventEmitter();
  const skeleton = {id: 8, name: 'skeleton', position: new Vec3(48, 19, 64)};
  const arrow = {id: 465, name: 'arrow'};
  const bot = {_client: client, entity: {id: 438}, game: {dimension: 'overworld'}, entities: {8: skeleton, 465: arrow}};
  const events = [];
  client.on('damage_event', () => events.push('普通受伤回调'));
  let tool = 'strip_mine';
  listenForMiningArrowHits(bot, () => tool, (source, projectile) => {
    assert.equal(source, skeleton);
    assert.equal(projectile, arrow);
    events.push('已核验采掘箭伤');
  });
  // _02 日志的实体编号按 1.21.1 格式构造成替身，原实机没有保留这一包。
  const hit = {entityId: 438, sourceCauseId: 9, sourceDirectId: 466};
  client.emit('damage_event', hit);
  assert.deepEqual(events.splice(0), ['已核验采掘箭伤', '普通受伤回调']);
  for (const packet of [{...hit, entityId: 439}, {...hit, sourceDirectId: 9}, {...hit, sourceDirectId: 0},
    {...hit, sourceDirectId: 470}, {...hit, sourceCauseId: 0}]) {
    client.emit('damage_event', packet);
    assert.deepEqual(events.splice(0), ['普通受伤回调']);
  }
  tool = 'attack';
  client.emit('damage_event', hit);
  assert.deepEqual(events, ['普通受伤回调']);
});

test('采掘中箭后先等真落地，两只射手的火线均避开才确认掩体', async () => {
  const body = {position: new Vec3(48.342, 18.420, 71.432), onGround: false};
  const first = {id: 8, name: 'skeleton', position: new Vec3(47, 19, 64)};
  const second = {id: 298, name: 'skeleton', position: new Vec3(58, 19, 69)};
  const visible = new Set([first.id, second.id]);
  const bot = {health: 16, game: {dimension: 'overworld'}, entity: body, entities: {8: first, 298: second},
    inventory: {slots: {45: {name: 'shield'}}},
    blockAt: p => ({name: p.y === 18 ? 'stone' : 'air', boundingBox: p.y === 18 ? 'block' : 'empty'}),
    world: {raycast: origin => visible.has(origin.x === first.position.x ? first.id : second.id) ? null : {name: 'stone'}}};
  let ticks = 0;
  const ctx = {bot, sleep: async ms => {
    assert.equal(ms, 50);
    if (++ticks === 4) {
      body.position = new Vec3(48.5, 19, 71.5);
      body.onGround = true;
    }
  }};
  const retreat = async target => {
    assert.ok(body.onGround && ticks === 4);
    visible.delete(target.id);
    return true;
  };
  assert.equal(await retreatFromMiningArrow(ctx, retreat), false);
  assert.equal(visible.size, 1);
  assert.equal(await retreatFromMiningArrow(ctx, retreat), true);

  body.onGround = false;
  ticks = 0;
  ctx.sleep = async () => { ticks++; };
  assert.equal(await retreatFromMiningArrow(ctx, () => assert.fail('没有踩稳时不能走退路')), false);
  assert.equal(ticks, 10);
});

test('普通蜘蛛只在确认蛛眼位于亮处且没有交战时放行', () => {
  const spider = {name: 'spider', position: new Vec3(5.5, 70.5, -2.5)};
  let light = {skyLight: 15, light: 0};
  const bot = {game: {dimension: 'overworld'}, time: {isDay: true, timeOfDay: 6000},
    isRaining: false, rainState: 0, thunderState: 0,
    blockAt: (point, extra) => {
      assert.ok(point.floored().equals(new Vec3(5, 71, -3)));
      assert.equal(extra, false);
      return light;
    }};
  assert.equal(isOverworldSpiderThreat(bot, spider, false), false);
  assert.equal(isOverworldSpiderThreat(bot, spider, true), true);
  bot.isRaining = true;
  assert.equal(isOverworldSpiderThreat(bot, spider, false), true);
  bot.isRaining = false;
  bot.time = {isDay: false, timeOfDay: 18000};
  assert.equal(isOverworldSpiderThreat(bot, spider, false), true);
  light = {skyLight: 0, light: 12};
  assert.equal(isOverworldSpiderThreat(bot, spider, false), false);
  assert.equal(isOverworldSpiderThreat(bot, spider, true), true);
  assert.equal(isOverworldSpiderThreat(bot, {...spider, name: 'cave_spider'}, false), true);
  light = null;
  assert.equal(isOverworldSpiderThreat(bot, spider, false), true);
});

test('已抢占的追击在亮处继续受控，放行只接受清楚的一次新观察', () => {
  const watch = new CloseThreatWatch();
  const spider = {name: 'spider', position: new Vec3(2.5, 62, 0.5)};
  const bot = {game: {dimension: 'overworld'}, blockAt: () => ({light: 12})};
  let engaged = true, releases = 0;
  const poll = now => watch.poll(now, () => isOverworldSpiderThreat(bot, spider, engaged) ? spider : null,
    () => {}, () => releases++);
  poll(0);
  assert.equal(watch.blocked, true);
  poll(150);
  assert.equal(releases, 0);
  engaged = false;
  poll(300);
  assert.equal(watch.blocked, false);
  assert.equal(releases, 1);
});

test('一次走到撤退点后仍有追兵时继续移动，重新观察确认脱险', async () => {
  const bot = {health: 20, entity: {position: new Vec3(0.5, 64, 0.5)}};
  const chaser = {position: new Vec3(-3, 64, 0)};
  let runs = 0;
  const ctx = {bot, sleep: async () => {}};
  const result = await evadeOverworldPursuit(ctx, () => runs < 3 ? chaser : null, async () => {
    bot.entity.position = bot.entity.position.offset(3, 0, 0);
    runs++;
  }, async () => false);
  assert.equal(runs, 3);
  assert.equal(result, 'clear');
});

test('撤离复查期间取消或死亡不能被当作脱险', async () => {
  for (const cancelled of [true, false]) {
    const bot = {health: 6, entity: {position: new Vec3(0.5, 64, 0.5)}};
    const ctx = {bot, sleep: async () => {
      if (cancelled) ctx.interrupted = true;
      else bot.health = 0;
    }};
    const result = await evadeOverworldPursuit(ctx, () => null, () => assert.fail('没有威胁位置'), () => false);
    assert.equal(result, cancelled ? 'cancelled' : 'exposed');
  }
});

test('无进展后只在当前格试一次就地封洞', async () => {
  const ctx = {bot: {health: 15, entity: {position: new Vec3(0.5, 64, 0.5)}}, sleep: async () => {}};
  let cover = 0;
  const result = await evadeOverworldPursuit(ctx, () => ({position: new Vec3(-4, 64, 0)}), async () => {}, async () => {
    cover++;
    return false;
  });
  assert.equal(cover, 1);
  assert.equal(result, 'exposed');
});

test('追兵距离尚未拉开但角色实际每轮仍在走时不进入停步守卫', async () => {
  const bot = {health: 5, entity: {position: new Vec3(0.5, 64, 0.5)}};
  const chaser = {position: new Vec3(-3, 64, 0.5)};
  let moves = 0;
  const result = await evadeOverworldPursuit({bot, sleep: async () => {}}, () => chaser, async () => {
    bot.entity.position = bot.entity.position.offset(1, 0, 0);
    chaser.position = chaser.position.offset(1, 0, 0);
    moves++;
  }, () => false, {guardWhenStalled: () => assert.fail('实际向前移动时不应举盾')});
  assert.equal(moves, 3);
  assert.equal(result, 'exposed');
});

test('挖三填一拒绝下方空洞，完整土层逐格到位后确认封顶', async () => {
  const empty = {name: 'air', boundingBox: 'empty'};
  const soil = {name: 'dirt', boundingBox: 'block'};
  const changed = new Map();
  const cuts = [];
  const bot = {entity: {position: new Vec3(0.5, 64, 0.5), onGround: true},
    blockAt(point) { return {...(changed.get(point.toString()) || (point.y < 64 ? soil : empty)), position: point}; },
    canDigBlock() { return true; },
    async dig(block) {
      cuts.push(block.position.y);
      changed.set(block.position.toString(), empty);
      this.entity.position = this.entity.position.offset(0, -1, 0);
    }};
  const ctx = {bot, sleep: async () => {}, countItem: name => name === 'dirt' ? cuts.length : 0,
    async placeBlock({x,y,z}) { changed.set(new Vec3(x,y,z).toString(), soil); }};
  const support = new Vec3(0, 60, 0);
  changed.set(support.toString(), empty);
  assert.equal(await digEmergencyPit(ctx, () => true), null);
  assert.equal(cuts.length, 0);
  changed.delete(support.toString());
  const pit = await digEmergencyPit(ctx, () => true);
  assert.deepEqual(cuts, [63, 62, 61]);
  assert.ok(bot.entity.position.floored().equals(pit.bottom));
  assert.equal(bot.blockAt(pit.roof).name, 'dirt');
});

test('进食前查箭线，进食途中射手绕出掩体会立即放下食物', async () => {
  let cover = true, eats = 0, stops = 0;
  const bot = Object.assign(new EventEmitter(), {
    game: {dimension: 'overworld'}, entity: {position: new Vec3(0,64,0)},
    entities: {875: {name: 'skeleton', position: new Vec3(0,64,-9)}},
    world: {raycast: () => cover ? {name:'stone'} : null},
    consume() { eats++; return new Promise(() => {}); }, deactivateItem() { stops++; },
  });
  const eating = consumeOutsideArcherFire(bot);
  cover = false;
  bot.emit('physicsTick');
  await assert.rejects(eating, /重新暴露/);
  assert.equal(stops,1);
  assert.equal(bot.listenerCount('physicsTick'), 0);
  await assert.rejects(consumeOutsideArcherFire(bot), /仍暴露/);
  assert.equal(eats,1);
});

test('返门短撤期间相同低血不重复抢占，新伤害、掉落和岩浆仍可抢占', () => {
  const bot = {health: 4.26, game: {dimension: 'the_nether'}, entity: {onGround: true}};
  assert.ok(continuingSafeRetreat(bot, 4.26));
  assert.equal(continuingSafeRetreat(bot, undefined), false);
  assert.equal(continuingSafeRetreat(bot, 5), false);
  bot.entity.isInLava = true;
  assert.equal(continuingSafeRetreat(bot, 4.26), false);
  bot.entity = {onGround: false, velocity: {y: -0.7}};
  assert.equal(continuingSafeRetreat(bot, 4.26), false);
});

test('hunger interrupts an action only when the local reflex can eat', () => {
  assert.equal(shouldInterruptForHunger(8, null), false);
  assert.equal(shouldInterruptForHunger(0, null), false);
  assert.equal(shouldInterruptForHunger(8, { name: 'bread' }), true);
  assert.equal(shouldInterruptForHunger(9, { name: 'bread' }), false);
  assert.equal(shouldInterruptForHunger(undefined, { name: 'bread' }), false);
});

test('local reflex runs through the controller with no Core notification channel', async () => {
  const controller = new ExecutionController();
  const events = [];
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  controller.enqueue({
    id: 'goal-action', priority: 3,
    run: async () => { events.push('goal-start'); await gate; return { status: 'succeeded' }; },
    onResult: (result) => events.push(`goal-${result.status}`),
  });
  const reflex = new LocalReflexScheduler({
    executor: controller,
    isReady: () => true,
    idFactory: (event) => `local-${event}`,
    run: async (event) => { events.push(`local-${event}`); return { status: 'succeeded' }; },
  });
  assert.equal(reflex.dispatch('low_oxygen', { oxygen: 4, position: { x: 20, y: 55, z: 62 } }), 'local-low_oxygen');
  assert.equal(controller.snapshot().safety_active, true);
  assert.deepEqual(events, ['goal-start']);
  release();
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.deepEqual(events, ['goal-start', 'goal-preempted', 'local-low_oxygen']);
  assert.equal(controller.status('local-low_oxygen').status, 'succeeded');
  assert.deepEqual(controller.status('goal-action').data.safety_interruption, {
    event: 'low_oxygen', oxygen: 4, position: { x: 20, y: 55, z: 62 }, safety_action_id: 'local-low_oxygen',
  });
  assert.equal(controller.status('goal-action').data.preempt_cause, 'safety_priority');
});

function activeSwimming() {
  const executor = new ExecutionController();
  const actions = [];
  let now = 0;
  let oxygen = 15;
  const position = new Vec3(51.7, 51.889, 221.7);
  const bot = { entity: { position }, blockAt: p => ({ name: p.y >= 54 ? 'air' : p.x < 53 ? 'water' : 'stone' }) };
  let finishSwim;
  const swimGate = new Promise(resolve => { finishSwim = resolve; });
  let finishSafety;
  const safetyGate = new Promise(resolve => { finishSafety = resolve; });
  let notifySafetyStarted;
  const safetyStarted = new Promise(resolve => { notifySafetyStarted = resolve; });
  const reflex = new LocalReflexScheduler({
    executor, now: () => now, idFactory: event => `test-${event}`,
    readWaterEscape: () => touchesWater(bot) ? { position, oxygen } : null,
    run: async event => {
      actions.push(event);
      notifySafetyStarted();
      await safetyGate;
      return { status: 'succeeded' };
    },
  });
  const swimResult = new Promise(resolve => executor.enqueue({ id: 'core-water', kind: 'goal', tool: 'swim_out', run: async token => {
    await swimGate;
    if (token.isCurrent()) actions.push('swim-finished');
    return { status: 'succeeded' };
  }, onResult: resolve }));
  reflex.sampleWaterEscape();
  return { executor, reflex, actions, position, swimResult, finishSwim, finishSafety, safetyStarted,
    setObservation: (ms, nextOxygen, inWater = true) => {
      now = ms;
      oxygen = nextOxygen;
      if (!inWater) { position.x = 53.5; position.y = 54; }
      reflex.sampleWaterEscape();
    },
  };
}

test('a working core swim_out keeps ownership until dry footing returns hostile priority', async () => {
  const world = activeSwimming();
  world.position.y += 0.65;
  world.setObservation(950, 8);
  assert.equal(world.reflex.dispatch('hostile_nearby', { entity_id: 67, distance: 6.86 }), null);
  assert.equal(world.reflex.dispatch('damage', { source_id: 67, health: 10 }), null);
  assert.equal(world.reflex.dispatch('low_health', { health: 7 }), null);
  assert.equal(world.reflex.dispatch('low_oxygen', { oxygen: 8 }), null);
  assert.equal(world.executor.active.token.cancelled, false);
  assert.deepEqual(world.executor.queue, []);
  world.setObservation(1300, 20, false);
  assert.equal(world.reflex.dispatch('hostile_nearby', { entity_id: 67 }), 'test-hostile_nearby');
  world.finishSwim();
  assert.equal((await world.swimResult).status, 'preempted');
  await world.safetyStarted;
  assert.deepEqual(world.actions, ['hostile_nearby']);
  world.finishSafety();
});

test('critical health immediately takes control after the swimmer reaches land', async () => {
  const world = activeSwimming();
  world.position.x += 1;
  world.setObservation(750, 20, false);
  assert.equal(world.reflex.dispatch('low_health', { health: 5 }), 'test-low_health');
  world.finishSwim();
  const previous = await world.swimResult;
  assert.equal(previous.status, 'preempted');
  assert.equal(previous.data.safety_interruption.health, 5);
  await world.safetyStarted;
  assert.deepEqual(world.actions, ['low_health']);
  world.finishSafety();
});

for (const scenario of ['stalled', 'critical']) test(`local drowning rescue takes over a ${scenario} core swim_out`, async () => {
  const world = activeSwimming();
  if (scenario === 'critical') world.position.y += 0.55;
  else world.position.y -= 0.35;
  const oxygen = scenario === 'critical' ? 2 : 8;
  world.setObservation(scenario === 'critical' ? 650 : 1800, oxygen);
  assert.equal(world.reflex.dispatch('hostile_nearby', { entity_id: 67 }), null);
  assert.equal(world.reflex.dispatch('low_oxygen', { oxygen }), 'test-low_oxygen');
  world.finishSwim();
  const previous = await world.swimResult;
  assert.equal(previous.status, 'preempted');
  assert.equal(previous.data.safety_interruption.event, 'low_oxygen');
  await world.safetyStarted;
  assert.equal(world.executor.active.tool, 'local_low_oxygen');
  assert.equal(world.reflex.dispatch('hostile_nearby', { entity_id: 67 }), null);
  assert.equal(world.reflex.dispatch('low_oxygen', { oxygen }), null);
  assert.deepEqual(world.actions, ['low_oxygen']);
  world.finishSafety();
});

for (const status of ['cancelled', 'disconnected']) test(`water protection leaves explicit ${status} intact`, async () => {
  const world = activeSwimming();
  assert.equal(world.reflex.dispatch('hostile_nearby'), null);
  if (status === 'cancelled') world.executor.stop();
  else world.executor.block('disconnected');
  assert.equal(world.reflex.sampleWaterEscape(), null);
  world.finishSwim();
  assert.equal((await world.swimResult).status, status);
  assert.deepEqual(world.actions, []);
  assert.equal(world.executor.snapshot().active_action_id, null);
});

test('local reflex remains available after respawn before Core lifecycle acknowledgement', () => {
  assert.equal(canRunLocalSafety({
    botPresent: true, botReady: true, health: 20, deathPending: true, respawnReady: false,
  }), false);
  assert.equal(canRunLocalSafety({
    botPresent: true, botReady: true, health: 20, deathPending: true, respawnReady: true,
    coreConnected: false,
  }), true);
  assert.equal(canRunLocalSafety({
    botPresent: true, botReady: true, health: 0, deathPending: true, respawnReady: true,
  }), false);
});
