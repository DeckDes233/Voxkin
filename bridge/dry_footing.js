import { surfaceSkyLight } from './water_escape.js';
import { magmaCubeBehindCover } from './combat_encounter.js';
import { stopPathfinderAndClearGoal } from './pathfinder_control.js';
import { trackManualNavigation } from './navigation_telemetry.js';
import { navigationHazard } from './navigation_risk.js';
import { aimView, managedNavigationBot, turnView } from './navigation_session.js';

export function netherRouteExclusion(bot, block) {
  if (!['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)) return 0;
  if (!block?.position) return 1000;
  for (const [dx, dz] of [[0, 0], [1, 0], [-1, 0], [0, 1], [0, -1]]) {
    for (const dy of [-1, 0]) {
      const cell = bot.blockAt(block.position.offset(dx, dy, dz), false);
      if (navigationHazard(cell)) return 1000;
    }
  }
  return 0;
}

export function dryNetherRoof(bot, feet) {
  const roof = feet.offset(0, 2, 0);
  const cover = bot.blockAt(roof, false);
  if (navigationHazard(cover)) return false;
  if (cover.boundingBox === 'block') return true;
  return [[1, 0, 0], [-1, 0, 0], [0, 0, 1], [0, 0, -1], [0, 1, 0]].every(([x, y, z]) => {
    const neighbor = bot.blockAt(roof.offset(x, y, z), false);
    return !navigationHazard(neighbor);
  });
}

export function miningRouteExclusion(bot, block) {
  if (!block?.position) return 100;
  // 液体代价只是偏好；换区路线必须直接排除水、含水方块和未知空间。
  // 斜向下坡时 pathfinder 检查的是落脚点上一格，水面上的空气也要排除。
  for (const dy of [-1, 0, 1]) {
    const cell = bot.blockAt(block.position.offset(0, dy, 0));
    if (navigationHazard(cell)) return 100;
  }
  return 0;
}

export async function withDryGroundMovement(bot, action, walkOnly = false, {allowScaffolding = false} = {}) {
  const movements = bot.pathfinder.movements;
  const original = {allowSprinting: movements.allowSprinting, allowParkour: movements.allowParkour,
    allow1by1towers: movements.allow1by1towers, canDig: movements.canDig,
    maxDropDown: movements.maxDropDown, infiniteLiquidDropdownDistance: movements.infiniteLiquidDropdownDistance,
    exclusionAreasStep: movements.exclusionAreasStep};
  Object.assign(movements, {allowParkour: false, allow1by1towers: false, canDig: false, maxDropDown: 1, infiniteLiquidDropdownDistance: false,
    exclusionAreasStep: [...(movements.exclusionAreasStep || []), block => miningRouteExclusion(bot, block)]});
  // 关闭单柱仍允许寻路器横向搭方块。干地移动只能沿现有支撑走。
  if (!allowScaffolding && Array.isArray(movements.scafoldingBlocks)) {
    original.scafoldingBlocks = movements.scafoldingBlocks;
    movements.scafoldingBlocks = [];
  }
  if (walkOnly) movements.allowSprinting = false;
  try { return await action(); }
  finally { Object.assign(movements, original); }
}

// 侦察时要给横移和被击退留出一步余地。相邻列下方三格都没有支撑就是悬崖边沿。
export function besideDrop(bot, position) {
  for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
    let supported = false;
    for (let dy = 0; dy >= -3; dy--) {
      const cell = bot.blockAt(position.offset(dx, dy, dz), false);
      if (cell?.boundingBox === 'block') { supported = true; break; }
    }
    if (!supported) return true;
  }
  return false;
}

// 护墙背后临崖时仍能走下内侧一级。落点、前方与两侧都要有同层实地承托。
export function supportedInwardDescent(bot, from, to) {
  const dx = to.x - from.x, dz = to.z - from.z;
  if (from.y - to.y !== 1 || Math.abs(dx) + Math.abs(dz) !== 1 || besideDrop(bot, to)
      || !dryMiningFooting(bot, to)) return false;
  return [[0, 0], [dx, dz], [dz, -dx], [-dz, dx]].every(([x, z]) => {
    const support = bot.blockAt(to.offset(x, -1, z), false);
    return support && !navigationHazard(support)
      && support.shapes?.some(([x0, y0, z0, x1, y1, z1]) =>
        x0 === 0 && z0 === 0 && x1 === 1 && z1 === 1 && y0 === 0 && y1 >= 0.875);
  });
}

export function dryFootCell(bot, position) {
  const feet = position.floored();
  const height = position.y - feet.y;
  if (height <= 0.01) return feet;
  // 泥巴、灵魂沙等方块的完整支撑面低于一格。真实脚位在支撑格内，通行格在它上方。
  const support = bot.blockAt(feet, false);
  if (navigationHazard(support)) return feet;
  const partialTop = support.shapes?.some(([x0, , z0, x1, top, z1]) =>
    x0 === 0 && z0 === 0 && x1 === 1 && z1 === 1 && top < 1 && Math.abs(height - top) < 0.01);
  const knownSoulSand = !support.shapes && support.name === 'soul_sand' && Math.abs(height - 0.875) < 0.01;
  return partialTop || knownSoulSand ? feet.offset(0, 1, 0) : feet;
}

export function dryMiningFooting(bot, position) {
  const feet = dryFootCell(bot, position);
  const ground = bot.blockAt(feet.offset(0, -1, 0));
  if (ground?.boundingBox !== 'block' || navigationHazard(ground)) return false;
  for (const dy of [0, 1]) {
    const block = bot.blockAt(feet.offset(0, dy, 0));
    if (block?.boundingBox !== 'empty' || navigationHazard(block)) return false;
  }
  return true;
}

export function supportedDrySurfaceDrop(bot, from, to) {
  if (String(bot.game?.dimension).replace(/^minecraft:/, '') !== 'overworld'
      || from.y - to.y !== 2 || Math.abs(from.x - to.x) + Math.abs(from.z - to.z) !== 1
      || !dryMiningFooting(bot, from) || !dryMiningFooting(bot, to) || besideDrop(bot, to)
      || !(surfaceSkyLight(bot, from) >= 12 && surfaceSkyLight(bot, to) >= 12)) return false;
  const floor = bot.blockAt(to.offset(0, -1, 0), false);
  if (!floor?.shapes?.some(shape => shape.length === 6 &&
      shape.every((value, index) => value === (index < 3 ? 0 : 1)))) return false;
  // 检查下降全过程中的身体净空。只看落脚点会漏掉上缘的液体或碰撞。
  return [0, 1, 2, 3].every(dy => {
    const block = bot.blockAt(to.offset(0, dy, 0), false);
    return block?.boundingBox === 'empty' && !navigationHazard(block);
  });
}

export function exposedMagmaCube(bot, p, cubes, retreatFrom = null) {
  const feet = p.offset(0.5, 0, 0.5);
  const previous = retreatFrom?.offset(0.5, 0, 0.5);
  return cubes.some(e => e?.name === 'magma_cube' && e.isValid !== false && e.position
    && feet.distanceTo(e.position) < 9.5 && !magmaCubeBehindCover(bot, e, feet)
    && (!previous || feet.distanceTo(e.position) <= previous.distanceTo(e.position) + 0.05));
}

export function walkNetherCell(ctx, p, retreating = false, shieldAim = null) {
  return walkDryCell(ctx, p, 'the_nether', retreating, shieldAim);
}

export async function walkDryCell(ctx, p, dimension, retreating = false, shieldAim = null, mayProceed = null,
  {arrivalRadius = 0.28, arrivalOffset, supportedDrop = false} = {}) {
  const bot = ctx.bot, start = dryFootCell(bot, bot.entity.position);
  const shift = value => Math.max(-0.2, Math.min(0.2, value ?? 0));
  const targetX = p.x + 0.5 + shift(arrivalOffset?.x);
  const targetZ = p.z + 0.5 + shift(arrivalOffset?.z);
  const nether = dimension === 'the_nether', health = bot.health;
  if (!nether && (dimension !== 'overworld' || !dryMiningFooting(bot, start))) return 'unreachable';
  if (supportedDrop) {
    const position = bot.entity.position;
    const lateral = start.x === p.x ? position.x - start.x - 0.5 : position.z - start.z - 0.5;
    if (bot.entity.onGround !== true || Math.abs(position.y - start.y) > 0.05 || Math.abs(lateral) > 0.18
        || !supportedDrySurfaceDrop(bot, start, p)) return 'unreachable';
  } else if (Math.abs(start.x - p.x) + Math.abs(start.z - p.z) > 1 || Math.abs(p.y - start.y) > 1) {
    return 'unreachable';
  }
  if (bot.pathfinder?.goal) stopPathfinderAndClearGoal(bot.pathfinder);
  const view = managedNavigationBot(bot.pathfinder) && {source: retreating ? 'retreat_step' : 'dry_ground_step',
    check: () => !ctx.interrupted};
  const ledge = nether && (besideDrop(bot, start) || besideDrop(bot, p));
  if (ledge && !dryMiningFooting(bot, start)) return 'unreachable';
  const wasSneaking = ledge && bot.getControlState?.('sneak') === true;
  const finishTrace = trackManualNavigation(bot, [p]);
  try {
    const steps = shieldAim ? 60 : ledge || bot.usingHeldItem ? 40 : 22;
    for (let tick = 0; tick < steps; tick++) {
      if (ctx.interrupted) return 'cancelled';
      const pos = bot.entity.position;
      if (String(bot.game?.dimension).replace(/^minecraft:/, '') !== dimension || bot.health <= 0 ||
          (!retreating && bot.health < health)) return 'unreachable';
      if (supportedDrop) {
        const actual = pos.floored();
        const onRoute = (actual.x === start.x && actual.z === start.z) || (actual.x === p.x && actual.z === p.z);
        if (!onRoute || pos.y < p.y - 0.05 || pos.y > start.y + 0.05 || !supportedDrySurfaceDrop(bot, start, p)) {
          return 'unreachable';
        }
      }
      const safe = dryMiningFooting(bot, p);
      const hazard = nether ? netherRouteExclusion(bot, {position: p}) : miningRouteExclusion(bot, {position: p});
      const descending = ledge && p.y < start.y;
      const cliff = ledge && (bot.health < 14 || (descending && !supportedInwardDescent(bot, start, p)));
      const cube = nether && exposedMagmaCube(bot, p, Object.values(bot.entities || {}), retreating ? start : null);
      if (!safe || hazard || cliff || cube) {
        ctx.log?.('干地停步', {target: p, footing: safe, hazard, cliff, magma_cube: cube});
        return 'unreachable';
      }
      const dx = targetX - pos.x, dz = targetZ - pos.z, distance = Math.hypot(dx, dz);
      if (distance <= arrivalRadius && Math.abs(pos.y - p.y) <= 0.25 && bot.entity.onGround) return 'reached';
      if (distance > 2.4) return 'unreachable';
      let forward = distance > 0.18;
      if (shieldAim) {
        const actual = dryFootCell(bot, pos);
        // 跨过墙边的物理帧里，脚中心已在验实的落点上方，onGround 仍可能对应上一步。
        const straddling = descending && actual.x === p.x && actual.z === p.z && actual.y === start.y
          && Math.abs(pos.y - start.y) <= 0.02;
        // 慢速持盾上阶时，碰撞箱前缘可先踩上目标顶面，中心仍在低一级的起点列。
        const halfWidth = Math.min(0.6, Number(bot.entity.width) || 0.6) / 2;
        const onUpperLip = p.y === start.y + 1 && actual.x === start.x && actual.z === start.z
          && Math.abs(pos.y - p.y) <= 0.02 && Math.abs(pos.x - p.x - 0.5) < 0.5 + halfWidth + 0.01
          && Math.abs(pos.z - p.z - 0.5) < 0.5 + halfWidth + 0.01;
        if (bot.entity.onGround && ((!dryMiningFooting(bot, actual) && !straddling && !onUpperLip) ||
            (actual.x !== start.x || actual.z !== start.z) && (actual.x !== p.x || actual.z !== p.z))) {
          return 'unreachable';
        }
        const aim = shieldAim(pos);
        if (!aim) return 'unreachable';
        if (view) {
          for (const key of ['forward', 'back', 'left', 'right', 'jump']) bot.setControlState(key, false);
          if (!await aimView(bot, aim, view)) return ctx.interrupted ? 'cancelled' : 'unreachable';
          if (bot.entity.position.distanceTo(pos) > 0.12) continue;
        } else await bot.lookAt(aim, true);
        const yaw = view ? bot.entity.yaw : Math.atan2(pos.x - aim.x, pos.z - aim.z);
        // 将目标方向投影到角色朝向的前后轴和左右轴。
        const along = -dx * Math.sin(yaw) - dz * Math.cos(yaw);
        const across = dx * Math.cos(yaw) - dz * Math.sin(yaw);
        const threshold = distance * Math.sin(Math.PI / 8);
        if (ctx.interrupted) return 'cancelled';
        forward = along > threshold;
        bot.setControlState('back', along < -threshold);
        bot.setControlState('right', across > threshold);
        bot.setControlState('left', across < -threshold);
      } else if (forward) {
        if (!bot.entity.onGround && distance <= 0.28 && Math.floor(pos.x) === p.x && Math.floor(pos.z) === p.z) {
          forward = false;
        } else {
          const targetYaw = Math.atan2(-dx, -dz);
          const yaw = bot.entity.yaw;
          const turn = Math.atan2(Math.sin(targetYaw - yaw), Math.cos(targetYaw - yaw));
          if (!Number.isFinite(turn) || Math.abs(turn) > 0.035 || Math.abs(bot.entity.pitch) > 0.035) {
            if (view) {
              bot.setControlState('forward', false);
              if (!await turnView(bot, targetYaw, 0, view)) return ctx.interrupted ? 'cancelled' : 'unreachable';
              if (bot.entity.position.distanceTo(pos) > 0.12) continue;
            } else await bot.look(Number.isFinite(turn) ? yaw + turn : targetYaw, 0, true);
          }
        }
      }
      if (ctx.interrupted) return 'cancelled';
      if (mayProceed && !mayProceed()) return 'unreachable';
      if (ledge) bot.setControlState('sneak', !descending);
      bot.setControlState('jump', p.y > pos.y + 0.25 && bot.entity.onGround);
      bot.setControlState('forward', forward);
      await ctx.sleep(50);
    }
    ctx.log?.('干地一步未到位', {target: p, actual: bot.entity.position, on_ground: bot.entity.onGround});
    return 'unreachable';
  } finally {
    finishTrace();
    // 取消处理已经撤下旧动作的控制键。旧循环结束时不能覆盖接手者的移动。
    if (!view || !ctx.interrupted) {
      bot.setControlState('forward', false);
      bot.setControlState('jump', false);
      if (shieldAim) {
        for (const key of ['back', 'left', 'right']) bot.setControlState(key, false);
      }
      if (ledge) bot.setControlState('sneak', wasSneaking);
    }
  }
}

export async function leaveMagmaBlock(bot, token, sleep) {
  const origin = bot.entity.position.floored();
  if (bot.blockAt(origin.offset(0, -1, 0))?.name !== 'magma_block') return false;
  bot.setControlState('sneak', true);
  try {
    for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      for (const dy of [0, 1, -1]) {
        if (token.cancelled) return false;
        const p = origin.offset(dx, dy, dz);
        if (!dryMiningFooting(bot, p)) continue;
        await bot.lookAt(p.offset(0.5, 1.5, 0.5), true);
        bot.setControlState('jump', dy > 0);
        bot.setControlState('forward', true);
        for (let tick = 0; tick < 24 && !token.cancelled; tick++) {
          await sleep(50);
          if (bot.entity.onGround && dryMiningFooting(bot, bot.entity.position)) return true;
        }
        bot.setControlState('forward', false);
        bot.setControlState('jump', false);
      }
    }
    return false;
  } finally {
    for (const control of ['forward', 'jump', 'sneak']) bot.setControlState(control, false);
  }
}

