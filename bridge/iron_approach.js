import {dryFootCell, dryMiningFooting, reachableDryGround} from './dry_footing.js';
import {scanLoadedBlockStates} from './loaded_block_scan.js';
import {setImmediate as yieldToGame} from 'node:timers/promises';
import {blockInReach} from './pathfinder_control.js';

export async function scanIron(ctx, entries, radius, count, accept) {
  const search = scanLoadedBlockStates(ctx.bot, entries, radius, count, -Infinity, Infinity, accept);
  let result = search.next();
  while (!result.done) {
    await yieldToGame();
    if (ctx.interrupted) throw new Error('查找铁矿时收到取消');
    result = search.next();
  }
  return result.value;
}

export function ironFaceInReach(bot, target, feet = bot.entity.position, maxReach = 4.5) {
  const eye = feet.offset(0,bot.entity.eyeHeight || 1.62,0);
  const ray = target.offset(.5,.5,.5).minus(eye), reach = ray.norm();
  return reach > 0 && reach <= maxReach && bot.world.raycast(eye,ray.scaled(1/reach),reach+.05)?.position.equals(target);
}

export function supportsMiningFooting(bot, target, feet = bot.entity.position) {
  const halfWidth = (bot.entity.width || 0.6) / 2;
  return dryFootCell(bot, feet).y === target.y + 1 &&
    Math.abs(feet.x - target.x - 0.5) < 0.5 + halfWidth && Math.abs(feet.z - target.z - 0.5) < 0.5 + halfWidth;
}

// 同一站位的矿块共用一份干地连通图，远处矿块本身不能作为寻路落点。
export function ironApproaches(ctx, range) {
  const bot = ctx.bot;
  let ground = null;
  const extra = [];
  const failedFaces = new Map();
  let scans = 0;

  function pathFrom(map, stand) {
    const path = [];
    for (let p = stand; map.parents.has(p.toString()); p = map.parents.get(p.toString())) path.push(p);
    return path.reverse();
  }

  function bestStand(map, target, keepSupport, failedStands) {
    const ore = target.offset(.5,.5,.5);
    let best = null, score = Infinity;
    for (const stand of [map.here,...map.points]) {
      if (keepSupport && supportsMiningFooting(bot, target, stand.offset(0.5, 0, 0.5))) continue;
      const eye = stand.offset(.5, bot.entity.eyeHeight || 1.62, .5);
      const ray = ore.minus(eye), reach = ray.norm();
      if (reach > 15 || stand.distanceTo(target) > 16) continue;
      const inSight = reach <= 4.5 && ironFaceInReach(bot,target,stand.offset(.5,0,.5));
      if (!inSight && (failedStands?.has(stand.toString()) || failedFaces.get(stand.toString())?.some(ore =>
        Math.max(Math.abs(ore.x-target.x),Math.abs(ore.y-target.y),Math.abs(ore.z-target.z)) <= 1))) continue;
      const cost = (inSight ? 0 : 20 + reach * 2) + stand.distanceTo(map.here) / 8;
      if (cost < score) { score = cost; best = stand; }
    }
    return best ? pathFrom(map, best) : null;
  }

  async function observedGround() {
    const actual = bot.entity.position;
    if (!dryMiningFooting(bot, actual)) return null;
    if (!ground || !actual.floored().equals(ground.here)) {
      scans++;
      ground = await reachableDryGround(ctx, 900, range);
      extra.length = 0;
    }
    return ground;
  }

  async function visiblePath(positions) {
    const map = await observedGround();
    if (!map) return null;
    const faces = positions.map(position => ({position, block: bot.blockAt(position, false)}))
      .filter(face => face.block?.shapes?.length);
    const stands = [map.here, ...map.points];
    for (const [index, stand] of stands.entries()) {
      if (index % 32 === 0) {
        await yieldToGame();
        if (ctx.interrupted) throw new Error('查找干地采矿站位时收到取消');
      }
      if (!dryMiningFooting(bot, stand)) continue;
      const feet = index ? stand.offset(0.5, 0, 0.5) : bot.entity.position;
      const face = faces.find(({block}) => !supportsMiningFooting(bot, block.position, feet) && blockInReach(bot, block, feet));
      if (face) return {position: face.position, path: pathFrom(map, stand)};
    }
    return null;
  }

  async function pathTo(target, {keepSupport = false, failedStands = null} = {}) {
    const map = await observedGround();
    if (!map) return null;
    let path = bestStand(map, target, keepSupport, failedStands);
    if (path || ground.points.length < 899) return path;
    // 空旷地形中近邻展开可能先用完预算。保留朝远矿脉搜索过的真实落点，
    // 相邻矿块换面也逐个验视线，不因一块矿不可采就宣判整脉不可用。
    let batch = extra.find(b => b.target.distanceTo(target) <= 4);
    if (!batch) {
      scans++;
      const guide = {destination: target, accept: p => p.distanceTo(target) <= 8};
      const map = await reachableDryGround(ctx,900,range,false,false,-Infinity,false,null,false,guide);
      batch = {target,map};
      extra.push(batch);
    }
    path = bestStand(batch.map, target, keepSupport, failedStands);
    return path;
  }
  return {
    pathTo, visiblePath,
    blockedFace(target) {
      const key = bot.entity.position.floored().toString();
      const ores = failedFaces.get(key) || [];
      ores.push(target);
      failedFaces.set(key, ores);
    },
    terrainChanged() { ground = null; failedFaces.clear(); },
    get scans() { return scans; },
  };
}
