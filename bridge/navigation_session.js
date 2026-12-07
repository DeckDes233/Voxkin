import {AsyncLocalStorage} from 'node:async_hooks';
import {setImmediate as afterCallbacks, setTimeout as delay} from 'node:timers/promises';
import physicsModule from 'prismarine-physics';
import {inspectNavigationEdge, navigationHazard, navigationStandAt} from './navigation_risk.js';

const sessions = new WeakMap();
const managedPathfinders = new WeakMap();
const pathScope = new AsyncLocalStorage();
const interactionScope = new AsyncLocalStorage();
const MAX_YAW_RATE = 150 * Math.PI / 180;
const MAX_PITCH_RATE = 120 * Math.PI / 180;
const ARRIVAL_ANGLE = 0.035;
const STAIR_CENTER_RADIUS = 0.185;
const STAIR_CENTER_FRAMES = 20;
const STAIR_CENTER_HISTORY = 24;
const MOVEMENT = new Set(['forward', 'back', 'left', 'right', 'jump', 'sprint']);
const NO_INPUT = Object.freeze(Object.fromEntries([...MOVEMENT, 'sneak'].map(control => [control, false])));
const PLAYER_MOTION = new Set(['position', 'velocity']);
const TERRAIN_CHANGE = new Set(['body_collision', 'hazardous_block', 'water', 'unsupported_edge', 'unsupported_landing', 'unsafe_drop']);
const clamp = (value, limit) => Math.max(-limit, Math.min(limit, value));
export const shortestViewTurn = (from, to) => Math.atan2(Math.sin(to - from), Math.cos(to - from));
export const navigationDimension = bot => String(bot.game?.dimension ?? '').replace(/^minecraft:/, '');
export const navigationPosition = bot => {
  const {x, y, z} = bot.entity.position;
  return {x, y, z, dimension: navigationDimension(bot)};
};

function navigationError(name, reason, message) {
  return Object.assign(new Error(message), {name, code: reason});
}

function checkToken(token) {
  token?.assertCurrent?.();
  if (token?.cancelled) throw navigationError('PathStopped', 'navigation_cancelled', '导航已取消');
}

function physicsFrame(bot, timeoutMs = 500, signal) {
  if (signal?.aborted) return Promise.resolve(false);
  return new Promise(resolve => {
    const finish = observed => {
      clearTimeout(timer);
      bot.removeListener('physicsTick', onTick);
      signal?.removeEventListener('abort', onAbort);
      resolve(observed);
    };
    const onTick = () => queueMicrotask(() => finish(true));
    const onAbort = () => finish(false);
    const timer = setTimeout(onAbort, timeoutMs);
    bot.on('physicsTick', onTick);
    signal?.addEventListener('abort', onAbort, {once: true});
  });
}

async function verifySettledLanding(bot, verify, token, policy, world, dimension, actionDeadline) {
  const entity = bot.entity;
  if (entity?.onGround !== false || entity.isInWater || entity.isInLava || policy === 'swimming') return false;
  const origin = entity.position.clone();
  const deadline = Math.min(actionDeadline, performance.now() + 375);
  for (let frame = 0; frame <= 6; frame++) {
    checkToken(token);
    if (bot.entity !== entity || bot.world !== world || navigationDimension(bot) !== dimension) {
      throw navigationError('NoPath', 'navigation_world_changed', '移动过程中世界已变化');
    }
    const position = entity.position;
    if (bot.pathfinder.goal || origin.y - position.y > 1.05 || Math.hypot(position.x - origin.x, position.z - origin.z) > 0.6 ||
        entity.isInLava || entity.isInWater) return false;
    // 只有落脚列当前存在可站立的已加载面，才等待原地落稳。
    const support = navigationStandAt(bot, position, {rise: 0.02, drop: 1.05, policy});
    if (!support || origin.y - support.y > 1.05) return false;
    if (entity.onGround) return Math.abs(support.y - position.y) <= 0.025 && verify();
    const remaining = deadline - performance.now();
    if (frame === 6 || remaining <= 0 || !await physicsFrame(bot, Math.min(150, remaining), token?.signal)) {
      checkToken(token);
      return false;
    }
  }
  return false;
}

