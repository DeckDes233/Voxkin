import {
  dryFootCell, dryMiningFooting, followDryGround, followDryGroundCells, miningRouteExclusion, reachableDryGround,
  supportedDrySurfaceDrop, walkDryCell,
} from '../dry_footing.js';
import { COMBAT_SEARCH_HOSTILE_RADIUS } from '../combat_encounter.js';
import { surfaceSkyLight, waterLike } from '../water_escape.js';
import { besideOpenWater, crossSurfaceWater, findSurfaceCrossing } from '../surface_crossing.js';
import { checkFoodBridge, foodBridgeGround, surveyFoodBridge, walkFoodBridge } from '../food_bridge.js';
import { gatherRouteOres, leaveCoveredMiningSite } from './gather.js';
import { setImmediate as yieldToGame } from 'node:timers/promises';
import { exploreSegment, runGatheringSegment } from '../directional_exploration.js';
export { dryMiningFooting, miningRouteExclusion } from '../dry_footing.js';
const horizontal = (a, b) => Math.hypot(a.x - b.x, a.z - b.z);
const point = (p) => ({ x: p.x, y: p.y, z: p.z });

async function findDrySurfaceDropRoute(ctx, upper, radius, isNewSite, check) {
  let tested = 0;
  const seen = new Set();
  for (const from of [upper.here, ...upper.points.slice(0, 63)]) {
    check();
    for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const landing = from.offset(dx, -2, dz), key = landing.toString();
      if (seen.has(key) || !supportedDrySurfaceDrop(ctx.bot, from, landing)) continue;
      if (tested >= 6) return null;
      tested++;
      seen.add(key);
      const lower = await reachableDryGround(ctx, 900, radius, false, true, -Infinity, false, landing);
      check();
      const target = lower.points.find(p => Math.abs(p.x - upper.here.x) + Math.abs(p.z - upper.here.z) <= radius
        && isNewSite(p));
      if (target) return {from, landing, target, parents: lower.parents};
    }
  }
  return null;
}

// 只从已加载地形选落脚点，必须实际到达才算换矿区。
export function miningSiteCandidates(bot, origin, minimum, avoid) {
  const candidates = [], seen = new Set();
  for (const radius of [...new Set([minimum + 2, Math.min(48, minimum + 10), 48])]) {
    for (let direction = 0; direction < 16; direction += 1) {
      const angle = direction * Math.PI / 8;
      const x = Math.floor(origin.x + Math.cos(angle) * radius) + 0.5;
      const z = Math.floor(origin.z + Math.sin(angle) * radius) + 0.5;
      const key = `${x},${z}`;
      if (seen.has(key) || avoid.some(p => horizontal(p, { x, z }) < 8)) continue;
      seen.add(key);
      // 优先同层和上坡，避免换位时进一步陷入深处。
      for (const dy of [0, ...Array.from({ length: 24 }, (_, i) => i + 1), ...Array.from({ length: 8 }, (_, i) => -i - 1)]) {
        const target = origin.offset(x - origin.x, Math.floor(origin.y) + dy - origin.y, z - origin.z);
        if (dryMiningFooting(bot, target)) { candidates.push(target); break; }
      }
    }
  }
  return candidates;
}

