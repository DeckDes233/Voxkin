from __future__ import annotations

import asyncio
from pathlib import Path

from voxkin.agent.runlog import RunLogger
from voxkin.agent.runner import StepSpec, TaskRunner, Verifier
from voxkin.agent.tasks import TaskStore
from voxkin.bridge.protocol import ActionResult


def make_store(tmp_path: Path) -> TaskStore:
    store = TaskStore(tmp_path / "tasks.db")
    store.initialize()
    return store


def test_inventory_verifier_counts_colored_wool_and_beds() -> None:
    verifier = Verifier()

    assert verifier.check(
        {"type": "inventory", "items": {"wool": 3}},
        {"inventory": {"red_wool": 1, "blue_wool": 2}},
    ) == (False, "缺少 {'wool': 1}")
    assert verifier.check(
        {"type": "inventory", "items": {"wool": 3}},
        {"inventory": {"red_wool": 1, "blue_wool": 3}},
    ) == (True, "背包满足")
    assert verifier.check(
        {"type": "inventory", "items": {"bed": 1}},
        {"inventory": {"white_bed": 1}},
    ) == (True, "背包满足")


def test_inventory_any_verifier_accepts_alternative_items() -> None:
    verifier = Verifier()
    rule = {"type": "inventory_any", "items": ["beef", "porkchop", "chicken"], "count": 3}

    assert verifier.check(rule, {"inventory": {"porkchop": 2, "chicken": 1}}) == (
        True,
        "背包满足",
    )
    assert verifier.check(rule, {"inventory": {"beef": 1, "chicken": 1}}) == (
        False,
        "可用物品共 2 个，还差 1 个",
    )


def test_dimension_verifier_normalizes_only_vanilla_namespaces() -> None:
    verifier = Verifier()

    assert verifier.check(
        {"type": "dimension", "value": "minecraft:the_nether"},
        {"dimension": "the_nether"},
    ) == (True, "维度 the_nether")
    assert verifier.check(
        {"type": "dimension", "value": "overworld"},
        {"dimension": "minecraft:overworld"},
    ) == (True, "维度 minecraft:overworld")
    assert verifier.check(
        {"type": "dimension", "value": "minecraft:the_end"},
        {"dimension": "custom:the_end"},
    ) == (False, "维度 custom:the_end")


def test_daylight_verifier_confirms_day_and_survival():
    verifier = Verifier()
    rule = {"type": "daylight", "min_health": 1}

    assert verifier.check(rule, {"is_day": True, "health": 20}) == (True, "白天 True，血量 20")
    assert verifier.check(rule, {"is_day": False, "health": 20}) == (False, "白天 False，血量 20")
    assert verifier.check(rule, {"is_day": True, "health": 0}) == (False, "白天 True，血量 0")


def test_result_event_verifier_requires_structured_event_data() -> None:
    verifier = Verifier()
    rule = {"type": "result_event", "event": "ender_dragon_killed"}

    assert verifier.check(rule, {}, {"events": ["ender_dragon_killed"]}) == (
        True,
        "结果事件包含 ender_dragon_killed",
    )
    assert verifier.check(rule, {}, {"detail": "末影龙已击败"}) == (
        False,
        "结果事件缺少 ender_dragon_killed",
    )


def test_runner_requires_dragon_kill_event_even_when_action_succeeds(tmp_path: Path) -> None:
    store = make_store(tmp_path)

    async def executor(tool: str, arguments: dict) -> ActionResult:
        return ActionResult(
            action_id="dragon-1",
            ok=True,
            detail="动作已完成",
            status="succeeded",
            data={"events": ["ender_dragon_killed"]},
        )

    steps = [
        StepSpec(
            "击败末影龙",
            "fight_dragon",
            {},
            {"type": "result_event", "event": "ender_dragon_killed"},
            retries=0,
        )
    ]
    result = asyncio.run(TaskRunner(executor, lambda: {}, store).run("S6", steps))

    assert result.ok
    assert store.has_event(result.task_id, "goal_event", "ender_dragon_killed")
    goal_event = next(
        event
        for event in store.events(result.task_id)
        if event["kind"] == "goal_event"
    )
    assert goal_event["payload"]["evidence"] is None