export async function reachableDryGround(ctx, limit, radius, nether = false, surface = false, minimumY = -Infinity, retreating = false, start = null, avoidPortals = false, guide = null) {
  const bot = ctx.bot, here = dryFootCell(bot, start ?? bot.entity.position);
  const cubes = Object.values(bot.entities || {}).filter(e => e?.name === 'magma_cube');
  const queue = [here], seen = new Set([here.toString()]);
  const parents = new Map();
  const scores = [], depths = [];
  const guided = Boolean(guide?.destination && guide.accept);
  let target = null;
  if (guided) { scores.push(0); depths.push(0); }
  for (let i = 0; i < queue.length && i < limit; i++) {
    if (i % 24 === 0) {
      if (ctx.interrupted) throw new Error('干地步行搜索被打断');
      guide?.check?.();
      await new Promise(resolve => setImmediate(resolve));
    }
    if (guided) {
      let best = i;
      for (let j=i+1; j<scores.length; j++) if (scores[j] < scores[best]) best = j;
      if (best !== i) {
        [queue[i], queue[best]] = [queue[best], queue[i]];
        [scores[i], scores[best]] = [scores[best], scores[i]];
        [depths[i], depths[best]] = [depths[best], depths[i]];
      }
    }
    const from = queue[i];
    if (guided && guide.accept(from) && dryMiningFooting(bot, from)) { target = from; break; }
    for (const [dx, dz] of [[1,0], [0,1], [-1,0], [0,-1]]) {
      for (const dy of [0, 1, -1]) {
        const p = from.offset(dx, dy, dz);
        if (p.y < minimumY || Math.abs(p.x - here.x) + Math.abs(p.z - here.z) > radius) continue;
        const key = p.toString();
        if (seen.has(key)) continue;
        if (dy !== 0) {
          const head = bot.blockAt((dy > 0 ? from : p).offset(0, 2, 0), false);
          if (!head || head.boundingBox !== 'empty') continue;
        }
        if (nether && (dy < 0 || Number(bot.health ?? 20) < 14) &&
            (besideDrop(bot, from) || besideDrop(bot, p)) &&
            (Number(bot.health ?? 20) < 14 || !supportedInwardDescent(bot, from, p))) continue;
        if (nether && retreating && exposedMagmaCube(bot, p, cubes, from)) continue;
        seen.add(key);
        if (!dryMiningFooting(bot, p) || (surface && surfaceSkyLight(bot, p) < 12)
            || (avoidPortals && [p, p.offset(0, 1, 0)].some(cell => bot.blockAt(cell, false)?.name === 'nether_portal'))
            || (nether && (netherRouteExclusion(bot, {position: p})
            || (!retreating && exposedMagmaCube(bot, p, cubes))))) continue;
        if (guide?.allowStep && !guide.allowStep(from, p)) {
          seen.delete(key);
          continue;
        }
        queue.push(p);
        if (guided) {
          const depth = depths[i] + 1;
          depths.push(depth);
          scores.push(depth + 1.5 * p.distanceTo(guide.destination));
        }
        parents.set(key, from);
        break;
      }
    }
  }
  return {here, points: queue.slice(1), parents, ...(guided ? {target} : {})};
}

