import assert from 'node:assert/strict';
import test from 'node:test';
import { Vec3 } from 'vec3';
import { skills } from '../skills/nether.js';
import { deferBlazeMelee } from '../blaze_doorway.js';

async function patrolFixture(spawner, run) {
  const originalNow = Date.now;
  let clock = 0;
  Date.now = () => clock;
  const waits = [];
  const controls = {};
  const bot = {
    game: {dimension: 'the_nether'}, health: 20, entities: {},
    entity: {position: new Vec3(0.5, 60, 0.5), onGround: true},
    registry: {blocksByName: {nether_bricks: {id: 5}, spawner: {id: 6}}},
    blockAt(p) {
      if (p.equals(spawner || new Vec3(999, 999, 999))) return {name: 'spawner', boundingBox: 'block'};
      if (p.y === 59 && p.x >= -2 && p.x <= 30 && Math.abs(p.z) <= 2) {
        return {name: 'nether_bricks', boundingBox: 'block'};
      }
      return {name: 'air', boundingBox: 'empty'};
    },
    findBlocks({matching}) {
      return matching === 5 ? [new Vec3(0, 59, 0)] : matching === 6 && spawner ? [spawner] : [];
    },
    async look(yaw) { this.yaw = yaw; },
    setControlState(name, enable) { controls[name] = enable; },
  };
  const ctx = {
    bot, countItem: () => 0, log() {},
    async travelTo() { assert.fail('绕过干地检查直接寻路'); },
    async sleep(ms) {
      clock += ms;
      if (ms === 750) waits.push(bot.entity.position.clone());
      if (controls.forward) {
        bot.entity.position = bot.entity.position.offset(-Math.sin(bot.yaw) * 0.25, 0, -Math.cos(bot.yaw) * 0.25);
      }
    },
  };
  try {
    await run(ctx, waits);
  } finally {
    Date.now = originalNow;
  }
}

test('离开砖面后不会把纯玄武岩当走廊沿来时路退回山顶', async () => {
  await patrolFixture(null, async (ctx, waits) => {
    const read = ctx.bot.blockAt;
    ctx.bot.blockAt = p => {
      if (p.equals(new Vec3(0, 58, 0))) return {name: 'nether_bricks', boundingBox: 'block'};
      const block = read(p);
      return block.name === 'nether_bricks' ? {...block, name: 'basalt'} : block;
    };
    ctx.bot.findBlocks = ({matching}) => matching === 5 ? [new Vec3(0, 58, 0)] : [];
    await assert.rejects(skills.collect_blaze_rods.handler({count: 1}, ctx), error => {
      assert.equal(error.data.reason, 'fortress_approach_required');
      assert.deepEqual(error.data.patrol.visited, []);
      return true;
    });
    assert.equal(waits.length, 0);
  });
});

test('暂缓追击的烈焰人仍有火线时，先找掩体再决定巡查或捡物', async () => {
  await patrolFixture(null, async ctx => {
    const blaze = {name: 'blaze', position: new Vec3(20, 60, 0)};
    ctx.bot.entities = {blaze};
    deferBlazeMelee(ctx.bot, blaze);
    let guarded = false;
    ctx.retreatFrom = async target => { assert.equal(target, blaze); guarded = true; return false; };
    ctx.bot.findBlocks = () => assert.fail('仍在火线中不能开始侦察');
    ctx.runSkill = () => assert.fail('不可达的目标尚未换位');
    await assert.rejects(skills.collect_blaze_rods.handler({count: 2, radius: 48}, ctx), err =>
      err.data.reason === 'fortress_approach_required');
    assert.ok(guarded);
  });
});

