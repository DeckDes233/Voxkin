import {coordinates, createRouteView, finite, isPoint} from './route.js';

const $ = (id) => document.getElementById(id);
const unknown = '—';
const maxFeed = 140;
const dimensionNames = {overworld: '主世界', the_nether: '下界', nether: '下界', the_end: '末地', end: '末地'};
const itemNames = {
  wooden_pickaxe: '木镐', crafting_table: '工作台', stone_pickaxe: '石镐', stone_sword: '石剑',
  furnace: '熔炉', iron_pickaxe: '铁镐', iron_sword: '铁剑', shield: '盾牌', bucket: '空桶',
  diamond_pickaxe: '钻石镐', blaze_rod: '烈焰棒', ender_pearl: '末影珍珠', raw_iron: '粗铁',
  iron_ingot: '铁锭', obsidian: '黑曜石', cobblestone: '圆石', oak_log: '橡木原木',
};
const groupLabels = {
  goal_action_started: ['action', 'Core 派发'],
  goal_action_progress: ['action', '已记录动作进度'],
  goal_action_terminal_failure_replanned: ['action', '动作失败后重新规划'],
  goal_action_terminal_s4_safe_stop_replanned: ['action', '安全停止后重新规划'],
  pending_action_reconciled: ['action', '动作已核对'],
  goal_action_finished: ['action', '动作已验收'],
  goal_action_recovered: ['action', '动作已对账'],
  goal_method_condition_missing: ['action', '动作未达条件'],
  goal_action_failed: ['action', '动作失败'],
  bridge_action_result: ['action', 'Bridge 回执'],
  action_progress: ['action', 'Bridge 执行'],
  action_started: ['action', '对话动作'],
  action_finished: ['action', '对话动作回执'],
  action_failed: ['action', '对话动作失败'],
  action_cancelled: ['player', '对话动作已取消'],
  action_skipped: ['action', '对话动作未启动'],
  actions_cancelled: ['player', '玩家已中断动作'],
  player_death: ['world', '死亡观察'],
  player_respawn: ['world', '重生观察'],
  bridge_world_unavailable: ['world', '世界连接中断'],
  bridge_disconnected: ['world', 'Bridge 断开'],
  bridge_state: ['world', '世界观察'],
  nav_update: ['world', '寻路变化'],
  reflex_event: ['world', '生存反射'],
  goal_done: ['task', '阶段通过'],
  goal_event: ['task', '阶段证据'],
  goal_blocked: ['task', '目标受阻'],
  goal_recovery_started: ['task', '续跑与对账'],
  death_recovery_started: ['task', '重生恢复'],
  cognitive_call_skipped: ['cognitive', '未发起模型'],
  cognitive_recovery_selected: ['cognitive', '选定恢复策略'],
  cognitive_diagnosis_selected: ['cognitive', '选定诊断'],
  cognitive_diagnosis_observed: ['cognitive', '诊断观察回执'],
  cognitive_recovery_invalidated: ['cognitive', '恢复策略已作废'],
  cognitive_recovery_admission_retried: ['cognitive', '策略重新准入'],
  cognitive_resume_original: ['cognitive', '恢复原目标'],
  cognitive_call: ['cognitive', '模型账本'],
  llm_delta: ['cognitive', '对话模型开始返回'],
  turn_interrupted: ['player', '对话打断'],
  actions_cancel_requested: ['player', '动作取消请求'],
  player_control: ['player', '玩家与自主状态'],
  ui_command: ['player', 'Studio 操作'],
};
const phaseLabels = {
  MONITORING: ['◌ 监测中', 'muted'], PROGRESSING: ['● 监测中', 'notice'],
  STAGNATING: ['⚠ 进展停滞', 'warning'], RECOVERING: ['↻ 恢复中', 'warning'],
  ESCALATING: ['↑ 正在升级', 'notice'], RESUMED: ['✓ 已恢复原目标', 'positive'],
  SUSPENDED: ['Ⅱ 已挂起', 'warning'], FAILED: ['× 失败', 'negative'], COMPLETED: ['✓ 已完成', 'positive'],
};
const noCallReasons = {
  unsafe_context: '最新观察未确认处境安全',
  missing_brain: '没有配置策略模型',
  brain_disabled: '策略模型已关闭',
  interrupts_disabled: '未开启认知中断',
  single_candidate: '只有一个已验证候选，可直接执行',
  experience: '沿用已验证的恢复经验',
  observation_pending: '正在等待补充观察',
  diagnosis_already_tried: '同一次故障已做过诊断',
  call_limit: '本任务调用次数已到上限',
  token_limit_or_unknown: 'Token 预算已到上限或历史用量未知',
  cost_limit_or_unknown: '费用预算已到上限或历史费用未知',
  duplicate: '同一次故障已登记模型请求',
  circuit_open: '这类故障已达到调用上限',
  cooldown: '模型调用间隔尚未到',
  no_safe_route: '未观察到安全改道',
};
const controlLabels = {
  waiting: '等待玩家或空闲计时',
  survival_requested: '等待开始连续生存',
  survival: '连续生存中',
  survival_blocked: '连续生存受阻',
  survival_paused: '连续生存已暂停',
  complete: '连续生存序列结束',
};

