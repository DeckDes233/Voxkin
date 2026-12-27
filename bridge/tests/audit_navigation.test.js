import assert from 'node:assert/strict';
import {EventEmitter} from 'node:events';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import chunkFactory from 'prismarine-chunk';
import {Vec3} from 'vec3';
import {dryFootCell, dryMiningFooting} from '../dry_footing.js';
import {executeHarvest} from '../harvest_task.js';
import {inspectNavigationEdge} from '../navigation_risk.js';
import {FollowMotion} from '../pathfinder_control.js';
import {resourceCandidates} from '../resource_search.js';
import {inspectResourceSites} from '../resource_sites.js';
import {retreatAlongTrail, retreatWaypoints} from '../retreat_route.js';
import {skills} from '../skills/movement.js';
import {surfaceSkyLight, waterRecoveryCanRelease} from '../water_escape.js';
import {inspectPositionTerrain} from '../world_readiness.js';

const registry = minecraftData('1.21.1');
const Block = blockFactory('1.21.1');
const walkPoint = x => new Vec3(x, 64, 0.5);

function terrain(pick = p => p.y < 64 ? 'stone' : 'air') {
  const bot = new EventEmitter();
  Object.assign(bot, {
    registry, game: {dimension: 'overworld'}, world: {}, entities: {}, oxygenLevel: 20,
    entity: {position: walkPoint(0.5), onGround: true, eyeHeight: 1.62},
    blockAt(position) {
      const p = position.floored();
      const name = pick(p);
      if (!name) return null;
      const block = Block.fromStateId(registry.blocksByName[name].defaultState, 0);
      block.position = p;
      return block;
    },
  });
  return bot;
}

function followingBot() {
  const bot = terrain();
  bot.pathfinder = {
    goal: null, movements: {allowSprinting: false}, isMoving: () => false,
    stop() {}, setGoal(goal) {this.goal = goal;},
  };
  return bot;
}

test('跨格移动会检查脚位下一格伸出的围栏碰撞箱', () => {
  const bot = terrain(p => p.x === 1 && p.y === 63 ? 'oak_fence' : p.y < 64 ? 'stone' : 'air');
  const from = walkPoint(0.5);
  const to = walkPoint(2.5);
  assert.ok(bot.blockAt(new Vec3(1, 63, 0)).shapes.some(shape => shape[4] === 1.5));
  const edge = inspectNavigationEdge(bot, from, to, {maxDrop: 2});
  assert.equal(edge.allowed, false);
  assert.equal(edge.reason, 'body_collision');
});

test('远距离跟随被别的路径接管后会归还冲刺设置', async () => {
  const bot = followingBot();
  const follow = new FollowMotion(bot, 2);
  const target = {position: walkPoint(16.5)};
  await follow.update(target);
  assert.equal(bot.pathfinder.movements.allowSprinting, true);
  const replacement = {};
  bot.pathfinder.setGoal(replacement);
  await follow.update(target);
  assert.equal(bot.pathfinder.goal, replacement);
  assert.equal(bot.pathfinder.movements.allowSprinting, false);
});

test('铁门开关只改变方块状态也会让停住的跟随重新规划', async () => {
  const bot = followingBot();
  const follow = new FollowMotion(bot, 2);
  await follow.update({position: walkPoint(16.5)});
  const {minStateId, maxStateId} = registry.blocksByName.iron_door;
  const doors = Array.from({length: maxStateId - minStateId + 1}, (_, i) => Block.fromStateId(minStateId + i, 0));
  const closed = doors.find(door => door.getProperties().open === false);
  const opened = doors.find(door => Object.entries(closed.getProperties()).every(([property, value]) =>
    door.getProperties()[property] === (property === 'open' ? true : value)));
  assert.ok(closed && opened && closed.type === opened.type);
  opened.position = new Vec3(1, 64, 0);
  bot.emit('blockUpdate', closed, opened);
  assert.equal(bot.pathfinder.goal.hasChanged(), true);
  follow.stop();
});

test('被击退后最近记录的安全脚位仍可选为退路', () => {
  const history = [walkPoint(0.5), walkPoint(3.5)];
  assert.deepEqual(retreatWaypoints(history, walkPoint(6.5)), history.reverse().map(({x, y, z}) => ({x, y, z})));
});

test('当前撤退路径取消后不会继续派发旧路点', async () => {
  const attempted = [];
  const start = walkPoint(6.5);
  const outcome = await retreatAlongTrail({
    trail: [walkPoint(0.5), walkPoint(3.5), start], currentPosition: start,
    makeGoal: point => point,
    gotoWaypoint: async goal => {
      attempted.push(goal.x);
      throw Object.assign(new Error('取消撤退'), {name: 'PathStopped', code: 'navigation_cancelled'});
    },
  });
  assert.equal(outcome, false);
  assert.deepEqual(attempted, [3.5]);
});

