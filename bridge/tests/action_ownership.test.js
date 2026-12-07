import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { test } from 'node:test';
import { guardActionWrites } from '../action_ownership.js';
import { ExecutionController } from '../execution_controller.js';
import { buildActionResult } from '../action_response.js';

function actor() {
  const bot = new EventEmitter();
  const packets = [];
  bot._client = Object.assign(new EventEmitter(), {write:(name, payload) => packets.push([name, payload])});
  bot.attack = () => bot._client.write('use_entity', {});
  bot.closeWindow = window => bot._client.write('close_window', {windowId:window.id});
  guardActionWrites(bot);
  return {bot, packets};
}

test('晚到的监听与插件定时器无法使用新动作的手、窗口或移动权', async () => {
  const controller = new ExecutionController();
  const {bot, packets} = actor();
  const window = {id:3}, replacement = {id:3};
  const {promise:released, resolve:release} = Promise.withResolvers();
  const {promise:timerRan, resolve:fireTimer} = Promise.withResolvers();
  const finished = new Promise(resolve => controller.enqueue({
    id:'collect', sessionId:'world-a', run:async token => {
      token.claimWindow(window);
      bot.once('late', () => bot.attack());
      released.then(() => {bot._client.write('window_click', {windowId:3}); fireTimer();});
      try {await token.wait(30000);} finally {
        assert.throws(() => token.withWindowCleanup(replacement, () => bot.closeWindow(replacement)));
        token.withWindowCleanup(window, () => bot.closeWindow(window));
      }
    }, onResult:resolve,
  }));
  controller.cancel('collect');
  assert.equal((await finished).status, 'cancelled');
  await new Promise(resolve => controller.enqueue({id:'new', run:async () => {
    bot.emit('late');
    release();
    await timerRan;
    bot.attack();
    return {status:'succeeded'};
  }, onResult:resolve}));
  assert.equal(bot.listenerCount('late'), 0);
  assert.deepEqual(packets, [['close_window', {windowId:3}], ['use_entity', {}]]);
});

test('取消排队动作保留未启动事实，未知枚举不产生成功回执', async () => {
  const controller = new ExecutionController();
  const first = new Promise(resolve => controller.enqueue({id:'first', run:token => token.wait(30000), onResult:resolve}));
  const queued = new Promise(resolve => controller.enqueue({id:'queued', run:() => assert.fail('不应执行'), onResult:resolve}));
  controller.stop();
  assert.equal((await queued).started, false);
  assert.equal((await first).started, true);
  const message = {action_id:'a', session_id:'s', state_revision:4, goal_id:'6', intent_id:'i'};
  const result = buildActionResult(message, {ok:true, status:'broken', started:true, effects:{count:1}});
  assert.deepEqual([result.status, result.ok, result.effects.count, result.goal_id], ['unknown', false, 1, '6']);
});
