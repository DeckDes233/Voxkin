import { inspectResourceSites } from './resource_sites.js';
import { observeOverworldMiningExits } from './overworld_mining_exits.js';
import {observedSupportStep} from './skills/movement.js';
import { observeStationReposition } from './station_reposition.js';
import { coveredWorkFooting, stationarySites } from './stationary_station.js';
import { findObservedBlocks } from './loaded_block_scan.js';
import { dryFootCell, dryMiningFooting } from './dry_footing.js';
import { onConnectedBank, shallowSurfaceExit, shoreHeadroomBlock, surfaceSkyLight, waterLike } from './water_escape.js';

const portalRooms = new WeakMap();

export function dragonHealth(bot, dragon) {
  if (!dragon || dragon.isValid === false) return null;
  const key = bot?.registry?.entitiesByName?.ender_dragon?.metadataKeys?.indexOf('health');
  const value = dragon.health ?? dragon.metadata?.[key];
  return Number.isFinite(value) ? value : null;
}

export function dragonPhase(bot, dragon) {
  const index = bot?.registry?.entitiesByName?.ender_dragon?.metadataKeys?.indexOf('phase');
  const phase = dragon?.metadata?.[index];
  return Number.isInteger(phase) ? phase : null;
}

function observeDragon(bot) {
  if (!['the_end', 'minecraft:the_end'].includes(bot?.game?.dimension)) return null;
  const entity = Object.values(bot.entities || {}).find(e => e?.name === 'ender_dragon' && e.isValid !== false);
  const hp = dragonHealth(bot, entity);
  if (hp !== null && entity.position) {
    const phase = dragonPhase(bot, entity);
    return {
      health: hp,
      position: { x: entity.position.x, y: entity.position.y, z: entity.position.z },
      ...(Number.isSafeInteger(entity.id) && entity.id > 0 ? {entity_id: entity.id} : {}),
      ...(phase !== null ? {phase} : {}),
    };
  }
  const bar = bot.bossBars?.find(b => b.isDragonBar && (b.title?.translate ?? b.title?.json?.translate) === 'entity.minecraft.ender_dragon');
  return bar && Number.isFinite(bar.health) ? { health_fraction: bar.health, source: 'dragon_boss_bar' } : null;
}

function observePortalRoom(bot, sessionId) {
  const p = bot?.entity?.position;
  const frame = bot?.registry?.blocksByName?.end_portal_frame;
  if (!p || frame?.id == null || !bot.findBlocks || !['overworld', 'minecraft:overworld'].includes(bot.game?.dimension)) {
    portalRooms.delete(bot);
    return null;
  }
  let cache = portalRooms.get(bot);
  const now = performance.now();
  if (!cache || cache.sessionId !== sessionId || cache.world !== bot.world
      || now - cache.time >= 1000 || p.distanceTo(cache.position) >= 3) {
    const positions = findObservedBlocks(bot, [frame], 12, 12);
    cache = { time: now, position: p.clone(), sessionId, world: bot.world, positions };
    portalRooms.set(bot, cache);
  }
  if (!cache.positions.length) return null;
  // 技能填眼和视线遮挡都可能发生在两次坐标搜索之间。
  const origin = p.floored();
  const frames = [];
  for (const pos of cache.positions) {
    if (origin.distanceTo(pos) > 12) continue;
    const block = bot.blockAt(pos, false);
    if (block?.name !== 'end_portal_frame' || !bot.canSeeBlock?.(block)) continue;
    const eye = block.getProperties().eye;
    if (![true, false, 'true', 'false', 0, 1].includes(eye)) continue;
    frames.push({ x: pos.x, y: pos.y, z: pos.z, filled: eye === true || eye === 'true' || eye === 1 });
  }
  return frames.length ? { frames } : null;
}

