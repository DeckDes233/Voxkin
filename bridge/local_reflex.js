import {besideDrop, dryFootCell, dryMiningFooting, miningRouteExclusion, reachableDryGround, walkDryCell} from './dry_footing.js';
import {HOSTILE_MOBS, confirmedBlazeDeath, creeperIsFusing, retreatSafetyScore} from './combat_encounter.js';
import {aimView, managedNavigationBot} from './navigation_session.js';
import {stopPathfinderAndClearGoal} from './pathfinder_control.js';

const archers = new Set(['skeleton', 'stray', 'bogged']);
export const SPIDER_PURSUIT_RANGE = 16;
const SPIDER_LEAP_RANGE = 4;
const SPIDER_DETOUR_GAP = 5;
const SPIDER_DETOUR_LOSS = 1.25;
const SPIDER_DETOUR_STEPS = 2;
const BLAZE_RETREAT_RELEASE_RANGE = 8;

export class CloseThreatWatch {
  blocked = false;
  nextCheckAt = 0;
  target = null;
  #blazeHit = null;

  rememberBlazeHit(bot, sessionId, source, tool) {
    const body = bot.entity;
    const dimension = bot.game?.dimension;
    if (tool !== 'collect_blaze_rods' || !sessionId || !['the_nether', 'minecraft:the_nether'].includes(dimension) ||
        !body?.position || !(bot.health > 0) || source?.name !== 'blaze' || source.isValid === false ||
        confirmedBlazeDeath(source) || !Number.isInteger(source.id) || bot.entities?.[source.id] !== source ||
        !source.position || body.position.distanceTo(source.position) >= 2) return;
    this.#blazeHit = {body, dimension, sessionId, source};
    // 受击即保留交还等待，反射结束后仍由下一次物理观察决定何时放行。
    this.blocked = true;
    this.target = source;
  }

  blazeRetreatTarget(bot, sessionId, covered) {
    const hit = this.#blazeHit;
    if (!hit) return null;
    const {body, dimension, source} = hit;
    if (hit.sessionId !== sessionId || bot.entity !== body || bot.game?.dimension !== dimension ||
        !(bot.health > 0) || source.isValid === false || confirmedBlazeDeath(source) ||
        bot.entities?.[source.id] !== source || !source.position) {
      this.#blazeHit = null;
      return null;
    }
    const lateralGap = Math.hypot(body.position.x - source.position.x, body.position.z - source.position.z);
    if (body.onGround === true && dryMiningFooting(bot, body.position) &&
        (lateralGap > BLAZE_RETREAT_RELEASE_RANGE || covered())) {
      this.#blazeHit = null;
      return null;
    }
    return source;
  }

  poll(now, detect, onThreat, onClear) {
    if (now < this.nextCheckAt) return;
    this.nextCheckAt = now + 125;
    const target = detect(this.target);
    const wasBlocked = this.blocked;
    // 反射技能退出仅代表本次动作结束。下一次感知确认脱险后才交还执行权。
    this.blocked = Boolean(target);
    this.target = target;
    if (target) onThreat(target);
    else if (wasBlocked) onClear();
  }
}

export function isOverworldSpiderThreat(bot, spider, engaged) {
  if (engaged || spider?.name !== 'spider' || !spider.position ||
      !['overworld', 'minecraft:overworld'].includes(bot.game?.dimension)) return true;
  const eye = spider.position.offset(0, spider.eyeHeight ?? 0.65, 0);
  const block = bot.blockAt(eye, false);
  // Java 按蛛眼位置的有效亮度决定是否主动索敌。亮度未知时仍保留警戒。
  if (block?.light >= 12) return false;
  const time = bot.time?.timeOfDay;
  const clearDay = bot.time?.isDay === true && time >= 1000 && time <= 11000 && bot.isRaining === false &&
    bot.rainState === 0 && bot.thunderState === 0;
  return !(clearDay && block?.skyLight === 15);
}

export function listenForMiningArrowHits(bot, activeTool, onHit) {
  // Mineflayer 的 entityHurt 只转发射手。同一伤害包先保留直接致伤的箭。
  bot._client.prependListener('damage_event', packet => {
    if (activeTool() !== 'strip_mine' || !bot.entity || packet.entityId !== bot.entity.id ||
        !['overworld', 'minecraft:overworld'].includes(bot.game?.dimension)) return;
    // Java 1.21.1 的射手和直接致伤实体均以 ID+1 编码，0 表示没有实体。
    const source = packet.sourceCauseId > 0 ? bot.entities?.[packet.sourceCauseId - 1] : null;
    const arrow = packet.sourceDirectId > 0 ? bot.entities?.[packet.sourceDirectId - 1] : null;
    if (archers.has(source?.name) && source.isValid !== false && source.position &&
        ['arrow', 'spectral_arrow'].includes(arrow?.name)) onHit(source, arrow);
  });
}

