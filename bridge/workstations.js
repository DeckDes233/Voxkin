import {Vec3} from 'vec3';
import {dryMiningFooting, withDryGroundMovement} from './dry_footing.js';
import {
  furnaceHasContents, nearbyOwnedFurnace, ownedFurnaceWork, ownsFurnace, recordOwnedFurnaceWork,
  rememberOwnedFurnace, safeFurnaceRecoveryFooting, shouldPackFurnace, smeltInWindow, withFurnaceWindow,
} from './furnace_work.js';
import {waitForInventoryGain} from './pathfinder_control.js';
import {
  dryStationAlcove, inspectSupportedPlacementTargets, isDryPlacementTarget, placeAboveVisibleSupport,
  playerOverlapsBlock, visiblePlacementSupport,
} from './placement.js';
import {centerForStation, observeStationReposition} from './station_reposition.js';
import {coveredWorkFooting, openStationSite, pinnedStation} from './stationary_station.js';
import {waterLike} from './water_escape.js';
import {ownedTableNearby, retainTemporaryTable, shouldRecoverTemporaryTable} from './workstation_lifecycle.js';

function countItem(actor, name) {
  return actor.inventory.items().reduce((count, item) => item.name === name ? count + item.count : count, 0);
}

function nearbyBlock(actor, name, range) {
  const block = actor.registry.blocksByName[name];
  return block ? actor.findBlock({matching: block.id, maxDistance: range}) : null;
}

function furnaceWorkSafe(actor, combatInterrupted) {
  return actor?.entity?.onGround === true && actor.health > 0 && !(actor.entity.metadata?.[0] & 1)
    && dryMiningFooting(actor, actor.entity.position) && !combatInterrupted();
}

export function createWorkstationService({log, blockLabel}) {
  // 所有权只在放置方块的客户端与世界中有效。
  const tables = new WeakMap();
  const nearbyTable = actor => {
    const record = tables.get(actor);
    return record && record.world === actor.world ? ownedTableNearby(actor, record) : null;
  };

  return {
    observe(actor, combatInterrupted) {
      const furnace = furnaceWorkSafe(actor, combatInterrupted) ? nearbyOwnedFurnace(actor) : null;
      return {
        nearbyOwnedCraftingTable: Boolean(nearbyTable(actor)),
        nearbyOwnedFurnace: Boolean(furnace),
        nearbyOwnedFurnaceWork: ownedFurnaceWork(actor, furnace),
      };
    },
    forAction(options) {
      return bindWorkstationAction(options, tables, nearbyTable, log, blockLabel);
    },
  };
}

