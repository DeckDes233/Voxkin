import { isDeepStrictEqual } from 'node:util';
import { assertWindowLease, unknownWindowState } from './window_sync.js';

const unresolvedOpens = new WeakMap();

function openSession({bot, sessionId}) {
  return {client: bot._client, world: bot.world, dimension: bot.game?.dimension, entity: bot.entity, sessionId};
}

function matchesOpenSession(left, right) {
  return left.client === right.client && left.world === right.world && left.dimension === right.dimension &&
    left.entity === right.entity && left.sessionId === right.sessionId;
}

function readyToClose(window) {
  // Mineflayer 收到首份窗口槽位数据后才扩展真实窗口对象。过早关闭会把空槽复制到背包。
  return typeof window.on !== 'function' || typeof window.close === 'function';
}

export function containerRange(window) {
  return { start: 0, end: window.inventoryStart ?? 27 };
}

export function inventoryRange(window) {
  const start = containerRange(window).end;
  return { start, end: window.inventoryEnd ?? start + 36 };
}

export function readWindowRange(window, { start, end }) {
  const counts = Object.create(null);
  for (const item of window.slots.slice(start, end)) {
    if (item?.name && item.count > 0) counts[item.name] = (counts[item.name] || 0) + item.count;
  }
  return counts;
}

function slotsIn({ start, end }) {
  return Array.from({ length: end - start }, (_, index) => start + index);
}

function compatible(source, target) {
  return source.name === target.name && (source.type == null || target.type == null || source.type === target.type) &&
    (source.metadata ?? 0) === (target.metadata ?? 0) && isDeepStrictEqual(source.nbt, target.nbt) &&
    isDeepStrictEqual(source.components, target.components) && isDeepStrictEqual(source.removedComponents, target.removedComponents);
}

export class WindowTransaction {
  constructor(ctx, window) {
    this.ctx = ctx;
    this.bot = ctx.bot;
    this.token = ctx.actionToken;
    this.window = window;
    this.confirmed = [];
    this.pending = null;
    if (this.token?.cancelled) this.token.claimLateWindow?.(window);
    else this.token?.claimWindow?.(window);
  }

  static async open(ctx, opener) {
    assertWindowLease(ctx.bot, null, ctx.actionToken);
    if (ctx.interrupted) throw new Error('打开窗口前操作被取消');
    if (ctx.bot.currentWindow) throw new Error('已有容器打开，无法确认新窗口归属');
    const window = await opener();
    if (!window) throw unknownWindowState(null, '没有确认打开窗口');
    const transaction = new WindowTransaction(ctx, window);
    try {
      transaction.assert();
      return transaction;
    } catch (error) {
      await transaction.close();
      throw unknownWindowState(window, error.message);
    }
  }

  static async openBlock(ctx, block, accepts) {
    const { bot } = ctx;
    const session = openSession(ctx);
    const old = unresolvedOpens.get(bot);
    if (old && !matchesOpenSession(old.session, session)) unresolvedOpens.delete(bot);
    else if (old) {
      assertWindowLease(bot, null, ctx.actionToken);
      // 未确认的请求只保留同会话的记录。后续动作可以观察和清理，但不能发送竞争的打开请求。
      const current = bot.currentWindow;
      if (!old.window && current && old.accepts(current)) old.window = current;
      if (old.window && current === old.window && readyToClose(current)) {
        await new WindowTransaction(ctx, old.window).close();
        unresolvedOpens.delete(bot);
        throw unknownWindowState(old.window, '已关闭上次迟到的窗口，需核对后重新执行');
      }
      if (old.window && !current) {
        unresolvedOpens.delete(bot);
        throw unknownWindowState(old.window, '上次迟到的窗口已关闭，需核对后重新执行');
      }
      throw unknownWindowState(null, '上次打开容器的请求仍未确认');
    }
    return WindowTransaction.open(ctx, async () => {
      if (typeof bot.on !== 'function' || typeof bot.activateBlock !== 'function') return bot.openBlock(block);
      // Mineflayer 的 openBlock 等待任意 windowOpen 且没有截止时间。监听必须随动作结束移除。
      return new Promise((resolve, reject) => {
        const hooks = ctx.actionToken?.cancelHooks;
        const pending = { session, accepts, window: null };
        let timer, settled = false;
        const finish = (error, window) => {
          if (settled) return;
          settled = true;
          clearTimeout(timer);
          bot.removeListener('windowOpen', onOpen);
          hooks?.delete(onCancel);
          if (error) reject(error);
          else resolve(window);
        };
        const onOpen = window => {
          if (window !== bot.currentWindow || !accepts(window)) return;
          if (!matchesOpenSession(session, openSession(ctx)) || ctx.sameWorldSession?.() === false) {
            finish(unknownWindowState(window, '等待容器时游戏会话已经变化'));
            return;
          }
          finish(null, window);
        };
        const timedOut = () => {
          if (matchesOpenSession(session, openSession(ctx)) && (ctx.sameWorldSession?.() ?? true) &&
              !['dead', 'disconnected'].includes(ctx.actionToken?.cancelStatus)) unresolvedOpens.set(bot, pending);
          finish(unknownWindowState(null, '没有确认打开指定容器'));
        };
        const onCancel = () => {
          clearTimeout(timer);
          // 只等已发出的打开请求，取消后不再次激活方块。
          timer = setTimeout(timedOut, 150);
        };
        bot.on('windowOpen', onOpen);
        hooks?.add(onCancel);
        timer = setTimeout(timedOut, 2000);
        try {
          assertWindowLease(bot, null, ctx.actionToken);
          Promise.resolve(bot.activateBlock(block)).catch(error => {
            if (error.code === 'STALE_ACTION_OWNER' && !bot.currentWindow && unresolvedOpens.get(bot) === pending) {
              unresolvedOpens.delete(bot);
            }
            finish(error);
          });
        } catch (error) {
          finish(error);
        }
      });
    });
  }