export function exposedOverworldArcher(bot, feet = bot?.entity?.position) {
  if (!feet || !['overworld', 'minecraft:overworld'].includes(bot.game?.dimension)) return null;
  let nearest = null, range = 16;
  for (const entity of Object.values(bot.entities || {})) {
    if (!archers.has(entity?.name) || entity.isValid === false || !entity.position) continue;
    const distance = feet.distanceTo(entity.position);
    if (distance > range) continue;
    const eye = entity.position.offset(0, entity.eyeHeight ?? 1.65, 0);
    const covered = bot.world?.raycast && [0.65, 1.55].every(height => {
      const ray = feet.offset(0, height, 0).minus(eye), length = ray.norm();
      return length > 0 && bot.world.raycast(eye, ray.scaled(1 / length), length);
    });
    if (!covered) { nearest = entity; range = distance; }
  }
  return nearest;
}

export async function retreatFromMiningArrow(ctx, retreat) {
  const {bot} = ctx, body = bot.entity;
  const live = () => !ctx.interrupted && bot.entity === body && bot.health > 0 &&
    ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension);
  const settled = () => live() && body.onGround === true && dryMiningFooting(bot, body.position);
  // 中箭可能正处于上台阶或击退的空中帧。只等短暂的落地观察，再找掩体。
  for (let tick = 0; tick < 10 && live() && body.onGround !== true; tick++) await ctx.sleep(50);
  if (!settled()) return false;
  const archer = exposedOverworldArcher(bot);
  if (!archer) return true;
  return await retreat(archer) && settled() && !exposedOverworldArcher(bot);
}

export async function consumeOutsideArcherFire(bot) {
  if (exposedOverworldArcher(bot)) throw new Error('骷髅火线仍暴露，停止进食');
  if (!['overworld', 'minecraft:overworld'].includes(bot.game?.dimension)) return bot.consume();
  let stop;
  const exposed = new Promise((_, reject) => {
    stop = () => {
      if (!exposedOverworldArcher(bot)) return;
      bot.deactivateItem();
      reject(new Error('进食时重新暴露在骷髅火线上'));
    };
    bot.on('physicsTick', stop);
  });
  try {
    return await Promise.race([bot.consume(), exposed]);
  } finally {
    bot.removeListener('physicsTick', stop);
  }
}

// 在同一片连通的实地上优先走到最近的遮挡处，途中不贴近其他怪，抵达后重新查射线。
export async function takeArcherCover(ctx, archer) {
  const bot = ctx.bot, start = bot.entity.position.clone();
  if (!bot.entity.onGround || !bot.world?.raycast || !dryMiningFooting(bot, start)) return false;
  const {here, points, parents} = await reachableDryGround(ctx, 144, 9);
  const threats = Object.values(bot.entities || {}).filter(e => e?.position && e.isValid !== false &&
    HOSTILE_MOBS.has(e.name) && e.position.distanceTo(start) <= 20);
  const clear = feet => !threats.some(e => e.isValid !== false &&
    e.position.distanceTo(feet) < Math.min(e.position.distanceTo(start), e.name === 'creeper' ? 7 : 4));
  const allowed = new Set([here.toString()]);
  for (const p of points) {
    if (!allowed.has(parents.get(p.toString()).toString()) || miningRouteExclusion(bot, {position: p})) continue;
    const feet = p.offset(0.5, 0, 0.5);
    if (!clear(feet)) continue;
    allowed.add(p.toString());
    if (exposedOverworldArcher(bot, feet)) continue;
    const steps = [];
    for (let next = p; parents.has(next.toString()); next = parents.get(next.toString())) steps.push(next);
    let shield = false;
    try {
      if (bot.inventory?.slots?.[45]?.name === 'shield') {
        if (bot.pathfinder?.goal) stopPathfinderAndClearGoal(bot.pathfinder);
        const point = archer.position.offset(0, 1.5, 0);
        if (managedNavigationBot(bot.pathfinder)) {
          if (!await aimView(bot, point, {source: 'archer_cover', mode: 'emergency', reason: 'exposed_archer',
            check: () => !ctx.interrupted})) return false;
        } else await bot.lookAt(point, true);
        if (ctx.interrupted) return false;
        bot.activateItem(true);
        shield = true;
      }
      const aim = pos => {
        const threat = exposedOverworldArcher(bot, pos) || archer;
        return clear(pos) && threat.position.offset(0, 1.5, 0);
      };
      for (const next of steps.reverse()) {
        if (ctx.interrupted || !clear(next.offset(0.5, 0, 0.5)) ||
            await walkDryCell(ctx, next, 'overworld', true, shield ? aim : null) !== 'reached') return false;
        if (!exposedOverworldArcher(bot) && dryMiningFooting(bot, bot.entity.position)) return true;
      }
      return false;
    } finally {
      if (shield) bot.deactivateItem();
    }
  }
  return false;
}