function observeSurfaceAccess(bot, makeVec) {
  const position = bot?.entity?.position;
  if (!position || !['overworld', 'minecraft:overworld'].includes(bot.game?.dimension) || !bot.blockAt) return null;
  const x = Math.floor(position.x), y = Math.floor(position.y), z = Math.floor(position.z);
  const sky = surfaceSkyLight(bot, makeVec(x, y + 1, z));
  if (!Number.isFinite(sky)) return null;
  const access = { sky_light: sky, exit: null };
  const settled = bot.entity.onGround === true && typeof position.floored === 'function';
  const dryFooting = (settled || sky >= 12) && dryMiningFooting(bot, position);
  if (settled && dryFooting) access.settled_dry_footing = true;
  if (sky < 12 && coveredWorkFooting(bot)) access.covered_footing = true;
  if (sky < 12 && bot.time?.isDay === false) {
    const sites = stationarySites(bot);
    if (Object.keys(sites).length) access.stationary_work = Object.keys(sites);
  }
  if (waterLike(bot.blockAt(makeVec(x, y, z), false))) {
    access.in_water = true;
    const roof = shoreHeadroomBlock(bot);
    if (roof) access.bank_ceiling = {x: roof.position.x, y: roof.position.y, z: roof.position.z};
    // 必须能沿本列浮上去，不能隔着实心屋顶或未加载的格子看见阳光就去游岸。
    access.open_water = false;
    for (let dy = 1; dy <= 4; dy++) {
      const point = makeVec(x, y + dy, z);
      const cell = bot.blockAt(point, false);
      if (cell?.boundingBox !== 'empty') break;
      if (cell.name === 'air' && surfaceSkyLight(bot, point) >= 14) {
        access.open_water = true;
        break;
      }
      if (!waterLike(cell) && cell.name !== 'air' && cell.name !== 'cave_air') break;
    }
  }
  if (sky >= 12) {
    if (dryFooting) access.dry_footing = true;
    if (onConnectedBank(bot)) access.connected_land = true;
    const walls = [[1, 0], [-1, 0], [0, 1], [0, -1]]
      .filter(([dx, dz]) => bot.blockAt(makeVec(x + dx, y + 2, z + dz), false)?.boundingBox === 'block');
    if (walls.length < 3) return access;
  }
  const columns = [[0, 0], [4, 0], [-4, 0], [0, 4], [0, -4]];
  // 水底的亮度可能接近地表，额外检查近岸的干燥落脚点。
  if (sky > 0 && Array.from({length: 8}, (_, i) => i + 2).some(dy =>
    ['water', 'bubble_column'].includes(bot.blockAt(makeVec(x, y + dy, z), false)?.name))) {
    columns.push([8, 0], [-8, 0], [0, 8], [0, -8], [5, 5], [-5, 5], [5, -5], [-5, -5]);
    const shallow = shallowSurfaceExit(bot);
    if (shallow) access.shallow_exit_y = shallow.surfaceY;
  }
  const passable = ['air', 'short_grass', 'tall_grass'];
  const ids = passable.map(name => bot.registry?.blocksByName?.[name]?.id);
  // 先用区块类型索引定位可能有支撑的第一格空气，再读取碰撞和光照。
  const isOpen = typeof bot.world?.getBlockType === 'function' && ids.every(Number.isInteger)
    ? pos => ids.includes(bot.world.getBlockType(pos))
    : pos => passable.includes(bot.blockAt(pos, false)?.name);
  for (const [dx, dz] of columns) {
    let openBelow = false;
    for (let height = y + 1; height <= y + 24; height++) {
      const feet = makeVec(x + dx, height, z + dz);
      const open = isOpen(feet);
      const aboveSupport = open && !openBelow;
      openBelow = open;
      if (!aboveSupport) continue;
      const ground = bot.blockAt(makeVec(x + dx, height - 1, z + dz), false);
      if (ground?.boundingBox !== 'block') continue;
      if (ground.name.endsWith('_leaves') || ['magma_block', 'cactus', 'campfire', 'soul_campfire', 'powder_snow'].includes(ground.name)) continue;
      const head = bot.blockAt(makeVec(x + dx, height + 1, z + dz), false);
      if (!passable.includes(head?.name) || !(surfaceSkyLight(bot, feet) >= 14)) continue;
      access.exit = { x: x + dx, y: height, z: z + dz };
      return access;
    }
  }
  return access;
}

function observePortalBank(bot, makeVec) {
  const p = bot?.entity?.position;
  if (!p || !bot.blockAt || !['the_nether', 'minecraft:the_nether'].includes(bot.game?.dimension)) return null;
  const x = Math.floor(p.x), y = Math.floor(p.y), z = Math.floor(p.z);
  if (bot.blockAt(makeVec(x, y, z), false)?.name !== 'nether_portal') return null;
  const rock = /^(?:netherrack|blackstone|basalt|smooth_basalt)$/;
  for (const [heading, dx, dz] of [['north', 0, -1], ['south', 0, 1], ['west', -1, 0], ['east', 1, 0]]) {
    if ([1, 2].every(i => rock.test(bot.blockAt(makeVec(x + dx * i, y + i - 1, z + dz * i), false)?.name))) return heading;
  }
  return null;
}