// 仅改变已验证相邻格的展开顺序。有完整连通路径且终点满足调用方的物理验收，才返回 target。
export function findNetherGroundRoute(ctx, destination, accept, {limit = 1200, radius = 64, allowStep} = {}) {
  return reachableDryGround(ctx, limit, radius, true, false, -Infinity, false, null, true,
    {destination, accept, allowStep});
}

export function reachableNetherGround(ctx, limit = 320, radius = 24, minimumY = -Infinity, retreating = false) {
  return reachableDryGround(ctx, limit, radius, true, false, minimumY, retreating);
}

function dryGroundPath(parents, target) {
  const path = [];
  let start = target;
  while (parents.has(start.toString())) {
    path.push(start);
    start = parents.get(start.toString());
  }
  return {start, path: path.reverse()};
}

export async function followDryGround(ctx, parents, target, check, atWaypoint, {walkElevationChanges = false} = {}) {
  const {start, path} = dryGroundPath(parents, target);
  if (!dryFootCell(ctx.bot, ctx.bot.entity.position).equals(start)) return 'unreachable';
  for (let first = 0; first < path.length;) {
    check();
    const previous = first === 0 ? start : path[first - 1];
    const heading = path[first].minus(previous);
    let end = first;
    while (end < path.length - 1 && end - first < 7 && path[end + 1].minus(path[end]).equals(heading)) end++;
    for (let i = first; i <= end; i++) {
      if (!dryMiningFooting(ctx.bot, path[i])) return 'unreachable';
    }
    if (walkElevationChanges && heading.y !== 0) {
      // 高差段保持已经验证的相邻落脚点，避免寻路器对连续台阶重选路线。
      for (let i = first; i <= end; i++) {
        const from = i === first ? previous : path[i - 1];
        if (!dryFootCell(ctx.bot, ctx.bot.entity.position).equals(from)) return 'unreachable';
        const outcome = await walkDryCell(ctx, path[i], 'overworld', false, null, () => {
          check();
          return true;
        });
        if (outcome !== 'reached') return outcome;
      }
    } else {
      const p = path[end];
      const outcome = await ctx.walkOnce(p.x, p.y, p.z, 0, 5000 + (end - first) * 400);
      if (outcome !== 'reached') return outcome;
    }
    if (atWaypoint) await atWaypoint();
    first = end + 1;
  }
  return 'reached';
}