async function exploreMiningSite(args, ctx) {
  const bot = ctx.bot;
  if (!bot?.entity || !bot.pathfinder || typeof ctx.walkOnce !== 'function') throw new Error('换矿区需要已连接的角色与寻路器');
  const minimum = Number(args.min_distance ?? 16);
  if (!Number.isFinite(minimum) || minimum < 8 || minimum > 48) throw new Error('min_distance 必须在 8–48 之间');
  const avoid = Array.isArray(args.avoid_positions) ? args.avoid_positions : [];
  if (avoid.some(p => !p || !['x', 'y', 'z'].every(axis => Number.isFinite(p[axis])))) throw new Error('avoid_positions 必须是有效坐标列表');
  const avoidLandings = args.avoid_mining_landings ?? [];
  if (!Array.isArray(avoidLandings) || avoidLandings.length > 12 ||
      avoidLandings.some(p => !p || !['x', 'y', 'z'].every(axis => Number.isSafeInteger(p[axis])))) {
    throw new Error('avoid_mining_landings 必须是最多 12 个有效脚位方块坐标');
  }
  const toward = args.toward;
  if (toward != null && !['x', 'y', 'z'].every(axis => Number.isFinite(toward[axis]))) throw new Error('toward 必须是有效坐标');
  const preferRiverbank = args.prefer_riverbank === true;
  const woolRecovery = args.wool_search_recovery === true;
  const dimension = String(bot.game?.dimension).replace(/^minecraft:/, '');
  const oldLandings = args.connected_route === true && dimension === 'overworld' ? avoidLandings : [];
  const awayFromLanding = (point, radius) => {
    if (!oldLandings.length) return true;
    const feet = dryFootCell(bot, point);
    // 已确认的矿道停步约束原层附近。换到有独立干燥脚位的另一层仍须走通并实测验收。
    return oldLandings.every(landing => Math.abs(landing.y - feet.y) > 1 || horizontal(landing, point) >= radius);
  };
  const awayFromSites = (point, radius) =>
    avoid.every(previous => horizontal(previous, point) >= radius) && awayFromLanding(point, radius);
  const verifiedDryFooting = actual => dryMiningFooting(bot, actual) && (!oldLandings.length || bot.entity.onGround === true);
  const furnaceRecovery = args.furnace_threat_recovery === true && dimension === 'overworld';
  const connectedRoute = woolRecovery || preferRiverbank || args.connected_route === true;
  const surfaceRoute = woolRecovery || preferRiverbank || args.surface_route === true;
  const coveredEscape = woolRecovery || furnaceRecovery || args.covered_escape === true;
  const foodBridge = args.food_bridge === true;
  if (foodBridge && (dimension !== 'overworld' || !connectedRoute || !surfaceRoute || coveredEscape
      || preferRiverbank || toward || args.search_surface_bank !== false || !ctx.INDEPENDENT
      || ctx.autonomousGoal !== true || ctx.goalId !== 'stage:s5')) {
    throw new Error('仅在自主地表寻食换区时允许铺设干路');
  }
  const threatRadius = woolRecovery || furnaceRecovery ? COMBAT_SEARCH_HOSTILE_RADIUS : 10;
  const allowSupportedDrop = args.allow_supported_drop === true && connectedRoute && surfaceRoute && !preferRiverbank
    && dimension === 'overworld';
  const origin = bot.entity.position.clone(), attempted = [];
  const oreWork = {mined: 0};
  const oreReceipt = () => oreWork.orePickup ? {ore_pickup: oreWork.orePickup} : {};
  let extent, dryDrop;
  const scans = [];
  const relocation = () => ({origin: point(origin), min_distance: minimum, attempted_positions: attempted,
    ...(scans.length ? {bridge_scans: scans} : {}),
    ...(Number.isFinite(extent) ? {dry_ground_extent: extent} : {}), ...(dryDrop ? {dry_drop: dryDrop} : {})});
  const arrival = actual => ({...relocation(), destination: point(actual),
    ...(preferRiverbank ? {riverbank: besideOpenWater(bot, actual.floored())} : {})});
  const fail = (detail, data = {}) => { const error = new Error(detail); error.data = { relocation: relocation(), ...data }; throw error; };
  const check = () => {
    if (ctx.interrupted || !bot.entity) fail('换矿区已取消或断开连接');
    if (bot.health <= 10) fail('血量不足，先处理生存恢复', {reason: 'low_health', health: bot.health, minimum_health: 10});
    const hostiles = ctx.nearbyHostiles?.(threatRadius);
    if ((woolRecovery || furnaceRecovery) && !Array.isArray(hostiles)) fail('无法确认搜索警戒区', {reason: 'combat_safety_unobserved'});
    if (hostiles?.length) fail('附近有敌对生物，先处理生存恢复', {reason: 'nearby_hostiles', hostiles});
  };
  const checkOres = !surfaceRoute && !coveredEscape ? async () => {
    check();
    const at = bot.entity.position;
    if (awayFromSites(at, 8)) await gatherRouteOres(ctx, oreWork);
  } : null;
  // 近处敌人曾连续耗尽换区次数。先沿已验证的安全退路脱离，再检查能否开始探路。
  if (foodBridge) {
    checkFoodBridge(ctx);
    if (bot.entity.onGround !== true || !dryMiningFooting(bot, bot.entity.position)) fail('未在干地站稳，放弃铺路');
  }
  const threat = ctx.findHostile?.(threatRadius);
  if (foodBridge && threat) fail('附近有威胁，停止铺路');
  if (threat && bot.health > 10 && !ctx.interrupted &&
      !waterLike(bot.blockAt(bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0)))) {
    if (coveredEscape) {
      try {
        await leaveCoveredMiningSite(ctx, threat, origin, minimum, attempted, connectedRoute, threatRadius, furnaceRecovery);
      } catch (error) { fail(error.message, error.data); }
      check();
      const actual = bot.entity.position;
      if (horizontal(actual, origin) >= minimum && verifiedDryFooting(actual) && awayFromSites(actual, 8)) {
        return {status: 'succeeded', detail: '已沿干燥通道撤离敌怪', data: {relocation: arrival(actual)}};
      }
    } else {
      await ctx.retreatFrom(threat);
    }
  }
  check();
  if (waterLike(bot.blockAt(bot.entity.position.offset(0, bot.entity.eyeHeight ?? 1.62, 0)))) {
    if (foodBridge) fail('角色入水，停止铺路');
    if (typeof ctx.swimToShore !== 'function' || !await ctx.swimToShore('换矿区前恢复呼吸', 25000, 8)) fail('换矿区前尚未恢复呼吸');
  }
  check();
  const movements = bot.pathfinder.movements;
  const previous = movements && {
    canDig: movements.canDig, allow1by1towers: movements.allow1by1towers,
    allowParkour: movements.allowParkour, maxDropDown: movements.maxDropDown, liquidCost: movements.liquidCost,
    exclusionAreasStep: movements.exclusionAreasStep,
    infiniteLiquidDropdownDistance: movements.infiniteLiquidDropdownDistance,
  };
  try {
    if (movements) Object.assign(movements, { canDig: false, allow1by1towers: false, allowParkour: false, maxDropDown: 2, liquidCost: 100 });
    if (movements) {
      if (Array.isArray(movements.scafoldingBlocks)) {
        previous.scafoldingBlocks = movements.scafoldingBlocks;
        movements.scafoldingBlocks = [];
      }
      movements.exclusionAreasStep = [...(movements.exclusionAreasStep || []), block => miningRouteExclusion(bot, block)];
      movements.infiniteLiquidDropdownDistance = false;
    }
    if (checkOres) await checkOres();
    let candidates, parents;
    if (connectedRoute) {
      const radius = Math.min(72, minimum + 32);
      if (foodBridge && movements) {
        previous.allowSprinting = movements.allowSprinting;
        movements.allowSprinting = false;
      }
      const ground = foodBridge ? await foodBridgeGround(ctx, () => checkFoodBridge(ctx)) :
        await reachableDryGround(ctx, 4000, radius, String(bot.game?.dimension).endsWith('the_nether'), surfaceRoute);
      parents = ground.parents;
      extent = ground.points.reduce((d, p) => Math.max(d, horizontal(origin, p.offset(0.5, 0, 0.5))), 0);
      const isNewSite = p => {
        const center = p.offset(0.5, 0, 0.5);
        return horizontal(origin, center) >= minimum + 1 && awayFromSites(center, 9);
      };
      candidates = ground.points.filter(isNewSite);
      if (foodBridge) {
        const {ground: surveyed, route} = await surveyFoodBridge(ctx, ground, isNewSite, check, scans);
        if (!route) fail('眼前没有材料足够、能连到新岸的浅水干路');
        attempted.push(point(route.end));
        const crossing = {departure: point(route.start), bank: point(route.end), blocks: route.tiles.length};
        ctx.reportProgress?.('relocating', '沿干地到浅水岸，逐格确认支撑后过桥寻食', 0,
          {relocation: relocation(), food_bridge: crossing});
        if (await walkFoodBridge(ctx, surveyed, route, check)) {
          const actual = bot.entity.position;
          if (horizontal(origin,actual) >= minimum && awayFromSites(actual,8) && verifiedDryFooting(actual)) {
            return {status:'succeeded', detail:'已铺好浅水干路并在对岸站稳，继续寻找口粮',
              data:{relocation:arrival(actual), food_bridge:crossing}};
          }
        }
        fail('未确认已沿干路到达对岸，保留补给目标', {food_bridge:crossing});
      }
      if (!candidates.length && allowSupportedDrop && bot.entity.onGround === true && dryMiningFooting(bot, bot.entity.position)
          && surfaceSkyLight(bot, bot.entity.position) >= 12) {
        const route = await findDrySurfaceDropRoute(ctx, ground, radius, isNewSite, check);
        if (route) {
          const mayProceed = () => { check(); return true; };
          attempted.push(point(route.target));
          ctx.reportProgress?.('relocating', '已确认两格落差下有干地，并能继续走到新矿区', 0, {relocation: relocation()});
          if (await followDryGroundCells(ctx, ground.parents, route.from, check, null, mayProceed) !== 'reached'
              || await walkDryCell(ctx, route.from, 'overworld', false, null, mayProceed, {arrivalRadius: 0.18}) !== 'reached') {
            fail('还未到达已观察的上缘干地，保留当前矿区');
          }
          check();
          const departure = point(bot.entity.position);
          const landed = await walkDryCell(ctx, route.landing, 'overworld', false, null, mayProceed, {supportedDrop: true});
          check();
          if (landed !== 'reached') fail('尚未确认从台沿落到干地，按实际脚位重新观察');
          dryDrop = {departure, landing: point(bot.entity.position)};
          const walked = await followDryGroundCells(ctx, route.parents, route.target, check, null, mayProceed);
          const actual = bot.entity.position;
          if (walked === 'reached' && horizontal(origin, actual) >= minimum && verifiedDryFooting(actual)
              && awayFromSites(actual, 8)) {
            return {status: 'succeeded', detail: '已从有支撑的台沿落到干地，并实走到新矿区', data: {relocation: arrival(actual)}};
          }
          fail('下台后尚未到达新矿区，按实际干地落点重新观察');
        }
      }
      const banks = new Set();
      if (preferRiverbank) {
        for (const [index, candidate] of candidates.entries()) {
          if (index && index % 64 === 0) {
            await yieldToGame();
            check();
          }
          if (besideOpenWater(bot, candidate)) banks.add(candidate);
          if (banks.size === 8) break;
        }
      }
      if (surfaceRoute && !banks.size) {
        const grassy = candidates.filter(p => bot.blockAt(p.offset(0, -1, 0), false)?.name === 'grass_block');
        if (grassy.length) candidates = grassy;
        candidates = candidates.map(position => ({
          position, distance: avoid.reduce((nearest, site) => Math.min(nearest, horizontal(position, site)), Infinity),
        })).sort((left, right) => right.distance - left.distance || left.position.y - right.position.y)
          .map(candidate => candidate.position);
      }
      if (toward) candidates.sort((a, b) => horizontal(a, toward) - horizontal(b, toward));
      if (banks.size) {
        const shore = candidates.filter(p => banks.has(p));
        candidates = [...shore, ...candidates.filter(p => !banks.has(p))];
      }
      const needsCrossing = toward && (!candidates.length || horizontal(origin, toward) - horizontal(candidates[0], toward) < minimum);
      if (!preferRiverbank && args.search_surface_bank !== false && (needsCrossing || args.search_surface_bank === true)) {
        const route = await findSurfaceCrossing(ctx, ground, toward, minimum, avoid);
        if (route && awayFromLanding(route.bank, 9)) {
          attempted.push(point(route.bank));
          ctx.reportProgress?.('relocating', '已确认开阔水面和对岸落脚点，前往可搜索的干岸', 0,
            {relocation: relocation(), crossing: {departure: point(route.shore), bank: point(route.bank)}});
          const landed = await crossSurfaceWater(ctx, ground, route, check);
          const actual = bot.entity.position;
          if (landed && horizontal(origin, actual) >= minimum && awayFromSites(actual, 8)
              && (!oldLandings.length || verifiedDryFooting(actual))) {
            return {status: 'succeeded', detail: '已从水面渡到可搜索的干岸',
              data: {relocation: arrival(actual), crossing: {departure: point(route.shore), bank: point(route.bank)}, ...oreReceipt()}};
          }
          if (!ctx.interrupted && !dryMiningFooting(bot, actual)) await ctx.swimToShore?.('渡水中止，恢复呼吸并靠岸', 25000, 8);
          fail('未确认抵达对岸，从实际位置重新规划');
        }
      }
    } else {
      candidates = miningSiteCandidates(bot, origin, minimum, avoid);
    }
    if (args.prefer_higher_ground === true && !toward && !preferRiverbank) {
      candidates.sort((left, right) => right.y - left.y);
    }
    // 一次最多试十二条路线，上层保留失败点并负责恢复及总预算。
    for (const target of candidates.slice(0, 12)) {
      check();
      attempted.push(point(target));
      ctx.reportProgress?.('relocating', '离开失败矿点，寻找干燥的新落脚点', 0, { relocation: relocation() });
      let outcome;
      if (parents) {
        const start = bot.entity.position.floored();
        outcome = await followDryGround(ctx, parents, target, check, checkOres,
          {walkElevationChanges: ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension)});
        if (outcome !== 'cancelled' && outcome !== 'reached' && !bot.entity.position.floored().equals(start)) {
          const actual = bot.entity.position;
          if (horizontal(actual, origin) >= minimum && verifiedDryFooting(actual) && awayFromSites(actual, 8)) {
            check();
            return {status: 'succeeded', detail: '已实走到原矿区以外的干地', data: {relocation: arrival(actual), ...oreReceipt()}};
          }
          fail('沿干地移动后路线中断，从实际落脚点重新观察');
        }
      } else {
        outcome = await ctx.walkOnce(target.x, target.y, target.z, 0, 8000);
        if (outcome === 'reached' && checkOres) await checkOres();
      }
      check();
      if (outcome === 'cancelled') fail('换矿区已取消');
      const actual = bot.entity.position;
      if (outcome === 'reached' && horizontal(actual, origin) >= minimum && verifiedDryFooting(actual)
        && awayFromSites(actual, 8)) {
        const verified = arrival(actual);
        const destination = verified.riverbank ? '可见水边的干岸' : '新的干燥矿区';
        return { status: 'succeeded', detail: `已到${destination}，水平移动 ${horizontal(actual, origin).toFixed(1)} 格`,
          data: { relocation: verified, ...oreReceipt() } };
      }
    }
    if (!connectedRoute && !coveredEscape && !surfaceRoute && dimension === 'overworld' && movements &&
        dryMiningFooting(bot, bot.entity.position)) {
      // 环形取样没找到可达站位时，用与玩家探索相同的连通干地搜索寻找一段实际路线。
      const start = bot.entity.position;
      const failedSite = [...avoid].sort((a, b) => horizontal(a, start) - horizontal(b, start))[0];
      const heading = toward ?? (failedSite && horizontal(failedSite, start) > 0.1
        ? {x: 2 * start.x - failedSite.x, z: 2 * start.z - failedSite.z} : null);
      const direction = heading && horizontal(heading, start) > 0.1
        ? {x: heading.x - start.x, z: heading.z - start.z}
        : {x: -Math.sin(bot.entity.yaw ?? 0), z: -Math.cos(bot.entity.yaw ?? 0)};
      const move = await runGatheringSegment({direction, distance: minimum}, ctx, {
        authorize: check,
        accept: foot => horizontal(origin, foot) >= minimum + 0.5 && avoid.every(p => horizontal(p, foot) >= 9),
        onCandidate: target => attempted.push(point(target)),
        onWaypoint: checkOres,
        timeoutMs: 16000,
      });
      check();
      const actual = bot.entity.position;
      if ((move.status === 'succeeded' || move.reason === 'exploration_frontier_reached') &&
          horizontal(origin, actual) >= minimum && dryMiningFooting(bot, actual) && avoid.every(p => horizontal(p, actual) >= 8)) {
        return {status: 'succeeded', detail: '已沿连通干地走到新的矿区', data: {relocation: arrival(actual), ...oreReceipt()}};
      }
    }
    fail('当前候选没有完成安全换位，保留采矿目标和已尝试位置');
  } catch (error) {
    error.data = { ...error.data, relocation: relocation(), ...oreReceipt() };
    throw error;
  } finally {
    if (movements) Object.assign(movements, previous);
  }
}

