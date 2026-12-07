import assert from 'node:assert/strict';
import test from 'node:test';
import minecraftData from 'minecraft-data';
import blockFactory from 'prismarine-block';
import physicsModule from 'prismarine-physics';
import {Vec3} from 'vec3';

import {dryMiningFooting, reachableDryGround, walkDryCell} from '../dry_footing.js';
import {inspectNavigationEdge} from '../navigation_risk.js';

const registry = minecraftData('1.21.1');
const Block = blockFactory('1.21.1');

function pit(ceiling) {
  const start = new Vec3(0.5, 62, 0.4334457029696);
  const target = new Vec3(1, 63, 0);
  // 将存档石井平移到原点附近，只保留第一道实际台阶及其净空。
  const world = {getBlock(point) {
    const p = point.floored();
    const open = p.z === 0 && (p.x === 0 && p.y >= 62 && p.y < ceiling ||
      p.x === 1 && p.y >= 63 && p.y <= 65);
    const block = Block.fromStateId(registry.blocksByName[open ? 'air' : 'stone'].defaultState, 0);
    block.position = p;
    return block;
  }};
  const controls = {forward:false, back:false, left:false, right:false, jump:false, sprint:false, sneak:false};
  const bot = {world, registry, version:'1.21.1', game:{dimension:'overworld'},
    entity:{position:start.clone(), velocity:new Vec3(0,0,0), yaw:-Math.PI/2, pitch:0,
      onGround:true, eyeHeight:1.62, effects:{}, attributes:{}},
    entities:{}, health:20, food:20, inventory:{items:() => [], slots:[]}, controlState:controls,
    jumpTicks:0, jumpQueued:false, fireworkRocketDuration:0, blockAt:p => world.getBlock(p),
    setControlState(name, value) {controls[name] = value;},
    async look(yaw, pitch) {Object.assign(bot.entity, {yaw, pitch});},
  };
  const physics = physicsModule.Physics(registry, world);
  const ctx = {bot, sleep:async () => physics.simulatePlayer(new physicsModule.PlayerState(bot, controls), world).apply(bot)};
  return {ctx, start, target};
}

for (const [ceiling, canExit] of [[65,true], [64,false]]) {
  test(`directional dry scan agrees with physical step in a pit with ceiling y=${ceiling}`, async () => {
    const {ctx, start, target} = pit(ceiling);
    assert.equal(dryMiningFooting(ctx.bot, start), true);
    assert.equal(dryMiningFooting(ctx.bot, target), true);
    const geom = (from, to) => inspectNavigationEdge(ctx.bot, from.offset(0.5,0,0.5), to.offset(0.5,0,0.5),
      {policy:'exploration', maxDrop:1, checkThreats:false});
    const path = await reachableDryGround(ctx, 40, 4, false, false, -Infinity, false, null, true,
      {allowStep:(from, to) => geom(from, to).allowed});
    assert.equal(path.points.some(point => point.equals(target)), canExit);
    assert.equal(geom(path.here, target).allowed, canExit);
    const actual = await walkDryCell(ctx, target, 'overworld');
    assert.equal(actual, canExit ? 'reached' : 'unreachable');
    if (canExit) {
      assert.equal(ctx.bot.entity.onGround, true);
      assert.equal(ctx.bot.entity.position.y, 63);
      assert.ok(ctx.bot.entity.position.x > 1 && ctx.bot.entity.position.x < 2);
    }
  });
}