export function creeperHasLineOfSight(bot, creeper, feet = bot.entity.position) {
  if (!bot.world?.raycast) return true;
  const eye = creeper.position.offset(0, creeper.eyeHeight ?? 1.53, 0);
  return [0.65, 1.6].some(height => {
    const ray = feet.offset(0, height, 0).minus(eye);
    const length = ray.norm();
    return length === 0 || !bot.world.raycast(eye, ray.scaled(1 / length), length);
  });
}

function nearbyCreepers(bot, creeper, start) {
  const threats = Object.values(bot.entities).filter(entity => entity?.name === 'creeper' &&
    entity.isValid !== false && entity.position?.distanceTo(start) <= 12);
  if (!threats.includes(creeper)) threats.push(creeper);
  return threats;
}

function creeperGap(threats, point) {
  return Math.min(...threats.map(entity => entity.position.distanceTo(point)));
}

function clearOfCreepers(bot, threats, point, margin = 0) {
  return threats.every(entity => entity.isValid === false || entity.position.distanceTo(point) >= 10 + margin ||
    !creeperHasLineOfSight(bot, entity, point));
}

function avoidsSpiderLunge(spider, from, to) {
  const segment = to.minus(from), offset = spider.position.minus(from);
  const length = segment.dot(segment);
  if (!length) return true;
  const fraction = Math.max(0, Math.min(1, offset.dot(segment) / length));
  return offset.minus(segment.scaled(fraction)).norm() >= Math.min(SPIDER_LEAP_RANGE, offset.norm()) - 1e-6;
}

async function takeCreeperDistancePastSpiders(ctx, creeper, isSpiderThreat, stopped) {
  const {bot} = ctx;
  const start = bot.entity.position.clone();
  const center = point => point.offset(0.5, 0, 0.5);
  const spidersAt = feet => Object.values(bot.entities).filter(entity => entity?.name === 'spider' &&
    entity.isValid !== false && entity.position?.distanceTo(feet) <= SPIDER_PURSUIT_RANGE && isSpiderThreat(entity));
  const canPrefer = (feet, threats) => !stopped() && threats.every(entity => entity.isValid === false ||
    (feet.distanceTo(entity.position) > 5 && !creeperIsFusing(entity, bot.registry)));
  const threats = nearbyCreepers(bot, creeper, start), spiders = spidersAt(start);
  if (!spiders.length || !canPrefer(start, threats)) return false;
  const before = creeperGap(threats, start), origin = dryFootCell(bot, start);
  // 候选终点留出落点误差。真到位仍要从实际脚位重新检查两种威胁。
  const margin = 0.28;
  const {points, parents} = await reachableDryGround(ctx, 96, 7, false, false, -Infinity, false, start, true, {
    allowStep(from, to) {
      if (!canPrefer(bot.entity.position, threats) || besideDrop(bot, to)) return false;
      const previous = from.equals(origin) ? start : center(from), next = center(to);
      const gap = creeperGap(threats, next);
      return gap >= before - 0.25 && gap >= creeperGap(threats, previous) - 0.5 &&
        spiders.every(spider => avoidsSpiderLunge(spider, previous, next));
    },
  });
  const target = points.find(point => clearOfCreepers(bot, threats, center(point), margin) &&
    spiders.every(spider => spider.position.distanceTo(center(point)) >= SPIDER_LEAP_RANGE + margin));
  if (!target || stopped() || !dryFootCell(bot, bot.entity.position).equals(origin)) return false;
  const destination = center(target);
  bot.setControlState('sprint', bot.food > 6);
  try {
    for (const step of retreatSteps(target, parents)) {
      const next = center(step);
      const mayProceed = () => {
        if (stopped()) return false;
        const feet = bot.entity.position, current = nearbyCreepers(bot, creeper, feet);
        return canPrefer(feet, current) && !besideDrop(bot, step) &&
          creeperGap(current, next) >= creeperGap(current, feet) - 0.5 &&
          clearOfCreepers(bot, current, destination, margin) && spidersAt(feet).every(spider =>
            spider.position.distanceTo(destination) >= SPIDER_LEAP_RANGE + margin && avoidsSpiderLunge(spider, feet, next));
      };
      if (!mayProceed() || await walkDryCell(ctx, step, 'overworld', true, null, mayProceed) !== 'reached' || stopped()) return false;
      const feet = bot.entity.position;
      if (clearOfCreepers(bot, nearbyCreepers(bot, creeper, feet), feet) &&
          spidersAt(feet).every(spider => spider.position.distanceTo(feet) >= SPIDER_LEAP_RANGE)) {
        ctx.log?.('已落在避爆干地，复查未见四格内的普通蜘蛛', {position: feet});
        return true;
      }
    }
    return false;
  } finally {
    bot.setControlState('sprint', false);
  }
}

