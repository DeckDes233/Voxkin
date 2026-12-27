export function validateActionState(message, current) {
  if (message.session_id && String(message.session_id) !== String(current.sessionId || '')) {
    return {
      status: 'blocked',
      detail: '动作基于过期的 Minecraft session',
      data: {
        expected_session_id: current.sessionId,
        admission: { started: false, retryable: false, reason: 'session_mismatch' },
      },
    };
  }
  const requestedRevision = message.state_revision ?? message.revision;
  if (current.safetyBlocked) {
    return {
      status: 'blocked',
      detail: '本地安全反射仍持有执行权；等待新的可接管观察',
      data: {
        expected_revision: current.revision,
        admission: { started: false, retryable: true, reason: 'safety_active' },
      },
    };
  }
  const hasRevision = requestedRevision !== undefined && requestedRevision !== null;
  const validRevision = Number.isSafeInteger(requestedRevision) && requestedRevision >= 0;
  const readLatest = current.readLatest && message.session_id && message.session_id === current.sessionId
    && validRevision && requestedRevision <= current.revision;
  if (hasRevision && (!validRevision || (requestedRevision !== current.revision && !readLatest))) {
    return {
      status: 'blocked',
      detail: '动作基于过期的 Bridge state revision，动作未启动；请基于新观察重新准入',
      data: {
        expected_revision: current.revision,
        requested_revision: validRevision ? requestedRevision : null,
        admission: {
          started: false,
          retryable: true,
          reason: 'stale_observation',
        },
      },
    };
  }
  if (!current.ready) {
    return { status: 'blocked', detail: current.reason || 'Bridge 尚未准备好接收普通动作',
      data: {admission: {started: false, retryable: true, reason: 'bridge_not_ready'}} };
  }
  if (message.tool === 'strip_mine') {
    const hostiles = current.miningHostiles?.();
    if (hostiles?.length) {
      return { status: 'blocked', detail: '敌怪已进入采矿警戒区，采矿未启动', data: {
        hostiles, expected_revision: current.revision,
        admission: { started: false, retryable: true, reason: 'mining_hostiles' },
      }};
    }
  }
  return null;
}

export const TERMINAL_ACTION_STATUSES = new Set([
  'succeeded', 'partial', 'failed', 'cancelled', 'disconnected', 'blocked', 'dead', 'preempted', 'unknown',
]);

export function actionOutcomeEvidence(outcome) {
  return Object.fromEntries(['reason', 'observed', 'effects', 'continuation']
    .filter(key => outcome?.[key] !== undefined).map(key => [key, outcome[key]]));
}

export function buildActionResult(message, outcome, observation = null) {
  const {ok, detail, status, data = {}} = outcome;
  const finalStatus = !status ? (ok ? 'succeeded' : 'failed')
    : TERMINAL_ACTION_STATUSES.has(status) ? status : 'unknown';
  const resultData = { ...data, ...(observation ? { observation } : {}) };
  const started = outcome.started ?? data.started ?? data.admission?.started;
  return {
    type: 'action_result',
    action_id: message.action_id,
    skill_id: message.skill_id || message.tool,
    ok: finalStatus === 'succeeded' || (finalStatus === 'partial' && ok === true),
    status: finalStatus,
    reason: String(outcome.reason || data.reason || data.admission?.reason || finalStatus),
    ...(typeof started === 'boolean' ? {started} : {}),
    ...Object.fromEntries(['session_id','goal_id','intent_id','state_revision']
      .filter(key => message[key] !== undefined).map(key => [key, message[key]])),
    ...Object.fromEntries(['observed','effects','continuation']
      .filter(key => outcome[key] || data[key]).map(key => [key, outcome[key] ?? data[key]])),
    detail: String(detail || '').slice(0, 500),
    data: resultData,
  };
}

export function mergeActionErrorData(error, progressData = {}, outcomeData = {}) {
  const errorData =
    error && error.data && typeof error.data === 'object' && !Array.isArray(error.data)
      ? error.data
      : {};
  return { ...progressData, ...outcomeData, ...errorData };
}