function inspectShelterDetails(bot, remembered, makeVec = (x, y, z) => ({ x, y, z })) {
  if (!remembered?.position || ![3, 4, 5].includes(Number(remembered.size))
      || ![remembered.position.x, remembered.position.y, remembered.position.z].every(Number.isFinite)
      || (remembered.dimension && remembered.dimension !== bot?.game?.dimension)) {
    return {
      observation: { position: null, size: null, sealed: false, inside: false },
      positionInside: null,
      nearbyBeds: [],
    };
  }
  const { position } = remembered;
  const size = Number(remembered.size);
  const min = -Math.floor(size / 2);
  const max = min + size - 1;
  const dangerous = new Set([
    'cactus', 'lava', 'fire', 'soul_fire', 'magma_block', 'sweet_berry_bush',
    'powder_snow', 'wither_rose', 'campfire', 'soul_campfire', 'cobweb',
  ]);
  const isSafeSolid = (block) => Boolean(block && block.boundingBox === 'block' && !dangerous.has(block.name));
  let sealed = true;
  let determinable = true;
  let missingBlocks = 0;
  let unsafeBlocks = 0;
  const nearbyBeds = new Map();
  const assessStructureBlock = (block) => {
    if (!block) {
      sealed = false;
      determinable = false;
      return;
    }
    if (!isSafeSolid(block)) {
      sealed = false;
      if (block.boundingBox === 'empty') missingBlocks += 1;
      else unsafeBlocks += 1;
    }
  };
  for (let dx = min; dx <= max; dx += 1) {
    for (let dz = min; dz <= max; dz += 1) {
      const floor = bot?.blockAt?.(makeVec(position.x + dx, position.y, position.z + dz));
      assessStructureBlock(floor);
      const edge = dx === min || dx === max || dz === min || dz === max;
      if (edge) {
        for (let dy = 1; dy <= 2; dy += 1) {
          const block = bot?.blockAt?.(makeVec(position.x + dx, position.y + dy, position.z + dz));
          assessStructureBlock(block);
        }
      } else {
        for (let dy = 1; dy <= 2; dy += 1) {
          const x = position.x + dx;
          const y = position.y + dy;
          const z = position.z + dz;
          const block = bot?.blockAt?.(makeVec(x, y, z));
          const isBed = /_bed$/.test(String(block?.name || ''));
          if (!block) determinable = false;
          if (isBed) {
            const bed = { x: Math.floor(x), y: Math.floor(y), z: Math.floor(z) };
            nearbyBeds.set(`${bed.x},${bed.y},${bed.z}`, bed);
          }
          if (!block || (block.boundingBox !== 'empty' && !isBed)) sealed = false;
        }
      }
      const roof = bot?.blockAt?.(makeVec(position.x + dx, position.y + 3, position.z + dz));
      assessStructureBlock(roof);
    }
  }
  const botPosition = bot?.entity?.position;
  const relativeX = botPosition ? Math.floor(botPosition.x) - position.x : Number.NaN;
  const relativeY = botPosition ? Math.floor(botPosition.y) - position.y : Number.NaN;
  const relativeZ = botPosition ? Math.floor(botPosition.z) - position.z : Number.NaN;
  const knownPosition = [relativeX, relativeY, relativeZ].every(Number.isFinite);
  const interior = knownPosition && relativeX > min && relativeX < max && relativeZ > min && relativeZ < max
    && relativeY >= 1 && relativeY <= 2;
  const exterior = knownPosition && (relativeX < min || relativeX > max || relativeZ < min || relativeZ > max
    || relativeY < 0 || relativeY > 3);
  // 墙格（含开口）、地板和屋顶都不能证明已经越过庇护所边界。
  const positionInside = interior ? true : exterior ? false : null;
  const currentCell = knownPosition
    ? bot?.blockAt?.(makeVec(Math.floor(botPosition.x), Math.floor(botPosition.y), Math.floor(botPosition.z)))
    : null;
  const clearCurrentCell = Boolean(currentCell && (currentCell.boundingBox === 'empty' || /_bed$/.test(String(currentCell.name || ''))));
  const inside = sealed && clearCurrentCell && interior;
  const observation = {
    position: { x: position.x, y: position.y, z: position.z },
    size,
    bounds: {
      min: { x: position.x + min, y: position.y, z: position.z + min },
      max: { x: position.x + max, y: position.y + 3, z: position.z + max },
    },
    sealed,
    inside,
  };
  if (determinable) {
    observation.missing_blocks = missingBlocks;
    observation.unsafe_blocks = unsafeBlocks;
  }
  return { observation, positionInside, nearbyBeds: [...nearbyBeds.values()] };
}

