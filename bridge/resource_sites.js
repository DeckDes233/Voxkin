import {dryMiningFooting} from './dry_footing.js';
import {surfaceSkyLight} from './water_escape.js';
import {findObservedBlocks} from './loaded_block_scan.js';
import {HOSTILE_MOBS} from './combat_encounter.js';
import {findGravelWorksite} from './mining_site.js';
import {discardableJunkStacks} from './inventory_cleanup.js';

const observedSites = new WeakMap();
const netherFoodSites = new WeakMap();
const fieldGear = new Set(['iron_sword', 'diamond_sword', 'netherite_sword', 'shield', 'stone_pickaxe',
  'iron_pickaxe', 'diamond_pickaxe', 'netherite_pickaxe', 'furnace', 'crafting_table']);

export function droppedItemName(entity) {
  try {
    return entity?.getDroppedItem?.()?.name || '';
  } catch {
    return '';
  }
}

export function collectedEntityLabel(entity) {
  if (entity?.name === 'experience_orb') return '经验球';
  const item = droppedItemName(entity);
  if (item) return item;
  const id = Number.isInteger(entity?.id) ? ` #${entity.id}` : '';
  return `${entity?.name || '未识别实体'}${id}`;
}

function observeNetherFood(bot, origin, sessionId) {
  const previous = netherFoodSites.get(bot);
  const now = performance.now();
  if (previous && previous.sessionId === sessionId && previous.world === bot.world && now - previous.at < 12000 &&
      previous.origin.distanceTo(origin) < 5 && Object.entries(previous.positions).every(([name, position]) =>
        bot.blockAt?.(position, false)?.name === name)) return previous.sites;
  const positions = {};
  const sites = {};
  for (const name of ['red_mushroom', 'brown_mushroom', 'crimson_stem', 'warped_stem']) {
    const entry = bot.registry?.blocksByName?.[name];
    if (!entry) continue;
    const [position] = findObservedBlocks(bot, [entry], 64, 1);
    if (position) {
      positions[name] = position;
      sites[name] = {x: position.x, y: position.y, z: position.z};
    }
  }
  netherFoodSites.set(bot, {world: bot.world, origin: origin.clone(), sessionId, at: now, positions, sites});
  return sites;
}

function candidatePositions(bot, origin, sessionId) {
  const now = performance.now();
  const previous = sessionId && observedSites.get(bot);
  if (previous && previous.sessionId === sessionId && previous.dimension === bot.game.dimension && previous.world === bot.world
      && now - previous.at < 2000 && Math.hypot(origin.x - previous.x, origin.y - previous.y, origin.z - previous.z) < 4) {
    return previous.positions;
  }
  const blocks = Object.values(bot.registry?.blocksByName || {})
    .filter(b => b.name === 'bell' || b.name === 'hay_block' || b.name === 'chest' || b.name === 'nether_portal' || /_bed$/.test(b.name));
  const positions = findObservedBlocks(bot, blocks, 32, 64);
  if (sessionId) observedSites.set(bot, { sessionId, dimension: bot.game.dimension, world: bot.world, at: now,
    x: origin.x, y: origin.y, z: origin.z, positions });
  return positions;
}

