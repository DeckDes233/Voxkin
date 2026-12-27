import { assessCombatEncounter, combatEquipment, evaluateEncounterStep } from './combat_encounter.js';

const POLL_MS = 50;
const TARGET_HOLD_MS = 750;
const MAX_APPROACH_ATTEMPTS = 3;
const MAX_ATTACK_ATTEMPTS = 20;
const ATTACK_BUDGET_MS = 30000;
const MELEE_REACH = 3;
const attackClocks = new WeakMap();

function vanillaAttackSpeed(name) {
  if (name?.endsWith('_sword')) return 1.6;
  if (name?.endsWith('_axe')) {
    if (name === 'wooden_axe' || name === 'stone_axe') return 0.8;
    return name === 'iron_axe' ? 0.9 : 1;
  }
  if (name?.endsWith('_pickaxe')) return 1.2;
  if (name?.endsWith('_shovel')) return 1;
  if (name?.endsWith('_hoe')) return ({ wooden_hoe: 1, golden_hoe: 1, stone_hoe: 2, iron_hoe: 3 })[name] ?? 4;
  if (name === 'trident') return 1.1;
  if (name === 'mace') return 0.6;
  return 4;
}

export function meleeCooldownMs(bot) {
  const attributes = bot.entity?.attributes;
  const entry = attributes?.[bot.registry?.attributesByName?.attackSpeed?.resource] ??
    attributes?.['generic.attack_speed'] ?? attributes?.['minecraft:generic.attack_speed'] ??
    attributes?.attack_speed ?? attributes?.['minecraft:attack_speed'];
  const fallback = vanillaAttackSpeed(bot.heldItem?.name);
  if (!Number.isFinite(entry?.value)) return Math.ceil(1000 / fallback / POLL_MS) * POLL_MS;
  let base = entry.value;
  let baseMultiplier = 1;
  let multiplier = 1;
  for (const modifier of entry.modifiers ?? []) {
    if (!Number.isFinite(modifier.amount)) continue;
    if (modifier.operation === 0) base += modifier.amount;
    if (modifier.operation === 1) baseMultiplier += modifier.amount;
    if (modifier.operation === 2) multiplier *= 1 + modifier.amount;
  }
  const speed = Math.min(1024, base * baseMultiplier * multiplier);
  return speed > 0 ? Math.ceil(1000 / speed / POLL_MS) * POLL_MS : Infinity;
}

function targetBounds(target) {
  const defaultSize = target.name === 'iron_golem' ? [1.4, 2.7] : [0.6, 1.8];
  return [target.width > 0 ? target.width : defaultSize[0], target.height > 0 ? target.height : defaultSize[1]];
}

function nearestHitboxPoint(eye, target) {
  const [width, height] = targetBounds(target);
  const { x, y, z } = target.position;
  return target.position.offset(
    Math.max(-width / 2, Math.min(width / 2, eye.x - x)),
    Math.max(0, Math.min(height, eye.y - y)),
    Math.max(-width / 2, Math.min(width / 2, eye.z - z)),
  );
}

export function eyeToTargetAabbDistance(bot, target, eyeHeight = bot.entity?.eyeHeight ?? 1.62) {
  if (!bot.entity?.position || !target?.position) return Infinity;
  const eye = bot.entity.position.offset(0, eyeHeight, 0);
  return eye.distanceTo(nearestHitboxPoint(eye, target));
}

export function meleeAim(bot, target, { reach = MELEE_REACH, eyeHeight = bot.entity?.eyeHeight ?? 1.62, point } = {}) {
  if (!bot.entity?.position || !target?.position || target.isValid === false) return null;
  const eye = bot.entity.position.offset(0, eyeHeight, 0);
  const edge = nearestHitboxPoint(eye, target);
  if (eye.distanceTo(edge) > reach) return null;
  const [, height] = targetBounds(target);
  const candidates = point ? [point] : [target.position.offset(0, height * 0.7, 0),
    target.position.offset(0, height * 0.35, 0), edge];
  if (!bot.world?.raycast) return null;
  return candidates.find(aim => {
    const ray = aim.minus(eye), length = ray.norm();
    return !length || !bot.world.raycast(eye, ray.scaled(1 / length), length);
  }) ?? null;
}