export function inspectShelter(bot, remembered, makeVec = (x, y, z) => ({ x, y, z })) {
  return inspectShelterDetails(bot, remembered, makeVec).observation;
}

export function shelterScreensExternalThreat(bot, remembered, target, makeVec) {
  const position = target?.position;
  const dimension = bot?.game?.dimension;
  if (!dimension || remembered?.dimension !== dimension || !position ||
      ![position.x, position.y, position.z].every(Number.isFinite) || target.name === 'creeper') return false;
  const shelter = inspectShelter(bot, remembered, makeVec);
  if (!shelter.sealed || !shelter.inside) return false;
  const {min, max} = shelter.bounds;
  const radius = Number.isFinite(target.width) && target.width > 0 ? target.width / 2 : 1;
  const height = Number.isFinite(target.height) && target.height > 0 ? target.height : 2;
  // 只有敌怪身体完全在房间外，墙顶地均经重新观察，才留在原处。
  return position.x + radius <= min.x + 1 || position.x - radius >= max.x ||
    position.z + radius <= min.z + 1 || position.z - radius >= max.z ||
    position.y + height <= min.y + 1 || position.y >= max.y;
}

export function createObservation(bot, options) {
  const {
    sessionId,
    revision,
    ready,
    executor,
    navigation,
    shelter,
    nearbyOwnedCraftingTable = false,
    nearbyOwnedFurnace = false,
    nearbyOwnedFurnaceWork = null,
    nearbyFoodAnimal = false,
    nearbyCraftingTable = false,
    makeVec = (x, y, z) => ({ x, y, z }),
  } = options;
  const health = Number(bot?.health);
  const position = bot?.entity?.position;
  const surfaceAccess = observeSurfaceAccess(bot, makeVec);
  if (ready && nearbyFoodAnimal && surfaceAccess?.sky_light >= 12 && !surfaceAccess.dry_footing && !surfaceAccess.in_water) {
    const support = observedSupportStep(bot);
    if (support) surfaceAccess.food_support_step = support;
  }
  const miningExits = ready && bot?.entity?.onGround === true &&
    ['overworld', 'minecraft:overworld'].includes(bot.game?.dimension) &&
    surfaceAccess?.covered_footing === true && surfaceAccess.sky_light === 0 &&
    !executor?.active_action_id && !executor?.safety_active && !executor?.safety_handoff_pending
    ? observeOverworldMiningExits(bot) : null;
  const netherFeet = ['the_nether', 'minecraft:the_nether'].includes(bot?.game?.dimension)
    && position?.floored && bot.blockAt ? dryFootCell(bot, position) : null;
  const endFeet = ['the_end', 'minecraft:the_end'].includes(bot?.game?.dimension) &&
    bot.entity?.onGround === true && position?.floored && bot.blockAt && dryMiningFooting(bot, position)
    ? dryFootCell(bot, position) : null;
  const playerMetadata = bot?.entity?.metadata;
  const playerFlags = playerMetadata?.[0];
  // Java 1.21.1 自体共享标志的协议初值为 0，跟踪初始状态可能省略默认项。
  const defaultPlayerFlags = ready === true && bot?.version === '1.21.1' && bot.entity?.type === 'player'
    && Array.isArray(playerMetadata) && !(0 in playerMetadata);
  const inventory = {};
  const items = bot?.inventory?.items?.() || [];
  for (const item of items) {
    inventory[item.name] = (inventory[item.name] || 0) + item.count;
  }
  const stationReposition = ready && inventory.crafting_table && !nearbyCraftingTable && !nearbyOwnedCraftingTable && !bot.currentWindow &&
    !executor?.active_action_id && !executor?.safety_active && !executor?.safety_handoff_pending &&
    Array.isArray(options.overworldMiningHostiles) && options.overworldMiningHostiles.length === 0
    ? observeStationReposition(bot) : null;
  const offHand = bot?.inventory?.slots?.[45];
  const slots = bot?.inventory?.slots;
  const armorSlots = Array.isArray(slots) && slots.length >= 9
    ? Object.fromEntries(['helmet', 'chestplate', 'leggings', 'boots'].map((name, i) => [name, slots[5 + i]?.name ?? null]))
    : null;
  // Java 1.21.1 的副手是单独的格子。已装备的盾仍满足持有装备的验收。
  if (offHand?.name === 'shield' && !items.some(item => item === offHand || item.slot === 45)) {
    inventory.shield = (inventory.shield || 0) + offHand.count;
  }
  const players = Object.values(bot?.players || {})
    .filter((player) => position && player.username !== bot?.username && player.entity?.position)
    .map((player) => ({
      name: player.username,
      position: { x: player.entity.position.x, y: player.entity.position.y, z: player.entity.position.z },
      distance: player.entity.position.distanceTo(position),
    }))
    .sort((left, right) => left.distance - right.distance)
    .slice(0, 8);
  const shelterDetails = inspectShelterDetails(bot, shelter, makeVec);
  const time = bot?.time;
  return {
    session_id: sessionId,
    world_id: options.worldId || sessionId,
    revision,
    ready: Boolean(ready),
    executor: { ...executor },
    container_window_open: Boolean(bot?.currentWindow),
    ...(navigation ? {navigation} : {}),
    alive: Number.isFinite(health) ? health > 0 : null,
    ...(typeof playerFlags === 'number' || defaultPlayerFlags ? {on_fire: ((playerFlags ?? 0) & 1) !== 0} : {}),
    position: position ? { x: position.x, y: position.y, z: position.z } : null,
    yaw: bot?.entity?.yaw,
    pitch: bot?.entity?.pitch,
    health: Number.isFinite(health) ? health : null,
    food: Number.isFinite(Number(bot?.food)) ? Number(bot.food) : null,
    dimension: String(bot?.game?.dimension || ''),
    time: Number.isFinite(time?.timeOfDay) && time.timeOfDay >= 0 ? time.timeOfDay : null,
    day: Number(time?.day ?? -1),
    is_day: typeof time?.isDay === 'boolean' ? time.isDay : null,
    weather: bot?.thunderState > 0 ? 'thunder' : bot?.rainState > 0 ? 'rain' : 'clear',
    players,
    inventory,
    ...(armorSlots ? {armor_slots: armorSlots} : {}),
    off_hand: offHand?.name || '',
    nearby_owned_crafting_table: Boolean(nearbyOwnedCraftingTable),
    nearby_owned_furnace: Boolean(nearbyOwnedFurnace),
    ...(nearbyOwnedFurnaceWork ? {nearby_owned_furnace_work: nearbyOwnedFurnaceWork} : {}),
    nearby_food_animal: Boolean(nearbyFoodAnimal),
    nearby_crafting_table: Boolean(nearbyCraftingTable || nearbyOwnedCraftingTable),
    surface_access: surfaceAccess,
    ...(stationReposition ? {station_reposition: stationReposition} : {}),
    ...(miningExits ? {overworld_mining_exits: miningExits} : {}),
    ...(Array.isArray(options.overworldMiningHostiles) ? {overworld_mining_hostiles: options.overworldMiningHostiles} : {}),
    ...(Array.isArray(options.overworldSearchHostiles) ? {overworld_search_hostiles: options.overworldSearchHostiles} : {}),
    ...(typeof options.overworldArcherExposed === 'boolean' ? {overworld_archer_exposed: options.overworldArcherExposed} : {}),
    nether_portal_bank: observePortalBank(bot, makeVec),
    ...(netherFeet?.y === Math.floor(position?.y) + 1 ? {nether_footing_y: netherFeet.y} : {}),
    ...(netherFeet && bot.entity.onGround && dryMiningFooting(bot, netherFeet)
      ? {nether_footing: {x: netherFeet.x, y: netherFeet.y, z: netherFeet.z}} : {}),
    ...(endFeet ? {end_footing: {x: endFeet.x, y: endFeet.y, z: endFeet.z}} : {}),
    ...(Array.isArray(options.netherMiningHostiles) ? {nether_mining_hostiles: options.netherMiningHostiles} : {}),
    end_portal_room: observePortalRoom(bot, sessionId),
    end_dragon: observeDragon(bot),
    ...(typeof options.endDragonHazard === 'boolean' ? {end_dragon_hazard: options.endDragonHazard} : {}),
    inventory_free_slots: typeof bot?.inventory?.emptySlotCount === 'function' ? bot.inventory.emptySlotCount() : null,
    resource_sites: inspectResourceSites(bot, shelter, sessionId),
    collection_within_reach: true,
    held: bot?.heldItem ? bot.heldItem.name : '',
    shelter: shelterDetails.observation,
    shelter_position_inside: ready === true ? shelterDetails.positionInside : null,
    nearby_beds: shelterDetails.nearbyBeds,
  };
}
