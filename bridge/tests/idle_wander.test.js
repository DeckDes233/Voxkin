import assert from 'node:assert/strict';
import test from 'node:test';
import {Vec3} from 'vec3';
import {IdleWanderHistory} from '../idle_wander.js';

function dryCorridor(length) {
  const floors = new Map(Array.from({length}, (_, x) => [`${x},0`, 'stone']));
  const bot = {game: {dimension: 'overworld'}, entity: {position: new Vec3(0.5, 64, 0.5), onGround: true},
    blockAt(p) {
      const floor = p.y === 63 && floors.get(`${p.x},${p.z}`);
      return {name: floor || 'air', boundingBox: floor ? 'block' : 'empty'};
    }};
  return {ctx: {bot}, floors};
}

test('闲逛不会在一分钟后折返回已经走过的相邻位置，有新路时继续', async () => {
  const {ctx, floors} = dryCorridor(9);
  const history = new IdleWanderHistory();
  const first = await history.choose(ctx, () => false, 0);
  assert.ok(first.target.equals(new Vec3(8, 64, 0)));
  for (let p = first.target; first.parents.has(p.toString()); p = first.parents.get(p.toString())) {
    history.observeStep(first.parents.get(p.toString()), p, 'reached', 10000);
  }
  ctx.bot.entity.position = first.target.offset(0.5, 0, 0.5);
  assert.equal((await history.choose(ctx, () => false, 90000)).target, undefined);

  for (let z = 1; z <= 4; z++) floors.set(`8,${z}`, 'stone');
  const next = await history.choose(ctx, () => false, 100000);
  assert.ok(next.target.equals(new Vec3(8, 64, 4)));
});

test('只记实际受阻的台阶，取消不留障碍，附近方块变化后可重走', async () => {
  const {ctx, floors} = dryCorridor(6);
  const history = new IdleWanderHistory();
  const from = new Vec3(0, 64, 0), to = new Vec3(1, 64, 0);
  const choose = now => history.choose(ctx, () => false, now);
  assert.ok((await choose(0)).target);
  history.observeStep(from, to, 'cancelled', 1000);
  assert.ok((await choose(2000)).target);
  history.observeStep(from, to, 'unreachable', 3000);
  assert.equal((await choose(90000)).target, undefined);

  floors.set('1,0', 'grass_block');
  assert.ok((await choose(100000)).target);
});