const clock = new Intl.DateTimeFormat('zh-CN', {hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false});
const epoch = (seconds) => finite(seconds) && seconds > 0 ? seconds * 1000 : null;
const time = (ms) => finite(ms) && ms > 0 && ms < 8.64e15 ? clock.format(ms) : unknown;
const n = (value, places = 1) => finite(value) ? new Intl.NumberFormat('zh-CN', {maximumFractionDigits: places}).format(value) : unknown;
const ms = (value) => finite(value) ? n(value) + ' ms' : unknown;
const blocks = (value) => finite(value) ? n(value) + ' 格' : unknown;
const deg = (raw, yaw = true) => finite(raw) ? n(yaw ? ((raw * 180 / Math.PI % 360) + 360) % 360 : raw * 180 / Math.PI) + '°' : unknown;
const item = (name) => itemNames[name] || name || unknown;
const safetyHolds = (executor) => executor?.safety_active === true || executor?.safety_handoff_pending === true;
const dimension = (name) => name ? dimensionNames[name.replace(/^minecraft:/, '')] || name : unknown;
const text = (id, value) => {
  const node = $(id);
  const display = value === null || value === undefined || value === '' ? unknown : String(value);
  if (node.textContent !== display) node.textContent = display;
};
function badge(id, label, tone) {
  text(id, label);
  $(id).dataset.tone = tone;
}

function element(tag, className, value) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (value !== undefined) node.textContent = value;
  return node;
}

function acceptanceItems(condition, items = {}) {
  if (condition?.type === 'inventory') Object.assign(items, condition.items);
  for (const child of condition?.conditions || []) acceptanceItems(child, items);
  return items;
}

function describeAcceptance(condition) {
  if (!condition) return '当前阶段未提供验收条件';
  switch (condition.type) {
    case 'all':
      return (condition.conditions || []).map(describeAcceptance).join('；');
    case 'inventory':
      return Object.entries(condition.items || {}).map(([name, count]) => '持有 ' + count + ' × ' + item(name)).join('；');
    case 'dimension':
      return '位于' + dimension(condition.value);
    case 'event':
      return condition.event === 'ender_dragon_killed' ? '收到末影龙击杀证据' : '记录 ' + condition.event;
    case 's2_prepared':
      return '在主世界存活，饥饿值 ≥ ' + condition.min_food
        + '，处于封闭且有床的庇护所内。进入过夜晚时，还需睡眠或守夜及天亮证据。';
    default:
      return condition.type || unknown;
  }
}

function describeStage(stage, run) {
  const task = stage.task || {};
  const status = task.status;
  if (!status) return ['◌ 未开始', 'muted'];
  if (status === 'done') return ['✓ 已完成', 'positive'];
  if (status === 'failed') return ['× 失败', 'negative'];
  if (['paused_by_user', 'blocked', 'cancelled', 'disconnected'].includes(status)) return ['Ⅱ 已挂起', 'warning'];
  if (['RECOVERING', 'ESCALATING'].includes(task.phase) || ['recovering', 'unknown', 'preempted', 'dead'].includes(status)) {
    return ['↻ 恢复中', 'warning'];
  }
  if (task.id === run.task_id && run.running) return [status === 'waiting' ? '◷ 等待观察' : '● 执行中', 'notice'];
  return ['◷ 待续跑', 'muted'];
}

function activityLabel(tool, nav, working) {
  if (!tool) return working ? '等待下一步' : '当前无动作';
  if (/(^|_)(mine|strip|drill)(_|$)/.test(tool) || /obsidian/.test(tool)) return '采矿';
  if (/^(craft|make|prepare_bow)/.test(tool)) return '制作';
  if (/^smelt/.test(tool)) return '熔炼';
  if (/fight|hunt|raid|attack|defend/.test(tool)) return '战斗 / 狩猎';
  if (/follow/.test(tool)) return '跟随';
  if (/explore|survey|scout|throw_eye/.test(tool)) return '探索';
  if (/^goto|return|travel|come_to|leave|walk/.test(tool) || nav?.mode === 'path') return '移动';
  if (/^wait|sleep/.test(tool)) return '等待';
  return '执行';
}