export class CombatSession {
  constructor(ctx, target) {
    this.ctx = ctx;
    this.bot = ctx.bot;
    this.player = this.bot.entity;
    this.dimension = this.bot.game?.dimension;
    this.startHealth = this.bot.health;
    this.damageTaken = 0;
    this.requested = target;
    this.records = new Map();
    this.closed = false;
    this.clock = attackClocks.get(this.player) ?? { attackAt: -Infinity, equipAt: -Infinity };
    if (this.player) attackClocks.set(this.player, this.clock);
    this.watch(target);
    this.onHurt = (entity, source) => {
      if (!this.current) return;
      if (entity === this.player) this.damageTaken++;
      if (entity !== this.target || !this.present()) return;
      this.record.damage_observed++;
      if (source === this.player && this.record.attack_attempts > 0) {
        this.record.damage_attributed++;
        this.lastAttributedHitAt = this.now();
      }
    };
    this.onDeath = entity => {
      if (!this.current || entity !== this.target || this.record.lost_contact ||
          (this.bot.entities && this.bot.entities[entity.id] !== entity)) return;
      this.record.death_evidence = 'entity_dead';
    };
    this.onGone = entity => {
      if (!this.current || entity !== this.target) return;
      this.record.lost_contact = true;
    };
    this.onExit = () => this.close();
    this.signal = ctx.actionToken?.signal;
    this.signal?.addEventListener('abort', this.onExit, { once: true });
    this.bot.on?.('entityHurt', this.onHurt);
    this.bot.on?.('entityDead', this.onDeath);
    this.bot.on?.('entityGone', this.onGone);
    for (const event of ['respawn', 'death', 'end']) this.bot.on?.(event, this.onExit);
  }

  get current() {
    return !this.closed && !this.ctx.interrupted && !this.ctx.actionToken?.cancelled &&
      this.ctx.actionToken?.isCurrent?.() !== false &&
      this.ctx.bot === this.bot && this.bot.entity === this.player && this.bot.game?.dimension === this.dimension;
  }

  now() {
    return this.ctx.combatNow?.() ?? performance.now();
  }

  watch(target) {
    this.target = target;
    this.selectedAt = this.now();
    this.lastAttributedHitAt = -Infinity;
    if (!this.records.has(target)) {
      this.records.set(target, { entity_id: target.id, name: target.name, attack_attempts: 0,
        melee_attempts: 0, ranged_attempts: 0, damage_observed: 0, damage_attributed: 0,
        death_evidence: null, lost_contact: false });
    }
    this.record = this.records.get(target);
  }

  present() {
    return this.target.position && this.target.isValid !== false && !this.record.lost_contact &&
      (!this.bot.entities || this.bot.entities[this.target.id] === this.target);
  }

  close() {
    if (this.closed) return;
    this.closed = true;
    this.bot.removeListener?.('entityHurt', this.onHurt);
    this.bot.removeListener?.('entityDead', this.onDeath);
    this.bot.removeListener?.('entityGone', this.onGone);
    this.signal?.removeEventListener('abort', this.onExit);
    for (const event of ['respawn', 'death', 'end']) this.bot.removeListener?.(event, this.onExit);
  }

  updateEquippedWeapon() {
    const item = this.bot.heldItem;
    const key = `${item?.name ?? ''}:${this.bot.quickBarSlot ?? item?.slot ?? ''}`;
    if (this.clock.weapon !== undefined && this.clock.weapon !== key) {
      this.clock.equipAt = this.now();
      this.clock.equipCooldown = Math.ceil(1000 / vanillaAttackSpeed(item?.name) / POLL_MS) * POLL_MS;
    }
    this.clock.weapon = key;
  }

  async equipWeapon(equip = this.ctx.equipWeapon) {
    if (!this.current) return false;
    this.updateEquippedWeapon();
    await equip?.();
    if (!this.current) return false;
    this.updateEquippedWeapon();
    return true;
  }

  meleeRemaining() {
    this.updateEquippedWeapon();
    const cooldown = meleeCooldownMs(this.bot);
    if (!Number.isFinite(cooldown)) return Infinity;
    return Math.max(0, this.clock.attackAt + cooldown - this.now(),
      this.clock.equipAt + (this.clock.equipCooldown ?? 0) - this.now());
  }

  async waitForMelee(valid = () => true) {
    const deadline = this.now() + 2500;
    for (let sample = 0; sample < 50 && this.current && this.present() && !this.record.death_evidence && valid(); sample++) {
      const remaining = this.meleeRemaining();
      if (remaining === 0) return true;
      if (!Number.isFinite(remaining) || this.now() >= deadline) return false;
      await this.ctx.sleep(Math.min(POLL_MS, remaining));
    }
    return false;
  }

