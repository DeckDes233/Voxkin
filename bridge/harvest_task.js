const FAILED_EDGE_TTL = 90_000;
const MAX_FAILURES = 128;
const failureByWorld = new Map();
const failureByBot = new WeakMap();

const point = p => p ? { x: Math.floor(p.x), y: Math.floor(p.y), z: Math.floor(p.z) } : null;
const keyOf = p => `${p.x},${p.y},${p.z}`;

function scopedFailures(ctx) {
  const identity = ctx.worldId;
  if (!identity) {
    const bot = ctx.bot;
    let scope = failureByBot.get(bot);
    if (!scope || scope.world !== bot.world || scope.session !== ctx.sessionId) {
      scope = { world: bot.world, session: ctx.sessionId, entries: new Map() };
      failureByBot.set(bot, scope);
    }
    return scope.entries;
  }
  if (!failureByWorld.has(identity)) {
    if (failureByWorld.size >= 8) failureByWorld.delete(failureByWorld.keys().next().value);
    failureByWorld.set(identity, new Map());
  }
  return failureByWorld.get(identity);
}

function itemOf(entity) {
  try { return entity.getDroppedItem?.(); } catch { return null; }
}

export class HarvestTask {
  constructor(ctx, kind) {
    this.ctx = ctx;
    this.bot = ctx.bot;
    this.kind = kind;
    this.world = ctx.bot.world;
    this.client = ctx.bot._client;
    this.sessionId = ctx.sessionId;
    this.dimension = ctx.bot.game?.dimension;
    this.entity = ctx.bot.entity;
    this.origin = point(this.entity?.position);
    this.failures = scopedFailures(ctx);
    this.localFailures = new Map();
    this.processed = new Map();
    this.numProcessed = 0;
    this.drops = new Map();
    this.old = new Set(Object.values(this.bot.entities || {}));
    this.start = new Map();
    this.inventory = new Map();
    this.position = this.origin;
    this.target = null;
    this.stepCount = 0;
    this.active = true;
    this.onDrop = entity => this.noteDrop(entity);
    this.onCollect = (collector, entity) => {
      if (!this.current() || !entity) return;
      const entry = this.noteDrop(entity);
      if (entry && !entry.collector) entry.collector = collector === this.entity ? 'bot' : 'other';
    };
    this.onBlock = packet => {
      if (this.current()) this.recordServerBlock(packet.location, packet.type);
    };
    this.onBlocks = packet => {
      const base = packet.chunkCoordinates;
      if (!base || !this.current()) return;
      for (const record of packet.records) {
        if (!Number.isInteger(record)) continue;
        this.recordServerBlock({x: base.x * 16 + ((record >> 8) & 15), y: base.y * 16 + (record & 15),
          z: base.z * 16 + ((record >> 4) & 15)}, record >> 12);
      }
    };
    this.bot.on?.('itemDrop', this.onDrop);
    this.bot.on?.('playerCollect', this.onCollect);
    this.client?.on?.('block_change', this.onBlock);
    this.client?.on?.('multi_block_change', this.onBlocks);
  }

  identityCurrent() {
    return this.ctx.bot === this.bot && this.ctx.sessionId === this.sessionId &&
      this.bot.entity === this.entity && this.bot.world === this.world && this.bot._client === this.client &&
      this.bot.game?.dimension === this.dimension && (this.ctx.sameWorldSession?.() ?? true) &&
      !['dead', 'disconnected'].includes(this.ctx.actionToken?.cancelStatus);
  }

  current() {
    return this.active && this.identityCurrent() && !this.ctx.interrupted && !this.ctx.actionToken?.cancelled &&
      (this.ctx.actionToken?.isCurrent?.() ?? true);
  }

  close() {
    this.active = false;
    this.bot.removeListener?.('itemDrop', this.onDrop);
    this.bot.removeListener?.('playerCollect', this.onCollect);
    this.client?.removeListener?.('block_change', this.onBlock);
    this.client?.removeListener?.('multi_block_change', this.onBlocks);
  }

  require(names, count, mode = 'inventory_total') {
    this.target = { names, count, mode };
    for (const name of names) this.watch(name);
    return this.target;
  }

  watch(name) {
    if (name && !this.start.has(name) && this.identityCurrent() && typeof this.ctx.countItem === 'function') {
      const count = this.ctx.countItem(name);
      this.start.set(name, count);
      this.inventory.set(name, count);
    }
  }