function canCoastOntoDryTread(bot, from, to, policy) {
  const column = to.floored();
  const inColumn = p => Math.floor(p.x) === column.x && Math.floor(p.z) === column.z;
  if (policy === 'swimming' || !bot.physics?.simulatePlayer || bot.controlState?.sneak || !inColumn(from) ||
      from.y - to.y < 0.25 || from.y - to.y > 1.25) return false;
  // 在同一列已核验的下台落点，先预测撤键后的物理轨迹。保留重力与惯性，不改脚位或速度。
  let unread = false;
  const world = {getBlock(p) {
    const block = bot.blockAt(p, false);
    if (!block) unread = true;
    return block;
  }};
  const state = new physicsModule.PlayerState(bot, NO_INPUT);
  for (let frame = 0; frame < 6; frame++) {
    bot.physics.simulatePlayer(state, world);
    if (unread || !inColumn(state.pos) || state.isInWater || state.isInLava || state.pos.y < to.y - 0.025) return false;
    if (state.onGround && Math.abs(state.pos.y - to.y) <= 0.025) {
      return Boolean(navigationStandAt(bot, state.pos, {rise: 0.025, drop: 0.025, policy}));
    }
  }
  return false;
}

class NavigationSession {
  constructor(bot, options = {}) {
    this.bot = bot;
    this.now = options.now ?? (() => performance.now());
    this.currentOwner = options.currentOwner ?? (() => null);
    this.runWithOwner = options.runWithOwner ?? ((_owner, action) => action());
    this.assertCurrent = options.assertCurrent ?? (() => {});
    this.rawLook = bot.look?.bind(bot);
    this.lastTurn = this.now();
    this.path = null;
    this.retired = new Set();
    this.intent = null;
    this.manual = null;
    this.lastView = null;
    this.viewEvents = [];
    this.viewEventSequence = 0;
    this.reset = null;
  }

  event(event, data = {}) {
    this.viewEvents.push({event, at_ms: this.now(), sequence: ++this.viewEventSequence, ...data});
    if (this.viewEvents.length > 32) this.viewEvents.shift();
  }

  check(lease) {
    this.assertCurrent(lease.owner);
    checkToken(lease.token);
    return lease.check?.() !== false;
  }

  aligned(yaw, pitch) {
    const entity = this.bot.entity;
    return Math.abs(shortestViewTurn(entity.yaw, yaw)) <= ARRIVAL_ANGLE && Math.abs(entity.pitch - pitch) <= ARRIVAL_ANGLE;
  }

  applyView(lease, yaw, pitch, mode = 'normal', reason) {
    const entity = this.bot.entity;
    if (!this.rawLook || ![entity?.yaw, entity?.pitch, yaw, pitch].every(Number.isFinite)) return false;
    if (this.aligned(yaw, pitch)) return true;
    const now = this.now();
    // 物理帧补算可能在同一时刻连发，不能让每次补算都有一个完整帧的转弯量。
    const dt = Math.max(0, Math.min(0.1, (now - this.lastTurn) / 1000));
    const yawDelta = shortestViewTurn(entity.yaw, yaw);
    const pitchDelta = pitch - entity.pitch;
    // Mineflayer 把角度按 0.15° 鼠标步长取整。先向内取整，使实际写入仍服从限速。
    const sensitivity = 0.15 * Math.PI / 180;
    const step = (delta, rate) => mode === 'emergency' ? delta
      : Math.sign(delta) * Math.floor(Math.abs(clamp(delta, rate * dt)) / sensitivity) * sensitivity;
    const nextYaw = entity.yaw + step(yawDelta, MAX_YAW_RATE);
    const nextPitch = entity.pitch + step(pitchDelta, MAX_PITCH_RATE);
    if (nextYaw === entity.yaw && nextPitch === entity.pitch) return false;
    const previousYaw = entity.yaw;
    this.lastTurn = now;
    // 这次写入已按实际时间限速。force 只让 Mineflayer 同步这一个小步的网络朝向。
    void this.rawLook(nextYaw, nextPitch, true);
    const unwrapped = this.lastView?.continuous_yaw_rad ?? previousYaw;
    const observedTurn = shortestViewTurn(previousYaw, entity.yaw);
    this.lastView = {source: lease.source, mode, reason: reason ?? null, yaw_rad: entity.yaw,
      yaw_target_rad: yaw, continuous_yaw_rad: unwrapped + observedTurn, pitch_rad: entity.pitch,
      yaw_velocity_rad_s: dt > 0 ? observedTurn / dt : null, owner: lease.owner?.actionId ?? lease.token?.actionId ?? null};
    this.event('view', this.lastView);
    return this.aligned(yaw, pitch);
  }