  async lookAt(point) {
    const check = () => this.current && this.present() && !this.record.death_evidence;
    if (!point || !check()) return false;
    if (this.ctx.combatLookAt) return Boolean(await this.ctx.combatLookAt(point, check)) && check();
    if (typeof this.bot.lookAt !== 'function') return false;
    await this.bot.lookAt(point, true);
    return check();
  }

  async melee({ aim = () => meleeAim(this.bot, this.target), valid = () => true, shield = false, part } = {}) {
    const record = this.record;
    const ready = () => this.current && this.record === record && this.present() && !record.death_evidence && valid();
    if (!ready() || this.meleeRemaining() > 0) return false;
    const point = aim();
    if (!point || !await this.lookAt(point) || !ready()) return false;
    const updatedAim = aim();
    if (!updatedAim || point.distanceTo(updatedAim) > 0.15) return false;
    const blocking = this.bot.usingHeldItem && this.bot.inventory?.slots?.[45]?.name === 'shield';
    if (this.bot.usingHeldItem && !blocking) return false;
    if (blocking) this.bot.deactivateItem();
    try {
      this.clock.attackAt = this.now();
      record.attack_attempts++;
      record.melee_attempts++;
      this.bot.attack(part ?? this.target);
      return true;
    } finally {
      if ((blocking || shield) && this.current && this.bot.inventory?.slots?.[45]?.name === 'shield') this.bot.activateItem(true);
    }
  }

  async ranged(guardedAim) {
    if (!this.current || !this.present() || this.record.death_evidence || !this.ctx.shootAt) return false;
    const record = this.record;
    const shot = await this.ctx.shootAt(this.target, guardedAim);
    if (shot) {
      record.attack_attempts++;
      record.ranged_attempts++;
    }
    this.updateEquippedWeapon();
    return Boolean(shot);
  }

  outcome(reason, detail, extra = {}) {
    const records = [...this.records.values()].map(record => ({ ...record }));
    const deaths = records.filter(record => record.death_evidence);
    const requestedDeath = Boolean(this.records.get(this.requested)?.death_evidence);
    const swings = records.reduce((total, record) => total + record.attack_attempts, 0);
    const status = reason === 'combat_cancelled' ? 'cancelled' :
      requestedDeath ? 'succeeded' : reason === 'target_lost' && swings ? 'unknown' :
        records.some(record => record.damage_attributed || record.death_evidence) ? 'partial' : 'failed';
    return { status, reason, detail, started: true, killed: requestedDeath, swings,
      lostContact: reason === 'target_lost' || reason === 'contact_lost', observed: { combat: {
        requested_target_id: this.requested.id, target_id: this.target.id, targets: records,
        health_before: this.startHealth ?? null, health_after: this.bot.health ?? null, hurt_events: this.damageTaken,
        ...(extra.retreat === undefined ? {} : { retreat_confirmed: extra.retreat }),
      } }, effects: { target_deaths: deaths.map(record => ({ entity_id: record.entity_id, evidence: record.death_evidence })) } };
  }
}

