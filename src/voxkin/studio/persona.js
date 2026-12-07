const MOTION_POSES = {
  nod: 'rotateX(24deg) translateY(4px)',
  tilt: 'rotate(11deg)',
  lift: 'translateY(-9px) scale(1.05)',
  dip: 'translateY(4px) scale(.97)',
};

export function createPersonaView(stage, send) {
  const avatar = stage.querySelector('.persona-avatar');
  const status = stage.querySelector('.persona-status');
  const audio = stage.querySelector('.persona-audio');
  let registry, localAckBehavior, turn, expectedTurn, active, animation, expiry;
  const retired = new Set();
  const pendingEvents = [];
  let loading = true;

  function reset(label = '等待对话') {
    clearTimeout(expiry);
    animation?.cancel();
    animation = null;
    active = null;
    avatar.removeAttribute('style');
    avatar.textContent = registry?.expressions.neutral?.face || '•ᴗ•';
    delete stage.dataset.behavior;
    delete stage.dataset.source;
    status.textContent = label;
    audio.textContent = '';
  }

  function retire(label) {
    if (turn) {
      retired.add(turn.id);
      if (retired.size > 64) retired.delete(retired.values().next().value);
    }
    turn = null;
    reset(label);
  }

  function visible() {
    const rect = avatar.getBoundingClientRect();
    return document.visibilityState === 'visible' && rect.width > 0 && rect.height > 0 &&
      rect.top < innerHeight && rect.left < innerWidth && rect.bottom > 0 && rect.right > 0;
  }

  function render(event, received, local = false) {
    const form = event.behavior;
    const emotion = registry.emotions[form?.emotion];
    const expression = registry.expressions[form?.expression];
    const motion = registry.motions[form?.motion];
    if (!emotion || !expression || !motion || (!local && event.seq <= turn.seq)) return;
    if (!local) turn.seq = event.seq;
    const neutral = form.behavior_id === 'B00' && form.emotion === 'neutral' && form.motion === 'still';
    if (!neutral && active && !active.local && (form.priority < active.form.priority ||
        (active.form.interruptible === false && form.priority <= active.form.priority))) return;
    const duration = motion.duration_ms ?? 1400;
    const offset = local ? 0 : Math.max(0, performance.now() - (turn.start + event.elapsed_ms));
    if (offset >= duration) return;

    clearTimeout(expiry);
    animation?.cancel();
    avatar.removeAttribute('style');
    stage.dataset.behavior = form.behavior_id || form.expression;
    stage.dataset.source = local ? 'local_ack' : 'model';
    avatar.textContent = expression.face;
    avatar.style.setProperty('--persona-color', emotion.color);
    avatar.style.setProperty('--persona-blend', `${form.blend_ms ?? 100}ms`);
    status.textContent = local ? form.label : [emotion.label || form.emotion, expression.label || form.expression, motion.label || form.motion].join(' · ');
    const current = {form, seq: event.seq, local};
    active = current;
    const pose = MOTION_POSES[motion.animation];
    if (pose && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
      animation = avatar.animate([{transform: 'none'}, {transform: pose}, {transform: 'none'}], {duration, easing: 'ease-in-out'});
      animation.currentTime = Math.min(offset, duration);
    }
    if (!local) {
      expiry = setTimeout(() => {
        if (active === current) reset();
      }, Math.max(100, duration - offset));
    }

    // 两次 rAF 之间浏览器有一次绘制机会。浏览器不提供该元素的物理屏幕扫描时间。
    requestAnimationFrame(() => requestAnimationFrame(() => {
      if (active !== current || !visible()) return;
      send({type: local ? 'persona_local_ack_rendered' : 'persona_rendered', turn_id: event.turn_id, request_id: event.request_id,
        seq: event.seq, render_ms: performance.now() - received, visibility: document.visibilityState});
    }));
  }

  function event(message, received = performance.now()) {
    if (!registry) {
      if (loading && ['turn_started', 'turn_finished', 'turn_failed', 'turn_interrupted', 'turn_cancelled',
          'persona_behavior', 'persona_audio_started', 'persona_cancel'].includes(message.type)) {
        pendingEvents.push([message, received]);
        if (pendingEvents.length > 64) pendingEvents.shift();
      }
      return;
    }
    if (message.type === 'turn_started') {
      if (message.turn_id && retired.has(message.turn_id)) return;
      expectedTurn = message.turn_id;
      if (turn && (expectedTurn ? turn.id !== expectedTurn : message.request_id !== turn.request)) retire();
      if (expectedTurn && !turn) {
        turn = {id: expectedTurn, request: message.request_id, seq: -1,
          start: Number.isFinite(message.elapsed_ms) ? received - message.elapsed_ms : Infinity};
        if (localAckBehavior && message.seq === 0 && Number.isFinite(message.elapsed_ms)) {
          render({...message, behavior: {...localAckBehavior, behavior_id: localAckBehavior.id}}, received, true);
        }
      }
      return;
    }
    const completedTurn = message.turn_id || message.summary?.meta?.turn_id;
    if (message.type === 'turn_finished') {
      if (turn && completedTurn === turn.id && message.summary?.request_id === turn.request) {
        turn.finished = true;
        audio.textContent = '';
        if (active?.local) reset();
      }
      return;
    }
    if (message.type === 'turn_failed' || message.type === 'turn_interrupted' || message.type === 'turn_cancelled') {
      if (turn && completedTurn === turn.id && (message.request_id || message.summary?.request_id) === turn.request) retire();
      return;
    }
    if (!['persona_behavior', 'persona_audio_started', 'persona_cancel'].includes(message.type) || !message.turn_id ||
        (expectedTurn && expectedTurn !== message.turn_id) ||
        !Number.isFinite(message.elapsed_ms) || !Number.isInteger(message.seq) || retired.has(message.turn_id)) return;
    if (message.type === 'persona_cancel') {
      if (turn?.id === message.turn_id && message.seq >= turn.seq) retire('已打断');
      else if (!turn && expectedTurn === message.turn_id) {
        turn = {id: message.turn_id};
        retire('已打断');
      }
      return;
    }
    if (message.type === 'persona_audio_started') {
      if (turn?.id === message.turn_id && active?.seq === message.seq) {
        if (message.timing === 'client_consumed') audio.textContent = 'Minecraft 客户端已开始读取语音';
        else if (!turn.finished) audio.textContent = '首段语音已交给播放器';
      }
      return;
    }
    if (turn?.id !== message.turn_id) {
      retire();
      turn = {id: message.turn_id, request: message.request_id, seq: -1, start: received - message.elapsed_ms};
    }
    if (turn.finished) return;
    turn.start = Math.min(turn.start, received - message.elapsed_ms);
    render(message, received);
  }

  async function load() {
    try {
      const response = await fetch('/api/persona/registry');
      if (!response.ok) return;
      const description = await response.json();
      if (!description.enabled) return;
      registry = description.registry;
      localAckBehavior = registry.behaviors[description.local_ack_behavior_id];
      stage.hidden = false;
      reset();
      for (const [message, received] of pendingEvents) event(message, received);
    } finally {
      loading = false;
      pendingEvents.length = 0;
    }
  }

  return {load, event, disconnect: () => {
    pendingEvents.length = 0;
    expectedTurn = null;
    retire('等待重新连接');
  }};
}