  checkpointInventory() {
    if (!this.identityCurrent()) return false;
    this.position = point(this.entity.position);
    for (const name of this.start.keys()) this.inventory.set(name, this.ctx.countItem(name));
    return true;
  }

  beginBlock(block, items) {
    if (!block.position) return null;
    for (const item of items) this.watch(item);
    const position = point(block.position);
    const entry = { position, stand: point(this.entity.position), block: block.name, items,
      state: block.stateId, at: Date.now(), attempted: true, observed: false, confirmed: false };
    this.processed.set(keyOf(position), entry);
    this.numProcessed += 1;
    if (this.processed.size > 64) this.processed.delete(this.processed.keys().next().value);
    return entry;
  }

  recordServerBlock(position, state) {
    if (!position || !Number.isInteger(state)) return;
    const entry = this.processed.get(keyOf(position));
    const block = this.bot.registry?.blocksByStateId?.[state];
    if (entry && (state === 0 || block && block.name !== entry.block)) entry.confirmed = true;
  }

  noteDrop(entity) {
    if (!this.current() || !entity.position) return null;
    const known = this.drops.get(entity);
    if (known) return known;
    const item = itemOf(entity);
    if (!item?.name || !this.start.has(item.name)) return null;
    const old = this.old.has(entity);
    const opening = !old && [...this.processed.values()].reverse().find(block => block.items.includes(item.name) &&
      Date.now() - block.at <= 30_000 && Math.hypot(entity.position.x - block.position.x - 0.5,
        entity.position.y - block.position.y - 0.5, entity.position.z - block.position.z - 0.5) <= 1.75);
    const entry = { entity_id: entity.id, item: item.name, count: item.count ?? 1,
      origin: old ? 'preexisting' : opening ? 'near_harvest_attempt' : 'unattributed', block: opening?.position || null,
      opening };
    this.drops.set(entity, entry);
    if (this.drops.size > 96) this.drops.delete(this.drops.keys().next().value);
    return entry;
  }

  terrainKey(position, dx, dz) {
    const origin = this.entity?.position;
    if (!origin?.offset || typeof this.bot.blockAt !== 'function') return null;
    const sample = (x, y, z) => {
      const block = this.bot.blockAt(origin.offset(position.x + x - origin.x, position.y + y - origin.y,
        position.z + z - origin.z), false);
      return block?.stateId ?? block?.name ?? '?';
    };
    const terrain = [[0, 0, 0], [0, -1, 0], [dx, -1, dz], [dx, 0, dz], [dx, 1, dz], [dx, 2, dz], [2 * dx, 0, 2 * dz],
      [dx - dz, 0, dz + dx], [dx + dz, 0, dz - dx]].map(p => sample(...p));
    const tools = [...new Set((this.bot.inventory?.items?.() || []).filter(item => /_(pickaxe|axe|shovel|hoe)$/.test(item.name) &&
      (item.maxDurability ?? 2) - (item.durabilityUsed ?? 0) > 0).map(item => item.name))].sort();
    return JSON.stringify({ terrain, tools });
  }

  edgeKey(position, direction) {
    return `${this.dimension}:${this.kind}:${this.policy || ''}:${keyOf(position)}:${direction.name}`;
  }

  failedEdge(position, direction, reason) {
    const edge = this.edgeKey(position, direction);
    const conditions = this.terrainKey(position, direction.x, direction.z);
    const entry = { position: point(position), direction: direction.name, reason, conditions, at: Date.now() };
    this.remember(edge, entry);
  }

  blocked(position, direction) {
    const key = this.edgeKey(position, direction);
    const entry = this.localFailures.get(key) || this.failures.get(key);
    return Boolean(entry && Date.now() - entry.at < FAILED_EDGE_TTL &&
      entry.conditions === this.terrainKey(position, direction.x, direction.z));
  }

  siteKey(stand, target) {
    return `${this.dimension}:${this.kind}:${this.policy || ''}:${keyOf(stand)}:${keyOf(target)}`;
  }

  siteConditions(stand, target) {
    const origin = this.terrainKey(stand, 0, 1);
    const destination = this.terrainKey(target, 0, 1);
    return origin && destination && `${origin}:${destination}`;
  }

  failedSite(target, reason) {
    const stand = point(this.entity.position);
    const position = point(target);
    this.remember(this.siteKey(stand, position), { position, stand, reason,
      conditions: this.siteConditions(stand, position), at: Date.now() });
  }

