import assert from 'node:assert/strict';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import physicsModule from 'prismarine-physics';
import WorldSync from 'prismarine-world/src/worldsync.js';
import {Vec3} from 'vec3';
import {chooseRetreatDestination} from '../combat_encounter.js';
import {dryMiningFooting} from '../dry_footing.js';
import {exposedBlaze, retreatFromZombifiedPiglin} from '../skills/combat.js';

// 取自 _controlled_01 关服副本，保留首次受击附近的地面和挡火墙。
const fortress = {
  55: ['BBBB........', 'BBBBBBBBBBBB', 'BBBBBBBBBBBB', 'BBBBBBBBBBBB', 'BBBBBBBBBBBB',
    'BBBBBB.BBBBB', 'BBBBB#......', 'BBBBB#......', 'BBBBB#......', 'BBBBB##.....'],
  56: ['B...........', 'B....BBBBBBB', '....#.......', '............', '....#.......',
    'B...BB.BBBBB', 'B...B.......', 'B...B#......', 'B...B#......', 'B...B##.....'],
  57: ['#...........', '#...........', '....#.......', '............', '....#.......',
    '#...#.......', '#...##......', '#...##......', '#...##......', '#...###.....'],
  58: ['#...........', '#...........', '............', '............', '....#.......',
    '#...##......', '#...##......', '#...##......', '#...###.....', '#...###.....'],
};

function encounter({closeHall = false, afterTick = () => {}, start} = {}) {
  const registry = minecraftData('1.21.1'), Block = blockFactory('1.21.1');
  const world = {raycast: WorldSync.prototype.raycast, getBlock(point) {
    const p = point.floored();
    const map = (closeHall && p.x === 270 && p.z === 251 && [56, 57].includes(p.y))
      ? 'B' : fortress[p.y]?.[p.z - 248]?.[p.x - 265] ?? 'B';
    const name = map === '.' ? 'air' : map === '#' ? 'netherrack' : 'nether_bricks';
    const block = Block.fromStateId(registry.blocksByName[name].defaultState, 0);
    block.position = p;
    return block;
  }};
  const origin = start ?? new Vec3(269.5031398132366, 56, 251.45397655178536);
  // 只知道两只猪灵当时都距玩家约 0.6 格。这里给它们同侧近似坐标。
  const attacker = {id: 120, name: 'zombified_piglin', position: origin.offset(-0.6, 0, 0), isValid: true};
  const bystander = {id: 200, name: 'zombified_piglin', position: origin.offset(-0.58, 0, 0.15), isValid: true};
  const blaze = {id: 193, name: 'blaze', position: new Vec3(266.5, 56, 255.5), isValid: true};
  const controls = {forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false};
  const bot = {
    registry, world, blockAt: point => world.getBlock(point), entities: {120: attacker, 193: blaze, 200: bystander},
    version: '1.21.1', game: {dimension: 'the_nether'}, health: 12, inventory: {slots: []},
    entity: {position: origin.clone(), velocity: new Vec3(0, 0, 0), yaw: 0, pitch: 0,
      onGround: true, height: 1.8, eyeHeight: 1.62, effects: {}, attributes: {}},
    jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0,
    setControlState: (name, value) => { controls[name] = value; },
    async look(yaw, pitch) { this.entity.yaw = yaw; this.entity.pitch = pitch; },
  };
  const path = [];
  const physics = physicsModule.Physics(registry, world);
  const actionToken = {cancelled: false};
  const ctx = {bot, actionToken, get interrupted() { return actionToken.cancelled; }, async sleep() {
    physics.simulatePlayer(new physicsModule.PlayerState(bot, controls), world).apply(bot);
    path.push(bot.entity.position.clone());
    afterTick(bot, attacker);
  }};
  return {ctx, attacker, blaze, origin, path, controls};
}

test('首个实际受击点避开旧径向无落脚处，沿近处有掩护的干地走远', async () => {
  const {ctx, attacker, blaze, origin, path, controls} = encounter();
  assert.equal(exposedBlaze(ctx.bot, origin), null);
  assert.equal(exposedBlaze(ctx.bot, new Vec3(268.3645809998754, 56, 252.4726946194944)), blaze);
  const radial = chooseRetreatDestination(origin, [attacker, blaze].map(entity =>
    ({entity, name: entity.name, distance: origin.distanceTo(entity.position)})), {stepDistance: 12});
  assert.equal([-2, -1, 0, 1, 2].some(y => dryMiningFooting(ctx.bot, new Vec3(radial.x, 56 + y, radial.z))), false);

  assert.equal(await retreatFromZombifiedPiglin(ctx, attacker), true);
  assert.deepEqual(ctx.bot.entity.position.floored(), new Vec3(272, 56, 251));
  assert.ok(ctx.bot.entity.position.distanceTo(attacker.position) >= 3);
  assert.ok(path.every(feet => feet.x >= origin.x - 0.01 && !exposedBlaze(ctx.bot, feet)));
  assert.ok(Object.values(controls).every(value => !value));
});

