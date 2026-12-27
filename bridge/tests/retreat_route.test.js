import test from 'node:test';
import assert from 'node:assert/strict';
import { createRetreatFailures, createRetreatTrail, retreatWaypoints, retreatAlongTrail } from '../retreat_route.js';

test('trail is bounded, samples distinct positions, and resets on dimension change', () => {
  const trail = createRetreatTrail({ maxPoints: 3, minDistance: 1 });
  assert.equal(trail.record({ x: 0, y: 64, z: 0 }, 'overworld'), true);
  assert.equal(trail.record({ x: 0.5, y: 64, z: 0 }, 'overworld'), false);
  trail.record({ x: 2, y: 64, z: 0 }, 'overworld');
  trail.record({ x: 4, y: 64, z: 0 }, 'overworld');
  trail.record({ x: 6, y: 64, z: 0 }, 'overworld');
  assert.deepEqual(trail.snapshot('overworld'), [
    { x: 2, y: 64, z: 0 }, { x: 4, y: 64, z: 0 }, { x: 6, y: 64, z: 0 },
  ]);
  assert.deepEqual(trail.snapshot('nether'), []);
  trail.record({ x: 1, y: 50, z: 1 }, 'nether');
  assert.deepEqual(trail.snapshot('nether'), [{ x: 1, y: 50, z: 1 }]);
});

test('retreat candidates follow the recorded route in reverse and ignore the current point', () => {
  const history = [
    { x: 0, y: 64, z: 0 }, { x: 3, y: 64, z: 0 },
    { x: 6, y: 64, z: 0 }, { x: 9, y: 64, z: 0 },
  ];
  assert.deepEqual(retreatWaypoints(history, { x: 9, y: 64, z: 0 }), [
    { x: 6, y: 64, z: 0 }, { x: 3, y: 64, z: 0 }, { x: 0, y: 64, z: 0 },
  ]);
  assert.deepEqual(retreatWaypoints(history.slice(0, 1), history[0]), []);
});

test('retreat skips unsafe or failed recent waypoint and succeeds at a safe earlier route point', async () => {
  let position = { x: 9, y: 64, z: 0 };
  const attempted = [];
  const pathfinder = {
    async goto(goal) {
      attempted.push(goal.point.x);
      if (goal.point.x === 6) throw new Error('route blocked');
      position = { ...goal.point };
    },
  };
  const result = await retreatAlongTrail({
    trail: [0, 3, 6, 9].map((x) => ({ x, y: 64, z: 0 })),
    currentPosition: () => position,
    pathfinder,
    makeGoal: (point) => ({ point }),
    isSafe: (point) => point.x !== 3,
    safetyScore: (point) => -point.x,
  });
  assert.equal(result, true);
  assert.deepEqual(attempted, [6, 0]);
  assert.equal(position.x, 0);
});

test('旧退路会靠近引爆中的苦力怕时立即中断，交给现场防护', async () => {
  let count = 0;
  const error = Object.assign(new Error('不可接近'), {name: 'NoPath', code: 'fusing_creeper'});
  await assert.rejects(retreatAlongTrail({
    trail: [0, 3, 6, 9].map(x => ({x, y: 64, z: 0})),
    currentPosition: {x: 9, y: 64, z: 0},
    makeGoal: p => p,
    interruptOnFuse: true,
    async gotoWaypoint() { count++; throw error; },
  }), e => e === error);
  assert.equal(count, 1);
});

test('没有独立防护交接时，起爆拒绝不记作地形失败，继续检查下一条退路', async () => {
  let feet = {x: 9, y: 64, z: 0};
  const tried = [];
  const result = await retreatAlongTrail({
    trail: [0, 3, 6, 9].map(x => ({x, y: 64, z: 0})),
    currentPosition: () => feet, makeGoal: p => p,
    failures: {has: () => false, remember: () => assert.fail('不能写入静态路点失败')},
    async gotoWaypoint(p) {
      tried.push(p.x);
      if (p.x === 6) throw Object.assign(new Error('引爆'), {name: 'NoPath', code: 'fusing_creeper'});
      feet = p;
    },
  });
  assert.equal(result, true);
  assert.deepEqual(tried, [6, 3]);
});

test('retreat requires real movement and improved safety when a score is supplied', async () => {
  const result = await retreatAlongTrail({
    trail: [{ x: 0, y: 64, z: 0 }, { x: 5, y: 64, z: 0 }],
    currentPosition: { x: 5, y: 64, z: 0 },
    pathfinder: { async goto() {} },
    makeGoal: (point) => point,
    safetyScore: () => 1,
  });
  assert.equal(result, false);
});

test('同一危险和落脚格不立即重试已经证实的失败撤退，取消不记作失败', async () => {
  let position = {x: 9.5, y: 64, z: 0.5};
  let time = 1000;
  const attempted = [];
  const failures = createRetreatFailures({now: () => time});
  const scope = {dimension: 'overworld', danger: 'creeper:4,64,1'};
  const trail = [0, 3, 6, 9].map(x => ({x, y: 64, z: 0}));
  const run = (risk = scope) => retreatAlongTrail({
    trail, currentPosition: () => position, makeGoal: point => point,
    failures, scope: risk,
    gotoWaypoint: async goal => {
      attempted.push(goal.x);
      if (goal.x === 6) throw Object.assign(new Error('空路径'), {name: 'NoPath'});
      if (goal.x === 0) throw Object.assign(new Error('抢占'), {name: 'PathStopped'});
    },
  });
  assert.equal(await run(), false);
  assert.deepEqual(attempted.splice(0), [6, 3, 0]);
  position = {...position, x: 9.6};
  assert.equal(await run(), false);
  assert.deepEqual(attempted.splice(0), [0]);
  failures.invalidate({x: 100, y: 64, z: 0}, 'overworld');
  await run();
  assert.deepEqual(attempted.splice(0), [0]);
  failures.invalidate({x: 6, y: 64, z: 0}, 'overworld');
  await run();
  assert.deepEqual(attempted.splice(0), [6, 3, 0]);
  await run({...scope, danger: 'new threat'});
  assert.deepEqual(attempted.splice(0), [6, 3, 0]);
  time += 5000;
  await run();
  assert.deepEqual(attempted, [6, 3, 0]);
});