export async function takeCreeperDistance(ctx, creeper, {isSpiderThreat, deadline = Infinity} = {}) {
  const {bot} = ctx;
  const stopped = () => ctx.interrupted || !bot.entity || bot.health <= 0 || Date.now() >= deadline;
  const hasFooting = () => !stopped() && dryMiningFooting(bot, bot.entity.position);
  if (!hasFooting() || !bot.entity.onGround) return false;
  if (isSpiderThreat && await takeCreeperDistancePastSpiders(ctx, creeper, isSpiderThreat, stopped)) return true;
  // 改路可能发生在步态中间。继续使用当前已验证支撑，抵达每步时仍由物理确认着地。
  if (!hasFooting()) return false;
  const start = bot.entity.position.clone(), threats = nearbyCreepers(bot, creeper, start);
  const distance = point => creeperGap(threats, point);
  const safe = point => clearOfCreepers(bot, threats, point);
  const before = distance(start);
  const {here, points, parents} = await reachableDryGround(ctx, 96, 7);
  const allowed = new Set([here.toString()]);
  let target = null;
  let best = before + 0.75;
  for (const point of points) {
    if (!allowed.has(parents.get(point.toString())?.toString()) || besideDrop(bot, point)) continue;
    const center = point.offset(0.5, 0, 0.5);
    const gap = distance(center);
    if (gap < before - 0.25) continue;
    allowed.add(point.toString());
    if (safe(center)) { target = point; break; }
    if (gap > best) { target = point; best = gap; }
  }
  if (!target || stopped()) return false;
  ctx.log?.('苦力怕接近，沿相连干地撤离', `距离 ${before.toFixed(1)} 格`);
  bot.setControlState('sprint', bot.food > 6);
  try {
    for (const step of retreatSteps(target, parents)) {
      if (stopped() || distance(step.offset(0.5, 0, 0.5)) < distance(bot.entity.position) - 0.5) break;
      if (await walkDryCell(ctx, step, 'overworld', true, null, () => !stopped()) !== 'reached' || stopped()) break;
      if (safe(bot.entity.position)) return true;
    }
    return !stopped() && bot.entity.position.distanceTo(start) > 0.5 && distance(bot.entity.position) > before + 0.5;
  } finally {
    bot.setControlState('sprint', false);
  }
}

function retreatSteps(target, parents) {
  const steps = [];
  for (let p = target; parents.has(p.toString()); p = parents.get(p.toString())) steps.unshift(p);
  return steps;
}

async function findSpiderDetour(ctx, start, spiderPosition, safeStep, remaining) {
  const startGap = spiderPosition.distanceTo(start);
  // 普通蜘蛛能在四格内跳扑，短绕弯要求从六格外开始，整个已验路线仍至少留五格。
  if (startGap < SPIDER_DETOUR_GAP + 1 || remaining <= 0) return null;
  const minimumGap = Math.max(SPIDER_DETOUR_GAP, startGap - SPIDER_DETOUR_LOSS);
  const gap = p => spiderPosition.distanceTo(p.offset(0.5, 0, 0.5));
  const {points, parents} = await reachableDryGround(ctx, remaining, SPIDER_PURSUIT_RANGE, false, false, -Infinity,
    false, start, true, {allowStep: (from, to) => safeStep(from, to) && gap(to) >= minimumGap});
  for (const point of points) {
    if (gap(point) < startGap + 2) continue;
    const steps = retreatSteps(point, parents);
    let lastDecrease = 0;
    let previousGap = startGap;
    for (const [index, step] of steps.entries()) {
      const currentGap = gap(step);
      if (currentGap < previousGap) lastDecrease = index + 1;
      previousGap = currentGap;
    }
    if (lastDecrease > 0 && lastDecrease <= SPIDER_DETOUR_STEPS && steps.length >= lastDecrease + 3) {
      return {steps, lastDecrease};
    }
  }
  return null;
}

