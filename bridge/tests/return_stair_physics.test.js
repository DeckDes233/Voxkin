import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import physicsModule from 'prismarine-physics';
import { Vec3 } from 'vec3';
import { dryMiningFooting, walkDryCell } from '../dry_footing.js';
import { skills } from '../skills/gather.js';

function levelGround(start = new Vec3(0.5, 79, 0.5)) {
  const registry = minecraftData('1.21.1');
  const Block = blockFactory('1.21.1');
  const edits = new Map();
  const dug = [];
  const controls = {forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false};
  const world = {getBlock(point) {
    const position = point.floored();
    const key = position.toString();
    const name = edits.has(key) ? edits.get(key) : position.y > 78 ? 'air' : position.y === 78 ? 'grass_block' : 'dirt';
    if (!name) return null;
    const result = Block.fromStateId(registry.blocksByName[name].defaultState, 0);
    result.position = position;
    return result;
  }};
  const bot = Object.assign(new EventEmitter(), {
    world, registry, game: {dimension: 'overworld'}, health: 20, food: 20,
    entity: {position: start, velocity: new Vec3(0, 0, 0), yaw: -Math.PI / 2, pitch: 0,
      onGround: true, height: 1.8, eyeHeight: 1.62, effects: {}, attributes: {}},
    version: '1.21.1', jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0,
    inventory: {slots: []}, blockAt: point => world.getBlock(point),
    setControlState(name, value) { controls[name] = value; },
    async look(yaw, pitch) { Object.assign(bot.entity, {yaw, pitch}); },
    async dig(block) {
      dug.push(block.position);
      edits.set(block.position.toString(), 'air');
    },
  });
  const physics = physicsModule.Physics(registry, world);
  const ctx = {bot, countItem: () => 0, equipToolFor: async () => {},
    sleep: async () => physics.simulatePlayer(new physicsModule.PlayerState(bot, controls), world).apply(bot)};
  const setBlock = (x, y, z, name) => edits.set(new Vec3(x, y, z).toString(), name);
  return {bot, ctx, controls, dug, setBlock};
}

const descend = {shaft: 3, length: 0, direction: 'east', torchInterval: 0};