  async turn(yaw, pitch, {source = 'skill', mode = 'normal', reason, check, token, requirePhysicsFrame = false} = {}) {
    if (![yaw, pitch].every(Number.isFinite)) return false;
    if (mode === 'emergency' && !reason) throw new Error('紧急转向需要记录原因');
    const path = pathScope.getStore();
    if (path?.session === this) {
      if (this.path !== path || !this.check(path)) return false;
      const interaction = interactionScope.getStore();
      if (interaction?.session === this) {
        return this.completeTurn({...path, source: interaction.source}, yaw, pitch, mode, reason,
          () => this.checkPath(path), true);
      }
      path.aligned = this.applyView(path, yaw, pitch, mode, reason);
      return path.aligned;
    }
    if (this.bot.pathfinder?.goal) return false;
    const lease = {owner: this.currentOwner(), source, check, token};
    this.manual = lease;
    this.event('view_handoff', {source});
    try {
      return await this.completeTurn(lease, yaw, pitch, mode, reason,
        () => this.manual === lease && !this.bot.pathfinder?.goal && this.check(lease), requirePhysicsFrame);
    } finally {
      if (this.manual === lease) this.manual = null;
    }
  }

  async completeTurn(lease, yaw, pitch, mode, reason, valid, requireFrame) {
    const deadline = performance.now() + 1800;
    do {
      if (!valid()) return false;
      if (this.applyView(lease, yaw, pitch, mode, reason)) {
        if (!requireFrame) return true;
        // 物理帧发出方向包后才允许点击或挖掘，避免本地刚转稳但服务器还没收到朝向。
        return await physicsFrame(this.bot) && valid() && this.aligned(yaw, pitch);
      }
      await delay(25);
    } while (performance.now() < deadline);
    return false;
  }

  setPath(goal) {
    this.manual = null;
    const previous = this.path;
    if (previous?.pending.size) this.retired.add(previous);
    if (previous?.exclusions && previous.movements.exclusionAreasStep === previous.exclusions) {
      previous.movements.exclusionAreasStep = previous.originalExclusions;
    }
    const intent = this.intent?.goal === goal ? this.intent : null;
    this.path = goal ? {session: this, goal, token: intent?.token, policy: intent?.policy ?? 'cruise',
      owner: this.currentOwner(), source: 'pathfinder', dimension: navigationDimension(this.bot),
      world: this.bot.world, nodes: [], aligned: false, failed: new Set(), centeredEdges: new Set(), lastProgress: this.now(),
      progressAt: this.bot.entity?.position?.clone(), pending: new Set()} : null;
    if (this.path && this.bot.pathfinder.movements?.exclusionAreasStep) {
      const path = this.path;
      path.movements = this.bot.pathfinder.movements;
      path.originalExclusions = path.movements.exclusionAreasStep;
      path.exclusions = [...path.originalExclusions, block => {
        if (!block?.position) return 100;
        const p = block.position;
        if ([p, p.offset(0, 1, 0), p.offset(0, -1, 0)].some(pos => path.failed.has(pos.toString()))) return 100;
        const danger = navigationHazard(block);
        return danger && (danger !== 'water' || path.policy !== 'swimming') ? 100 : 0;
      }];
      path.movements.exclusionAreasStep = path.exclusions;
    }
    this.event('view_handoff', {source: goal ? 'pathfinder' : null, goal: goal?.constructor?.name ?? null});
  }

  checkPath(path) {
    try {
      return this.path === path && this.check(path) && navigationDimension(this.bot) === path.dimension && this.bot.world === path.world;
    } catch {
      return false;
    }
  }