export async function takeSpiderDistance(ctx, spider, observeThreats, {pursuing = false, deadline = Infinity} = {}) {
  const {bot} = ctx;
  const stopped = () => ctx.interrupted || !bot.entity || bot.health <= 0 || Date.now() >= deadline;
  if (pursuing) {
    // 上一步因威胁变化松开按键时可能还在落下，接着读真实落脚帧再决定能否迈步。
    for (let tick = 0; tick < 12 && !bot.entity?.onGround; tick++) {
      if (stopped() || bot.entity.isInWater || bot.entity.isInLava) return false;
      await ctx.sleep(50);
    }
  }
  if (stopped()) return false;
  const start = bot.entity.position.clone(), usefulGap = 3;
  if (!spider?.position || spider.isValid === false || !bot.entity.onGround ||
      !dryMiningFooting(bot, start) || spider.position.distanceTo(start) > (pursuing ? SPIDER_PURSUIT_RANGE : 6)) return false;
  const center = p => p.offset(0.5, 0, 0.5);
  const clear = p => {
    const block = bot.blockAt(p, false);
    return block?.boundingBox === 'empty' && !['cobweb', 'nether_portal'].includes(block.name);
  };
  const safeStep = (from, to) => {
    if (besideDrop(bot, to) || miningRouteExclusion(bot, {position: to}) || exposedOverworldArcher(bot, center(to)) ||
        !clear(to) || !clear(to.offset(0, 1, 0))) return false;
    if (from.y === to.y) return true;
    const stepHead = (from.y < to.y ? from : to).offset(0, 2, 0);
    return clear(stepHead) && !miningRouteExclusion(bot, {position: stepHead});
  };
  const enoughGap = (from, to, threats) => threats.length > 0 && threats.every(entry => {
    const at = entry.entity.position;
    const limit = entry.name === 'creeper' ? (entry.fusing ? 12 : 7) : usefulGap;
    return at.distanceTo(to) >= Math.min(at.distanceTo(from), limit);
  });
  const keepsDistance = (from, to, threats) => enoughGap(from, to, threats) &&
    retreatSafetyScore(to, threats) >= retreatSafetyScore(from, threats);
  const scoreGain = (at, threats) => threats.length > 0 ? retreatSafetyScore(at, threats) - retreatSafetyScore(start, threats) : 0;
  const provedSafer = (at, threats) => at.distanceTo(start) > 0.5 && scoreGain(at, threats) > 0.5 &&
    threats.every(entry => entry.entity.position.distanceTo(at) >= usefulGap);

  const threats = observeThreats();
  const onlyThisSpider = entries => spider.name === 'spider' && spider.isValid !== false && spider.position &&
    entries.length === 1 && entries[0].entity === spider;
  const origin = dryFootCell(bot, start);
  const searchLimit = pursuing ? 240 : 72;
  const {points, parents} = await reachableDryGround(ctx, searchLimit, pursuing ? SPIDER_PURSUIT_RANGE : 5,
    false, false, -Infinity, false, start, true,
    {allowStep: (from, to) => safeStep(from, to) && keepsDistance(from.equals(origin) ? start : center(from), center(to), threats)});
  let target;
  if (pursuing) {
    let best = 0.5;
    for (const point of points) {
      const feet = center(point);
      const gain = scoreGain(feet, threats);
      if (gain > 0.5 && threats.every(({entity}) => entity.position.distanceTo(feet) >= SPIDER_PURSUIT_RANGE)) {
        target = point;
        break;
      }
      if (gain > best) { target = point; best = gain; }
    }
  } else {
    target = points.find(p => provedSafer(center(p), threats));
  }
  if (stopped() || !dryFootCell(bot, bot.entity.position).equals(origin)) return false;
  const detour = !target && pursuing && onlyThisSpider(observeThreats())
    ? await findSpiderDetour(ctx, start, spider.position.clone(), safeStep, searchLimit - points.length - 1) : null;
  const steps = detour?.steps ?? (target ? retreatSteps(target, parents) : []);
  if (!steps.length || stopped() || !dryFootCell(bot, bot.entity.position).equals(origin)) return false;
  if (pursuing) bot.setControlState('sprint', bot.food > 6);
  try {
    for (const [index, step] of steps.entries()) {
      const from = bot.entity.position.clone();
      const previous = dryFootCell(bot, from);
      const settledFrom = pursuing ? center(previous) : from;
      const next = center(step);
      const mayProceed = () => {
        if (stopped()) return false;
        const threats = observeThreats();
        if (!safeStep(previous, step)) return false;
        if (!pursuing) return keepsDistance(from, next, threats);
        const actual = bot.entity.position;
        if (detour) {
          if (!onlyThisSpider(threats)) return false;
          if (index < detour.lastDecrease) {
            const at = spider.position;
            const currentGap = at.distanceTo(actual);
            const startGap = at.distanceTo(start);
            return currentGap >= SPIDER_DETOUR_GAP && at.distanceTo(next) >=
              Math.max(SPIDER_DETOUR_GAP, startGap - SPIDER_DETOUR_LOSS, currentGap - SPIDER_DETOUR_LOSS) &&
              at.distanceTo(center(steps.at(-1))) >= startGap + 2;
          }
        }
        const leaving = bot.entity.onGround && dryFootCell(bot, actual).equals(previous);
        // 跨级途中从实时脚位判断贴身风险，避免用已经离开的上一级台阶作为基准。
        return enoughGap(actual, next, threats) && (!leaving || keepsDistance(settledFrom, next, threats));
      };
      if (stopped() || !bot.entity.onGround || !mayProceed() ||
          await walkDryCell(ctx, step, 'overworld', true, null, mayProceed, pursuing ? {arrivalRadius: 0.18} : undefined) !== 'reached') return false;
      if (stopped()) return false;
      const at = bot.entity.position;
      if (!pursuing && bot.entity.onGround && dryMiningFooting(bot, at) && !exposedOverworldArcher(bot, at) &&
          provedSafer(at, observeThreats())) return true;
    }
    return pursuing && bot.entity.onGround && dryMiningFooting(bot, bot.entity.position) &&
      bot.entity.position.distanceTo(start) > 0.5;
  } finally {
    if (pursuing) bot.setControlState('sprint', false);
  }
}