def test_runner_recovers_verified_result_event_from_task_history(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    task = store.create_task("S6", stage="S6")
    store.save_checkpoint(task.id, 0, {"reason": "runner restarted"})
    store.log_event(
        task.id,
        "goal_event",
        {"event": "ender_dragon_killed", "evidence": "dragon_health_zero"},
    )
    calls: list[str] = []

    async def executor(tool: str, arguments: dict) -> str:
        calls.append(tool)
        return "unexpected"

    steps = [
        StepSpec(
            "击败末影龙",
            "fight_dragon",
            {},
            {"type": "result_event", "event": "ender_dragon_killed"},
        )
    ]
    result = asyncio.run(
        TaskRunner(executor, lambda: {}, store).run("S6", steps, task_id=task.id)
    )

    assert result.ok
    assert calls == []
    assert result.steps_done == 1


def test_runner_rejects_success_status_without_dragon_kill_event(tmp_path: Path) -> None:
    store = make_store(tmp_path)

    async def executor(tool: str, arguments: dict) -> ActionResult:
        return ActionResult(
            action_id="dragon-1",
            ok=True,
            detail="末影龙已击败",
            status="succeeded",
            data={},
        )

    steps = [
        StepSpec(
            "击败末影龙",
            "fight_dragon",
            {},
            {"type": "result_event", "event": "ender_dragon_killed"},
            retries=0,
        )
    ]
    result = asyncio.run(TaskRunner(executor, lambda: {}, store).run("S6", steps))

    assert not result.ok
    assert result.status == "blocked"


def test_inventory_verifier_reports_colored_item_progress() -> None:
    verifier = Verifier()

    assert verifier.classify(
        {"type": "inventory", "items": {"wool": 3}},
        {"inventory": {"red_wool": 1}},
    ) == "partial"


def test_runner_completes_steps(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    logger = RunLogger(tmp_path / "run.jsonl")
    state = {"inventory": {}}
    calls: list[str] = []

    async def executor(tool: str, arguments: dict) -> str:
        calls.append(tool)
        state["inventory"]["oak_log"] = 3
        if tool == "collect_blocks":
            state["inventory"]["wooden_pickaxe"] = 1
        return "ok"

    steps = [
        StepSpec("收集木头", "collect_blocks", {"block": "oak_log", "count": 3}, {"type": "inventory", "items": {"oak_log": 3}}),
        StepSpec("做木镐", "craft", {"item": "wooden_pickaxe"}, {"type": "inventory", "items": {"wooden_pickaxe": 1}}),
    ]
    runner = TaskRunner(executor, lambda: state, store, logger=logger)
    result = asyncio.run(runner.run("S0", steps))
    assert result.ok
    assert result.cursor == 2
    assert calls == ["collect_blocks", "craft"]
    assert store.get_task(result.task_id).status == "done"
    assert logger.tail()[-1]["kind"] == "step"


def test_runner_blocks_when_verification_fails(tmp_path: Path) -> None:
    store = make_store(tmp_path)

    async def executor(tool: str, arguments: dict) -> str:
        return "done"

    steps = [
        StepSpec("挖钻石", "collect_blocks", {"block": "diamond_ore"}, {"type": "inventory", "items": {"diamond": 1}}),
    ]
    runner = TaskRunner(executor, lambda: {"inventory": {}}, store)
    result = asyncio.run(runner.run("S4", steps))
    assert not result.ok
    assert result.cursor == 0
    assert store.get_task(result.task_id).status == "blocked"


def test_runner_waits_for_fresh_state(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    inventory: dict[str, int] = {}
    polls = {"count": 0}

    async def executor(tool: str, arguments: dict) -> str:
        inventory["oak_log"] = 3
        return "ok"

    def state() -> dict:
        polls["count"] += 1
        if polls["count"] <= 5:
            return {"inventory": {}}
        return {"inventory": dict(inventory)}

    steps = [StepSpec("收集木头", "collect_blocks", {"block": "oak_log"}, {"type": "inventory", "items": {"oak_log": 3}})]
    runner = TaskRunner(executor, state, store)
    result = asyncio.run(runner.run("S0", steps))
    assert result.ok
    assert polls["count"] > 5


def test_runner_retries_then_succeeds(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    attempts = {"count": 0}

    async def executor(tool: str, arguments: dict) -> str:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("网络抖动")
        return "ok"

    steps = [StepSpec("走一步", "goto", {"x": 1, "y": 2, "z": 3}, {"type": "always"},
                      retries=1, effect_class="idempotent")]
    runner = TaskRunner(executor, lambda: {}, store)
    result = asyncio.run(runner.run("M0", steps))
    assert result.ok
    assert attempts["count"] == 2


def test_runner_passes_step_timeout_to_executor(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    seen: list[float] = []

    async def executor(tool: str, arguments: dict, timeout_s: float) -> str:
        seen.append(timeout_s)
        return "ok"

    steps = [StepSpec("收集木头", "collect_blocks", {}, {"type": "always"}, timeout_s=180)]
    runner = TaskRunner(executor, lambda: {}, store)
    result = asyncio.run(runner.run("S0", steps))
    assert result.ok
    assert seen == [180]


def test_runner_resumes_from_checkpoint(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    task = store.create_task("S1")
    store.save_checkpoint(task.id, 1, {"step": "done"})
    calls: list[str] = []

    async def executor(tool: str, arguments: dict) -> str:
        calls.append(tool)
        return "ok"

    steps = [
        StepSpec("第一步", "a", {}, {"type": "always"}),
        StepSpec("第二步", "b", {}, {"type": "always"}),
    ]
    runner = TaskRunner(executor, lambda: {}, store)
    result = asyncio.run(runner.run("S1", steps, task_id=task.id))
    assert result.ok
    assert calls == ["b"]
    assert store.resume_cursor(task.id) == 2


def test_runner_skips_verified_step_after_interrupted_checkpoint(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    task = store.create_task("S2")
    store.save_checkpoint(task.id, 0, {"reason": "action outcome was uncertain"})
    calls: list[str] = []
    state = {"inventory": {"iron_ingot": 2}}

    async def executor(tool: str, arguments: dict) -> str:
        calls.append(tool)
        return "ok"

    steps = [
        StepSpec(
            "熔炼铁锭",
            "smelt_batch",
            {"item": "raw_iron", "count": 2, "output": "iron_ingot"},
            {"type": "inventory", "items": {"iron_ingot": 2}},
        ),
        StepSpec("做剪刀", "craft", {"item": "shears"}, {"type": "always"}),
    ]
    runner = TaskRunner(executor, lambda: state, store)

    result = asyncio.run(runner.run("S2", steps, task_id=task.id))

    assert result.ok
    assert calls == ["craft"]
    assert result.steps_done == 2
    assert [event["kind"] for event in store.events(task.id)] == [
        "step_recovered",
        "step_done",
    ]


def test_run_logger_tail(tmp_path: Path) -> None:
    logger = RunLogger(tmp_path / "events.jsonl")
    logger.log("state", {"health": 20})
    logger.log("step", {"ok": True})
    tail = logger.tail(1)
    assert tail == [{"ts": tail[0]["ts"], "kind": "step", "ok": True}]