  edge(path) {
    const from = this.bot.entity.position;
    const next = path.nodes.find(node => Math.abs(node.x - from.x) > 0.35 || Math.abs(node.z - from.z) > 0.35 ||
      Math.abs(node.y - from.y) >= 1) ?? path.goal.entity?.position;
    if (!next) return {allowed: true};
    if (next.toBreak?.length || next.toPlace?.length || this.bot.pathfinder.isMining?.() || this.bot.pathfinder.isBuilding?.()) {
      // 打开门、破障或搭点是插件交互。改变地形后的下一条移动边仍要复查。
      return {allowed: true};
    }
    const to = from.offset(next.x - from.x, next.y - from.y, next.z - from.z);
    path.next = to.floored();
    const jump = Math.hypot(to.x - from.x, to.z - from.z) > 1.55 || to.y - from.y > 0.6;
    const options = {policy: path.policy, jump, maxDrop: Math.min(3, this.bot.pathfinder.movements?.maxDropDown ?? 2),
      airborne: this.bot.entity.onGround === false};
    const edge = inspectNavigationEdge(this.bot, from, to, options);
    if (edge.reason === 'body_collision' && next === path.nodes[0]) this.stageStairCentering(path, from, to, options);
    if (edge.allowed && path.nodes.length === 1 && next === path.nodes[0]) edge.coast = canCoastOntoDryTread(this.bot, from, to, path.policy);
    return edge;
  }

  stairCenteringSafe(path, stage, position) {
    const {entity} = this.bot;
    const {foot, center, to, options} = stage;
    return !entity.isInWater && !entity.isInLava && position.floored().equals(foot) && Math.abs(position.y - foot.y) <= 0.025 &&
      Boolean(navigationStandAt(this.bot, position, {rise: 0.025, drop: 0.025, policy: path.policy})) &&
      inspectNavigationEdge(this.bot, position, center, {policy: path.policy, maxDrop: 0}).allowed &&
      inspectNavigationEdge(this.bot, center, to, options).allowed;
  }

  stageStairCentering(path, position, to, options) {
    if (path.policy === 'swimming' || this.bot.entity.onGround !== true) return;
    const foot = position.floored(), destination = to.floored();
    if (Math.abs(destination.x - foot.x) + Math.abs(destination.z - foot.z) !== 1 ||
        Math.abs(to.y - position.y - 1) > 0.025) return;
    const center = foot.offset(0.5, 0, 0.5);
    const behind = (center.x - position.x) * (destination.x - foot.x) + (center.z - position.z) * (destination.z - foot.z);
    const key = `${foot}:${destination}`;
    if (behind <= STAIR_CENTER_RADIUS || path.centeredEdges.has(key)) return;
    const stage = {foot, center, to, options, frames: 0};
    if (!this.stairCenteringSafe(path, stage, position)) return;
    path.centeredEdges.add(key);
    if (path.centeredEdges.size > STAIR_CENTER_HISTORY) path.centeredEdges.delete(path.centeredEdges.values().next().value);
    path.stairCentering = stage;
    this.event('stair_centering', {cell: foot.toString(), next: destination.toString()});
  }

  advanceStairCentering(path) {
    const stage = path.stairCentering;
    const {position, onGround} = this.bot.entity;
    const stop = () => { for (const control of MOVEMENT) this.bot.setControlState(control, false); };
    stop();
    if (++stage.frames > STAIR_CENTER_FRAMES || !this.stairCenteringSafe(path, stage, position)) {
      path.stairCentering = null;
      path.blocked = 'body_collision';
      return true;
    }
    const dx = stage.center.x - position.x, dz = stage.center.z - position.z;
    if (Math.hypot(dx, dz) <= STAIR_CENTER_RADIUS) {
      if (onGround && inspectNavigationEdge(this.bot, position, stage.to, stage.options).allowed) {
        path.stairCentering = null;
        this.event('stair_centered', {cell: stage.foot.toString()});
        return false;
      }
      return true;
    }
    // 只在已落脚的这一格低速居中。留在同一视角和动作所有者，继续等待真实脚位。
    path.aligned = this.applyView(path, Math.atan2(-dx, -dz), 0);
    path.edge = {allowed: true};
    if (path.aligned) this.bot.setControlState('forward', true);
    return true;
  }

  preparePillar(path) {
    const target = path.nodes[0]?.toPlace?.[0];
    if (target?.jump) path.pillarTarget = target;
    if (!path.pillarTarget) return;
    const {x, y, z, dx, dy, dz} = path.pillarTarget;
    const position = this.bot.entity.position;
    const facePoint = position.offset(x + 0.5 + dx * 0.5 - position.x,
      y + 0.5 + dy * 0.5 - position.y, z + 0.5 + dz * 0.5 - position.z);
    const {yaw, pitch} = pointAngles(this.bot, facePoint);
    path.pillarAligned = this.applyView({...path, source:'pathfinder_pillar'}, yaw, pitch);
  }

