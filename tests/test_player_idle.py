from voxkin.agent.player_idle import PlayerIdle
from voxkin.agent.progress_budget import s2_wool_recovery_ready


class Actions:
    def __init__(self):
        self.cancelled = []

    async def cancel(self, action_id, reason, interrupt_status):
        self.cancelled.append((action_id, interrupt_status))
        return True


class Runs:
    def __init__(self):
        self.current_task_id = None
        self.running = False
        self.started = []
        self.resumed = []
        self.saved = {}
        self.goal_state = {}
        self.tasks = {}

    async def start(self, stage, *, budget_mode, survival_plan):
        self.started.append((stage, budget_mode))
        if self.saved:
            self.tasks[self.saved["task_id"]] = self.saved
        self.current_task_id = max(self.tasks, default=0) + 1
        self.running = True
        self.saved = {"task_id": self.current_task_id, "stage": stage, "goal_status": "active",
                      "goal": {"survival_plan": survival_plan}}
        self.tasks[self.current_task_id] = self.saved
        return self.saved

    def survival_checkpoint(self, task_id):
        if self.saved["task_id"] == task_id:
            return self.saved
        return self.tasks[task_id]

    def goal_outcome(self, task_id):
        goal = self.survival_checkpoint(task_id)
        return goal["goal_status"], goal.get("blocked_reason", "")

    def survival_goal_progress(self, task_id):
        outcome, reason = self.goal_outcome(task_id)
        return {"task_id": task_id, "status": outcome, "block_reason": reason, "stage_complete": outcome == "done"}

    def s2_wool_recovery_ready(self, task_id, world):
        if self.goal_outcome(task_id)[0] == "blocked":
            return s2_wool_recovery_ready(self.goal_state, world)
        return None

    def status(self):
        return self.saved

    def pause_for_player(self, task_id, *, explicit=False):
        assert self.current_task_id == task_id
        self.running = False
        self.saved.update(goal_status="paused_by_user", blocked_reason="user_stop" if explicit else "player_interaction")
        return "goal-action"

    async def resume(self, task_id, *, survival_plan):
        self.resumed.append(task_id)
        self.current_task_id = task_id
        self.running = True
        self.saved = self.survival_checkpoint(task_id)
        self.saved.update(goal_status="active", goal={"survival_plan": survival_plan})


def fixture():
    now = [0.0]
    world = {"ready": True, "alive": True, "session_id": "test-world", "dimension": "overworld",
             "executor": {"active_action_id": None, "safety_active": False}, "inventory": {}}
    actions = Actions()
    runs = Runs()
    timer = PlayerIdle(actions, runs, lambda: world, lambda: 0, clock=lambda: now[0])
    return timer, actions, runs, world, now


async def test_idle_thresholds_and_stage_advance_need_verified_completion():
    timer, _, runs, world, now = fixture()
    await timer.tick()
    for elapsed in (60, 300, 599.9):
        now[0] = elapsed
        await timer.tick()
        assert not runs.started
    now[0] = 600
    world["executor"]["safety_handoff_pending"] = True
    await timer.tick()
    assert not runs.started
    world["executor"]["safety_handoff_pending"] = False
    await timer.tick()
    assert runs.started == [("S0", "adaptive")]
    runs.running = False
    runs.saved["goal_status"] = "blocked"
    await timer.tick()
    await timer.tick()
    assert runs.resumed == [] and len(runs.started) == 1
    world["inventory"]["oak_log"] = 1
    await timer.tick()
    assert runs.resumed == [1]
    for i in range(7):
        assert runs.started[-1] == (f"S{i}", "adaptive")
        runs.running = False
        runs.saved["goal_status"] = "done"
        await timer.tick()
    assert timer.status()["phase"] == "complete" and len(runs.started) == 7


async def test_player_takeover_requires_the_same_players_affirmation_and_resumes_after_300_seconds():
    timer, actions, runs, _, now = fixture()
    await timer.tick()
    now[0] = 600
    await timer.tick()
    runs.saved["pending_action"] = {"tool": "collect_flint", "arguments": {"riverbank_only": True}}
    reply, action = await timer.player_turn("过来", "Alex")
    assert reply == "我在沿河岸找砂砾，要我现在过来吗？" and action is None
    assert (await timer.player_turn("可以", "Steve"))[1] is None
    assert runs.running and actions.cancelled == []
    now[0] = 608
    reply, action = await timer.player_turn("好，来吧！", "Alex")
    assert reply == "好，我现在过来。"
    assert action == {"name": "come_to_player", "arguments": {"player": "Alex"}}
    assert actions.cancelled == [("goal-action", "preempted")]
    assert runs.saved["blocked_reason"] == "player_interaction"
    now[0] = 907.9
    runs.current_task_id = 2
    await timer.tick()
    assert runs.resumed == []
    now[0] = 908
    await timer.tick()
    assert runs.resumed == [1] and len(runs.started) == 1
    await timer.player_interaction(stop=True)
    now[0] = 1800
    await timer.tick()
    assert runs.resumed == [1]