export async function runCombatSession(ctx, target, {
  allowTargetSwitch = false, encounterRadius = 16, emergencyHunt = false, dryDefense = false, contactOnly = false,
} = {}) {
  const session = new CombatSession(ctx, target);
  const bot = ctx.bot;
  const label = current => ctx.blockLabel?.(current.name) ?? current.name;
  const finish = (reason, detail, extra) => session.outcome(reason, detail, extra);
  const deadline = session.now() + ATTACK_BUDGET_MS;
  const healthFloor = emergencyHunt && !allowTargetSwitch ? 2 : 4;
  let approaches = 0;
  const encounterFacts = () => ({
    entities: bot.entities, origin: bot.entity.position, registry: bot.registry, health: bot.health,
    requestedTarget: target, currentTarget: session.target, radius: encounterRadius, equipment: combatEquipment(bot),
    behindFloor: entity => ctx.isSpiderThreat?.(entity) === false || ctx.hostileBehindCover?.(entity, emergencyHunt),
    allowTargetSwitch: allowTargetSwitch && session.now() >= Math.max(session.selectedAt + TARGET_HOLD_MS,
      session.lastAttributedHitAt + Math.min(meleeCooldownMs(bot), 1250)),
    retreat: threat => session.current ? ctx.retreatFrom?.(threat) : false,
  });
  const encounterStep = () => evaluateEncounterStep(encounterFacts());
  const terminal = () => {
    if (!session.current) return finish('combat_cancelled', '战斗已中断');
    if (session.record.death_evidence) return finish(session.target === target ? 'target_death_observed' : 'alternate_target_death_observed',
      `确认${label(session.target)}死亡${session.target === target ? '' : `，原目标${label(target)}尚未确认死亡`}`);
    if (!session.present()) {
      session.record.lost_contact = true;
      return finish('target_lost', `与${label(session.target)}失联，死亡未确认`);
    }
    if (!Number.isFinite(bot.health) || bot.health <= healthFloor) return finish('low_health', '生命值不足或未知，停止交战');
    return null;
  };
  const assess = async () => {
    const decision = await encounterStep();
    const end = terminal();
    if (end) return { end };
    if (decision.status === 'retreated') return { end: finish('combat_retreat',
      `${decision.encounter.retreat_reason}，${decision.moved_away ? '已拉开距离' : '后撤未确认'}`,
      { retreat: decision.moved_away }) };
    if (!decision.switched || !decision.target || session.records.get(decision.target)?.death_evidence) return {};
    ctx.log?.('群怪威胁变化，切换目标', `${label(session.target)} → ${label(decision.target)}`);
    session.watch(decision.target);
    approaches = 0;
    return { switched: true };
  };
  try {
    const start = terminal();
    if (start) return start;
    if (!await session.equipWeapon()) return finish('combat_cancelled', '战斗已中断');
    for (let steps = 0; steps < ATTACK_BUDGET_MS / POLL_MS && session.now() < deadline; steps++) {
      const end = terminal();
      if (end) return end;
      if ([...session.records.values()].reduce((count, record) => count + record.attack_attempts, 0) >= MAX_ATTACK_ATTEMPTS) break;
      const decision = await assess();
      if (decision.end) return decision.end;
      const current = session.target;
      const aim = meleeAim(bot, current);
      if (!aim && contactOnly) return finish('contact_lost', `超过${label(current)}的近战距离，或视线受阻`);
      const distance = bot.entity.position.distanceTo(current.position);
      const airborne = current.name === 'phantom' || current.position.y - bot.entity.position.y > 2.5;
      if (!contactOnly && !aim && !['enderman', 'breeze'].includes(current.name) &&
          distance > (airborne ? 3.5 : 6) && ctx.findRangedWeapon?.()) {
        if (await session.ranged()) continue;
        const afterShot = terminal();
        if (afterShot) return afterShot;
      }
      if (!aim) {
        if (airborne) {
          await ctx.sleep(POLL_MS);
          continue;
        }
        if (approaches++ >= MAX_APPROACH_ATTEMPTS || !ctx.approach) return finish('target_unreachable', '接敌次数达到上限，停止追击');
        const start = bot.entity.position.clone();
        const reached = await ctx.approach(current, { timeoutMs: Math.max(1, Math.min(12000, deadline - session.now())),
          verify: () => Boolean(meleeAim(bot, current)) });
        const afterApproach = terminal();
        if (afterApproach) return afterApproach;
        if (!reached && dryDefense) {
          const moved = await ctx.retreatFrom?.(current);
          return terminal() ?? finish('target_unreachable', moved ? '干地上无法接敌，已撤离' : '干地路线受阻，停止追击', { retreat: Boolean(moved) });
        }
        if (!reached && bot.entity.position.distanceTo(start) < 0.75) return finish('target_unreachable', '没有找到可达的接敌路线');
        continue;
      }
      if (session.clock.weapon !== undefined && /^(bow|crossbow):/.test(session.clock.weapon)) {
        if (!await session.equipWeapon()) return finish('combat_cancelled', '战斗已中断');
      }
      if (await session.melee({ valid: () => bot.health > healthFloor && !assessCombatEncounter(encounterFacts()).should_retreat })) approaches = 0;
      await ctx.sleep(POLL_MS);
    }
    return terminal() ?? finish('combat_budget_exhausted', `本轮战斗结束，${label(session.target)}死亡未确认`);
  } catch (error) {
    if (!session.current || error?.name === 'AbortError') return finish('combat_cancelled', '战斗已中断');
    const { observed, effects } = finish('combat_failed', '战斗执行失败');
    error.data = { ...error.data, observed, effects };
    throw error;
  } finally {
    session.close();
  }
}