  trackOperation(path, pending) {
    if (!path || path.session !== this || typeof pending?.then !== 'function') return pending;
    path.pending.add(pending);
    const finish = async () => {
      // 旧 equip 后还会有原生 dig 回调。让同一事件循环内的 .catch/.then 收尾再恢复新路线。
      await afterCallbacks();
      path.pending.delete(pending);
      if (path.pending.size === 0) this.retired.delete(path);
    };
    void pending.then(finish, finish);
    return pending;
  }

  blocked(path, reason) {
    if (this.path !== path) return;
    if (path.movements && typeof this.bot.pathfinder.setMovements === 'function' && path.next &&
        TERRAIN_CHANGE.has(reason) && path.failed.size < 3 && !path.failed.has(path.next.toString())) {
      // 用新观察排除这条已失败边附近的格子，在同一个 Goal 内从实际脚位重算。
      path.failed.add(path.next.toString());
      path.blocked = null;
      this.event('replan_requested', {reason, cell: path.next.toString()});
      this.bot.pathfinder.setMovements(path.movements);
      return;
    }
    if (this.intent?.goal === path.goal) this.intent.reason = reason;
    this.event('route_blocked', {reason});
    this.bot.pathfinder.setGoal(null);
  }
}

function state(bot) {
  let session = sessions.get(bot);
  if (!session) {
    session = new NavigationSession(bot);
    sessions.set(bot, session);
  }
  return session;
}

export function turnView(bot, yaw, pitch, options) {
  return state(bot).turn(yaw, pitch, options);
}

function pointAngles(bot, point) {
  const entity = bot.entity;
  const dx = point.x - entity.position.x, dz = point.z - entity.position.z;
  const dy = point.y - entity.position.y - (entity.eyeHeight ?? 1.62);
  const horizontal = Math.hypot(dx, dz);
  // 近乎垂直时，水平偏差在瞄准容差内，不用为脚下一点横移另转半圈。
  const verticalAim = horizontal <= Math.max(0.001, Math.abs(dy) * Math.tan(ARRIVAL_ANGLE / 2));
  return {yaw: verticalAim ? entity.yaw : Math.atan2(-dx, -dz), pitch: Math.atan2(dy, horizontal)};
}

export function aimView(bot, point, options) {
  const {yaw, pitch} = pointAngles(bot, point);
  return turnView(bot, yaw, pitch, options);
}

export function navigationViewSnapshot(bot, {includeEvents = true, afterEvent = 0} = {}) {
  const session = sessions.get(bot);
  if (!session) return null;
  const snapshot = {view: session.lastView, view_owner: session.path ? 'pathfinder' : session.manual?.source ?? null,
    replan: session.reset};
  if (includeEvents) snapshot.view_events = session.viewEvents.filter(event => event.sequence > afterEvent);
  return snapshot;
}

export function managedNavigationBot(pathfinder) {
  return managedPathfinders.get(pathfinder);
}

export function assignNavigationIntent(bot, goal, token, policy = 'cruise') {
  const session = sessions.get(bot);
  const intent = {goal, token, policy};
  if (session) session.intent = intent;
  return () => { if (session?.intent === intent) session.intent = null; };
}

export function navigationCallbackCurrent() {
  const path = pathScope.getStore();
  return !path || path.session.checkPath(path);
}

export function pathfinderCallbackActive() {
  return Boolean(pathScope.getStore());
}

function guardNativeInteraction(bot, session, method) {
  const native = bot[method];
  if (typeof native !== 'function') return;
  bot[method] = function (...args) {
    if (interactionScope.getStore()?.session === session) return native.apply(this, args);
    const path = pathScope.getStore();
    const interaction = {session, source: `mineflayer_${method}`};
    if (path) path.interaction = interaction;
    const pending = interactionScope.run(interaction, async () => {
      try { return await native.apply(this, args); }
      finally {
        if (path?.interaction === interaction) {
          path.interaction = null;
          path.pillarTarget = null;
        }
      }
    });
    return session.trackOperation(path, pending);
  };
}