const PIT_SOIL = new Set(['grass_block', 'dirt', 'coarse_dirt', 'rooted_dirt', 'podzol', 'mycelium']);
const PIT_CAPS = ['dirt', 'cobblestone', 'cobbled_deepslate', 'stone', 'coarse_dirt'];

export function emergencyPitPlan(bot) {
  if (!bot.entity.onGround || bot.entity.isInWater || bot.entity.isInLava) return null;
  const origin = bot.entity.position.floored();
  const center = origin.offset(0.5, 0, 0.5);
  if (center.distanceTo(bot.entity.position) > 0.38 || !dryMiningFooting(bot, origin)) return null;
  const cuts = [1, 2, 3].map(depth => origin.offset(0, -depth, 0));
  if (!cuts.every(point => PIT_SOIL.has(bot.blockAt(point, false)?.name))) return null;
  for (const point of cuts) {
    for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const side = bot.blockAt(point.offset(dx, 0, dz), false);
      if (!side || side.boundingBox !== 'block' || miningRouteExclusion(bot, side)) return null;
    }
  }
  const support = bot.blockAt(origin.offset(0, -4, 0), false);
  return support?.boundingBox === 'block' && !miningRouteExclusion(bot, support) ? {origin, cuts} : null;
}

export async function digEmergencyPit(ctx, canDigHere) {
  const {bot} = ctx;
  const plan = emergencyPitPlan(bot);
  if (!plan || !canDigHere()) return null;
  const {origin, cuts} = plan;
  for (const point of cuts) {
    const block = bot.blockAt(point, false);
    const at = bot.entity.position.floored();
    if (ctx.interrupted || !canDigHere() || at.x !== origin.x || at.z !== origin.z || at.y !== point.y + 1 ||
        !bot.entity.onGround || !PIT_SOIL.has(block?.name) || !bot.canDigBlock(block)) return null;
    await bot.dig(block, true, 'raycast');
    for (let tick = 0; tick < 16 && !ctx.interrupted; tick++) {
      if (bot.entity.onGround && bot.entity.position.floored().equals(point)) break;
      await ctx.sleep(50);
    }
    if (!bot.entity.onGround || !bot.entity.position.floored().equals(point)) return null;
  }
  let cap;
  for (let tick = 0; tick < 15 && !ctx.interrupted; tick++) {
    if (PIT_CAPS.reduce((total, name) => total + ctx.countItem(name), 0) >= 3) {
      cap = PIT_CAPS.find(name => ctx.countItem(name) > 0);
    }
    if (cap) break;
    await ctx.sleep(50);
  }
  if (ctx.interrupted || !cap || !bot.entity.position.floored().equals(cuts[2])) return null;
  const [roof] = cuts;
  await ctx.placeBlock({block: cap, x: roof.x, y: roof.y, z: roof.z});
  if (bot.blockAt(roof, false)?.name !== cap || !dryMiningFooting(bot, cuts[2])) return null;
  return {origin, roof, cap, bottom: cuts[2]};
}

