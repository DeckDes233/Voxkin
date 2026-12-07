export function syncWindowWithLease(bot, window, token, toNotchSlot, timeoutMs = 2000) {
  if (!bot || !window || typeof bot._client?.write !== 'function') return Promise.resolve(false);
  try { assertWindowLease(bot, window, token); } catch { return Promise.resolve(false); }
  if (typeof bot.supportFeature === 'function' && !bot.supportFeature('stateIdUsed')) return Promise.resolve(true);
  const eventName = `setWindowItems:${window.id}`;
  const hooks = token?.cancelHooks || (token ? (token.cancelHooks = new Set()) : null);
  return new Promise((resolve) => {
    let settled = false;
    let timer = null;
    const cleanup = () => {
      if (timer) clearTimeout(timer);
      bot.removeListener(eventName, onSynchronized);
      bot.removeListener('windowClose', onClosed);
      hooks?.delete(cancel);
    };
    const finish = (synchronized) => {
      if (settled) return;
      settled = true;
      cleanup();
      resolve(synchronized);
    };
    const onSynchronized = () => {
      try { assertWindowLease(bot, window, token); } catch { return finish(false); }
      finish(true);
    };
    const onClosed = closed => { if (closed === window) finish(false); };
    const cancel = () => finish(false);
    bot.on(eventName, onSynchronized);
    bot.on('windowClose', onClosed);
    hooks?.add(cancel);
    timer = setTimeout(cancel, Math.max(1, Number(timeoutMs) || 2000));
    try {
      assertWindowLease(bot, window, token);
      bot._client.write('window_click', {
        windowId: window.id,
        stateId: -1,
        slot: -999,
        mouseButton: 2,
        mode: 5,
        changedSlots: [],
        cursorItem: toNotchSlot(window.selectedItem),
      });
    } catch {
      finish(false);
    }
  });
}

export async function writeWindowClickWithLease(bot, window, {
  slot,
  mouseButton,
  mode,
  stateId,
  toNotchSlot,
  token,
  wait,
  cleanup = false,
}) {
  assertWindowLease(bot, window, token, cleanup);
  if (!cleanup) token?.claimWindow?.(window);
  const click = {
    slot,
    mouseButton,
    mode,
    item: slot === -999 ? null : window.slots[slot] ?? null,
  };
  const changed = window.acceptClick(click) || [];
  const changedSlots = changed.map((location) => ({
    location,
    item: toNotchSlot(window.slots[location]),
  }));
  assertWindowLease(bot, window, token, cleanup);
  bot._client.write('window_click', {
    windowId: window.id,
    stateId,
    slot,
    mouseButton,
    mode,
    changedSlots,
    cursorItem: toNotchSlot(window.selectedItem),
  });
  await wait();
  assertWindowLease(bot, window, token, cleanup);
  return true;
}

export function unknownWindowState(window, detail = '') {
  const error = new Error(detail || `窗口 ${window?.id ?? '?'} 未同步，物品位置状态未知`);
  error.code = 'UNKNOWN_WINDOW_STATE';
  error.data = { reason: 'window_state_unknown', window_state_unknown: true, observed: { window_id: window?.id ?? null } };
  return error;
}

export function assertWindowLease(bot, window, token, cleanup = false) {
  if (window && 'currentWindow' in bot && (bot.currentWindow || bot.inventory) !== window) {
    throw unknownWindowState(window, '窗口已关闭或替换，物品位置状态未知');
  }
  if (cleanup) {
    if (!(token?.canCleanup ? token.canCleanup(window) : token?.cleanupDeadlineAt > Date.now())) {
      throw unknownWindowState(window, '窗口清理授权已到期');
    }
    return;
  }
  token?.assertCurrent?.();
  if (token?.cancelled) throw new Error(token.cancelReason || '窗口操作被取消');
}