export const skills = {
  explore_segment: {
    description: '沿长期意图走一段安全路线，回报实际位移、经过的脚位和受阻边。',
    parameters: [
      {name: 'direction', type: 'object', required: true, default: null, description: '方向 {x,z}，东为 +x，南为 +z。'},
      {name: 'distance', type: 'number', required: false, default: 24, description: '本段方向推进距离，1–48 格。'},
      {name: 'allow_detours', type: 'boolean', required: false, default: true, description: '允许为地形和威胁绕行。'},
      {name: 'risk_policy', type: 'string', required: false, default: 'survival', description: '生存风险策略。'},
      {name: 'continuation', type: 'object', required: false, default: null, description: '同一世界和方向版本的有界续作。'},
      {name: 'intent_revision', type: 'integer', required: false, default: 0, description: '方向意图的版本。'},
    ],
    handler: exploreSegment,
  },
  explore_mining_site: {
    description: '避开失败矿点，走到新的干燥落脚点。步行撤离敌怪受阻时可开挖有支撑的侧向通道。',
    parameters: [
      {name: 'covered_escape', type: 'boolean', required: false, default: false, description: '步行撤退失败后允许背离敌怪开挖干燥通道。'},
      {name: 'wool_search_recovery', type: 'boolean', required: false, default: false, description: '找羊遇敌时沿连通干地撤离，按找羊的十二格范围复查。'},
      {name: 'furnace_threat_recovery', type: 'boolean', required: false, default: false, description: '主世界开炉遇敌时先沿干路脱离开炉的十二格警戒区。'},
      {name: 'connected_route', type: 'boolean', required: false, default: false, description: '从脚下搜索连通干地，沿观察到的路点分段行走。'},
      {name: 'allow_supported_drop', type: 'boolean', required: false, default: false, description: '主世界连通地表换区时，没有普通干路才可向已验实的相邻干地下降两格。'},
      {name: 'surface_route', type: 'boolean', required: false, default: false, description: '沿连通的露天干地换区，优先寻找远离旧点的草地。'},
      {name: 'search_surface_bank', type: 'boolean', required: false, default: false, description: '多处材料搜索失败后，可沿完整可见的水面前往未搜索的干岸。'},
      {name: 'food_bridge', type: 'boolean', required: false, default: false, description: '自主补粮时只用现有实心方块在已观察的浅水上铺设短干路，不下水。'},
      { name: 'avoid_mining_landings', type: 'array', required: false, default: [], description: '主世界连通换矿区时避开最多 12 个已确认矿道停步脚位及相邻高度；其他高度仍须实走到干燥落点。',
        items: {type: 'object', properties: {x: {type: 'integer'}, y: {type: 'integer'}, z: {type: 'integer'}}, required: ['x', 'y', 'z'], additionalProperties: false} },
      {name: 'prefer_riverbank', type: 'boolean', required: false, default: false, description: '只走连通露天干地，优先到附近静水河岸；没有观察到水边时继续探索干地。'},
      {name: 'prefer_higher_ground', type: 'boolean', required: false, default: false, description: '未指定资源方向时，优先选择地势较高的干燥落脚点。'},
      {name: 'toward', type: 'object', required: false, default: null, description: '已观测资源的 x/y/z 坐标，连通干地优先选靠近目标的落脚点。'},
      { name: 'min_distance', type: 'number', required: false, default: 16, description: '相对动作起点的最小水平位移，8–48 格。' },
      { name: 'avoid_positions', type: 'array', required: false, default: [], description: '已失败矿点和落点的 x/y/z 坐标列表，候选需远离其八格范围。',
        items: { type: 'object', properties: { x: { type: 'number' }, y: { type: 'number' }, z: { type: 'number' } }, required: ['x', 'y', 'z'], additionalProperties: false } },
    ],
    handler: exploreMiningSite,
  },
};