// 高差路沿用已检查的每个相邻脚位，避免子目标的 A* 另选一条跨落差的路径。
export async function followDryGroundCells(ctx, parents, target, check, onStep, mayProceed) {
  const {bot} = ctx;
  const {start, path} = dryGroundPath(parents, target);
  if (!dryFootCell(bot, bot.entity.position).equals(start)) return 'unreachable';
  const dimension = String(bot.game?.dimension).replace(/^minecraft:/, '');
  let from = start;
  for (const to of path) {
    check();
    const status = await walkDryCell(ctx, to, dimension, false, null, mayProceed && (() => mayProceed(from, to)));
    check();
    onStep?.(from, to, status);
    if (status !== 'reached') return status;
    from = to;
  }
  return 'reached';
}

function fullDryNetherCell(bot, feet) {
  if (!dryMiningFooting(bot, feet) || netherRouteExclusion(bot, {position: feet}) || besideDrop(bot, feet)) return false;
  const floor = bot.blockAt(feet.offset(0, -1, 0), false);
  return floor?.shapes?.some(shape => shape.length === 6
    && shape.every((value, index) => value === (index < 3 ? 0 : 1))) === true;
}

function netherLevelRun(bot, route, next, start) {
  const direction = route[next].minus(start);
  if (direction.y !== 0 || Math.abs(direction.x) + Math.abs(direction.z) !== 1 ||
      bot.entity.onGround !== true || !dryFootCell(bot, bot.entity.position).equals(start) ||
      ![bot.entity.yaw, bot.entity.pitch].every(Number.isFinite) ||
      Math.abs(bot.entity.position.y - start.y) > 0.02 || !fullDryNetherCell(bot, start)) return [];
  const lateral = direction.x * (bot.entity.position.z - start.z - 0.5)
    - direction.z * (bot.entity.position.x - start.x - 0.5);
  if (Math.abs(lateral) > 0.17) return [];
  const cells = [];
  let previous = start;
  for (const cell of route.slice(next, next + 8)) {
    if (!cell.minus(previous).equals(direction) || !fullDryNetherCell(bot, cell)) break;
    cells.push(cell);
    previous = cell;
  }
  return cells;
}