test('Java 1.21.1 平地开挖三层后可沿实走阶梯原路返回', async () => {
  const {bot, ctx, controls, dug} = levelGround();
  const result = await skills.strip_mine.handler(descend, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(bot.entity.position.floored(), new Vec3(3, 76, 0));
  assert.ok(dug.length > 3);
  assert.deepEqual(result.data.stair_route, [0, 1, 2, 3].map(x => ({x, y: 79 - x, z: 0})));
  for (const tread of [new Vec3(2, 77, 0), new Vec3(1, 78, 0), new Vec3(0, 79, 0)]) {
    assert.ok(dryMiningFooting(bot, tread));
    assert.equal(await walkDryCell(ctx, tread, 'overworld'), 'reached');
    assert.deepEqual(bot.entity.position.floored(), tread);
  }
  assert.equal(controls.forward || controls.jump, false);
});

test('到指定深度提前结束时仍回报实际返程台阶', async () => {
  const {ctx} = levelGround();
  const result = await skills.strip_mine.handler({...descend, y: 78}, ctx);
  assert.deepEqual(result.data.stair_route, [{x: 0, y: 79, z: 0}, {x: 1, y: 78, z: 0}]);
});

test('既有坑内唯一可见上行支撑未经核对时保留原样', async () => {
  const {bot, ctx, dug, setBlock} = levelGround(new Vec3(0.5, 78, 0.5));
  setBlock(0, 78, 0, 'air');
  for (const [x, z] of [[-1, 0], [0, 1], [0, -1]]) setBlock(x, 76, z, 'air');
  await assert.rejects(skills.strip_mine.handler(descend, ctx), error => {
    assert.equal(error.data.reason, 'no_safe_stair');
    assert.deepEqual(error.data.candidates.map(({direction, reason}) => [direction, reason]), [
      ['east', 'up_stair_support'], ['south', 'unsupported'], ['west', 'unsupported'], ['north', 'unsupported'],
    ]);
    return true;
  });
  assert.equal(dug.length, 0);
  assert.equal(await walkDryCell(ctx, new Vec3(1, 79, 0), 'overworld'), 'reached');
});

test('仅剩反向候选时保留刚走过的上层台阶', async () => {
  const {bot, ctx, dug, setBlock} = levelGround();
  for (const [x, z] of [[2, 0], [1, 1], [1, -1]]) setBlock(x, 76, z, 'air');
  await assert.rejects(skills.strip_mine.handler(descend, ctx), error => {
    assert.equal(error.data.reason, 'no_safe_stair');
    assert.equal(error.data.candidates.find(candidate => candidate.direction === 'west')?.reason, 'up_stair_support');
    return true;
  });
  assert.deepEqual(dug, [new Vec3(1, 78, 0)]);
  assert.equal(bot.blockAt(new Vec3(0, 78, 0)).name, 'grass_block');
  assert.equal(await walkDryCell(ctx, new Vec3(0, 79, 0), 'overworld'), 'reached');
});

test('已经走过的返程支撑消失时停在当前脚位', async () => {
  const {bot, ctx, dug, setBlock} = levelGround();
  const sleep = ctx.sleep;
  ctx.sleep = async () => {
    await sleep();
    if (bot.entity.onGround && bot.entity.position.floored().equals(new Vec3(1, 78, 0))) {
      setBlock(0, 78, 0, 'air');
    }
  };
  await assert.rejects(skills.strip_mine.handler(descend, ctx), error => {
    assert.equal(error.data.reason, 'return_route_changed');
    assert.deepEqual(error.data.position, {x: 1, y: 78, z: 0});
    assert.deepEqual(error.data.return_footing, {x: 0, y: 79, z: 0});
    return true;
  });
  assert.deepEqual(dug, [new Vec3(1, 78, 0)]);
});

const oldLanding = {x: 1, y: 78, z: 0};
const retryDescent = {shaft: 2, length: 0, direction: 'east', torchInterval: 0, known_unsupported_landings: [oldLanding]};

function oldPit(start) {
  const ground = levelGround(start);
  for (const [x, z] of [[0, 0], [2, 0], [1, -1], [1, 1]]) ground.setBlock(x, 76, z, 'air');
  return ground;
}

test('从两个井口遇到同一无支撑井底时先改走其他阶梯', async () => {
  for (const [start, direction] of [[new Vec3(0.5, 79, 0.5), 'east'], [new Vec3(1.5, 79, -0.5), 'south']]) {
    const {ctx, bot, dug} = oldPit(start);
    const result = await skills.strip_mine.handler({...retryDescent, direction}, ctx);
    assert.equal(result.status, 'succeeded');
    assert.equal(bot.entity.position.y, 77);
    assert.ok(dug.length > 0);
    assert.equal(bot.blockAt(new Vec3(oldLanding.x, oldLanding.y, oldLanding.z)).name, 'grass_block');
  }
});

test('唯一可进的井底仍无下一级支撑时不再开挖', async () => {
  const {ctx, bot, dug, setBlock} = oldPit();
  for (const [x, z] of [[-1, 0], [0, -1], [0, 1]]) setBlock(x, 77, z, 'air');
  await assert.rejects(skills.strip_mine.handler(retryDescent, ctx), error => {
    assert.equal(error.data.reason, 'no_safe_stair');
    const candidate = error.data.candidates.find(({direction}) => direction === 'east');
    assert.equal(candidate.reason, 'known_unsupported_landing');
    assert.deepEqual(candidate.landing_position, oldLanding);
    return true;
  });
  assert.equal(dug.length, 0);
  assert.equal(bot.entity.position.y, 79);
});

test('旧井底的一个支撑回填后按实时地形重验并继续下探', async () => {
  const {ctx, bot, setBlock} = oldPit();
  setBlock(2, 76, 0, 'dirt');
  assert.equal((await skills.strip_mine.handler(retryDescent, ctx)).status, 'succeeded');
  assert.deepEqual(bot.entity.position.floored(), new Vec3(2, 77, 0));
  assert.equal(bot.blockAt(new Vec3(2, 76, 0)).name, 'dirt');
});

test('旧坐标在另一世界有支撑时允许照常下探', async () => {
  const {ctx, bot} = levelGround();
  ctx.worldId = 'second-world';
  assert.equal((await skills.strip_mine.handler(retryDescent, ctx)).status, 'succeeded');
  assert.deepEqual(bot.entity.position.floored(), new Vec3(2, 77, 0));
});

test('旧井底恰好是本动作目标高度时仍可安全站入', async () => {
  const {ctx, bot, dug} = oldPit();
  const result = await skills.strip_mine.handler({...retryDescent, y: oldLanding.y}, ctx);
  assert.equal(result.status, 'succeeded');
  assert.deepEqual(bot.entity.position.floored(), new Vec3(oldLanding.x, oldLanding.y, oldLanding.z));
  assert.deepEqual(dug, [new Vec3(oldLanding.x, oldLanding.y, oldLanding.z)]);
});

test('未来支撑未加载时用普通落点检查，避免把未知写成已确认死路', async () => {
  const {ctx, bot, dug, setBlock} = oldPit();
  setBlock(2, 76, 0, null);
  await assert.rejects(skills.strip_mine.handler(retryDescent, ctx), error => {
    assert.equal(error.data.reason, 'no_safe_stair');
    assert.deepEqual(error.data.position, oldLanding);
    assert.equal(error.data.candidates.find(({direction}) => direction === 'east').reason, 'unknown_terrain');
    return true;
  });
  assert.deepEqual(bot.entity.position.floored(), new Vec3(oldLanding.x, oldLanding.y, oldLanding.z));
  assert.deepEqual(dug, [new Vec3(oldLanding.x, oldLanding.y, oldLanding.z)]);
});