// 原生 fullStop 会改写脚位和速度。插件可读取它们来规划，但真正的移动只能由物理帧和服务器更新。
function pathfinderBotView(bot) {
  const players = new WeakMap();
  const entities = new WeakMap();
  const playerView = player => {
    if (!player) return player;
    if (!players.has(player)) players.set(player, new Proxy(player, {
      get(target, key) {
        const value = Reflect.get(target, key);
        return PLAYER_MOTION.has(key) && value ? value.clone?.() ?? {...value} : value;
      },
      set(target, key, value) {
        return PLAYER_MOTION.has(key) || Reflect.set(target, key, value);
      },
    }));
    return players.get(player);
  };
  return new Proxy(bot, {
    get(target, key) {
      const value = Reflect.get(target, key);
      if (key === 'entity') return playerView(value);
      if (key === 'entities' && value) {
        if (!entities.has(value)) entities.set(value, new Proxy(value, {
          get(table, id) {
            const entity = Reflect.get(table, id);
            // Movements 查重时按对象身份排除自身。
            return entity === bot.entity ? playerView(entity) : entity;
          },
        }));
        return entities.get(value);
      }
      return typeof value === 'function' ? value.bind(target) : value;
    },
  });
}

export function navigationPathfinderPlugin(plugin, options = {}) {
  return (bot, pluginOptions) => {
    const previousTicks = new Set(bot.listeners('physicsTick'));
    plugin(pathfinderBotView(bot), pluginOptions);
    const session = new NavigationSession(bot, options);
    sessions.set(bot, session);
    managedPathfinders.set(bot.pathfinder, bot);
    const ticks = bot.listeners('physicsTick').filter(listener => !previousTicks.has(listener));
    for (const tick of ticks) bot.removeListener('physicsTick', tick);
    const originalSetGoal = bot.pathfinder.setGoal.bind(bot.pathfinder);
    const originalControl = bot.setControlState.bind(bot);
    bot.pathfinder.setGoal = (goal, dynamic) => {
      if (goal && session.path?.goal === goal && bot.pathfinder.goal === goal) return;
      session.setPath(goal);
      // 清除控制键由换权动作负责。插件前一条路径的异步上下文不能拥有这次清理。
      return pathScope.exit(() => originalSetGoal(goal, dynamic));
    };
    bot.on('path_update', result => {
      if (!session.path) return;
      session.path.nodes = result.path ?? [];
      if (session.intent?.goal === session.path.goal) session.intent.emptyNoPath = result.status === 'noPath' && !result.path?.length;
      session.path.pillarTarget = null;
      if (session.path.nodes[0]?.toPlace?.[0]?.jump) session.preparePillar(session.path);
      if (session.reset) session.reset.elapsed_ms = session.now() - session.reset.at_ms;
    });
    bot.on('path_reset', reason => {
      if (!session.path) return;
      session.path.nodes = [];
      session.path.stairCentering = null;
      session.path.pillarTarget = null;
      session.reset = {reason, at_ms: session.now(), elapsed_ms: null};
      session.event('goal_reset', {reason});
      if (reason === 'stuck' && session.now() - session.path.lastProgress > 5500) session.path.blocked = 'navigation_no_progress';
    });
    const releaseAfterNativeStop = () => {
      const path = session.path;
      queueMicrotask(() => { if (session.path === path && !bot.pathfinder.goal) session.setPath(null); });
    };
    bot.on('goal_reached', releaseAfterNativeStop);
    bot.on('path_stop', releaseAfterNativeStop);
    bot.on('forcedMove', () => {
      session.manual = null;
      session.lastView = null;
      if (session.path) session.blocked(session.path, 'server_position_correction');
    });
    bot.look = (yaw, pitch) => turnView(bot, yaw, pitch, {source: 'mineflayer_look'});
    bot.lookAt = async point => {
      const interaction = interactionScope.getStore();
      const ready = await aimView(bot, point, {source: interaction?.source ?? 'mineflayer_look_at',
        requirePhysicsFrame: interaction?.session === session});
      if (!ready && interaction?.session === session) throw navigationError('ViewUnverified', 'view_unverified', '交互前未确认朝向');
      return ready;
    };
    for (const method of ['dig', 'placeBlock', '_placeBlockWithOptions', 'activateBlock']) {
      guardNativeInteraction(bot, session, method);
    }
    const equip = bot.equip;
    if (typeof equip === 'function') {
      bot.equip = function (...args) {
        return session.trackOperation(pathScope.getStore(), equip.apply(this, args));
      };
    }
    bot.setControlState = (control, value) => {
      const path = pathScope.getStore();
      if (path?.session === session && value && MOVEMENT.has(control)) {
        if (!session.checkPath(path)) return;
        if (control === 'jump' && bot.pathfinder.isBuilding?.() && path.pillarAligned === false) {
          return originalControl(control, false);
        }
        const edge = path.edge ?? (path.edge = session.edge(path));
        if (!edge.allowed) {
          if (!path.stairCentering) path.blocked = edge.reason;
          return originalControl(control, false);
        }
        if (edge.coast || !path.aligned && !bot.pathfinder.isBuilding?.()) return originalControl(control, false);
      }
      return originalControl(control, value);
    };
    for (const tick of ticks) bot.on('physicsTick', (...args) => {
      const path = session.path;
      if (!path || !bot.pathfinder.goal) return;
      if (session.retired.size) return;
      if (!session.checkPath(path)) {
        session.blocked(path, 'navigation_owner_expired');
        return;
      }
      session.runWithOwner(path.owner, () => pathScope.run(path, () => {
        if (path.progressAt && bot.entity.position.distanceTo(path.progressAt) >= 0.15) {
          path.progressAt = bot.entity.position.clone();
          path.lastProgress = session.now();
        }
        path.edge = null;
        if (!path.interaction && (!path.stairCentering || !session.advanceStairCentering(path))) {
          session.preparePillar(path);
          tick(...args);
        }
        if (path.blocked) session.blocked(path, path.blocked);
      }));
    });
  };
}