async def test_declining_takeover_keeps_the_autonomous_stage_running():
    timer, actions, runs, _, now = fixture()
    await timer.tick()
    now[0] = 600
    await timer.tick()
    assert (await timer.player_turn("你忙吗", "Alex"))[1] is None
    assert await timer.player_turn("不用过来", "Alex") == ("好，我继续。", None)
    assert actions.cancelled == []
    runs.running = False
    runs.saved["goal_status"] = "done"
    now[0] = 601
    await timer.tick()
    assert runs.started[-1] == ("S1", "adaptive")


async def test_player_idle_restores_checkpoint_after_runtime_restart():
    _, actions, runs, world, now = fixture()
    runs.saved = {"task_id": 7, "stage": "S2", "goal_status": "paused_by_user", "blocked_reason": "player_interaction"}
    timer = PlayerIdle(actions, runs, lambda: world, lambda: 0, clock=lambda: now[0])
    await timer.tick()
    now[0] = 299.9
    await timer.tick()
    assert runs.resumed == []
    now[0] = 300
    await timer.tick()
    assert runs.resumed == [7] and runs.started == []


async def test_explicit_survival_start_advances_completed_checkpoint_without_idle_delay():
    timer, _, runs, world, now = fixture()
    runs.current_task_id = 7
    runs.saved = {"task_id": 7, "stage": "S2", "goal_status": "done"}
    world["executor"]["safety_active"] = True
    assert (await timer.start_survival())["survival_requested"] is True
    await timer.tick()
    assert runs.started == []

    world["executor"]["safety_active"] = False
    await timer.tick()
    assert runs.started == [("S3", "adaptive")]
    runs.running = False
    runs.saved["goal_status"] = "done"
    now[0] = 2
    await timer.tick()
    assert runs.started == [("S3", "adaptive"), ("S4", "adaptive")]


async def test_explicit_survival_start_resumes_stopped_stage_then_yields_to_player():
    timer, actions, runs, _, _ = fixture()
    runs.current_task_id = 7
    runs.saved = {"task_id": 7, "stage": "S2", "goal_status": "paused_by_user", "blocked_reason": "user_stop"}
    await timer.start_survival()
    await timer.tick()
    assert runs.resumed == [7]

    await timer.player_interaction(stop=True)
    assert actions.cancelled == [("goal-action", "preempted")]
    assert timer.status()["survival_requested"] is False


async def test_manual_stop_keeps_a_blocked_survival_run_still_until_explicit_resume():
    timer, actions, runs, world, now = fixture()
    await timer.start_survival()
    await timer.tick()
    runs.running = False
    runs.saved.update(stage="S0", goal_status="blocked")
    await timer.tick()
    timer.stop_survival()
    now[0] = 900
    world["inventory"]["oak_log"] = 1
    await timer.tick()
    assert timer.status()["phase"] == "survival_paused"
    assert timer.status()["survival_requested"] is False
    assert runs.resumed == []

    runs.saved.update(goal_status="paused_by_user", blocked_reason="目标由用户停止")
    restarted = PlayerIdle(actions, runs, lambda: world, lambda: 0, clock=lambda: now[0])
    await restarted.tick()
    now[0] = 1800
    await restarted.tick()
    assert runs.resumed == []
    await restarted.start_survival()
    await restarted.tick()
    assert runs.resumed == [1]


def wool_exhausted(runs, world):
    runs.saved = {"task_id": 3, "stage": "S2", "goal_status": "blocked", "blocked_reason": "budget_recovery_exhausted"}
    world.update(revision=201, is_day=True, health=20, position={"x": -123.4, "y": 69, "z": 27.56},
                 inventory={"stone_sword": 1})
    runs.goal_state = {
        "stage": "S2", "status": "blocked", "block_reason": "budget_recovery_exhausted",
        "autonomy": {"objective": "wool"},
        "progress_watchdog": {"session_id": world["session_id"], "revision": world["revision"],
                              "milestone_peaks": {"wool": 0, "bed": 0}},
        "last_observation": dict(world),
    }