export async function holdShieldAgainstSpider(ctx, spider, deadline, hasSingleThreat) {
  const {bot} = ctx;
  if (spider?.name !== 'spider' || !bot.entity || typeof bot.lookAt !== 'function' ||
      typeof bot.activateItem !== 'function' || typeof bot.deactivateItem !== 'function') return;
  const player = bot.entity;
  const origin = dryFootCell(bot, player.position);
  const flagsIndex = bot.registry?.entitiesByName?.player?.metadataKeys?.indexOf('living_entity_flags');
  // Java 1.21.1 的服务端状态以 bit 0 记录使用物品，bit 1 记录副手。
  const serverUsesOffhand = () => bot.entity === player && (player.metadata?.[flagsIndex] & 3) === 3;
  let observedOffhandUse = false;
  const isHolding = () => {
    const active = serverUsesOffhand();
    observedOffhandUse ||= active;
    // Mineflayer 收到任意 entity_status 会清掉本地标志，格挡回执不会收起服务端的盾。
    return observedOffhandUse ? active : bot.usingHeldItem;
  };
  const canHold = () => {
    const body = bot.entity;
    const shield = bot.inventory?.slots?.[45];
    return !ctx.interrupted && Date.now() < deadline && bot.health > 0 &&
      ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension) &&
      body === player && body.onGround && !body.isInWater && !body.isInLava && !body.isInWeb &&
      dryFootCell(bot, body.position).equals(origin) && dryMiningFooting(bot, body.position) && !besideDrop(bot, origin) &&
      shield?.name === 'shield' && Number.isFinite(shield.durabilityUsed) && shield.durabilityUsed < shield.maxDurability &&
      spider.isValid !== false && spider.position && body.position.distanceTo(spider.position) <= SPIDER_PURSUIT_RANGE &&
      hasSingleThreat();
  };
  if (!canHold() || bot.usingHeldItem || serverUsesOffhand()) return;
  let raised = false;
  const aim = () => spider.position.offset(0, (spider.height ?? 0.9) / 2, 0);
  const onBlock = packet => {
    // Java 1.21.1 的 EntityEvent.ATTACK_BLOCKED 是服务端对格挡的确认。
    if (raised && packet.entityStatus === 29 && packet.entityId === bot.entity?.id) {
      ctx.log?.('服务端确认副手盾格挡', {spider: spider.id, health: bot.health});
    }
  };
  try {
    const view = managedNavigationBot(bot.pathfinder);
    if (view) {
      if (bot.pathfinder?.goal) stopPathfinderAndClearGoal(bot.pathfinder);
      if (!await aimView(bot, aim(), {source: 'spider_shield', mode: 'emergency', reason: 'spider_in_melee_range', check: canHold})) return;
    } else await bot.lookAt(aim(), true);
    if (!canHold() || bot.usingHeldItem || serverUsesOffhand()) return;
    bot._client?.on('entity_status', onBlock);
    raised = true;
    bot.activateItem(true);
    ctx.log?.('干地退路受阻，面向普通蜘蛛举副手盾', {spider: spider.id, position: origin});
    while (canHold() && isHolding()) {
      await ctx.sleep(50);
      if (canHold() && isHolding()) {
        if (view) await aimView(bot, aim(), {source: 'spider_shield', check: canHold});
        else await bot.lookAt(aim(), true);
      }
    }
  } catch (error) {
    if (!ctx.interrupted && bot.health > 0) ctx.log?.('未能继续持盾', error.message);
  } finally {
    bot._client?.removeListener('entity_status', onBlock);
    if (raised && bot.entity === player && (bot.usingHeldItem || serverUsesOffhand())) {
      try { bot.deactivateItem(); } catch (error) { ctx.log?.('未能收盾', error.message); }
    }
  }
}

export async function evadeOverworldPursuit(ctx, threat, withdraw, cover, {guardWhenStalled} = {}) {
  const deadline = Date.now() + 26000;
  let stalled = 0;
  let stationary = 0;
  let lastCoverColumn = '';
  while (!ctx.interrupted && ctx.bot.health > 0 && Date.now() < deadline) {
    const target = threat();
    if (!target) {
      await ctx.sleep(600);
      if (ctx.interrupted || ctx.bot.health <= 0) break;
      if (Date.now() < deadline && !threat()) return 'clear';
      continue;
    }
    const start = ctx.bot.entity.position.clone();
    const priorGap = start.distanceTo(target.position);
    const column = start.floored().toString();
    if ((stalled > 0 || ctx.bot.health <= 10) && column !== lastCoverColumn) {
      lastCoverColumn = column;
      if (await cover() && !ctx.interrupted && ctx.bot.health > 0) return 'sheltered';
      if (ctx.interrupted) break;
    }
    await withdraw(target, deadline);
    if (ctx.interrupted || ctx.bot.health <= 0 || !ctx.bot.entity) break;
    const displaced = ctx.bot.entity.position.distanceTo(start);
    const nearest = threat();
    const gap = nearest ? ctx.bot.entity.position.distanceTo(nearest.position) : Infinity;
    stationary = displaced < 0.6 ? stationary + 1 : 0;
    stalled = stationary > 0 || (gap < 7 && gap < priorGap + 0.25) ? stalled + 1 : 0;
    if (stalled >= 3) {
      if (stationary >= 3 && nearest && Date.now() < deadline) await guardWhenStalled?.(nearest, deadline);
      break;
    }
  }
  return ctx.interrupted ? 'cancelled' : 'exposed';
}