export async function runNavigationGoal(bot, goal, timeoutMs, {token, verify, policy = 'cruise', message = '寻路超时'} = {}) {
  const pathfinder = bot.pathfinder;
  if (!pathfinder?.goto) throw navigationError('NoPath', 'navigation_unavailable', '当前没有寻路能力');
  const session = sessions.get(bot);
  token ??= session?.currentOwner();
  checkToken(token);
  const start = navigationPosition(bot);
  const world = bot.world;
  const actionDeadline = performance.now() + timeoutMs;
  const verifyArrival = verify && (() => {
    if (!verify()) return false;
    if (policy === 'swimming') return true;
    const entity = bot.entity;
    if (!entity || entity.onGround === false) return false;
    // 方块先变化时，上一物理帧的 onGround 标记仍可能为真。
    return !managedPathfinders.has(pathfinder) || Boolean(navigationStandAt(bot, entity.position, {rise: 0.025, drop: 0.025, policy}));
  });
  const intent = {goal, token, policy, start, reason: null};
  if (session) session.intent = intent;
  const stopOwnedGoal = () => { if (pathfinder.goal === goal) pathfinder.setGoal(null); };
  const timer = setTimeout(() => {
    intent.reason = 'navigation_timeout';
    if (token?.isCurrent?.() !== false) stopOwnedGoal();
  }, timeoutMs);
  if (token) (token.cancelHooks ??= new Set()).add(stopOwnedGoal);
  try {
    if (verifyArrival?.()) return;
    await pathfinder.goto(goal);
    checkToken(token);
    if (navigationDimension(bot) !== start.dimension || bot.world !== world) {
      throw navigationError('NoPath', 'navigation_world_changed', '移动过程中世界已变化');
    }
    const arrived = verifyArrival && (verifyArrival() ||
      await verifySettledLanding(bot, verifyArrival, token, policy, world, start.dimension, actionDeadline));
    // 原生 goto 将任何空路径视为结束，连 noPath 也会 resolve。
    if (!arrived && intent.emptyNoPath) throw navigationError('NoPath', 'navigation_no_path', '当前没有可执行的寻路路线');
    if (verifyArrival && !arrived) {
      throw navigationError('NoPath', 'arrival_unverified', '寻路结束后仍未进入目标范围');
    }
  } catch (error) {
    checkToken(token);
    if (intent.reason) throw navigationError(intent.reason === 'navigation_timeout' ? 'CollectTimeout' : 'NoPath', intent.reason,
      intent.reason === 'navigation_timeout' ? message : '路线发生变化，已停在实际位置');
    throw error;
  } finally {
    clearTimeout(timer);
    token?.cancelHooks?.delete(stopOwnedGoal);
    if (!session || session.intent === intent) {
      if (token?.isCurrent?.() !== false) stopOwnedGoal();
      if (session) session.intent = null;
    }
  }
}

export function coordinateArrival(position, target, radius, horizontalOnly = false) {
  const dx = target.x - position.x, dy = horizontalOnly ? 0 : target.y - position.y, dz = target.z - position.z;
  return Math.hypot(dx, dy, dz) <= radius + 0.001;
}
