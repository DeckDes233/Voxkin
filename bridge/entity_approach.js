import { assignNavigationIntent } from './navigation_session.js';
import { stopOwnedWrites } from './action_ownership.js';

export async function approachEntity(bot, target, GoalFollow, options = {}) {
  const { token, verify = () => bot.entity.position.distanceTo(target.position) <= 3 } = options;
  const signal = token?.signal;
  const player = bot.entity;
  const dimension = bot.game?.dimension;
  const present = () => Boolean(target?.position && target.isValid !== false &&
    (target.id == null || !bot.entities || bot.entities[target.id] === target));
  const cancelled = () => token?.cancelled || signal?.aborted || token?.isCurrent?.() === false;
  const cancellationError = () => Object.assign(new Error('接敌已取消'), { name: 'AbortError' });
  if (cancelled()) throw cancellationError();
  if (!present()) return false;
  if (verify()) return true;

  const goal = new GoalFollow(target, options.followRange ?? 2);
  const releaseIntent = assignNavigationIntent(bot, goal, token, 'combat');
  const timeoutMs = options.timeoutMs ?? 12000;
  return new Promise((resolve, reject) => {
    const startedAt = Date.now();
    let interval;
    let finished = false;
    const cleanup = () => {
      clearInterval(interval);
      bot.removeListener('goal_updated', onGoalUpdated);
      bot.removeListener('entityGone', onEntityGone);
      bot.removeListener('path_stop', onPathStop);
      for (const event of ['respawn', 'end', 'death']) bot.removeListener(event, onCancelled);
      signal?.removeEventListener('abort', onCancelled);
      releaseIntent();
      if (bot.pathfinder.goal !== goal) return;
      const clearGoal = () => bot.pathfinder.setGoal(null);
      if (token?.cancelled && token.ownsExecutor?.()) stopOwnedWrites(token, clearGoal);
      else if (token?.isCurrent?.() !== false) clearGoal();
    };
    const finish = (error, reached = false) => {
      if (finished) return;
      finished = true;
      cleanup();
      if (error) reject(error);
      else resolve(reached);
    };
    const onGoalUpdated = (updatedGoal) => {
      if (updatedGoal !== goal) finish(new Error('Approach interrupted by another action'));
    };
    const onEntityGone = entity => { if (entity === target) finish(null, false); };
    const onCancelled = () => finish(cancellationError());
    const onPathStop = () => finish(null, false);

    bot.on('goal_updated', onGoalUpdated);
    bot.on('entityGone', onEntityGone);
    bot.on('path_stop', onPathStop);
    for (const event of ['respawn', 'end', 'death']) bot.on(event, onCancelled);
    signal?.addEventListener('abort', onCancelled, { once: true });
    try {
      bot.pathfinder.setGoal(goal, true);
    } catch (error) {
      finish(error);
    }
    if (finished) return;
    interval = setInterval(() => {
      if (cancelled() || bot.entity !== player || bot.game?.dimension !== dimension) {
        onCancelled();
        return;
      }
      if (!present()) {
        finish(null, false);
        return;
      }
      if (verify()) {
        finish(null, true);
        return;
      }
      if (Date.now() - startedAt >= timeoutMs) finish(new Error('Approach timed out'));
    }, 100);
  });
}