async function walkNetherLevelRun(ctx, start, cells) {
  const {bot} = ctx;
  const route = [start, ...cells];
  const heading = cells[0].minus(start), center = start.offset(0.5, 0, 0.5);
  const health = bot.health;
  const turnLimit = 150 * Math.PI / 180 * 0.05;
  if (bot.pathfinder?.goal) stopPathfinderAndClearGoal(bot.pathfinder);
  const finishTrace = trackManualNavigation(bot, cells);
  try {
    bot.setControlState('jump', false);
    bot.setControlState('sprint', false);
    for (let tick = 0; tick < cells.length * 22; tick++) {
      if (ctx.interrupted) return 'cancelled';
      const pos = bot.entity.position;
      if (String(bot.game?.dimension).replace(/^minecraft:/, '') !== 'the_nether' ||
          bot.health <= 0 || bot.health < health || Math.abs(pos.y - start.y) > 0.02) return 'unreachable';
      const along = (pos.x - center.x) * heading.x + (pos.z - center.z) * heading.z;
      const across = (pos.z - center.z) * heading.x - (pos.x - center.x) * heading.z;
      const index = Math.floor(along + 0.5);
      if (!route[index] || !dryFootCell(bot, pos).equals(route[index]) || Math.abs(across) > 0.23) return 'unreachable';
      const cubes = Object.values(bot.entities || {}).filter(entity => entity?.name === 'magma_cube');
      // 每个物理步重新检查脚下和前方两格；新障碍出现时，在前进前交还上层。
      if (route.slice(index, index + 3).some(cell =>
        !fullDryNetherCell(bot, cell) || exposedMagmaCube(bot, cell, cubes))) return 'unreachable';
      const remaining = cells.length - along;
      if (Math.hypot(remaining, across) <= 0.28 && index === cells.length) {
        if (bot.entity.onGround) return 'reached';
        bot.setControlState('forward', false);
        await ctx.sleep(50);
        continue;
      }
      if (remaining < -0.28) return 'unreachable';

      // 前进方向来自整段路线，视线向前取至少一格，不追着脚边的格中心反复转身。
      const lookAhead = Math.max(1, Math.min(remaining, 2));
      const dx = heading.x * lookAhead + heading.z * across;
      const dz = heading.z * lookAhead - heading.x * across;
      const yaw = bot.entity.yaw, pitch = bot.entity.pitch;
      const targetYaw = Math.atan2(-dx, -dz);
      const turn = Math.atan2(Math.sin(targetYaw - yaw), Math.cos(targetYaw - yaw));
      if (!Number.isFinite(turn) || !Number.isFinite(pitch)) return 'unreachable';
      bot.setControlState('forward', Math.abs(turn) <= 2 * turnLimit);
      if (Math.abs(turn) > 0.035 || Math.abs(pitch) > 0.035) {
        await bot.look(yaw + Math.max(-turnLimit, Math.min(turn, turnLimit)),
          Math.sign(pitch) * Math.max(0, Math.abs(pitch) - Math.PI / 30), true);
      }
      await ctx.sleep(50);
    }
    return 'unreachable';
  } finally {
    bot.setControlState('forward', false);
    finishTrace();
  }
}