  assert(cleanup = false) {
    assertWindowLease(this.bot, this.window, this.token, cleanup);
    if (!cleanup && this.ctx.interrupted) throw new Error('窗口操作被取消');
  }

  async sync(timeoutMs = 2000) {
    this.assert();
    const synced = await this.ctx.syncWindow?.(this.window, timeoutMs);
    this.assert();
    if (synced === false || !this.ctx.syncWindow) throw unknownWindowState(this.window);
  }

  async click(slot, button, mode, { cleanup = false } = {}) {
    this.assert(cleanup);
    if (!this.ctx.clickWindowSlot) throw new Error('桥接没有提供窗口点击能力');
    if (!cleanup) this.pending = { window_id: this.window.id, slot, button, mode };
    await this.ctx.clickWindowSlot(this.window, slot, button, mode, cleanup);
    this.assert(cleanup);
  }

  async close() {
    const { bot, window, token } = this;
    if (window === bot.inventory || ('currentWindow' in bot && bot.currentWindow !== window)) return;
    const cleanup = token?.cancelled || (token?.isCurrent && !token.isCurrent());
    if (cleanup && !token?.canCleanup?.(window)) return;
    assertWindowLease(bot, window, token, Boolean(cleanup));
    try {
      if (cleanup && token?.withWindowCleanup) await token.withWindowCleanup(window, () => bot.closeWindow(window));
      else await bot.closeWindow(window);
      if (bot.currentWindow === window) throw new Error('当前窗口仍是原窗口');
    } catch (error) {
      throw this.outcome(unknownWindowState(window, `无法确认窗口关闭：${error.message}`));
    }
  }

  outcome(error) {
    if (!this.pending && error?.code !== 'UNKNOWN_WINDOW_STATE') return error;
    const unknown = unknownWindowState(this.window, error?.message);
    unknown.data = {
      ...error?.data,
      ...unknown.data,
      observed: { ...error?.data?.observed, ...unknown.data.observed, pending_click: this.pending },
      effects: { ...error?.data?.effects, confirmed_transfers: this.confirmed },
      continuation: { reconcile: 'inventory_and_container' },
    };
    return unknown;
  }

  transferExact(name, count, direction) {
    const container = containerRange(this.window);
    const inventory = inventoryRange(this.window);
    return this.transfer(name, count, direction === 'deposit' ? inventory : container,
      direction === 'deposit' ? container : inventory, { shift: true });
  }

  async transfer(name, count, source, target, { shift = false, observeConsumption = null } = {}) {
    this.assert();
    const { window } = this;
    let moved = 0;
    const targetSlots = slotsIn(target);
    try {
      while (moved < count) {
        if (window.selectedItem) throw unknownWindowState(window, '窗口光标已有物品');
        const available = slotsIn(source).filter(slot => window.slots[slot]?.name === name && window.slots[slot].count > 0);
        const remaining = count - moved;
        available.sort((a, b) => {
          const left = window.slots[a].count;
          const right = window.slots[b].count;
          return Number(left > remaining) - Number(right > remaining) || right - left;
        });
        let candidates;
        const from = available.find(slot => {
          const item = window.slots[slot];
          candidates = targetSlots.filter(targetSlot => {
            const stack = window.slots[targetSlot];
            return !stack || compatible(item, stack) && stack.count < (stack.stackSize || item.stackSize || 64);
          });
          return candidates.length > 0;
        });
        if (from === undefined) break;
        candidates.sort((a, b) => Number(!window.slots[a]) - Number(!window.slots[b]));
        const item = window.slots[from];
        const stackCount = item.count;
        const beforeSource = readWindowRange(window, source)[name] || 0;
        const beforeTarget = readWindowRange(window, target)[name] || 0;
        const consumption = observeConsumption?.();
        let planned = Math.min(stackCount, remaining);
        if (shift && stackCount <= remaining) {
          await this.click(from, 0, 1);
        } else {
          await this.click(from, 0, 0);
          let placed = 0;
          for (const slot of candidates) {
            const stack = window.slots[slot];
            if (stack && !compatible(item, stack)) continue;
            const room = Math.min((stack?.stackSize || item.stackSize || 64) - (stack?.count || 0), planned - placed);
            if (room <= 0 || !window.selectedItem) continue;
            if (window.selectedItem.count <= room) {
              const held = window.selectedItem.count;
              await this.click(slot, 0, 0);
              placed += held;
            } else {
              for (let index = 0; index < room && window.selectedItem; index += 1) {
                await this.click(slot, 1, 0);
                placed += 1;
              }
            }
            if (placed >= planned) break;
          }
          if (window.selectedItem) await this.click(from, 0, 0);
          planned = placed;
        }
        await this.sync();
        const sourceDecrease = beforeSource - (readWindowRange(window, source)[name] || 0);
        const targetIncrease = (readWindowRange(window, target)[name] || 0) - beforeTarget;
        const consumed = consumption?.() ?? 0;
        const confirmed = targetIncrease + consumed;
        if (window.selectedItem || sourceDecrease < 0 || confirmed > planned || sourceDecrease !== confirmed) {
          throw unknownWindowState(window, '源格、目标格或光标的确认结果不一致');
        }
        this.pending = null;
        if (confirmed <= 0) break;
        moved += confirmed;
        this.confirmed.push({ item: name, count: confirmed, source: { ...source }, target: { ...target } });
      }
      return moved;
    } catch (error) {
      throw this.outcome(error);
    }
  }
}