  blockedSite(target) {
    const stand = point(this.entity.position);
    const position = point(target);
    const key = this.siteKey(stand, position);
    const entry = this.localFailures.get(key) || this.failures.get(key);
    if (!entry || Date.now() - entry.at >= FAILED_EDGE_TTL || entry.conditions !== this.siteConditions(stand, position)) return false;
    this.localFailures.set(key, entry);
    return true;
  }

  remember(key, entry) {
    this.localFailures.delete(key);
    this.localFailures.set(key, entry);
    if (this.localFailures.size > MAX_FAILURES) this.localFailures.delete(this.localFailures.keys().next().value);
    if (entry.conditions != null) {
      this.failures.delete(key);
      this.failures.set(key, entry);
      if (this.failures.size > MAX_FAILURES) this.failures.delete(this.failures.keys().next().value);
    }
  }

  receipt(reason) {
    const readingCurrent = this.checkpointInventory();
    const inventory = Object.fromEntries(this.inventory), net = {}, attributed = {}, old = {};
    const drops = [...this.drops.values()].map(({opening, ...drop}) => ({ ...drop,
      block_change_confirmed: Boolean(opening?.confirmed),
    }));
    for (const [name, start] of this.start) {
      net[name] = inventory[name] - start;
      let remaining = Math.max(0, net[name]);
      for (const drop of drops.filter(entry => entry.item === name && entry.collector === 'bot')) {
        const count = Math.min(remaining, drop.count);
        remaining -= count;
        const recorded = drop.origin === 'near_harvest_attempt' && drop.block_change_confirmed
          ? attributed : drop.origin === 'preexisting' ? old : null;
        if (recorded && count > 0) recorded[name] = (recorded[name] ?? 0) + count;
      }
    }
    const position = this.position;
    const inventoryStart = Object.fromEntries(this.start);
    const failed = [...this.localFailures.values()].slice(-16);
    const processed = [...this.processed.values()].slice(-16).map(({ at, ...entry }) => entry);
    return {
      reason,
      observed: { origin: this.origin, position, dimension: this.dimension, inventory_start: inventoryStart, inventory,
        inventory_current: readingCurrent,
        attempted_blocks: this.numProcessed, processed, drops: drops.slice(-24) },
      effects: { inventory_net: net, collected_near_mined_blocks: attributed, collected_preexisting: old, tunnel_steps: this.stepCount },
      continuation: { world_id: this.ctx.worldId ?? null, dimension: this.dimension, position, requirement: this.target, failed },
    };
  }
}

export async function executeHarvest(ctx, kind, work) {
  if (ctx.harvestTask || !ctx.bot?.entity) return work(ctx);
  const task = new HarvestTask(ctx, kind);
  const scoped = Object.assign(Object.create(ctx), { harvestTask: task });
  try {
    const result = await work(scoped);
    if (!result || typeof result !== 'object') return result;
    if (!task.identityCurrent()) {
      return { status: 'unknown', detail: '采集期间世界或会话发生变化，需重新核对旧动作效果。',
        data: task.receipt('harvest_session_changed') };
    }
    const {reason, observed, effects, continuation, data, ...outcome} = result;
    const evidence = task.receipt(data?.reason ?? reason ?? 'harvest_observed');
    return { ...outcome, data: {
      ...data, ...evidence,
      observed: { ...evidence.observed, ...observed, ...data?.observed },
      effects: { ...evidence.effects, ...effects, ...data?.effects },
      continuation: { ...evidence.continuation, ...continuation, ...data?.continuation },
    } };
  } catch (error) {
    const sameSession = task.identityCurrent();
    const evidence = task.receipt(sameSession ? error.data?.reason ?? 'harvest_interrupted' : 'harvest_session_changed');
    const counts = Object.values(evidence.effects.inventory_net);
    // 路上可先拾取物品，再因资源耗尽或受阻停止。
    if (!sameSession || task.numProcessed || task.localFailures.size || task.stepCount || counts.some(count => count !== 0)) {
      error.data = sameSession ? {...evidence, ...error.data} : evidence;
      if (!sameSession) error.status = 'unknown';
      if (!ctx.interrupted && !ctx.actionToken?.cancelled && !error.code && !error.status &&
          (task.stepCount || counts.some(count => count > 0))) {
        error.status = 'partial';
      }
    }
    throw error;
  } finally {
    task.close();
  }
}