export async function followNetherPath(ctx, parents, target, retreating = false, shieldAim = null) {
  const bot = ctx.bot, path = [];
  for (let p = target; parents.has(p.toString()); p = parents.get(p.toString())) path.push(p);
  const start = dryFootCell(bot, bot.entity.position);
  if (!path.length) return start.equals(target) ? 'reached' : 'unreachable';
  if (!parents.get(path.at(-1).toString()).equals(start)) return 'unreachable';
  const route = path.reverse();
  for (let i = 0; i < route.length;) {
    const previous = i ? route[i - 1] : start;
    const run = !retreating && !shieldAim && !bot.usingHeldItem ? netherLevelRun(bot, route, i, previous) : [];
    const outcome = run.length >= 2
      ? await walkNetherLevelRun(ctx, previous, run)
      : await walkNetherCell(ctx, route[i], retreating, shieldAim);
    if (outcome !== 'reached') return outcome;
    i += Math.max(run.length, 1);
  }
  return dryFootCell(bot, bot.entity.position).equals(target) ? 'reached' : 'unreachable';
}

export function shelteredNetherEdge(bot, start, from, to, exposedAt) {
  const inward = from.equals(start) && supportedInwardDescent(bot, from, to);
  if ((!inward && besideDrop(bot, from)) || besideDrop(bot, to)) return false;
  const before = from.offset(.5, 0, .5), after = to.offset(.5, 0, .5);
  return !exposedAt(after) && !exposedAt(before.plus(after).scaled(.5));
}

