import { AsyncLocalStorage } from 'node:async_hooks';
import { navigationCallbackCurrent, pathfinderCallbackActive } from './navigation_session.js';

const execution = new AsyncLocalStorage();
const installed = new WeakSet();
const writes = [
  'look', 'lookAt', 'setControlState', 'clearControlStates', 'attack', 'dig', 'stopDigging',
  'equip', 'unequip', 'activateItem', 'deactivateItem', 'activateBlock', 'activateEntity',
  'placeBlock', '_placeBlockWithOptions', 'clickWindow', 'closeWindow', 'openBlock',
  'openContainer', 'openFurnace', 'consume', 'sleep', 'wake', 'toss', 'tossStack',
  'setQuickBarSlot', 'swingArm', 'chat', 'craft',
];
const businessPackets = new Set([
  'use_entity', 'use_item', 'block_place', 'block_dig', 'window_click', 'close_window',
  'held_item_slot', 'arm_animation', 'entity_action', 'enchant_item', 'craft_recipe_request',
  'set_creative_slot', 'use_item_on', 'look', 'position_look', 'position', 'player_input',
]);

export function currentOwner() {
  return execution.getStore()?.token;
}

export function runWithOwner(token, fn) {
  return execution.run({token}, fn);
}

export function withWindowCleanup(token, window, fn) {
  if (!token?.canCleanup(window)) throw new Error('当前动作不能清理此窗口');
  return execution.run({token, window}, fn);
}

function mayWrite(method, args) {
  const scope = execution.getStore();
  if (!scope?.token) return true;
  const {token, window} = scope;
  if (window) {
    if (!token.canCleanup(window)) return false;
    if (method === 'closeWindow') return args[0] === window;
    return (method === 'window_click' || method === 'close_window') && args[0]?.windowId === window.id;
  }
  if (scope.stopping) {
    if (!token.ownsExecutor()) return false;
    if (scope.handSlot !== undefined && method === 'held_item_slot') return args[0]?.slotId === scope.handSlot;
    const use = token.heldUse;
    const releasing = use?.releaseAllowed();
    const switchSlot = releasing && use.drawn && !use.offhand && (use.slot + 1) % 9;
    return ['stopDigging', 'clearControlStates', 'stop'].includes(method)
      || (releasing && !use.drawn && (method === 'deactivateItem' || (method === 'block_dig' && args[0]?.status === 5)))
      || (Number.isInteger(switchSlot) && ((method === 'setQuickBarSlot' && args[0] === switchSlot) ||
          (method === 'held_item_slot' && args[0]?.slotId === switchSlot)))
      || (method === 'setGoal' && args[0] == null)
      || (method === 'block_dig' && args[0]?.status === 1)
      || (method === 'setControlState' && args[1] === false);
  }
  return token.isCurrent() && navigationCallbackCurrent();
}

export function stopOwnedWrites(token, fn) {
  return execution.run({token, stopping: true}, fn);
}

export function releaseOwnedHand(token) {
  const use = token?.heldUse;
  if (!use || !use.releaseAllowed()) return;
  if (use.drawn) {
    // Java 版结束蓄弓会发射。只切离原来持弓的主手槽位。
    if (!use.offhand) {
      const handSlot = (use.slot + 1) % 9;
      execution.run({token, stopping:true, handSlot}, () => use.bot.setQuickBarSlot(handSlot));
    }
  } else {
    use.bot.deactivateItem();
  }
  delete token.heldUse;
}

function guardMethods(target, methods) {
  for (const method of methods) {
    const original = target?.[method];
    if (typeof original !== 'function') continue;
    target[method] = function (...args) {
      if (!mayWrite(method, args)) {
        const error = new Error('动作已交出执行权');
        error.code = 'STALE_ACTION_OWNER';
        if (pathfinderCallbackActive()) {
          // 插件通过 Promise 回收内部的采挖/放置状态；旧路径的清理不得打断新路径。
          if (['clearControlStates','stopDigging'].includes(method) ||
              (method === 'setControlState' && args[1] === false)) return;
          if (['dig','placeBlock','activateBlock','equip'].includes(method)) return Promise.reject(error);
        }
        throw error;
      }
      return original.apply(this, args);
    };
  }
}

function bindActionListeners(emitter) {
  // EventEmitter 在发起 emit 的上下文中执行回调。保留注册者令牌，off 仍接受原函数。
  for (const name of ['on', 'addListener', 'prependListener']) {
    const register = emitter[name];
    if (!register) continue;
    emitter[name] = function (event, listener) {
      const scope = execution.getStore();
      if (!scope?.token) return register.call(this, event, listener);
      const bound = function (...args) {
        return execution.run(scope, () => {
          try {
            const result = listener.apply(this, args);
            return result?.catch ? result.catch(error => {
              if (error.code !== 'STALE_ACTION_OWNER') throw error;
            }) : result;
          } catch (error) {
            if (error.code !== 'STALE_ACTION_OWNER') throw error;
          }
        });
      };
      bound.listener = listener.listener || listener;
      // once 内部会以自己的 wrapper 作 removeListener 的参数。
      if (listener.listener) {
        const once = function (...args) {
          emitter.removeListener(event, once);
          return bound.apply(this, args);
        };
        once.listener = listener.listener;
        return register.call(this, event, once);
      }
      return register.call(this, event, bound);
    };
  }
}

export function guardActionWrites(bot) {
  if (installed.has(bot)) return;
  installed.add(bot);
  guardMethods(bot, writes);
  guardMethods(bot.pathfinder, ['goto', 'setGoal', 'setMovements', 'stop']);
  guardMethods(bot.tool, ['equipForBlock']);
  bindActionListeners(bot);
  bindActionListeners(bot._client);
  const write = bot._client.write;
  bot._client.write = function (packet, data) {
    // 插件定时器可能在动作返回后才发送数据包，保留协议心跳和服务器确认。
    if (businessPackets.has(packet) && !mayWrite(packet, [data])) return;
    const token = currentOwner();
    if (token?.isCurrent() && packet === 'use_item') {
      const offhand = data.hand === 1;
      const slot = bot.quickBarSlot;
      const item = offhand ? bot.inventory.slots[45] : bot.heldItem;
      if (item) {
        const use = {bot, slot, offhand, drawn:['bow','crossbow','trident'].includes(item.name)};
        use.releaseAllowed = () => token.ownsExecutor() && bot.usingHeldItem &&
          (offhand ? bot.inventory.slots[45] === item : bot.heldItem === item && bot.quickBarSlot === slot);
        token.heldUse = use;
      }
    }
    return write.apply(this, arguments);
  };
}
