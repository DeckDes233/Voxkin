import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import test from 'node:test';
import { Vec3 } from 'vec3';
import { buildActionResult } from '../action_response.js';
import { runCombatSession } from '../combat_session.js';
import { ExecutionController } from '../execution_controller.js';
import { dodgeProjectile } from '../skills/combat.js';

function createFight() {
  const target = { id: 42, name: 'pig', position: new Vec3(2, 64, 0), height: 0.9, isValid: true };
  const bot = Object.assign(new EventEmitter(), {
    entity: { id: 1, position: new Vec3(0, 64, 0), eyeHeight: 1.62 },
    health: 20,
    game: { dimension: 'minecraft:overworld' },
    world: { raycast: () => null },
    entities: { [target.id]: target },
    heldItem: { name: 'iron_sword' },
    async lookAt() {},
  });
  const attacks = [];
  let now = 0;
  bot.attack = entity => attacks.push({ entity, time: now });
  const controller = new ExecutionController();
  const message = { action_id: 'attack-1', tool: 'attack_target', session_id: 'combat-world', state_revision: 7 };
  const fight = (context = {}) => new Promise(resolve => controller.enqueue({ id: message.action_id,
    run: actionToken => runCombatSession({ bot, actionToken, combatNow: () => now,
      async sleep(ms) { now += ms; }, ...context }, target),
    onResult: outcome => resolve(buildActionResult(message, outcome)),
  }));
  const loseContact = () => {
    bot.emit('entityGone', target);
    target.isValid = false;
    delete bot.entities[target.id];
  };
  return { bot, target, fight, attacks, loseContact, controller };
}

test('F06: an attack then unload produces an unknown result without a death, including ID reuse', async () => {
  const { bot, target, fight, attacks, loseContact } = createFight();
  const attack = bot.attack;
  bot.attack = entity => {
    attack(entity);
    bot.emit('entityHurt', target, { id: 50 });
    loseContact();
    const replacement = { ...target, isValid: true };
    bot.entities[target.id] = replacement;
    bot.emit('entityDead', replacement);
  };
  const result = await fight();
  assert.equal(result.status, 'unknown');
  assert.equal(result.reason, 'target_lost');
  assert.equal(result.ok, false);
  assert.equal(result.session_id, 'combat-world');
  assert.equal(result.state_revision, 7);
  assert.equal(attacks.length, 1);
  assert.deepEqual(result.effects.target_deaths, []);
  assert.deepEqual(result.observed.combat.targets[0], { entity_id: 42, name: 'pig', attack_attempts: 1,
    melee_attempts: 1, ranged_attempts: 0, damage_observed: 1, damage_attributed: 0, death_evidence: null, lost_contact: true });
  assert.equal(bot.listenerCount('entityDead'), 0);
  assert.equal(bot.listenerCount('entityGone'), 0);
  bot.emit('entityDead', target);
  assert.deepEqual(result.effects.target_deaths, []);
});

test('F06: an observed target death and attributed damage survive the action receipt', async () => {
  const { bot, target, fight, loseContact } = createFight();
  bot.attack = () => {
    bot.emit('entityHurt', target, bot.entity);
    bot.emit('entityHurt', target);
    bot.emit('entityDead', target);
    loseContact();
  };
  const result = await fight();
  assert.equal(result.status, 'succeeded');
  assert.equal(result.reason, 'target_death_observed');
  assert.deepEqual(result.effects.target_deaths, [{ entity_id: 42, evidence: 'entity_dead' }]);
  assert.equal(result.observed.combat.targets[0].damage_observed, 2);
  assert.equal(result.observed.combat.targets[0].damage_attributed, 1);
  assert.equal(bot.listenerCount('entityHurt'), 0);
});

test('the live Java attack speed attribute controls the interval regardless of local physicsTick bursts', async () => {
  const { bot, target, fight, attacks } = createFight();
  bot.entity.attributes = { 'generic.attack_speed': { value: 4, modifiers: [
    { operation: 0, amount: -3 }, { operation: 1, amount: 0.25 }, { operation: 2, amount: 0.6 },
  ] } };
  const attack = bot.attack;
  bot.attack = entity => {
    attack(entity);
    for (let tick = 0; tick < 40; tick++) bot.emit('physicsTick');
    if (attacks.length === 2) bot.emit('entityDead', target);
  };
  assert.equal((await fight()).status, 'succeeded');
  assert.deepEqual(attacks.map(entry => entry.time), [0, 500]);
});

test('cancellation during aim removes listeners and prevents the old action from striking', async () => {
  const { bot, target, fight, attacks, controller } = createFight();
  let finishAim;
  let startedAim;
  const aiming = new Promise(resolve => { startedAim = resolve; });
  const resultPromise = fight({ combatLookAt: async () => {
    startedAim();
    await new Promise(resolve => { finishAim = resolve; });
    return true;
  } });
  await aiming;
  controller.cancel('attack-1', '停止', 'cancelled');
  assert.equal(bot.listenerCount('entityDead'), 0);
  bot.emit('entityDead', target);
  finishAim();
  const result = await resultPromise;
  assert.equal(result.status, 'cancelled');
  assert.equal(result.observed.combat.targets[0].death_evidence, null);
  assert.deepEqual(attacks, []);
});

test('an observed death remains in the receipt when cancellation wins during the following wait', async () => {
  const { bot, target, fight, controller } = createFight();
  bot.attack = () => {
    bot.emit('entityDead', target);
    controller.cancel('attack-1', '停止', 'cancelled');
  };
  const result = await fight({ async sleep() { throw Object.assign(new Error('aborted'), { name: 'AbortError' }); } });
  assert.equal(result.status, 'cancelled');
  assert.deepEqual(result.effects.target_deaths, [{ entity_id: 42, evidence: 'entity_dead' }]);
});

test('projectile dodge refuses lava, a drop and two unloaded exits before issuing movement', async () => {
  const position = new Vec3(0.5, 64, 0.5);
  const terrain = {
    stone: { name: 'stone', boundingBox: 'block' }, air: { name: 'air', boundingBox: 'empty' },
    lava: { name: 'lava', boundingBox: 'empty' },
  };
  const writes = [];
  const bot = { entity: { position }, health: 20, game: { dimension: 'minecraft:overworld' },
    blockAt(point) {
      const p = point.floored();
      if (p.z !== 0) return null;
      if (p.x === 1) return terrain.lava;
      if (p.x === -1) return terrain.air;
      return p.y === 63 ? terrain.stone : terrain.air;
    },
    setControlState(...args) { writes.push(args); },
  };
  const projectile = { position: new Vec3(0.5, 65, -2), velocity: new Vec3(0, 0, 1) };
  assert.equal(await dodgeProjectile({ bot }, projectile), false);
  assert.deepEqual(writes, []);
});