async function shortNetherRetreat(ctx, target, avoid, guard, requireTarget = false) {
  const bot = ctx.bot;
  const origin = dryFootCell(bot, bot.entity.position);
  let start = origin, cover = null;
  const threat = guard.exposedAt(bot.entity.position);
  if (threat) {
    if (await guard.takeCover(threat) && bot.entity.onGround && dryMiningFooting(bot, bot.entity.position)
        && !dryFootCell(bot, bot.entity.position).equals(origin)) cover = dryFootCell(bot, bot.entity.position);
    if (!requireTarget || !cover || guard.exposedAt(bot.entity.position)) return cover;
    start = cover;
  }
  const {points, parents} = await reachableDryGround(ctx, requireTarget ? 300 : 180, requireTarget ? 12 : 8,
    true, false, -Infinity, true, null, true);
  const protectedCells = new Set([start.toString()]);
  const safeEdge = (from, to) => shelteredNetherEdge(bot, start, from, to, guard.exposedAt);
  const choices = [];
  for (const p of points) {
    const parent = parents.get(p.toString());
    if (!protectedCells.has(parent.toString()) || !safeEdge(parent, p)) continue;
    protectedCells.add(p.toString());
    if (requireTarget && (p.distanceTo(target) > 1.5 || Math.hypot(p.x - origin.x, p.z - origin.z) < 2)) continue;
    if (avoid?.some(origin => p.distanceTo(origin) < 1) || (!avoid && p.distanceTo(target) >= start.distanceTo(target))) continue;
    choices.push(p);
  }
  const goal = choices.sort((a, b) => a.distanceTo(target) - b.distanceTo(target))[0];
  if (!goal) return cover;
  const path = [];
  for (let p = goal; !p.equals(start); p = parents.get(p.toString())) path.push(p);
  let current = start;
  for (const p of path.reverse()) {
    if (current.equals(start) && besideDrop(bot, start) && supportedInwardDescent(bot, start, p)) {
      if (Number(bot.health) < 14 || guard.exposedAt(bot.entity.position)
          || await walkNetherCell(ctx, start, true) !== 'reached' || guard.exposedAt(bot.entity.position)) break;
    }
    if (!safeEdge(current, p) || await walkNetherCell(ctx, p, true) !== 'reached') break;
    current = p;
  }
  return !current.equals(start) && bot.entity.onGround && dryFootCell(bot, bot.entity.position).equals(current)
    ? current : cover;
}