// 状态广播共用候选坐标，每次重读方块、占用状态与实体。技能调用仍直接搜索。
export function inspectResourceSites(bot, shelter = null, sessionId = null) {
  const result = { beds: [], hay: [], chests: [], golems: [], village_evidence: false };
  const origin = bot?.entity?.position;
  if (origin && bot.health >= 14 && bot.entity.onGround && !bot.entity.isInWater && !bot.usingHeldItem) {
    const junk = discardableJunkStacks(bot);
    if (junk.length && dryMiningFooting(bot, origin)) result.discardable_junk = [...new Set(junk.map(item => item.name))];
  }
  if (origin && ['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension) && bot.food < 18 && bot.findBlocks) {
    result.nether_food = observeNetherFood(bot, origin, sessionId);
    return result;
  }
  if (!origin || !['overworld', 'minecraft:overworld'].includes(bot.game?.dimension)) {
    if (bot) observedSites.delete(bot);
    return result;
  }
  const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
  const items = bot.inventory?.items?.() ?? [];
  if (bot.world?.raycast && items.some(item => item.name === 'gravel' && item.count > 0) &&
      items.filter(item => item.name === 'flint').reduce((total, item) => total + item.count, 0) < 16) {
    const site = findGravelWorksite(bot);
    result.gravel_worksite = site ? {x: site.position.x, y: site.position.y, z: site.position.z, kind: site.kind} : null;
  }
  const carryingBucket = items.some(item => item.name === 'bucket');
  if (bot.time?.isDay && items.some(item => item.name === 'oak_sapling') && dryMiningFooting(bot, origin)) {
    const feet = origin.floored();
    for (const [dx, dz] of [[2, 0], [-2, 0], [0, 2], [0, -2]]) {
      const at = feet.offset(dx, 0, dz);
      const soil = bot.blockAt(at.offset(0, -1, 0));
      if (!['dirt', 'grass_block'].includes(soil?.name) || (bot.canSeeBlock && !bot.canSeeBlock(soil))
          || bot.blockAt(at)?.name !== 'air' || !(surfaceSkyLight(bot, at.offset(0, 1, 0)) >= 12)
          || (shelter?.position && distance(at, shelter.position) < 8)) continue;
      if ([1, 2, 3, 4, 5].every(h => bot.blockAt(at.offset(0, h, 0))?.name === 'air')) {
        result.oak_planting_site = {x: at.x, y: at.y, z: at.z};
        break;
      }
    }
  }
  if (carryingBucket && origin.floored && bot.world?.raycast && dryMiningFooting(bot, origin)) {
    const feet = origin.floored(), eye = origin.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
    for (const [dx, dz] of [[1,0],[-1,0],[0,1],[0,-1]]) {
      for (const dy of [-1, 0]) {
        const p = feet.offset(dx, dy, dz), water = bot.blockAt(p);
        if (water?.name !== 'water' || Number(water.getProperties?.().level ?? water.metadata) !== 0) continue;
        const ray = p.offset(0.5, 0.85, 0.5).minus(eye), length = ray.norm();
        if (!length || bot.world.raycast(eye, ray.scaled(1 / length), length)) continue;
        result.water_source = {x: p.x, y: p.y, z: p.z};
        break;
      }
      if (result.water_source) break;
    }
  }
  const entities = Object.values(bot.entities || {}).filter(e => e?.position && e.isValid !== false);
  const rangedDrops = new Set();
  const gearDrops = new Set();
  for (const entity of entities) {
    if (entity.name !== 'item' || !entity.position.floored || distance(entity.position, origin) > 5 ||
        Math.abs(entity.position.y - origin.y) > 1 || !dryMiningFooting(bot, entity.position)) continue;
    const name = droppedItemName(entity);
    if (['bow', 'arrow', 'string', 'feather'].includes(name)) rangedDrops.add(name);
    if (fieldGear.has(name) && !gearDrops.has(name) && origin.floored && bot.world?.raycast) {
      const here = origin.floored(), there = entity.position.floored();
      const eye = origin.offset(0, bot.entity.eyeHeight ?? 1.62, 0);
      const ray = entity.position.offset(0, 0.15, 0).minus(eye), reach = ray.norm();
      if (here.y !== there.y || reach && bot.world.raycast(eye, ray.scaled(1 / reach), reach)) continue;
      // 在同层验证一条不跳跃的短路线；执行拾取时仍要重新核对敌人、实地和入包。
      const dryRoute = axes => {
        const cell = here.clone();
        if (!dryMiningFooting(bot, cell)) return false;
        for (const axis of axes) {
          while (cell[axis] !== there[axis]) {
            cell[axis] += Math.sign(there[axis] - cell[axis]);
            if (!dryMiningFooting(bot, cell)) return false;
          }
        }
        return true;
      };
      if (dryRoute(['x', 'z']) || dryRoute(['z', 'x'])) gearDrops.add(name);
    }
  }
  if (rangedDrops.size) result.ranged_drops = [...rangedDrops];
  if (gearDrops.size) result.gear_drops = [...gearDrops];
  const reachableSpider = entity => {
    const p = entity.position, reach = distance(p, origin);
    if (reach > 26 || Math.abs(p.y - origin.y) > 2.5 || !p.floored || !dryMiningFooting(bot, p)) return false;
    if (reach <= 18) return true;
    if (!bot.world?.raycast || entities.some(other => other !== entity && HOSTILE_MOBS.has(other.name) &&
        distance(other.position, p) <= 8)) return false;
    const eye = origin.offset(0, bot.entity.eyeHeight ?? 1.62, 0), ray = p.offset(0, 0.55, 0).minus(eye);
    const length = ray.norm();
    return length > 0 && !bot.world.raycast(eye, ray.scaled(1 / length), length);
  };
  result.combat_materials = {
    string: entities.some(e => e.name === 'spider' && distance(e.position, origin) <= 32 && Math.abs(e.position.y - origin.y) <= 4),
    feather: entities.some(e => e.name === 'chicken' && distance(e.position, origin) <= 32 && Math.abs(e.position.y - origin.y) <= 4),
    local_spider: entities.some(e => e.name === 'spider' && reachableSpider(e)),
  };
  const anchors = entities.filter(e => e.name === 'villager' && distance(e.position, origin) <= 48).map(e => e.position);
  const protectedSite = p => shelter?.position && Math.hypot(p.x - shelter.position.x, p.z - shelter.position.z) <= 8;
  if (typeof bot.findBlocks === 'function') {
    const positions = candidatePositions(bot, origin, sessionId);
    const blocks = positions.filter(p => distance(p, origin) <= 32).map(p => bot.blockAt(p)).filter(Boolean);
    anchors.push(...blocks.filter(b => b.name === 'bell').map(b => b.position));
    for (const block of blocks) {
      const p = block.position;
      if (!p) continue;
      const site = { name: block.name, x: p.x, y: p.y, z: p.z };
      const village = anchors.some(anchor => distance(anchor, p) <= 48);
      if (block.name === 'hay_block') result.hay.push(site);
      if (block.name === 'nether_portal') result.nether_portal ??= site;
      if (/_bed$/.test(block.name)) {
        const properties = block.getProperties?.() || {};
        if (properties.occupied !== true && properties.occupied !== 'true' && properties.part !== 'head') {
          result.sleep_bed ??= site;
          if (village && !protectedSite(p)) result.beds.push(site);
        }
      }
      if (protectedSite(p)) continue;
      if (block.name === 'chest' && village) result.chests.push(site);
    }
  }
  result.village_evidence = anchors.length > 0;
  result.golems = entities.filter(e => e.name === 'iron_golem' && distance(e.position, origin) <= 32)
    .map(e => ({ id: e.id, x: e.position.x, y: e.position.y, z: e.position.z }));
  return result;
}