function bindWorkstationAction({
  actor, token, sessionId, goalId, sameWorldSession, interrupted, combatInterrupted, wait,
  travelTo, reachTable, placeBlock, equipToolFor, collectDrops, findHostile, syncWindow, clickWindowSlot,
}, tables, nearbyTable, log, blockLabel) {
  const isCurrent = () => sameWorldSession() && !interrupted()
    && !token?.cancelled && token?.isCurrent?.() !== false;
  const assertCurrent = (message) => {
    token?.assertCurrent?.();
    if (!isCurrent()) throw new Error(message);
  };
  const ctx = {
    bot: actor, actionToken: token, sessionId, sameWorldSession, log, sleep: wait,
    syncWindow, clickWindowSlot,
    get interrupted() { return !isCurrent(); },
  };

  async function placeInventoryBlock(name, label, searchRadius = 1) {
    const check = () => assertCurrent('放置动作已失效');
    check();
    const base = actor.entity.position.clone();
    const scan = inspectSupportedPlacementTargets({
      base,
      searchRadius,
      getBlock: ({x, y, z}) => actor.blockAt(new Vec3(x, y, z)),
    });
    const table = name === 'crafting_table';
    const spots = scan.targets.filter(({target}) => {
      if (playerOverlapsBlock(actor.entity, target)) return false;
      const position = new Vec3(target.x, target.y, target.z);
      return !table || (base.distanceTo(position) <= 4 && visiblePlacementSupport(actor, position));
    });
    const reposition = table && !spots.length && observeStationReposition(actor);
    if (reposition) {
      const centered = await centerForStation(ctx, reposition);
      check();
      if (!centered) throw new Error('未能安全让出工作台位置');
      log('同格内让出工作台位置', JSON.stringify(reposition));
      spots.push({target: reposition.target});
    }
    if (dryMiningFooting(actor, base) && !spots.some(({target}) => base.distanceTo(target) <= 4)) {
      const alcove = dryStationAlcove(actor);
      if (alcove && (!table || !findHostile(8))) {
        for (const point of alcove.cells) {
          assertCurrent('工作台站位准备已取消');
          const block = actor.blockAt(point);
          if (block?.boundingBox === 'empty') continue;
          if (!block || !actor.canDigBlock(block) || !dryStationAlcove(actor)?.target.equals(alcove.target)) break;
          await equipToolFor(block);
          check();
          if (!dryStationAlcove(actor)?.target.equals(alcove.target) || actor.blockAt(point)?.type !== block.type) break;
          await actor.dig(block);
          check();
        }
        if (dryMiningFooting(actor, alcove.target) && (!table || visiblePlacementSupport(actor, alcove.target))) {
          spots.unshift({target: alcove.target});
        }
      }
    }
    const supported = spots.length;
    let openSpots = 0;
    for (const {target} of spots) {
      const targetPosition = new Vec3(target.x, target.y, target.z);
      try {
        if (!table && actor.entity.position.distanceTo(targetPosition) > 4) {
          await travelTo(target.x, target.y, target.z, 2);
        }
        check();
        if (playerOverlapsBlock(actor.entity, targetPosition) || !isDryPlacementTarget(actor.blockAt(targetPosition))) continue;
        openSpots += 1;
        if (table) {
          const item = actor.inventory.items().find(entry => entry.name === name);
          if (!item) throw new Error('背包里没有工作台');
          await actor.equip(item, 'hand');
          check();
          if (!await placeAboveVisibleSupport(actor, targetPosition, check)) continue;
        } else {
          await placeBlock({block: name, x: target.x, y: target.y, z: target.z}, {dryTarget: true, check});
        }
        check();
        const placed = actor.blockAt(targetPosition);
        if (placed?.name === name) return placed;
        log('放置后没看到方块', `${label} (${target.x}, ${target.y}, ${target.z})`);
      } catch (error) {
        check();
        log('这个位置放不下', `${label} (${target.x}, ${target.y}, ${target.z}): ${error.message}`);
      }
    }
    const diagnostic = {
      ...scan.diagnostics,
      bot_position: {x: base.x, y: base.y, z: base.z},
      supported_targets: supported,
      placement_attempts: openSpots,
      ...(reposition ? {station_reposition_attempted: true} : {}),
    };
    if (token) {
      token.progressData = {
        ...(token.progressData || {}),
        phase: scan.diagnostics.unknown_count > 0 ? 'placement_terrain_unknown' : 'placement_no_target',
        placement_diagnostics: diagnostic,
      };
    }
    log('放置点地形诊断', label, JSON.stringify(diagnostic));
    log('放置点搜索失败', label, `半径 ${searchRadius}，有支撑且上方空 ${supported} 个，尝试放置 ${openSpots} 个`);
    if (scan.diagnostics.unknown_count > 0) {
      const error = new Error(
        `放置${label}附近有 ${scan.diagnostics.unknown_count} 个方块状态未知，无法判断有效落点`
      );
      error.code = 'UNKNOWN_TERRAIN';
      throw error;
    }
    throw new Error(`附近没有地方放${label}`);
  }

  const placeCraftingTable = () => placeInventoryBlock('crafting_table', '工作台', 4);

  function stationaryGuard() {
    const origin = actor.entity.position.floored();
    return () => {
      if (!isCurrent() || combatInterrupted() || (actor.entity.metadata?.[0] & 1)
          || !Number.isFinite(actor.health) || actor.health < 16 || !Number.isFinite(actor.food) || actor.food < 16
          || !origin.equals(actor.entity.position.floored()) || !coveredWorkFooting(actor)) {
        throw new Error('就地生产暂停，脚位、健康或周围威胁已变化');
      }
    };
  }

  function openLocalStation(name, check) {
    return openStationSite(actor, name, () => {
      assertCurrent('工作方块动作已结束或被接管');
      check();
    });
  }

  async function recoverLocalStation(station, check) {
    try {
      assertCurrent('工作方块回收动作已结束或被接管');
      check();
      const block = pinnedStation(actor, station, station.name);
      await equipToolFor(block);
      assertCurrent('工作方块回收动作已结束或被接管');
      check();
      const current = pinnedStation(actor, station, station.name);
      if (!actor.canDigBlock(current) || !current.canHarvest(actor.heldItem?.type)) return;
      const inventory = actor.inventory;
      const before = countItem(actor, station.name);
      await actor.dig(current, true, 'raycast');
      const gained = () => sameWorldSession() && actor.inventory === inventory && countItem(actor, station.name) > before;
      // Java 物品掉落后有 10 tick 的拾取延迟。仅等待原地拾取的背包回执。
      await waitForInventoryGain(inventory, gained, 1200, token);
      if (gained()) return true;
      log('原地未拾回工作方块', station.name, station.position.toString());
    } catch (error) {
      log('保留原地工作方块或掉落物', error.message);
    }
    return false;
  }

  async function recoverPlacedTable(table) {
    const safe = () => isCurrent() && !findHostile(8) && dryMiningFooting(actor, actor.entity.position);
    if (!safe() || table.position.equals(actor.entity.position.floored().offset(0, -1, 0))) return false;
    const besideFluid = [[0,1,0],[1,0,0],[-1,0,0],[0,0,1],[0,0,-1]].some(([x,y,z]) => {
      const neighbor = actor.blockAt(table.position.offset(x,y,z));
      return !neighbor || waterLike(neighbor) || neighbor.name === 'lava';
    });
    if (besideFluid) return false;
    const inventory = actor.inventory;
    const before = countItem(actor, 'crafting_table');
    const recovered = () => sameWorldSession() && actor.inventory === inventory && countItem(actor, 'crafting_table') > before;
    try {
      if (!actor.canSeeBlock(table)) {
        await withDryGroundMovement(actor, () => reachTable(table, 3500), true);
      }
      if (!safe() || table.position.equals(actor.entity.position.floored().offset(0, -1, 0))) return false;
      await equipToolFor(table);
      if (!safe()) return false;
      const current = actor.blockAt(table.position);
      if (current?.name !== 'crafting_table' || !actor.canDigBlock(current) || !actor.canSeeBlock(current)) return false;
      await actor.dig(current, true, 'raycast');
      await waitForInventoryGain(inventory, recovered, 1200, token);
      if (!recovered() && safe()) await collectDrops(4, 'crafting_table');
    } catch (error) {
      log('回收工作台失败', error.message);
      return false;
    }
    if (recovered()) log('自放工作台已回包', table.position.toString());
    else log('尚未确认工作台回包', table.position.toString());
    return recovered();
  }

  async function prepareCraftingTable(check) {
    assertCurrent('工作台动作已结束或被接管');
    // 矿井里携带工作台时就地合成，避免穿过岩层回到地表的旧工作台。
    const carried = countItem(actor, 'crafting_table') > 0;
    let table, placed = false;
    if (check) {
      ({station: table, placed} = await openLocalStation('crafting_table', check));
    } else {
      table = nearbyBlock(actor, 'crafting_table', carried ? 3 : 32);
      if (carried && table && (!actor.canSeeBlock(table) || !actor.canDigBlock(table))) table = null;
    }
    if (!table) {
      if (!carried) throw new Error('附近 32 格内没有工作台，背包里也没有');
      table = await placeCraftingTable();
      placed = true;
    }
    assertCurrent('工作台动作已结束或被接管');
    if (placed) {
      tables.set(actor, {position: table.position.clone(), dimension: String(actor.game?.dimension || ''), world: actor.world});
    }
    if (check) {
      check();
      table = pinnedStation(actor, table, 'crafting_table');
    } else if (!actor.canDigBlock(table) || !actor.canSeeBlock(table)) {
      await withDryGroundMovement(actor, () => reachTable(table, 5000), true);
      assertCurrent('工作台动作已结束或被接管');
      if (!actor.canDigBlock(table) || !actor.canSeeBlock(table)) throw new Error('还没有找到能使用工作台的站位');
    }
    return {table, placed};
  }

  function forgetRemovedTable(record) {
    if (record && record.world === actor.world && record.dimension === String(actor.game?.dimension || '') &&
        sameWorldSession() && tables.get(actor) === record && actor.blockAt(record.position)?.name !== 'crafting_table') {
      tables.delete(actor);
    }
  }

  async function finishCraftingTable(table, placed, check) {
    if (!table || !sameWorldSession()) return false;
    const record = tables.get(actor);
    const owned = nearbyTable(actor);
    let recovered = false;
    if (check && placed && isCurrent()) {
      recovered = await recoverLocalStation(table, check);
    } else if (!check && owned?.position.equals(table.position) && isCurrent() && !retainTemporaryTable(goalId)) {
      recovered = await recoverPlacedTable(owned);
    }
    if (owned) forgetRemovedTable(record);
    return recovered;
  }

  const assertFurnaceLease = () => assertCurrent('熔炉动作已结束或被接管');
  const furnaceSafe = () => furnaceWorkSafe(actor, combatInterrupted);

  async function prepareFurnace(check, recoverOwned = false) {
    assertFurnaceLease();
    check?.();
    if (!furnaceSafe()) throw new Error('当前脚位或附近威胁不适合开炉');
    const retained = nearbyOwnedFurnace(actor);
    if (retained) return retained;
    if (recoverOwned) throw new Error('当前没有可安全打开的自用熔炉');

    if (check) {
      const {station, placed} = await openLocalStation('furnace', check);
      if (placed) rememberOwnedFurnace(actor, station);
      return station;
    }
    const closest = nearbyBlock(actor, 'furnace', 16);
    if (closest && actor.canSeeBlock(closest) && actor.entity.position.distanceTo(closest.position) <= 3) return closest;
    if (countItem(actor, 'furnace') > 0) {
      const station = await placeInventoryBlock('furnace', '熔炉', 4);
      assertFurnaceLease();
      if (actor.blockAt(station.position)?.name === 'furnace') rememberOwnedFurnace(actor, station);
      log('就地放置自用熔炉', station.position.toString());
      return station;
    }
    if (closest) return closest;
    throw new Error('附近没有可用熔炉，背包里也没有熔炉');
  }

  async function packOwnedFurnace() {
    const block = nearbyOwnedFurnace(actor);
    if (!block || !furnaceSafe() || !safeFurnaceRecoveryFooting(actor, block) || actor.currentWindow) return;
    const check = () => {
      assertFurnaceLease();
      if (!furnaceSafe() || !nearbyOwnedFurnace(actor)?.position.equals(block.position)
          || !safeFurnaceRecoveryFooting(actor, block)) {
        throw new Error('原熔炉已不在安全视线内');
      }
    };
    try {
      const empty = await withFurnaceWindow(actor, block, async window => {
        check();
        return !furnaceHasContents(window);
      }, ctx);
      if (!empty) {
        log('保留仍有物品的自用熔炉', block.position.toString());
        return;
      }
      const before = countItem(actor, 'furnace');
      await recoverLocalStation(block, check);
      assertFurnaceLease();
      if (countItem(actor, 'furnace') <= before && actor.blockAt(block.position)?.boundingBox === 'empty'
          && furnaceSafe() && dryMiningFooting(actor, block.position)) {
        // 掉落未自动入包时，只从已观察到的干燥落脚点收近处炉子。
        await withDryGroundMovement(actor, () => collectDrops(3, 'furnace'), true);
        assertFurnaceLease();
      }
      if (countItem(actor, 'furnace') > before) log('离开前已拾回自用熔炉', block.position.toString());
    } catch (error) {
      if (!isCurrent()) throw error;
      log('暂不回收自用熔炉', error.message);
    }
  }

  async function beforeAction(tool, args) {
    if (!isCurrent()) return;
    if (shouldPackFurnace(tool, args)) {
      await packOwnedFurnace();
      assertFurnaceLease();
    }
    if (!shouldRecoverTemporaryTable(tool)) return;
    const owned = nearbyTable(actor);
    if (!owned) return;
    const record = tables.get(actor);
    await recoverPlacedTable(owned);
    assertCurrent('工作台回收动作已结束或被接管');
    forgetRemovedTable(record);
  }

  async function smeltItem(args, station, check = null) {
    const name = String(args.item || '');
    const count = args.count;
    const outputName = args.output;
    if (!actor.registry.itemsByName[name] || !outputName) throw new Error(`没有 ${name} 的熔炉配方`);
    assertFurnaceLease();
    check?.();
    const eye = actor.entity.position.offset(0, actor.entity.eyeHeight || 1.62, 0);
    const inReach = eye.distanceTo(station.position.offset(0.5, 0.5, 0.5)) <= 3 && actor.canSeeBlock(station);
    if (!check && !inReach) {
      await travelTo(station.position.x, station.position.y, station.position.z, 2);
      assertFurnaceLease();
    }
    const furnaceBlock = pinnedStation(actor, station, 'furnace');
    const ownedStation = ownsFurnace(actor, furnaceBlock);
    const before = countItem(actor, outputName);
    if (!furnaceSafe()) throw new Error('脚位或附近威胁已变化，暂不开炉');

    const batch = await withFurnaceWindow(actor, furnaceBlock, async (furnace, burningTicks) => {
      const verify = () => {
        assertFurnaceLease();
        check?.();
        if (actor.currentWindow !== furnace || !furnaceSafe()) throw new Error('熔炉窗口或周围安全状况已变化');
        pinnedStation(actor, furnaceBlock, 'furnace');
        recordOwnedFurnaceWork(actor, furnaceBlock, furnace, name, outputName);
      };
      const result = await smeltInWindow(actor, furnace, {
        inputName: name, outputName, count, preferred: String(args.fuel || ''), ownedStation,
        recoverOwned: args.recover_owned === true, readHeat: burningTicks, verify, wait,
      });
      assertFurnaceLease();
      if (actor.currentWindow === furnace) recordOwnedFurnaceWork(actor, furnaceBlock, furnace, name, outputName);
      return {
        position: {x: furnaceBlock.position.x, y: furnaceBlock.position.y, z: furnaceBlock.position.z},
        owned: ownedStation,
        ...result,
      };
    }, ctx);
    assertFurnaceLease();
    if (countItem(actor, outputName) - before < count) {
      await syncWindow(actor.inventory, 2000);
      assertFurnaceLease();
    }
    const gained = countItem(actor, outputName) - before;
    log('熔炉回执', JSON.stringify({...batch, item: name, output: outputName, gained}));
    if (gained <= 0) throw new Error(`熔炼了 ${name}，但没有取到 ${outputName}`);
    return {detail: `熔炼出 ${gained} 个 ${blockLabel(outputName)}`, ...batch};
  }

  return {
    beforeAction, stationaryGuard, openStationSite: openLocalStation, recoverLocalStation,
    placeInventoryBlock, placeCraftingTable, recoverPlacedTable, prepareCraftingTable, finishCraftingTable,
    prepareFurnace, smeltItem,
  };
}