export async function returnToNetherWaypoint(ctx, target, toward = false, avoid = null, guard = null, requireTarget = false) {
  if (!['the_nether', 'minecraft:the_nether'].includes(ctx.bot.game?.dimension)) throw new Error('下界回撤需要在下界执行');
  if (guard) {
    const reached = await shortNetherRetreat(ctx, target, avoid, guard, requireTarget);
    if (!reached) throw new Error('当前地形未确认有遮挡的安全步行路径');
    const entity = ctx.bot.entity;
    if (requireTarget && (reached.distanceTo(target) > 1.5 || entity?.onGround !== true ||
        !dryFootCell(ctx.bot, entity.position).equals(reached) || guard.exposedAt(entity.position))) {
      const error = new Error('已停在干地，尚未到达选定的要塞走廊');
      const position = entity ? dryFootCell(ctx.bot, entity.position) : reached;
      error.data = {reason: 'nether_route_stopped_short', position: {x: position.x, y: position.y, z: position.z}};
      throw error;
    }
    return `已沿干地撤到 (${reached.x}, ${reached.y}, ${reached.z})`;
  }
  const {here, points, parents} = await reachableDryGround(ctx, 600, 28, true, false, -Infinity, false, null, true);
  const maxDistance = avoid ? Infinity : toward ? here.distanceTo(target) - 6 : 1.5;
  const destination = points.filter(p => p.distanceTo(target) <= maxDistance && here.distanceTo(p) >= 6
      && (!avoid || (Math.hypot(p.x - here.x, p.z - here.z) >= 6 && avoid.every(origin => p.distanceTo(origin) >= 6))))
    .sort((a, b) => a.distanceTo(target) - b.distanceTo(target))[0];
  if (!destination || await followNetherPath(ctx, parents, destination) !== 'reached') {
    throw new Error('当前地形未确认到原路标的安全步行路径');
  }
  return `已沿干地回撤到 (${destination.x}, ${destination.y}, ${destination.z})`;
}

export async function ascendNetherColumn(ctx, requested) {
  const bot = ctx.bot, feet = dryFootCell(bot, bot.entity.position);
  if (!['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension) || !dryMiningFooting(bot, feet) ||
      requested.x !== feet.x || requested.z !== feet.z || !Number.isInteger(requested.y) ||
      requested.y - feet.y < 4 || requested.y - feet.y > 32) {
    throw new Error('下界原竖井回撤需要脚下有支撑、同列且高度在 4–32 格内');
  }
  let exit;
  for (let height = 2; height <= requested.y - feet.y + 1; height++) {
    const cell = feet.offset(0, height, 0), block = bot.blockAt(cell, false);
    if (block?.boundingBox !== 'empty' || navigationHazard(block)) break;
    if (height < 5) continue;
    const stand = cell.offset(0, -1, 0);
    const adjacent = [stand.offset(1, 0, 0), stand.offset(-1, 0, 0), stand.offset(0, 0, 1), stand.offset(0, 0, -1)];
    if (adjacent.some(p => dryMiningFooting(bot, p) && !netherRouteExclusion(bot, {position: p}))) exit = stand;
  }
  if (!exit) throw new Error('当前竖井没有通往已观察干地的出口');
  const outcome = await withDryGroundMovement(bot, () => {
    const movements = bot.pathfinder.movements;
    movements.allow1by1towers = true;
    movements.exclusionAreasStep.push(block => block?.position?.x === feet.x && block.position.z === feet.z ? 0 : 1000);
    return ctx.walkOnce(exit.x, exit.y, exit.z, 0, 60000);
  }, true, {allowScaffolding: true});
  for (let i = 0; outcome === 'reached' && !bot.entity.onGround && i < 10; i++) await ctx.sleep(50);
  const actual = dryFootCell(bot, bot.entity.position);
  if (outcome !== 'reached' || !actual.equals(exit) || !dryMiningFooting(bot, actual)) throw new Error('未确认沿原竖井回到上层');
  return `已沿已观察的下界竖井回升到 Y=${actual.y}`;
}