test('可见烈焰人进入射程时先交战，再扫远处刷怪笼和捡地面物资', async () => {
  await patrolFixture(null, async ctx => {
    let rods = 0;
    ctx.countItem = () => rods;
    ctx.bot.entities = {
      blaze: {name: 'blaze', position: new Vec3(24, 60, 0)},
      item: {name: 'item', position: new Vec3(2, 60, 0), getDroppedItem: () => ({name: 'blaze_rod'})},
    };
    ctx.bot.findBlocks = () => assert.fail('可见敌人尚未处理就开始扫区块');
    ctx.runSkill = async (name, options) => {
      assert.equal(name, 'fight_blaze');
      rods = options.count;
      return {status: 'succeeded'};
    };
    const result = await skills.collect_blaze_rods.handler({count: 2, radius: 48}, ctx);
    assert.equal(result.data.inventory.blaze_rod, 2);
  });
});

test('暂缓近战时仍可派发可见烈焰人的弓箭交战，隔墙的更近者不抢先', async () => {
  await patrolFixture(null, async ctx => {
    const far = {id: 4, name: 'blaze', position: new Vec3(9, 60, 0.5), isValid: true};
    const hidden = {id: 1, name: 'blaze', position: new Vec3(-4, 60, 0.5), isValid: true};
    ctx.bot.entities = {1: hidden, 4: far};
    ctx.bot.world = {raycast: (_origin, direction) => direction.x < 0 ? {name: 'nether_bricks'} : null};
    ctx.findRangedWeapon = () => ({bow: {name: 'bow'}, arrows: {name: 'arrow', count: 6}});
    deferBlazeMelee(ctx.bot, far);
    deferBlazeMelee(ctx.bot, hidden);
    ctx.retreatFrom = () => assert.fail('有射击窗口时被近战暂缓拦在外层');
    let rods = 0;
    ctx.countItem = () => rods;
    ctx.runSkill = async name => {
      assert.equal(name, 'fight_blaze');
      rods++;
      return {status: 'succeeded'};
    };
    const result = await skills.collect_blaze_rods.handler({count: 1}, ctx);
    assert.deepEqual(result.data.blaze_evidence[0].position, {x: 9, y: 60, z: 0});
  });
});

test('掉落烈焰棒只能沿仍有掩护的已加载干地实际走过去拾取', async () => {
  await patrolFixture(null, async ctx => {
    const blaze = {name: 'blaze', position: new Vec3(13, 60, 0), isValid: true};
    const drop = {name: 'item', position: new Vec3(5.5, 60, 0.5), getDroppedItem: () => ({name: 'blaze_rod'})};
    ctx.bot.entities = {blaze, drop};
    ctx.bot.world = {raycast: () => ({name: 'nether_bricks'})};
    ctx.collectDrops = () => assert.fail('泛用拾取不应绕过掩护和干地检查');
    ctx.countItem = () => Number(ctx.bot.entity.position.distanceTo(drop.position) < 0.8);
    const result = await skills.collect_blaze_rods.handler({count: 1}, ctx);
    assert.equal(result.data.inventory.blaze_rod, 1);
    assert.ok(ctx.bot.entity.position.x >= 4.75);
  });
});

test('拾棒最短路进入未处理的火线时不步入火线', async () => {
  await patrolFixture(null, async ctx => {
    const blaze = {name: 'blaze', position: new Vec3(13, 60, 0), isValid: true};
    const drop = {name: 'item', position: new Vec3(5.5, 60, 0.5), getDroppedItem: () => ({name: 'blaze_rod'})};
    ctx.bot.entities = {blaze, drop};
    ctx.bot.world = {raycast: origin => origin.x < 3 ? {name: 'nether_bricks'} : null};
    const read = ctx.bot.blockAt;
    ctx.bot.blockAt = point => {
      const block = read(point);
      return block.name === 'nether_bricks' ? {...block, name: 'basalt'} : block;
    };
    ctx.bot.findBlocks = () => [];
    ctx.collectDrops = () => assert.fail('不可通过通用掉落拾取绕开火线判定');
    await assert.rejects(skills.collect_blaze_rods.handler({count: 1}, ctx), error =>
      error.data.inventory.blaze_rod === 0);
    assert.ok(ctx.bot.entity.position.x < 3);
  });
});

