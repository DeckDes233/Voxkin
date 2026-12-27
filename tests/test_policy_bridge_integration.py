from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from voxkin.agent.goal_methods import choose_s2_action
from voxkin.agent.goal_runtime import GoalRuntime
from voxkin.agent.goals import GOALS, evaluate_condition
from voxkin.agent.outcome_reconciler import OutcomeReconciler
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionStatusResult


@pytest.fixture(scope="module")
def bridge_samples():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Bridge 联动测试需要 Node.js")

    program = """
import {createObservation} from './world_observation.js';

const dirt = {name: 'dirt', boundingBox: 'block'};
const air = {name: 'air', boundingBox: 'empty'};
const opened = new Set();
const shelter = {position: {x: 0, y: 63, z: 0}, size: 4, dimension: 'overworld'};
const bot = {
  game: {dimension: 'overworld'},
  time: {timeOfDay: null, day: null, isDay: null},
  health: 20,
  food: 20,
  entity: {position: {x: 0.5, y: 64, z: 0.5}},
  blockAt({x, y, z}) {
    if (opened.has(`${x},${y},${z}`)) return air;
    if (x < -2 || x > 1 || z < -2 || z > 1 || y < 63 || y > 66) return air;
    return y === 63 || y === 66 || x === -2 || x === 1 || z === -2 || z === 1 ? dirt : air;
  },
};
function sample(knownShelter = shelter) {
  return createObservation(bot, {
    ready: true, revision: 15, sessionId: 'observation-test',
    executor: {active_action_id: null, safety_active: false},
    shelter: knownShelter,
  });
}
const unknownClock = sample();
bot.time = {timeOfDay: 2000, day: 1, isDay: true};
const daytime = sample();
bot.time = {timeOfDay: 18000, day: 1, isDay: false};
const nighttime = sample();
opened.add('1,64,0');
opened.add('1,65,0');
const openFromInside = sample();
bot.entity.position = {x: 1.5, y: 64, z: 0.5};
const doorway = sample();
bot.entity.position = {x: 2.5, y: 64, z: 0.5};
const outside = sample();
const noShelter = sample(null);
delete bot.entity.position;
const noPosition = sample();
console.log(JSON.stringify({unknownClock, daytime, nighttime, openFromInside, doorway, outside, noShelter, noPosition}));
"""

    run = subprocess.run(
        [node, "--input-type=module", "-e", program],
        cwd=Path(__file__).resolve().parents[1] / "bridge", capture_output=True, text=True, timeout=10,
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def test_bridge_open_shelter_only_confirms_exit_after_crossing_outer_wall(bridge_samples, tmp_path):
    runtime = GoalRuntime(GOALS["S2"], TaskStore(tmp_path / "tasks.db"), None, lambda: {})
    condition = {"type": "outside_shelter"}

    inside = bridge_samples["openFromInside"]
    assert not inside["shelter"]["sealed"]
    assert inside["shelter"]["missing_blocks"] == 2
    assert not runtime._verify_pending_method_condition(condition, inside, {}, "unknown", {})[0]
    for name in ("doorway", "noShelter", "noPosition"):
        assert not runtime._verify_pending_method_condition(condition, bridge_samples[name], {}, "unknown", {})[0]
    assert runtime._verify_pending_method_condition(condition, bridge_samples["outside"], {}, "unknown", {})[0]

    for name, expected in (("openFromInside", False), ("noShelter", False), ("outside", True)):
        legacy = dict(bridge_samples[name])
        del legacy["shelter_position_inside"]
        assert runtime._verify_pending_method_condition(condition, legacy, {}, "unknown", {})[0] is expected

    malformed = dict(bridge_samples["outside"])
    del malformed["shelter_position_inside"]
    malformed["shelter"] = {**malformed["shelter"], "bounds": {
        "min": {"x": -2, "y": 63, "z": -2}, "max": {"x": float("nan"), "y": 66, "z": 1},
    }}
    assert not runtime._verify_pending_method_condition(condition, malformed, {}, "unknown", {})[0]


def test_bridge_uninitialized_clock_does_not_create_a_night_requirement(bridge_samples):
    unknown = bridge_samples["unknownClock"]
    assert unknown["is_day"] is None
    assert unknown["time"] is None

    for sample_name, needs_night in (("unknownClock", False), ("daytime", False), ("nighttime", True)):
        state = bridge_samples[sample_name]
        method_context = {}
        acceptance_context = {}
        choose_s2_action(state, method_context)
        evaluate_condition(GOALS["S2"].acceptance, state, context=acceptance_context)
        assert method_context.get("night_required", False) is needs_night
        assert acceptance_context.get("night_required", False) is needs_night


@pytest.mark.asyncio
async def test_reconciliation_preserves_active_receipt_during_temporary_status_loss(tmp_path):
    calls = []

    async def query(action_id):
        calls.append(action_id)
        state = "running" if len(calls) == 1 else "unknown"
        return ActionStatusResult(action_id, state)

    reconciler = OutcomeReconciler(TaskStore(tmp_path / "tasks.db"), query)
    result = await reconciler.resolve({"action_id": "still-executing"}, 1.5, lambda: len(calls) == 2)

    assert calls == ["still-executing"] * 2
    assert result.status == "running"