test('下界蘑菇被采走后从观察中删除并找到剩余的最近一株', () => {
  const first = new Vec3(1, 64, 0), second = new Vec3(3, 64, 0);
  let mushrooms = [first, second];
  const bot = terrain(p => mushrooms.some(at => p.equals(at)) ? 'red_mushroom' : 'air');
  bot.game.dimension = 'the_nether';
  bot.food = 12;
  bot.findBlocks = () => mushrooms.slice(0, 1);
  const seen = () => inspectResourceSites(bot, null, 'session').nether_food.red_mushroom;
  assert.deepEqual(seen(), {x: 1, y: 64, z: 0});
  mushrooms = [second];
  assert.deepEqual(seen(), {x: 3, y: 64, z: 0});
});

test('缺失坐标时不会用原点附近的方块冒充脚下地形', () => {
  let reads = 0;
  const result = inspectPositionTerrain({x: null, y: 64, z: 4}, () => {
    reads++;
    return {name: 'air', boundingBox: 'empty'};
  });
  assert.equal(result.readable, false);
  assert.equal(reads, 0);
});

test('安全出行在目标半径内悬空时仍要核对落地', async () => {
  const bot = terrain();
  bot.entity.onGround = false;
  let attempted = 0;
  const result = await skills.safe_travel.handler({x: 0.5, y: 64, z: 0.5}, {
    bot,
    async walkOnce() {attempted++; return 'unreachable';},
  });
  assert.equal(result.status, 'blocked');
  assert.ok(attempted > 0);
});

test('同名维度换了世界后目标坐标不能算旧出行成功', async () => {
  const bot = terrain();
  const previousMovements = {allowParkour: true};
  const nextMovements = {allowParkour: false};
  bot.pathfinder = {movements: previousMovements};
  let attempted = 0;
  const result = await skills.safe_travel.handler({x: 4.5, y: 64, z: 0.5}, {
    bot,
    async walkOnce(x, y, z) {
      attempted++;
      bot.world = {};
      bot.pathfinder = {movements: nextMovements};
      bot.entity.position = new Vec3(x, y, z);
      return 'reached';
    },
  });
  assert.equal(result.status, 'unknown');
  assert.equal(result.reason, 'navigation_world_changed');
  assert.equal(attempted, 1);
  assert.equal(previousMovements.allowParkour, true);
  assert.equal(nextMovements.allowParkour, false);
});

test('接触无碰撞箱的凋零玫瑰时不能交还脱水避险', () => {
  const bot = terrain(p => p.y < 64 ? 'stone' : p.y === 64 ? 'wither_rose' : 'air');
  assert.equal(bot.blockAt(bot.entity.position).boundingBox, 'empty');
  assert.equal(waterRecoveryCanRelease(bot), false);
});

test('缺少光照数据时洞穴空气不会挡住直射天光回退检查', () => {
  const Chunk = chunkFactory('1.21.1');
  const column = new Chunk();
  const cave = new Vec3(0, 64, 0);
  column.setBlockStateId(cave, registry.blocksByName.cave_air.defaultState);
  const bot = terrain();
  bot.blockAt = p => column.getBlock(p);
  bot.world.getColumnAt = () => column;
  assert.equal(bot.blockAt(cave).skyLight, 0);
  assert.equal(surfaceSkyLight(bot, cave), 15);
});

test('站在低于整格的干燥泥巴上仍可确认脚下支撑', () => {
  const bot = terrain(p => p.y < 63 ? 'stone' : p.y === 63 ? 'mud' : 'air');
  bot.entity.position = new Vec3(0.5, 63.875, 0.5);
  assert.ok(bot.blockAt(bot.entity.position).shapes.some(shape => shape[4] === 0.875));
  assert.equal(dryMiningFooting(bot, bot.entity.position), true);
  assert.deepEqual(dryFootCell(bot, bot.entity.position), new Vec3(0, 64, 0));
});

test('采集在等待候选排序时取消后不会交出新目标', async () => {
  const site = new Vec3(1, 64, 0);
  const ctx = {bot: {entity: {}, findBlocks: () => [site]}, interrupted: false};
  const stream = resourceCandidates(ctx, 1, 16, 1, null, async positions => {
    await Promise.resolve();
    ctx.interrupted = true;
    return positions[0];
  });
  await assert.rejects(stream.next(), /取消/);
});

test('采集先捡到地上物品再遇阻时回执保留已入包进度', async () => {
  const bot = terrain();
  const drop = {id: 7, position: walkPoint(1.5), getDroppedItem: () => ({name: 'diamond', count: 2})};
  bot.entities[7] = drop;
  let diamonds = 0;
  const ctx = {bot, sessionId: 'session', countItem: () => diamonds};
  await assert.rejects(executeHarvest(ctx, 'mine_collect', async ({harvestTask}) => {
    harvestTask.require(['diamond'], 3);
    bot.emit('playerCollect', bot.entity, drop);
    diamonds += 2;
    throw new Error('暂时没有可到的矿面');
  }), error => {
    assert.equal(error.status, 'partial');
    assert.equal(error.data.effects.inventory_net.diamond, 2);
    assert.equal(error.data.effects.collected_preexisting.diamond, 2);
    return true;
  });
});