async def test_idle_keeps_the_wool_exhaustion_parked_through_night_and_empty_respawn():
    timer, _, runs, world, now = fixture()
    wool_exhausted(runs, world)
    await timer.tick()
    now[0] = 600
    await timer.tick()
    assert timer.status()["phase"] == "survival_blocked"

    world.update(revision=269, is_day=False)
    await timer.tick()
    world.update(revision=277, health=12, nearby_food_animal=True, position={"x": -106, "y": 69, "z": 27})
    await timer.tick()
    world.update(session_id="respawned", revision=10, health=20, inventory={},
                 position={"x": -11.5, "y": 70, "z": 12.5})
    await timer.tick()
    world.update(revision=11, is_day=True)
    await timer.tick()
    assert runs.resumed == [] and not runs.started
    assert timer.status()["survival_task_id"] == 3


async def test_idle_resumes_the_same_wool_task_when_matching_wool_is_available_and_safe():
    timer, _, runs, world, now = fixture()
    wool_exhausted(runs, world)
    await timer.tick()
    now[0] = 600
    await timer.tick()

    world.update(revision=202, inventory={"white_wool": 2, "gray_wool": 1})
    await timer.tick()
    assert timer.status()["phase"] == "survival_blocked"

    world.update(revision=203, inventory={"white_wool": 3})
    world["executor"]["safety_handoff_pending"] = True
    await timer.tick()
    assert runs.resumed == []

    world["executor"]["safety_handoff_pending"] = False
    world["revision"] += 1
    await timer.tick()
    assert runs.resumed == [3] and not runs.started
    assert timer.status()["survival_task_id"] == 3


async def test_survival_works_on_iron_with_shelter_owed_then_resumes_same_shelter():
    timer, _, runs, world, _ = fixture()
    wool_exhausted(runs, world)
    world.update(revision=202, inventory={"stone_pickaxe": 1, "furnace": 1})
    await timer.start_survival(task_id=3)
    await timer.tick()
    assert runs.started == [("S3", "adaptive")]
    assert timer.status()["goals"]["S2"] == {
        "task_id": 3, "status": "deferred", "block_reason": "budget_recovery_exhausted", "stage_complete": False,
    }
    assert timer.status()["survival_task_id"] == 4

    # Bridge 已恢复补给目标时，沿用同一趟生存的任务账本。
    timer = PlayerIdle(Actions(), runs, lambda: world, lambda: 0)
    assert (await timer.start_survival(task_id=3))["survival_task_id"] == 4
    assert runs.running and not runs.resumed

    world.update(revision=208, inventory={"stone_pickaxe": 1, "furnace": 1, "iron_ingot": 2})
    await timer.tick()
    assert not runs.resumed
    runs.running = False
    runs.saved.update(goal_status="waiting", blocked_reason="survival_shelter_ready")
    await timer.tick()
    assert runs.resumed == [3]
    assert timer.status()["goals"]["S3"]["task_id"] == 4
    assert not timer.status()["goals"]["S3"]["stage_complete"]

    runs.running = False
    runs.saved.update(goal_status="done")
    restarted = PlayerIdle(Actions(), runs, lambda: world, lambda: 0)
    await restarted.start_survival()
    await restarted.tick()
    assert runs.resumed == [3, 4]
    assert runs.started == [("S3", "adaptive")]

    runs.running = False
    runs.saved.update(goal_status="done")
    await restarted.tick()
    assert runs.started == [("S3", "adaptive"), ("S4", "adaptive")]


async def test_survival_can_start_tool_recovery_without_a_pickaxe():
    timer, _, runs, world, _ = fixture()
    wool_exhausted(runs, world)
    world.update(revision=202, food=20, shelter={"inside": False},
                 inventory={"spruce_planks": 8, "stick": 9, "mutton": 4, "crafting_table": 1})
    await timer.start_survival(task_id=3)
    await timer.tick()
    assert runs.started == [("S3", "adaptive")]
    assert timer.status()["goals"]["S2"]["status"] == "deferred"


async def test_survival_does_not_complete_with_shelter_deferred_after_later_work():
    timer, _, runs, world, _ = fixture()
    wool_exhausted(runs, world)
    runs.saved["goal"] = {"survival_plan": {"start_stage": "S2",
                                         "tasks": {f"S{i}": i + 1 for i in range(2, 7)}}}
    for i in range(3, 7):
        runs.tasks[i + 1] = {"task_id": i + 1, "stage": f"S{i}", "goal_status": "done"}
    await timer.start_survival(task_id=3)
    await timer.tick()
    assert timer.status()["phase"] == "survival_blocked"
    assert timer.status()["survival_requested"] is True
    assert not runs.started and not runs.resumed

    world.update(revision=202, inventory={"white_wool": 3})
    await timer.tick()
    assert runs.resumed == [3]
    runs.running = False
    runs.saved.update(goal_status="done")
    await timer.tick()
    assert timer.status()["phase"] == "complete"
