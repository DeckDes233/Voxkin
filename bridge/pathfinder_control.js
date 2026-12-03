export function stopPathfinderAndClearGoal(pathfinder) {
  if (typeof pathfinder?.stop !== 'function' || typeof pathfinder.setGoal !== 'function') return false;
  pathfinder.stop();
  pathfinder.setGoal(null);
  return true;
}

// stop() 是软停止；清空 goal 才会让当前 goto 的 Promise 结束并释放监听器。
export async function gotoWithTimeout(pathfinder, goal, timeoutMs, message = '寻路超时', currentPosition) {
  let timedOut = false;
  const movement = pathfinder.goto(goal);
  const timer = setTimeout(() => {
    timedOut = true;
    stopPathfinderAndClearGoal(pathfinder);
  }, timeoutMs);
  try {
    const result = await movement;
    if (currentPosition && !goal.isEnd(currentPosition().floored())) {
      const error = new Error('寻路已结束，但实际坐标尚未进入目标范围');
      error.name = 'NoPath';
      throw error;
    }
    return result;
  } finally {
    clearTimeout(timer);
    if (timedOut) {
      const error = new Error(message);
      error.name = 'CollectTimeout';
      throw error;
    }
  }
}

// 路上已经实际入包时，释放这一次拾取的目标和 Mineflayer goto 的监听器。
export async function gotoUntilInventoryGain(pathfinder, goal, inventory, gained, cancelled, walk) {
  if (!cancelled() && gained()) return;
  const onSlot = () => {
    if (!cancelled() && gained() && pathfinder.goal === goal) stopPathfinderAndClearGoal(pathfinder);
  };
  inventory.on('updateSlot', onSlot);
  try {
    await walk();
  } catch (error) {
    if (cancelled() || !gained()) throw error;
  } finally {
    inventory.removeListener('updateSlot', onSlot);
  }
}

export function waitForInventoryGain(inventory, gained, timeoutMs, token) {
  if (gained() || token?.cancelled) return Promise.resolve();
  return new Promise(resolve => {
    const hooks = token?.cancelHooks || (token ? (token.cancelHooks = new Set()) : null);
    const finish = () => {
      clearTimeout(timer);
      hooks?.delete(finish);
      inventory.removeListener('updateSlot', onSlot);
      resolve();
    };
    const onSlot = () => { if (gained()) finish(); };
    const timer = setTimeout(finish, timeoutMs);
    inventory.on('updateSlot', onSlot);
    hooks?.add(finish);
  });
}