const PRIORITIES = Object.freeze({
  low_oxygen: 0,
  end_knockback: 1,
  low_health: 2,
  damage: 3,
  hostile_nearby: 4,
  critical_hunger: 5,
});
const WATER_PROGRESS_WINDOW_MS = 1500;
const URGENT_OXYGEN = 2;
const LOW_OXYGEN = 8;

export function canRunLocalSafety({ botPresent, botReady, health, deathPending, respawnReady }) {
  return Boolean(botPresent && botReady && Number(health) > 0 && (!deathPending || respawnReady));
}

export function shouldInterruptForHunger(food, edibleItem) {
  return Number.isFinite(food) && food <= 8 && Boolean(edibleItem);
}

// 朝门撤离已经在逐格避火、避崖。血量持平时继续走，血量下降或脚下重新遇险时让反射接手。
export function continuingSafeRetreat(bot, startedAtHealth) {
  const body = bot.entity;
  return Number.isFinite(startedAtHealth) && bot.health > 0 && bot.health >= startedAtHealth
    && ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)
    && !body.isInWater && !body.isInLava && (body.onGround || body.velocity?.y > -0.5);
}

export class LocalReflexScheduler {
  constructor({ executor, isReady, run, onCancel = () => {}, idFactory = null,
    readWaterEscape = () => null, now = () => performance.now() }) {
    if (!executor || typeof executor.enqueue !== 'function') throw new TypeError('reflex scheduler requires an executor');
    if (typeof run !== 'function') throw new TypeError('reflex scheduler requires run()');
    this.executor = executor;
    this.isReady = isReady || (() => true);
    this.runReflex = run;
    this.onCancel = onCancel;
    this.idFactory = idFactory || ((event) => `reflex-${event}-${Date.now()}-${Math.random().toString(36).slice(2)}`);
    this.readWaterEscape = readWaterEscape;
    this.now = now;
    this.waterProgress = null;
  }

  sampleWaterEscape() {
    const active = this.executor.active;
    const owner = active?.token;
    const observation = active?.tool === 'swim_out' && owner?.isCurrent?.() && this.readWaterEscape();
    if (!observation) {
      this.waterProgress = null;
      return null;
    }
    const {position, oxygen} = observation;
    if (![position?.x, position?.y, position?.z].every(Number.isFinite)) {
      this.waterProgress = null;
      return {oxygen, progressing: false};
    }
    const now = this.now();
    const previous = this.waterProgress;
    const rise = previous ? position.y - previous.position.y : 0;
    const horizontal = previous ? Math.hypot(position.x - previous.position.x, position.z - previous.position.z) : 0;
    // 向水面上升、保持高度游向岸边、实际回氧都提供进展。下沉不会刷新等待窗口。
    if (previous?.owner !== owner || rise >= 0.35 || (rise >= -0.15 && horizontal >= 0.7) ||
        (Number.isFinite(oxygen) && Number.isFinite(previous.oxygen) && oxygen >= previous.oxygen + 2)) {
      this.waterProgress = {owner, position: {x: position.x, y: position.y, z: position.z}, oxygen, observedAt: now};
    }
    return {oxygen, progressing: now - this.waterProgress.observedAt < WATER_PROGRESS_WINDOW_MS};
  }

  dispatch(event, data = {}) {
    const priority = PRIORITIES[event];
    if (priority === undefined || !this.isReady()) return null;
    if (this.executor.active?.kind === 'safety' && priority >= this.executor.active.priority) return null;
    const water = this.sampleWaterEscape();
    if (water) {
      if (event !== 'low_oxygen') return null;
      const oxygen = Number.isFinite(water.oxygen) ? water.oxygen : data.oxygen;
      if (oxygen > LOW_OXYGEN || (water.progressing && !(oxygen <= URGENT_OXYGEN))) return null;
    }
    const id = this.idFactory(event);
    const interrupted = this.executor.active;
    const queued = this.executor.enqueue({
      id,
      tool: `local_${event}`,
      kind: 'safety',
      priority,
      dedupeKey: `safety:${event}`,
      onCancel: this.onCancel,
      run: async (token) => {
        token.phase = `safety:${event}`;
        return this.runReflex(event, data, token);
      },
    });
    if (queued.accepted && interrupted?.token?.cancelStatus === 'preempted') {
      const previous = interrupted.token.safetyInterruption;
      if (!previous || priority < PRIORITIES[previous.event]) {
        // 把实际危险原因和坐标留在被打断动作的回执里，恢复时不能丢失。
        interrupted.token.safetyInterruption = { ...data, event, safety_action_id: id };
      }
    }
    return queued.accepted ? id : (queued.duplicate ? queued.record?.action_id || null : null);
  }
}