test('原掩护干地不通时拒绝从旁边进入烈焰人火线', async () => {
  const {ctx, attacker, origin, path} = encounter({closeHall: true});
  assert.equal(await retreatFromZombifiedPiglin(ctx, attacker), false);
  assert.equal(path.length, 0);
  assert.deepEqual(ctx.bot.entity.position, origin);
});

test('猪灵跟上时有净位移但未离开有效剑距，仍返回受阻', async () => {
  const {ctx, attacker, origin} = encounter({afterTick(bot, source) {
    source.position = bot.entity.position.offset(-0.6, 0, 0);
  }});
  assert.equal(await retreatFromZombifiedPiglin(ctx, attacker), false);
  assert.ok(ctx.bot.entity.position.distanceTo(origin) > 2);
  assert.ok(ctx.bot.entity.position.distanceTo(attacker.position) < 3);
});

test('同一撤退令牌在单格走到一半前遇到新火线，当格就停止', async () => {
  let exposure, ticksAfterExposure = 0;
  const {ctx, attacker} = encounter({afterTick(bot) {
    if (exposure) {
      ticksAfterExposure++;
    } else if (bot.entity.position.x > 269.55) {
      exposure = bot.entity.position.clone();
      bot.entities[194] = {id: 194, name: 'blaze', position: new Vec3(273.5, 56, 251.5), isValid: true};
    }
  }});
  const token = ctx.actionToken;
  assert.equal(await retreatFromZombifiedPiglin(ctx, attacker), false);
  assert.ok(exposure.x < 270);
  assert.equal(exposedBlaze(ctx.bot, exposure), ctx.bot.entities[194]);
  assert.equal(ctx.actionToken, token);
  assert.equal(token.cancelled, false);
  assert.equal(ticksAfterExposure, 0);
  assert.deepEqual(ctx.bot.entity.position, exposure);
});

test('行走时只有当前脚位出现新火线，当格停止', async () => {
  let exposure;
  const {ctx, attacker} = encounter({afterTick(bot) {
    if (!exposure && bot.entity.position.x > 269.55) {
      exposure = bot.entity.position.clone();
      bot.entities[194] = {id: 194, name: 'blaze', position: new Vec3(266.5, 56, 253.8), isValid: true};
    }
  }});
  assert.equal(await retreatFromZombifiedPiglin(ctx, attacker), false);
  assert.equal(exposedBlaze(ctx.bot, exposure), ctx.bot.entities[194]);
  assert.equal(exposedBlaze(ctx.bot, new Vec3(270, 56, 251.5)), null);
  assert.equal(exposedBlaze(ctx.bot, new Vec3(270.5, 56, 251.5)), null);
  assert.deepEqual(ctx.bot.entity.position, exposure);
});

test('同一格内伤源实体被换掉，当格停止', async () => {
  let replacedAt;
  const {ctx, attacker} = encounter({afterTick(bot, source) {
    if (bot.entity.position.x > 269.55 && bot.entities[120] === source) {
      replacedAt = bot.entity.position.clone();
      bot.entities[120] = {...source};
    }
  }});
  assert.equal(await retreatFromZombifiedPiglin(ctx, attacker), false);
  assert.ok(replacedAt.x < 270);
  assert.deepEqual(ctx.bot.entity.position, replacedAt);
});

test('起步时已在火线内，脚步中点和落点有墙遮挡就可离开', async () => {
  const {ctx, attacker, blaze, origin, path} = encounter({start: new Vec3(269.02, 56, 251.45)});
  assert.equal(exposedBlaze(ctx.bot, origin), blaze);
  assert.equal(exposedBlaze(ctx.bot, new Vec3(270, 56, 251.5)), null);
  assert.equal(exposedBlaze(ctx.bot, new Vec3(270.5, 56, 251.5)), null);

  assert.equal(await retreatFromZombifiedPiglin(ctx, attacker), true);
  assert.ok(path.some(point => point.x > 270));
  assert.equal(exposedBlaze(ctx.bot), null);
});