export function createDashboard() {
  const view = createRouteView({canvas: $('navMap'), empty: $('navEmpty'), probe: $('navProbe'),
    showTrack: $('showTrack'), showPlan: $('showPlan')});
  let run = {};
  let world = null;
  let socket = false;
  let bridgeConnected = null;
  let httpAvailable = null;
  let lastFrameAt = null;
  let frameSerial = 0;
  let inventoryDeltas = new Map();
  let sampledTrack = [];
  let lastWorldEventAt = 0;
  let targetStart = null;
  let navMark = null;
  let lastNavAt = 0;
  let actionProgress = null;
  let lastBridgeReceipt = null;
  let latestTakeover = null;
  let selectedStage = null;
  let currentStage = null;
  let stageSignature = null;
  let inventorySignature = null;
  let progressMark = null;
  let runControlMark = null;
  let refreshPending = null;
  let worldPaint = 0;
  const entries = new Map();
  const feedNodes = new Map();
  let feedPaint = 0;
  let seq = 0;

  function insertEvent(key, kind, payload, at, taskId) {
    if (entries.has(key)) return;
    const [group, label] = groupLabels[kind] ?? (kind.startsWith('cognitive_') ? ['cognitive', kind] : ['task', kind]);
    const subject = [payload.tool || payload.skill_id, payload.fault || payload.event, payload.status || payload.outcome || payload.phase,
      payload.candidate || payload.reason || payload.detail || payload.condition || payload.action_id,
      taskId != null ? '任务 #' + taskId : ''].filter(Boolean).join(' · ');
    const raw = JSON.stringify(payload, null, 2);
    const json = raw.length <= 10000 ? raw : JSON.stringify({truncated: true, excerpt: raw.slice(0, 9000)}, null, 2);
    const entry = {key, group, label, subject, json, at, order: ++seq,
      search: [kind, label, subject, json].join(' ').toLowerCase()};
    entries.set(key, entry);
    if (!feedPaint) feedPaint = requestAnimationFrame(renderFeed);
  }

  function renderFeed() {
    feedPaint = 0;
    const needle = $('feedSearch').value.trim().toLowerCase();
    const filter = $('feedFilter').value;
    const all = [...entries.values()].sort((left, right) => right.at - left.at || right.order - left.order);
    for (const entry of all.slice(maxFeed)) {
      entries.delete(entry.key);
      feedNodes.get(entry.key)?.remove();
      feedNodes.delete(entry.key);
    }
    const shown = all.slice(0, maxFeed).filter((row) => (!filter || filter === row.group) && row.search.includes(needle));
    text('feedCount', shown.length + ' / ' + entries.size + ' 条');
    const list = $('feedList');
    if (!shown.length) {
      list.replaceChildren(element('p', 'muted', entries.size ? '没有符合筛选的事件' : '等待运行事件'));
      return;
    }
    const keep = new Set();
    shown.forEach((entry, index) => {
      let row = feedNodes.get(entry.key);
      if (!row) {
        row = element('details', 'json-detail feed-row');
        const title = element('summary');
        title.append(element('span', 'feed-time', time(entry.at)), element('span', 'feed-label', entry.label),
          element('span', 'event-subject', entry.subject.slice(0, 220)));
        row.append(title, element('pre', '', entry.json));
        feedNodes.set(entry.key, row);
      }
      keep.add(row);
      if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
    });
    for (const row of Array.from(list.children)) if (!keep.has(row)) row.remove();
  }

  function stageReadout() {
    const rows = run.dashboard?.stages || [];
    if (currentStage !== run.stage) {
      currentStage = run.stage;
      selectedStage = currentStage || selectedStage;
    }
    if (!rows.some((row) => row.id === selectedStage)) selectedStage = rows[0]?.id;
    const computed = rows.map((row) => [row.id, row.title, ...describeStage(row, run)]);
    const signature = JSON.stringify(computed);
    const stageList = $('stageList');
    if (signature !== stageSignature) {
      const focused = document.activeElement?.dataset.stage;
      stageSignature = signature;
      stageList.replaceChildren(...computed.map(([id, title, label, tone]) => {
        const li = element('li');
        const button = element('button', 'stage-button');
        button.type = 'button';
        button.dataset.stage = id;
        const state = element('span', 'stage-status', label);
        state.dataset.tone = tone;
        button.append(element('span', 'stage-id', id), element('span', 'stage-name', title), state);
        button.addEventListener('click', () => {
          if (selectedStage !== id) $('stageEvidence').open = false;
          selectedStage = id;
          stageReadout();
        });
        li.append(button);
        return li;
      }));
      if (focused) [...stageList.querySelectorAll('button')].find((button) => button.dataset.stage === focused)?.focus();
    }
    for (const button of stageList.querySelectorAll('button')) button.setAttribute('aria-pressed', String(button.dataset.stage === selectedStage));
    const selected = rows.find((row) => row.id === selectedStage);
    text('stageTitle', selected ? selected.id + ' · ' + selected.title : '阶段验收');
    text('stageRequirements', selected?.acceptance
      ? '验收条件 · ' + describeAcceptance(selected.acceptance) : '阶段条件暂未取得');
    text('stageResult', selected ? describeStage(selected, run)[0] : unknown);
    const task = selected?.task;
    const observation = selected?.evidence?.observation;
    text('stageEvidenceSummary', task
      ? ['任务 #' + task.id, task.status === 'done' ? '验收 ' + time(epoch(task.updated_at)) : task.reason || task.detail,
        observation?.position ? dimension(observation.dimension) + ' · ' + coordinates(observation.position) : null,
        observation?.revision != null ? '观察 #' + observation.revision : null].filter(Boolean).join('  ·  ')
      : '本账本暂无记录');
    $('stageEvidence').hidden = !selected?.evidence;
    text('stageEvidenceJson', selected?.evidence ? JSON.stringify(selected.evidence, null, 2) : null);
  }

  function renderInventory() {
    const requirements = acceptanceItems(run.dashboard?.stages?.find((row) => row.id === run.stage)?.acceptance);
    const counts = world?.inventory;
    const slots = world?.inventory_free_slots;
    badge('inventorySlots', finite(slots) ? (slots ? '◉ ' + slots + ' 个空槽' : '⚠ 背包已满') : '◌ 空槽缺测',
      finite(slots) ? (slots ? 'notice' : 'warning') : 'muted');
    const order = [...new Set([...Object.keys(requirements), ...Object.keys(counts || {}).sort(), ...inventoryDeltas.keys()])];
    const sig = JSON.stringify([order.map((name) => [name, counts?.[name], inventoryDeltas.get(name), requirements[name]]), Boolean(counts)]);
    if (sig === inventorySignature) return;
    inventorySignature = sig;
    const rows = order.map((name) => {
      const row = element('tr');
      const label = element('td', '', item(name));
      label.title = name;
      const count = counts ? counts[name] ?? 0 : null;
      const delta = inventoryDeltas.get(name);
      const need = requirements[name];
      const change = element('td', 'delta', finite(delta) ? (delta > 0 ? '+' : '') + delta : unknown);
      if (delta) change.dataset.tone = delta > 0 ? 'positive' : 'warning';
      const needed = need == null ? unknown : (count ?? unknown) + ' / ' + need + (count > need ? '（+' + (count - need) + '）' : '');
      row.append(label, element('td', '', n(count, 0)), change, element('td', '', needed));
      return row;
    });
    if (!rows.length) {
      const tr = element('tr');
      const td = element('td', 'muted', counts ? '背包为空' : '等待有效的背包观察');
      td.colSpan = 4;
      tr.append(td);
      rows.push(tr);
    }
    $('inventoryRows').replaceChildren(...rows);
  }

  function renderAction() {
    const exec = world?.executor;
    const queued = run.dashboard?.action;
    const progressed = actionProgress?.action_id === exec?.active_action_id ? actionProgress : null;
    const candidate = run.bridge_action?.action_id === exec?.active_action_id ? run.bridge_action : null;
    const pending = queued && run.running ? queued : null;
    const active = exec?.active_action_id;
    const tool = active && active !== pending?.action_id ? candidate?.tool || progressed?.skill_id : pending?.tool;
    const safety = safetyHolds(exec);
    const monitoring = run.autonomy?.phase;
    const [label, tone] = safety
      ? ['↻ 安全恢复', 'warning']
      : active ? ['● Bridge 执行中', 'positive']
      : pending ? ['◷ 等待 Bridge 确认', 'notice']
      : ['RECOVERING', 'ESCALATING'].includes(monitoring) ? ['↻ 正在恢复', 'warning']
      : run.goal?.status === 'paused_by_user' ? ['Ⅱ 已暂停', 'warning'] : ['◌ 无在途动作', 'muted'];
    badge('activityState', label, tone);
    const group = activityLabel(tool, world?.navigation, run.running);
    text('activityAction', tool ? group + ' · ' + tool : active ? 'Bridge 动作 ' + active : group);
    const start = epoch(pending?.started_at);
    text('activityTiming', start ? time(start) + ' · ' + n(Math.max(0, Date.now() - start) / 1000) + ' 秒' : unknown);
    const args = pending?.arguments || {};
    const itemTarget = args.block || args.item || args.output;
    const goal = isPoint(world?.navigation?.target) ? coordinates(world.navigation.target)
      : itemTarget ? item(itemTarget) + (finite(args.count) ? ' × ' + args.count : '')
      : isPoint(args) ? coordinates(args) : run.goal?.title;
    text('activityTarget', goal);
    text('activityNext', !active && pending ? '等待 Bridge 开始 ' + pending.tool
      : active && run.running ? '等待动作结果后决策' : run.running ? '等待新的执行方案' : null);
    const workingInventory = Boolean(active && /^(craft|smelt|discard)/.test(tool || ''));
    const work = $('inventoryActiveWork');
    work.hidden = !workingInventory;
    if (workingInventory) text('inventoryActiveWork', [tool, progressed?.detail || progressed?.phase,
      progressed && finite(progressed.progress) ? n(progressed.progress * 100, 0) + '%' : null].filter(Boolean).join(' · '));
    const last = lastBridgeReceipt?.receivedAt >= (epoch(run.dashboard?.last_action?.resolved_at) ?? 0)
      ? lastBridgeReceipt : run.dashboard?.last_action;
    text('activityResult', last ? [last.tool, last.status, last.result_detail || last.detail].filter(Boolean).join(' · ').slice(0, 230) : unknown);
    const progress = $('activityProgress');
    progress.hidden = !finite(progressed?.progress);
    if (!progress.hidden) {
      progress.value = progressed.progress;
      progress.title = progressed.detail || progressed.phase || '';
    }
    const idle = run.player_control;
    const reason = run.goal?.block_reason;
    text('playerControl', reason === 'player_interaction' ? '玩家已接管，自主任务暂停，检查点保留'
      : idle?.enabled ? controlLabels[idle.phase] || idle.phase : '连续生存入口未启用');
    $('takeoverFeedback').hidden = !latestTakeover;
    if (latestTakeover) badge('takeoverFeedback', latestTakeover.label, latestTakeover.tone);
  }

  function reportTakeover(kind, payload) {
    if (typeof payload.tool !== 'string' || payload.tool.split(':').at(-1) !== 'come_to_player') return;
    const status = payload.status;
    let note;
    if (kind === 'action_started') note = ['正在请求前往玩家位置', 'notice'];
    else if (kind === 'bridge_action_result') {
      const admission = payload.data?.admission;
      if (status === 'succeeded') note = ['已到达玩家位置', 'positive'];
      else if (status === 'partial') note = ['前往玩家位置只完成了一部分', 'warning'];
      else if (admission?.started === false && admission.reason === 'stale_observation') {
        note = ['前往玩家未启动 · 等待游戏位置刷新后可重发指令', 'warning'];
      } else if (admission?.started === false && admission.retryable === true) {
        note = ['前往玩家未启动 · 游戏条件恢复后可重发指令', 'warning'];
      } else if (status === 'cancelled') note = ['前往玩家已取消', 'warning'];
      else note = ['未确认到达玩家位置', 'negative'];
    } else if (latestTakeover?.bridge) return;
    else if (kind === 'action_cancelled') note = ['前往玩家已取消', 'warning'];
    else if (kind === 'action_failed' || kind === 'action_skipped') {
      note = ['前往玩家未完成 · 可查看运行时间线', 'negative'];
    } else if (kind === 'action_finished') note = ['已收到动作结果，抵达状态待核对', 'notice'];
    if (note) {
      latestTakeover = {label: note[0], tone: note[1], bridge: kind === 'bridge_action_result'};
      renderAction();
    }
  }

  function cognitiveReadout() {
    const cognition = run.dashboard?.cognitive || {};
    const monitor = run.autonomy || {};
    const history = cognition.events || [];
    const isChoice = (row) => ['cognitive_recovery_selected', 'cognitive_diagnosis_selected'].includes(row.kind);
    const lastChoice = history.findLast(isChoice);
    const lastSkip = history.findLast((row) => row.kind === 'cognitive_call_skipped');
    const matchesRuntime = (row) => !lastChoice || (row.created_at >= lastChoice.created_at
      && (!lastChoice.payload.event_key || row.payload.event_key === lastChoice.payload.event_key)
      && (row.payload.request_id ?? null) === (lastChoice.payload.request_id ?? null));
    const recovery = history.findLast((row) => row.kind === 'cognitive_resume_original' && matchesRuntime(row));
    const signal = cognition.signal || cognition.review_reason;
    const checkpoint = cognition.checkpoint || {};
    const diagnosis = cognition.diagnosis_attempt;
    const suspendedByDecision = run.goal?.status === 'blocked' && run.goal?.block_reason === 'budget_recovery_exhausted'
      && lastChoice?.kind === 'cognitive_diagnosis_selected' && lastChoice.payload.candidate === 'suspend_goal'
      && diagnosis?.candidate === 'suspend_goal' && Boolean(diagnosis.event_key)
      && lastChoice.payload.event_key === diagnosis.event_key && lastChoice.payload.request_id === diagnosis.request_id
      && lastChoice.payload.source === diagnosis.source;
    const phase = suspendedByDecision ? 'SUSPENDED'
      : ['PROGRESSING', 'MONITORING'].includes(monitor.phase) && recovery?.payload.verified === true
      && Date.now() - (epoch(recovery.created_at) || 0) < 15_000 ? 'RESUMED' : monitor.phase || 'MONITORING';
    badge('cognitionPhase', ...(phaseLabels[phase] || [phase, 'muted']));
    const latest = cognition.calls?.[0];
    const sameOccurrence = Boolean(latest && lastSkip && ((latest.event_key && latest.event_key === lastSkip.payload.event_key)
      || latest.request_id === lastSkip.payload.request_id));
    const skipIsLatest = lastSkip && (!latest || sameOccurrence || lastSkip.created_at > latest.started);
    const lastFault = checkpoint.fault || lastChoice?.payload.fault || latest?.fault || lastSkip?.payload.fault;
    const prefix = signal ? '当前异常 ' + signal : monitor.reason || (lastFault ? '最近异常 ' + lastFault : '当前无异常记录');
    text('cognitionFault', lastFault && signal && lastFault !== signal ? prefix + ' · ' + lastFault : prefix);
    const activeLayer = latest?.outcome === 'started' ? latest.layer : phase === 'RECOVERING' ? 'L1 · 局部恢复'
      : phase === 'ESCALATING' ? checkpoint.mode === 'diagnosis' ? 'L2 · 诊断' : '升级中' : run.running ? 'L0 · 监测' : null;
    text('cognitionLayer', [activeLayer, (signal || checkpoint.fault) ? '有中断证据' : null].filter(Boolean).join(' · '));
    let modelStatus = unknown;
    if (latest?.outcome === 'started') modelStatus = '已准入 · 等待模型回执';
    else if (latest) modelStatus = [latest.layer, latest.provider, latest.model || (latest.requested_model && '请求 ' + latest.requested_model),
      finite(latest.http_status) ? 'HTTP ' + latest.http_status : null, latest.outcome].filter(Boolean).join(' · ');
    else if (cognition.usage) modelStatus = signal || checkpoint.fault ? '未记录请求 · 原因缺测' : '本任务尚无请求';
    if (skipIsLatest) {
      const reason = noCallReasons[lastSkip.payload.reason] || lastSkip.payload.reason || '原因缺测';
      modelStatus = latest ? modelStatus + (sameOccurrence ? ' · 未再次调用 · ' : ' · 后续事件未调用 · ') + reason
        : '本次未调用 · ' + reason;
    }
    text('cognitionModel', modelStatus);
    text('cognitionUsage', latest ? '总 ' + ms(latest.elapsed_ms) + ' / 首字 ' + ms(latest.ttft_ms)
      + ' · 入 ' + n(latest.input_tokens, 0) + ' / 出 ' + n(latest.output_tokens, 0) : unknown);
    const requestEvents = latest?.request_id ? (cognition.latest_request_events || history)
      .filter((row) => row.payload.request_id === latest.request_id) : [];
    const modelSelection = requestEvents.findLast((row) => isChoice(row) && row.payload.source === 'llm');
    const modelInvalidation = requestEvents.findLast((row) => row.kind === 'cognitive_recovery_invalidated');
    const modelCandidate = latest?.candidate_id || modelSelection?.payload.candidate;
    const modelResume = modelSelection && requestEvents.findLast((row) =>
      row.kind === 'cognitive_resume_original' && row.payload.verified === true && row.payload.action_id
      && row.created_at >= modelSelection.created_at && row.payload.event_key === modelSelection.payload.event_key);
    const matchesModelAction = (row) => modelResume && row.payload.action_id === modelResume.payload.action_id;
    const modelReceipt = requestEvents.findLast((row) => row.kind === 'goal_action_finished'
      && row.payload.status === 'succeeded' && matchesModelAction(row));
    const modelDispatch = requestEvents.findLast((row) => row.kind === 'goal_action_started' && matchesModelAction(row));
    const modelTarget = modelDispatch?.payload.arguments;
    const verifiedModelAction = modelReceipt?.payload.tool === 'goto' && isPoint(modelTarget)
      ? 'goto 目标 (' + [modelTarget.x, modelTarget.y, modelTarget.z].join(', ') + ') 已核验'
      : modelReceipt?.payload.tool ? modelReceipt.payload.tool + ' 回执已核验' : '恢复动作已核验';
    const invalidationReason = modelInvalidation?.payload.reason;
    const modelSuspended = suspendedByDecision && latest?.request_id === diagnosis.request_id
      && modelSelection?.id === lastChoice.id;
    const modelDecision = invalidationReason === 'observation_changed' ? '观察变化，方案作废，未派发'
      : invalidationReason === 'admission_context_changed' ? '准入条件变化，已取消重试'
      : modelInvalidation ? '方案作废' : modelSuspended ? 'Runtime 已采纳，原目标已挂起'
      : modelResume ? verifiedModelAction + '，随后续跑原目标'
      : modelSelection ? 'Runtime 已选用，等待同请求回执' : '等待 Runtime 确认';
    text('cognitionSuggestion', modelCandidate || modelInvalidation
      ? [modelCandidate, modelDecision].filter(Boolean).join(' · ') : unknown);
    const resourceOutcomes = cognition.original_resource_outcomes || [];
    const resourceOutcome = modelResume && resourceOutcomes.find((row) => row.action_id === modelResume.payload.action_id
      && row.evidence.request_id === latest.request_id && row.evidence.event_key === modelResume.payload.event_key);
    $('cognitionResourceRow').hidden = !resourceOutcome;
    if (resourceOutcome) {
      const evidence = resourceOutcome.evidence;
      const result = resourceOutcome.outcome === 'success' ? '资源增加' : '未取得资源进展';
      text('cognitionOriginalResource', item(evidence.resource) + ' ' + n(evidence.stock_before, 0)
        + ' → ' + n(evidence.stock_after, 0) + ' · ' + result);
    }

    const candidate = lastChoice?.payload.candidate || checkpoint.candidate;
    const source = lastChoice?.payload.source || checkpoint.source;
    const observed = history.findLast((row) => row.kind === 'cognitive_diagnosis_observed' && matchesRuntime(row));
    const invalidated = history.findLast((row) => row.kind === 'cognitive_recovery_invalidated' && matchesRuntime(row));
    const validated = suspendedByDecision ? '已挂起，未派发动作' : recovery
      ? (recovery.payload.verified === true ? '动作回执已验证，原目标续跑' : '恢复效果未确认')
      : invalidated ? '策略已作废'
      : observed ? (observed.payload.verified === true
        ? '诊断观察已确认' + (phase === 'SUSPENDED' ? '，原目标仍挂起' : '，等待后续动作')
        : '诊断观察未通过')
      : '等待可核对结果';
    text('cognitionOutcome', candidate ? [candidate, source === 'llm' ? '采纳模型建议'
      : source === 'experience' ? '已验证经验' : source === 'local' ? '本地选择' : source,
      validated].filter(Boolean).join(' · ') : unknown);
    $('cognitionEvidence').hidden = !history.length && !latest;
    text('cognitionJson', history.length || latest ? JSON.stringify({calls: cognition.calls,
      latest_request_events: requestEvents, original_resource_outcomes: resourceOutcomes, events: history}, null, 2) : null);
  }

  function navigationReadout() {
    const nav = world?.navigation;
    const yaw = nav?.yaw_rad ?? world?.yaw;
    const pitch = nav?.pitch_rad ?? world?.pitch;
    const travel = nav?.travel_yaw_rad;
    const count = Array.isArray(nav?.path) ? nav.path.length : null;
    const sampled = Array.isArray(nav?.recent_positions) ? nav.recent_positions.length : sampledTrack.length;
    const delta = finite(nav?.distance_to_target) && finite(targetStart?.distance) ? nav.distance_to_target - targetStart.distance : null;
    const modes = {path: '● 寻路中', manual: '● 直接移动', idle: '◌ 空闲'};
    badge('navMode', nav?.livelock === true ? '⚠ 检出活锁' : modes[nav?.mode] || '◌ 未采集', nav?.livelock === true ? 'warning' : nav ? 'notice' : 'muted');
    text('navStatus', nav?.path_status ? [nav.path_status, nav.path_reset_reason].filter(Boolean).join(' · ')
      : world ? '当前世界的 X／Z 坐标视图' : '等待世界帧');
    text('navTarget', coordinates(nav?.target));
    text('navFacing', deg(yaw) + ' / ' + deg(pitch, false));
    text('navTravel', deg(travel));
    text('navNodes', n(count, 0) + ' / ' + n(world ? sampled : null, 0));
    text('navCounts', [nav?.revisits, nav?.replans, nav?.failures].map((value) => n(value, 0)).join(' / '));
    text('navDistance', blocks(nav?.distance_walked) + ' / ' + blocks(nav?.distance_to_target)
      + (finite(delta) ? '（' + (delta > 0 ? '+' : '') + n(delta) + '）' : ''));
    const heading = '横轴为 X，纵轴为 Z 的机器人轨迹';
    $('navMap').setAttribute('aria-label', heading + (world ? '。当前位置 ' + coordinates(nav?.position ?? world.position)
      + '。视线 ' + deg(yaw) + '。移动方向 ' + deg(travel) : '。暂无世界坐标'));
  }

  function paintWorld() {
    worldPaint = 0;
    const age = finite(lastFrameAt) ? (Date.now() - lastFrameAt) / 1000 : null;
    if (!socket && httpAvailable === false) {
      badge('bridgeConnection', world ? '× Studio 断线 · 最后观察' : '× Studio 断线', 'negative');
    } else if (bridgeConnected === false) badge('bridgeConnection', '× 已离线', 'negative');
    else if (!world || (age ?? Infinity) > 15) badge('bridgeConnection', bridgeConnected ? '◷ 等待新鲜世界帧' : '◌ 等待 Bridge', 'warning');
    else if (world.alive === false) badge('bridgeConnection', '◷ 在线 · 等待重生', 'warning');
    else if (safetyHolds(world.executor)) badge('bridgeConnection', '↻ 在线 · 安全恢复', 'warning');
    else if (world.ready === false) badge('bridgeConnection', '◷ 在线 · 等待动作就绪', 'warning');
    else if (socket) badge('bridgeConnection', '● 在线', 'positive');
    else badge('bridgeConnection', '◷ 在线 · 轮询刷新', 'warning');
    text('bridgeRevision', world?.revision != null ? '观察 #' + world.revision : '暂无世界帧');
    text('bridgeDimension', dimension(world?.dimension));
    text('bridgeWorld', typeof world?.world_name === 'string' ? world.world_name : typeof world?.world === 'string' ? world.world : '世界名未上报');
    text('bridgePosition', coordinates(world?.navigation?.position ?? world?.position));
    text('bridgeHeld', '手持 ' + (world ? (world.held === '' ? '空手' : item(world.held)) : unknown));
    text('bridgeVitals', n(world?.health) + ' / ' + n(world?.food, 0));
    const hasDaylight = ['overworld', 'minecraft:overworld'].includes(world?.dimension) && typeof world.is_day === 'boolean';
    $('bridgeTime').hidden = !hasDaylight;
    text('bridgeTime', hasDaylight ? (world.is_day ? '白天' : '夜晚') : null);
    navigationReadout();
    renderAction();
    renderInventory();
    view.update(world, sampledTrack);
  }

  function scheduleWorld() {
    if (!worldPaint) worldPaint = requestAnimationFrame(paintWorld);
  }

  function clearWorld() {
    frameSerial++;
    lastFrameAt = null;
    world = null;
    sampledTrack = [];
    inventoryDeltas = new Map();
    targetStart = null;
    navMark = null;
    lastNavAt = 0;
    actionProgress = null;
    lastBridgeReceipt = null;
    scheduleWorld();
  }

  function receiveWorld(next, receivedAt, live = false) {
    // ready 用于新动作准入。收到的真实世界帧仍可显示安全恢复和等待过程。
    if (!isPoint(next?.position)) {
      clearWorld();
      return;
    }
    const sameWorld = world && world.session_id === next.session_id && world.dimension === next.dimension;
    if (sameWorld && finite(world.revision) && finite(next.revision) && next.revision <= world.revision) {
      if (next.revision === world.revision) receiveNavigation(next.navigation, Date.now());
      return;
    }
    if (!sameWorld) {
      clearWorld();
      lastWorldEventAt = 0;
    }
    frameSerial++;
    lastFrameAt = receivedAt;
    const counts = next.inventory;
    const previous = world?.inventory;
    const changes = new Map();
    if (previous && counts) for (const key of new Set([...Object.keys(previous), ...Object.keys(counts)])) {
      const difference = (counts[key] ?? 0) - (previous[key] ?? 0);
      if (difference) changes.set(key, difference);
    }
    if (!counts || changes.size) inventoryDeltas = changes;
    const point = next.position;
    const sample = sampledTrack.at(-1);
    if (!sample || Math.hypot(point.x - sample.x, point.y - sample.y, point.z - sample.z) >= 0.12) {
      sampledTrack = [...sampledTrack.slice(-127), point];
    }
    const previousNav = world?.navigation;
    world = {...next, navigation: previousNav};
    receiveNavigation(next.navigation, receivedAt);
    bridgeConnected = true;
    if (receivedAt - lastWorldEventAt >= 6000) {
      lastWorldEventAt = receivedAt;
      insertEvent('frame:' + next.session_id + ':' + next.revision, 'bridge_state',
        {session_id: next.session_id, revision: next.revision, dimension: next.dimension, position: next.position,
          health: next.health, food: next.food, ready: next.ready, safety_active: next.executor?.safety_active,
          safety_handoff_pending: next.executor?.safety_handoff_pending, source: live ? 'WebSocket' : 'HTTP'}, receivedAt);
    }
    scheduleWorld();
  }

  function receiveNavigation(nav, receivedAt) {
    if (!world) return;
    if (!isPoint(nav?.position) || !finite(nav.sampled_at_ms)) {
      if (world.navigation && Date.now() - lastNavAt > 7000) {
        world = {...world, navigation: null};
        targetStart = null;
        navMark = null;
        scheduleWorld();
      }
      return;
    }
    if (world.navigation && nav.sampled_at_ms <= world.navigation.sampled_at_ms) return;
    lastNavAt = receivedAt;
    const target = isPoint(nav.target) ? JSON.stringify(nav.target) : null;
    if (!target) targetStart = null;
    else if (targetStart?.id !== target || (!finite(targetStart.distance) && finite(nav.distance_to_target))) {
      targetStart = {id: target, distance: nav.distance_to_target};
    }
    world = {...world, navigation: nav};
    const mark = [nav.path_status, nav.path_reset_reason, nav.replans, nav.failures, nav.livelock].join('|');
    if (navMark !== mark && (nav.path_status || nav.livelock || nav.replans || nav.failures)) {
      insertEvent('nav:' + world.session_id + ':' + nav.sampled_at_ms, 'nav_update', {
        revision: world.revision, sampled_at_ms: nav.sampled_at_ms, status: nav.path_status, reason: nav.path_reset_reason,
        replans: nav.replans, failures: nav.failures, livelock: nav.livelock, target: nav.target,
      }, receivedAt);
    }
    navMark = mark;
    scheduleWorld();
  }

  function fetchWorld() {
    if (refreshPending) return refreshPending;
    const start = frameSerial;
    refreshPending = fetch('/api/bridge/state', {cache: 'no-store', signal: AbortSignal.timeout(5000)})
      .then(async (response) => {
        if (!response.ok) throw new Error('世界状态 HTTP ' + response.status);
        const packet = await response.json();
        httpAvailable = true;
        scheduleWorld();
        if (start !== frameSerial) return;
        bridgeConnected = packet.connected === true;
        if (bridgeConnected && finite(packet.age_s) && packet.age_s <= 15) {
          receiveWorld(packet.state, Date.now() - packet.age_s * 1000);
        } else clearWorld();
      }).catch(() => {
        httpAvailable = false;
        scheduleWorld();
        if (start === frameSerial && (!lastFrameAt || Date.now() - lastFrameAt > 15_000)) {
          bridgeConnected = null;
          clearWorld();
        }
      }).finally(() => { refreshPending = null; });
    return refreshPending;
  }

  function setRun(next) {
    if (run.task_id !== next.task_id) actionProgress = null;
    run = next;
    const stage = run.stage ? run.stage + ' · ' : '';
    text('opsGoal', run.goal?.title ? stage + run.goal.title + (run.goal.block_reason && !run.running ? ' · ' + run.goal.block_reason : '')
      : run.running ? '正在处理任务' : '暂无运行中的任务');
    stageReadout();
    cognitiveReadout();
    const maintenance = run.dashboard?.maintenance || [];
    const notes = maintenance.slice(-4).reverse().map((result) => {
      const detail = result.data?.dropped != null ? '丢出 ' + result.data.dropped + ' × ' + item(result.data.item)
        : result.result_detail || result.status;
      return result.tool + ' · ' + detail;
    });
    if (!notes.length) notes.push('无已记录回执');
    const work = $('inventoryWork');
    if (Array.from(work.children, (child) => child.textContent).join('\n') !== notes.join('\n')) {
      work.replaceChildren(...notes.map((note) => element('li', '', note)));
    }
    for (const row of run.dashboard?.events || []) {
      insertEvent('db:' + row.id + ':' + row.created_at, row.kind, row.payload, epoch(row.created_at) || Date.now(), row.task_id);
    }
    for (const call of run.dashboard?.cognitive?.calls || []) {
      insertEvent('call:' + call.request_id + ':' + call.outcome, 'cognitive_call', call, epoch(call.started) || Date.now(), run.task_id);
    }
    const idle = run.player_control;
    if (idle) {
      const mark = [idle.phase, idle.survival_task_id, idle.survival_requested, run.goal?.block_reason === 'player_interaction'].join(':');
      if (mark !== runControlMark) insertEvent('control:' + seq, 'player_control', {
        phase: idle.phase, survival_stage: idle.survival_stage, survival_requested: idle.survival_requested,
        reason: run.goal?.block_reason === 'player_interaction' ? '玩家接管，保留检查点' : controlLabels[idle.phase] || idle.phase,
      }, Date.now(), idle.survival_task_id);
      runControlMark = mark;
    }
    renderAction();
    renderInventory();
  }

  function event(payload) {
    const received = Date.now();
    const kind = payload.type || '';
    if (kind === 'bridge_state') {
      bridgeConnected = true;
      receiveWorld(payload.data, received, true);
      return;
    }
    if (kind === 'bridge_navigation') {
      if (world && world.session_id === payload.session_id && world.dimension === payload.dimension) {
        receiveNavigation(payload.data, received);
      }
      return;
    }
    if (kind === 'bridge_disconnected' || kind === 'bridge_world_unavailable') {
      bridgeConnected = kind !== 'bridge_disconnected';
      clearWorld();
    }
    if (kind === 'player_death' || kind === 'player_respawn') clearWorld();
    if (kind === 'action_progress') {
      if (payload.accepted !== true) return;
      actionProgress = payload;
      scheduleWorld();
      const mark = payload.action_id + ':' + payload.phase;
      if (mark === progressMark) return;
      progressMark = mark;
    }
    reportTakeover(kind, payload);
    if (kind === 'bridge_action_result') {
      lastBridgeReceipt = {...payload, receivedAt: received};
      if (actionProgress?.action_id === payload.action_id) actionProgress = null;
      renderAction();
    }
    if (kind === 'llm_delta') {
      if (payload.request_id) insertEvent('llm:' + payload.request_id, kind, {request_id: payload.request_id, status: '开始响应'}, received);
      return;
    }
    if (groupLabels[kind]) {
      const {data, text: messageText, tool, request_id, action_id, status, phase, reason, detail, error, event, skill_id} = payload;
      insertEvent('ws:' + seq, kind, {data, tool, request_id, action_id, status, phase, reason, detail: detail || error, event, skill_id,
        message: kind === 'ui_command' ? messageText : undefined}, received);
    }
  }

  $('feedFilter').addEventListener('change', renderFeed);
  $('feedSearch').addEventListener('input', renderFeed);
  return {
    event,
    setRun,
    fetchWorld,
    socketChanged(connected) {
      socket = connected;
      scheduleWorld();
      return fetchWorld();
    },
  };
}
