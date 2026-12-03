import { dryFootCell, dryMiningFooting, reachableDryGround, shelteredNetherEdge } from './dry_footing.js';
import { blazeBehindCover, confirmedBlazeDeath } from './combat_encounter.js';

const xyz = p => ({x: p.x, y: p.y, z: p.z});

export async function observeFortressRoutes(ctx, readSpawner, fortressFloor) {
  const bot = ctx.bot;
  const blazes = () => Object.values(bot.entities || {}).filter(e => e?.name === 'blaze' &&
    e.isValid !== false && e.position && !confirmedBlazeDeath(e));
  let threats = blazes();
  const exposed = feet => threats.some(e => e.isValid !== false && e.position &&
    feet.distanceTo(e.position) <= 48 && !blazeBehindCover(bot, e, feet));
  if (exposed(bot.entity.position)) return {origin: xyz(dryFootCell(bot, bot.entity.position)), exposed: true, targets: []};
  const spawner = readSpawner();
  const {here, points, parents} = await reachableDryGround(ctx, 160, 8, true, false, -Infinity, true, null, true);
  threats = blazes();
  if (exposed(bot.entity.position)) return {origin: xyz(here), exposed: true, targets: []};
  const seen = new Set([here.toString()]);
  const directions = new Map();
  let closest = null;
  let nextYield = performance.now() + 4;
  for (const p of points) {
    if (performance.now() >= nextYield) {
      await new Promise(resolve => setImmediate(resolve));
      if (ctx.interrupted) throw new Error('要塞路口观察已中止');
      threats = blazes();
      if (exposed(bot.entity.position)) return {origin: xyz(here), exposed: true, targets: []};
      nextYield = performance.now() + 4;
    }
    const parent = parents.get(p.toString());
    if (!seen.has(parent.toString()) || !shelteredNetherEdge(bot, here, parent, p, exposed)) continue;
    seen.add(p.toString());
    if (Math.hypot(p.x - here.x, p.z - here.z) < 2 || !dryMiningFooting(bot, p)) continue;
    const sector = Math.round(4 * Math.atan2(p.z - here.z, p.x - here.x) / Math.PI) & 7;
    const before = directions.get(sector);
    if (!before || p.distanceTo(here) > before.distanceTo(here)) directions.set(sector, p);
    if (spawner && (!closest || p.distanceTo(spawner) < closest.distanceTo(spawner))) closest = p;
  }
  const cells = [...directions.values()];
  if (closest && !cells.some(p => p.equals(closest))) cells.push(closest);
  // 异步扫描期间射手可能换位。发布目标前再验证一次沿父节点的全部遮挡。
  const safeRoute = target => {
    while (!target.equals(here)) {
      const parent = parents.get(target.toString());
      if (!parent || !shelteredNetherEdge(bot, here, parent, target, exposed)) return false;
      target = parent;
    }
    return true;
  };
  return {origin: xyz(here), spawner: spawner ? xyz(spawner) : null,
    targets: cells.filter(safeRoute).map(p => ({position: xyz(p), fortress_floor: fortressFloor(bot, p)}))};
}
