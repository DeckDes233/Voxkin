import {dryMiningFooting} from './dry_footing.js';
import {waterLike} from './water_escape.js';

const SIDES = [[1, 0], [-1, 0], [0, 1], [0, -1]];
const BAD_ROOF = new Set(['lava', 'fire', 'soul_fire', 'powder_snow', 'sand', 'red_sand', 'gravel', 'pointed_dripstone']);

// 在地下等天亮时只使用眼前一格。整个生命周期没有寻路、挖墙或追掉落物。
export function coveredWorkFooting(bot) {
  const feet = bot.entity?.position;
  if (!feet?.floored || !bot.world?.raycast || bot.entity.onGround !== true
      || !['overworld', 'minecraft:overworld'].includes(bot.game?.dimension)
      || !dryMiningFooting(bot, feet)) return false;
  const base = feet.floored();
  for (let dy = 2; dy <= 6; dy++) {
    const roof = bot.blockAt(base.offset(0, dy, 0), false);
    if (!roof || waterLike(roof) || BAD_ROOF.has(roof.name)) return false;
    if (roof.shapes?.some(([x0, y0, z0, x1, y1, z1]) =>
      x0 === 0 && z0 === 0 && x1 === 1 && z1 === 1 && y1 - y0 >= 0.5)) return true;
  }
  return false;
}

function visibleAt(bot, point, target) {
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0);
  const ray = point.minus(eye), length = ray.norm();
  return length > 0 && length <= 3 && bot.world.raycast(eye, ray.scaled(1 / length), length + 0.02)?.position.equals(target);
}

function overlapsBody(position, cell) {
  return cell.y + 1 > position.y && cell.y < position.y + 1.8
    && cell.x + 1 > position.x - 0.3 && cell.x < position.x + 0.3
    && cell.z + 1 > position.z - 0.3 && cell.z < position.z + 0.3;
}

export function stationarySites(bot) {
  const sites = {};
  if (!coveredWorkFooting(bot)) return sites;
  const base = bot.entity.position.floored();
  for (const dy of [0, -1, 1]) {
    for (const [dx, dz] of SIDES) {
      const p = base.offset(dx, dy, dz);
      const block = bot.blockAt(p, false);
      if (['furnace', 'crafting_table'].includes(block?.name) && visibleAt(bot, p.offset(0.5, 0.5, 0.5), p)) {
        sites[block.name] ??= block;
      }
      if (sites.placement || !['air', 'cave_air'].includes(block?.name)
          || overlapsBody(bot.entity.position, p) || !dryMiningFooting(bot, p)) continue;
      const support = p.offset(0, -1, 0);
      if (visibleAt(bot, p.offset(0.5, 0, 0.5), support)) sites.placement = bot.blockAt(support);
    }
  }
  return sites;
}

export async function openStationSite(bot, name, check) {
  check();
  const sites = stationarySites(bot);
  const carried = bot.inventory.items().find(item => item.name === name);
  if (carried && sites.placement) {
    const support = sites.placement.position;
    await bot.equip(carried, 'hand');
    check();
    const nativePlace = typeof bot._placeBlockWithOptions === 'function' && typeof bot.lookAt === 'function';
    if (nativePlace) {
      await bot.lookAt(support.offset(0.5, 1, 0.5), true);
      check();
    }
    const current = stationarySites(bot).placement;
    if (!current?.position.equals(support)) throw new Error('近身放置面发生变化');
    const face = support.offset(0, 1, 0).minus(support);
    if (nativePlace) {
      await bot._placeBlockWithOptions(current, face, {swingArm: 'right', forceLook: 'ignore'});
    } else {
      await bot.placeBlock(current, face);
    }
    check();
    const station = bot.blockAt(support.offset(0, 1, 0));
    if (station?.name !== name) throw new Error('就地放置工作方块尚未得到确认');
    return {station, placed: true};
  }
  if (sites[name]) return {station: sites[name], placed: false};
  throw new Error('没有可从掩护内直接使用的工作方块或放置面');
}

export function pinnedStation(bot, ref, name) {
  const station = ref?.position && bot.blockAt(ref.position, false);
  if (station?.name !== name || !visibleAt(bot, station.position.offset(0.5, 0.5, 0.5), station.position)) {
    throw new Error('原工作方块已消失或被遮挡');
  }
  return station;
}