test('扫到要塞砖而没有烈焰人时巡查连通桥面，并报告实际落脚点', async () => {
  await patrolFixture(null, async (ctx, waits) => {
    await assert.rejects(skills.collect_blaze_rods.handler({count: 1}, ctx), error => {
      assert.equal(error.data.reason, 'fortress_approach_required');
      assert.equal(error.data.inventory.blaze_rod, 0);
      assert.ok(error.data.patrol.visited.length > 0);
      assert.equal(error.data.patrol.position.x, ctx.bot.entity.position.x);
      assert.equal(new Set(error.data.patrol.visited.map(p => JSON.stringify(p))).size, error.data.patrol.visited.length);
      return true;
    });
    assert.equal(waits.length, 0);
  });
});

test('刷怪笼在远处时先沿干地走进触发球，之后才开始等待', async () => {
  const spawner = new Vec3(21, 60, 0);
  await patrolFixture(spawner, async (ctx, waits) => {
    await assert.rejects(skills.collect_blaze_rods.handler({count: 1, timeout_s: 10}, ctx), /还差 1 根/);
    assert.ok(waits.length > 0);
    assert.ok(waits.every(p => p.distanceTo(spawner.offset(0.5, 0.5, 0.5)) < 16));
    assert.ok(waits.every(p => Math.hypot(p.x - spawner.x, p.z - spawner.z) < 7 && Math.abs(p.y - spawner.y) <= 2));
  });
});

test('选择伏击时必须核准刷怪笼与装备，等待一轮而没有棒不能算进展', async () => {
  const spawner = new Vec3(5, 60, 0);
  await patrolFixture(spawner, async (ctx, waits) => {
    ctx.bot.food = 20;
    ctx.countItem = item => Number(['shield','iron_sword'].includes(item));
    const args = {camp_spawner: spawner, count: 1, timeout_s: 10};
    await assert.rejects(skills.collect_blaze_rods.handler({...args, camp_spawner: new Vec3(9,60,0)}, ctx),
      err => err.data.reason === 'fortress_camp_unavailable');
    await assert.rejects(skills.collect_blaze_rods.handler(args, ctx),
      err => err.data.reason === 'fortress_camp_no_rod' && err.data.inventory.blaze_rod === 0 && err.data.patrol.attempted === 0);
    assert.ok(waits.length >= 10 && waits.every(p => p.equals(new Vec3(.5,60,.5))));
  });
});

test('巡尽入口砖面后，侦察要实走到新走廊才能交回成功', async () => {
  await patrolFixture(null, async ctx => {
    const {bot} = ctx;
    const dug = new Set();
    bot.pathfinder = {movements: {exclusionAreasStep: []}};
    bot.blockAt = p => {
      const position = p.floored();
      let name = 'netherrack';
      if (position.y === 59 && position.z === 0 && (position.x === 0 || position.x >= 4)) name = 'nether_bricks';
      if (position.y >= 60 && position.z === 0 && (position.x === 0 || position.x >= 4)) name = 'air';
      if (dug.has(position.toString())) name = 'air';
      return {name, position, boundingBox: name === 'air' ? 'empty' : 'block'};
    };
    bot.canDigBlock = () => true;
    bot.digTime = () => 100;
    bot.dig = async block => {
      assert.equal(block.name, 'netherrack');
      dug.add(block.position.toString());
    };
    ctx.equipToolFor = async () => {};
    ctx.walkOnce = async () => 'unreachable';
    await assert.rejects(skills.collect_blaze_rods.handler({count: 1}, ctx), error =>
      error.data.reason === 'fortress_approach_required' && error.data.patrol.visited.length === 0);
    assert.equal(bot.entity.position.x, 0.5);

    const result = await skills.raid_fortress.handler({
      scout_only: true, surveyed: [{x: 0, z: 0}], allow_branch_change: true,
    }, ctx);
    assert.equal(result.status, 'succeeded');
    assert.ok(bot.entity.position.x >= 4);
    assert.ok(dug.size > 0);
    assert.equal(bot.blockAt(new Vec3(0, 59, 0)).name, 'nether_bricks');
  });
});
