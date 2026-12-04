import {reachableDryGround} from './dry_footing.js';

const WANDER_HISTORY_MS = 300000;

function edgeKey(from, to) {
  return `${from}>${to}`;
}

function edgeTerrain(bot, from, to) {
  return [from, to].flatMap(cell => [-1, 0, 1, 2].map(dy => {
    const block = bot.blockAt(cell.offset(0, dy, 0), false);
    return block?.stateId ?? block?.name ?? null;
  }));
}

export class IdleWanderHistory {
  bot = null;
  dimension = '';
  visited = new Map();
  failed = new Map();

  async choose(ctx, nearDanger, now = Date.now()) {
    const {bot} = ctx;
    const dimension = String(bot.game?.dimension).replace(/^minecraft:/, '');
    if (this.bot !== bot || this.dimension !== dimension) {
      this.bot = bot;
      this.dimension = dimension;
      this.visited.clear();
      this.failed.clear();
    }
    for (const [key, entry] of this.visited) if (entry.expires <= now) this.visited.delete(key);
    for (const [key, entry] of this.failed) if (entry.expires <= now) this.failed.delete(key);
    const allowStep = (from, to) => {
      const key = edgeKey(from, to);
      const failure = this.failed.get(key);
      if (!failure) return true;
      if (edgeTerrain(bot, from, to).every((state, i) => failure.terrain[i] === state)) return false;
      this.failed.delete(key);
      return true;
    };
    const {here, points, parents} = await reachableDryGround(ctx, 192, 8, dimension === 'the_nether',
      false, -Infinity, false, null, true, {allowStep});
    const recentlyVisited = [...this.visited.values()];
    const target = points.findLast(p => {
      const distance = Math.hypot(p.x - here.x, p.z - here.z);
      return distance >= 3 && distance <= 8 && !nearDanger(p) && !recentlyVisited.some(({cell}) =>
        Math.abs(p.y - cell.y) <= 1 && Math.hypot(p.x - cell.x, p.z - cell.z) <= 2);
    });
    if (target && bot.entity.onGround) this.visit(here, now);
    return {target, parents, dimension};
  }

  visit(cell, now = Date.now()) {
    this.visited.set(cell.toString(), {cell, expires: now + WANDER_HISTORY_MS});
  }

  observeStep(from, to, status, now = Date.now()) {
    if (status === 'reached') this.visit(to, now);
    if (status === 'unreachable') this.failed.set(edgeKey(from, to),
      {terrain: edgeTerrain(this.bot, from, to), expires: now + WANDER_HISTORY_MS});
  }
}
