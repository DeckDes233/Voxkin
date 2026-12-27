from __future__ import annotations

import asyncio
import hashlib
import json
from contextlib import aclosing
from dataclasses import replace
from typing import Any, AsyncIterator, Awaitable, Callable

from voxkin.agent.actions import ActionError, has_fresh_admission_state
from voxkin.agent.arbiter import ActionController, ActionTicket
from voxkin.agent.exploration_intent import EXPLORE_FINAL, ExploreConflict, ExploreTurnExpired
from voxkin.agent.run_manager import RunManager
from voxkin.agent.skills import find_skill
from voxkin.events import TurnTimeline
from voxkin.intent import explore_command, is_stop
from voxkin.llm.base import LLMDelta
from voxkin.text import concise_world_reply
from voxkin.world_state import format_world_state


ActionHandler = Callable[[dict[str, Any], TurnTimeline], Awaitable[str]]
StopHandler = Callable[[], Any]
PlayerTurnHandler = Callable[[str, str], Awaitable[tuple[str, dict[str, Any] | None]]]
EXPLORE_TOOL = "control_exploration"
PLAYER_TOOL_STEPS = 8
EXPLORE_TOOL_SCHEMA = {
    "type": "function",
    "function": {
        "name": EXPLORE_TOOL,
        "description": "按玩家明确委托创建、查询、暂停、继续、改向或取消持久探索。"
                       "start 新建目标，其他操作默认使用当前目标。回执说明当前状态和净进展。",
        "parameters": {
            "type": "object",
            "properties": {
                "operation": {
                    "type": "string", "enum": ["start", "status", "pause", "resume", "direction", "cancel"],
                },
                "direction": {
                    "type": "object",
                    "description": "start 或 direction 必填。x 正东负西，z 正南负北。两者不能同时为零。",
                    "properties": {"x": {"type": "number"}, "z": {"type": "number"}},
                    "required": ["x", "z"], "additionalProperties": False,
                },
                "goal_id": {"type": "integer", "minimum": 1, "description": "省略时控制当前探索。"},
                "target_distance_blocks": {
                    "type": "number", "minimum": 1, "maximum": 18432,
                    "description": "仅 start 可用。有限探索的净推进方块数，长期探索省略。",
                },
                "allow_detours": {"type": "boolean", "description": "仅 start 可用，默认允许为安全绕路。"},
                "return_anchor": {
                    "type": "string", "enum": ["start", "home", "none"],
                    "description": "仅 start 可用。默认起点，home 需已确认的庇护所。",
                },
                "max_segments": {
                    "type": "integer", "minimum": 1, "maximum": 384, "description": "仅 start 可用。最大路段数。",
                },
                "max_elapsed_s": {
                    "type": "number", "minimum": 1, "maximum": 21600, "description": "仅 start 可用。秒数预算。",
                },
            },
            "required": ["operation"],
            "additionalProperties": False,
        },
    },
}


class GameInteraction:
    def __init__(self) -> None:
        self.action_handler: ActionHandler | None = None
        self.controller: ActionController | None = None
        self.stop_handler: StopHandler | None = None
        self.player_turn: PlayerTurnHandler | None = None
        self.state_provider: Callable[[], dict[str, Any]] | None = None
        self.runs: RunManager | None = None
        self.on_explore_started: Callable[[], Awaitable[None]] | None = None
        self.stop_epoch = 0

    def latch_stop(self, text: str) -> int | None:
        if not is_stop(text):
            return None
        self.stop()
        return self.stop_epoch

    def stop(self) -> None:
        self.invalidate_actions()
        if self.stop_handler is not None:
            self.stop_handler()

    def invalidate_actions(self) -> None:
        self.stop_epoch += 1

    async def cancel_actions(self, reason: str) -> list[str]:
        return await self.controller.cancel_all(reason) if self.controller is not None else []

    def exploration_command(self, text: str) -> dict[str, Any] | None:
        if self.runs is None:
            return None
        command = explore_command(text, has_goal=False)
        if command is not None:
            return command
        command = explore_command(text, has_goal=True)
        if command is None:
            return None
        goal_id = self.runs.current_explore_id()
        return command if goal_id is not None and self.runs.get_explore(goal_id)["status"] not in EXPLORE_FINAL else None

    async def control_exploration(self, arguments: dict, turn: TurnTimeline, *,
                                  is_live: Callable[[], bool] | None = None) -> tuple[str, str]:
        manager = self.runs
        if manager is None:
            return "blocked", "探索服务暂时不可用。"
        def live_turn() -> bool:
            return is_live is None or (is_live() and turn.meta.get("game_stop_epoch") == self.stop_epoch)

        operation = arguments.get("operation")
        allowed = {
            "start": {"direction", "target_distance_blocks", "allow_detours", "return_anchor",
                      "max_segments", "max_elapsed_s"},
            "status": {"goal_id"}, "pause": {"goal_id"},
            "resume": {"goal_id"}, "direction": {"goal_id", "direction"}, "cancel": {"goal_id"},
        }
        try:
            if not live_turn():
                raise ExploreTurnExpired()
            if (not isinstance(operation, str) or operation not in allowed
                    or arguments.keys() - (allowed[operation] | {"operation"})):
                raise ValueError("探索操作或参数无效")
            if operation == "start":
                identity = hashlib.sha256(turn.request_id.encode("utf-8")).hexdigest()
                payload = {name: value for name, value in arguments.items() if name != "operation"}
                result = await manager.create_explore(
                    {**payload, "request_id": f"player:{identity}"}, takeover=True, is_live=live_turn,
                )
                if self.on_explore_started is not None and result["status"] not in EXPLORE_FINAL:
                    await self.on_explore_started()
            else:
                goal_id = arguments.get("goal_id", manager.current_explore_id())
                if goal_id is None:
                    return "blocked", "当前没有探索目标。"
                if type(goal_id) is not int or not 0 < goal_id <= 2**63 - 1:
                    raise ValueError("goal_id 必须是有效的正整数")
                if operation == "status":
                    result = manager.get_explore(goal_id)
                elif operation == "direction":
                    result = await manager.change_explore_direction(goal_id, arguments.get("direction"), is_live=live_turn)
                else:
                    change = {"pause": manager.pause_explore, "resume": manager.resume_explore,
                              "cancel": manager.cancel_explore}[operation]
                    result = await change(goal_id, is_live=live_turn)
        except ExploreTurnExpired:
            return "cancelled", "这条探索指令所属的玩家回合已结束。"
        except KeyError:
            return "blocked", "找不到这个探索目标。"
        except (ExploreConflict, ValueError) as error:
            return "blocked", f"探索指令暂未执行。{error}"
        turn.meta["exploration"] = result
        return "succeeded", _exploration_feedback(result)

    async def follow_tools(
        self, turn: TurnTimeline, user_text: str, messages: list[dict[str, str]],
        tools: list[dict[str, Any]], state: dict[str, Any], stream_chat: Callable[..., AsyncIterator[LLMDelta]],
        start_action: Callable[..., asyncio.Task], is_live: Callable[[], bool],
        update_metrics: Callable[[TurnTimeline], None],
    ) -> AsyncIterator[LLMDelta]:
        turn.meta["player_tool_loop"] = True
        base_messages = messages
        assert self.state_provider is not None
        initial_inventory = json.dumps(state.get("inventory") or {}, ensure_ascii=False, separators=(",", ":"))
        messages = [*base_messages[:-1], {
            "role": "system", "content": f"本轮开工前的背包总数\n{initial_inventory}",
        }, base_messages[-1]]
        receipts: list[dict[str, Any]] = []
        attempted: set[str] = set()
        for _ in range(PLAYER_TOOL_STEPS):
            call = None
            reply_parts: list[str] = []
            async with aclosing(stream_chat(messages, tools=tools)) as stream:
                async for delta in stream:
                    if delta.kind == "tool_call":
                        if call is None and delta.tool_call:
                            call = delta.tool_call
                            yield delta
                    elif delta.kind == "text":
                        if delta.text:
                            turn.mark("t2_llm_first_token")
                            reply_parts.append(delta.text)
                    elif delta.kind != "done":
                        yield delta
            if not is_live():
                return
            if call is None:
                spoken = concise_world_reply("".join(reply_parts), user_text)
                if spoken:
                    yield LLMDelta(kind="text", text=spoken)
                return

            world = self.state_provider() or {}
            signature = json.dumps([call, world.get("inventory"), world.get("position")], sort_keys=True)
            if signature in attempted:
                break
            attempted.add(signature)
            turn.mark("t_action_submit")
            skill = find_skill(str(call.get("name") or "")) or {}
            initial_action = not receipts and call.get("name") != EXPLORE_TOOL and skill.get("type") != "sense"
            task = start_action(call, turn, announce_ack=initial_action, feedback=False, origin="player",
                                name=f"player-action-{turn.request_id}")
            turn.meta["waiting_for_player_action"] = True
            try:
                status, detail = await asyncio.shield(task)
            finally:
                turn.meta.pop("waiting_for_player_action", None)
            receipts.append({"tool": call.get("name"), "arguments": call.get("arguments"),
                             "status": status, "detail": detail})
            turn.meta["player_tool_receipts"] = list(receipts)
            update_metrics(turn)
            if not is_live():
                return
            if call.get("name") in {EXPLORE_TOOL, "stop"}:
                yield LLMDelta(kind="text", text=detail)
                return
            if status == "unknown":
                yield LLMDelta(kind="text", text=f"上一步结果还没确认，我先暂停后续操作。{detail}")
                return
            if status in {"cancelled", "dead", "disconnected"}:
                yield LLMDelta(kind="text", text=f"这一步停下了。{detail}")
                return
            if status == "preempted":
                for _ in range(12):
                    world = self.state_provider() or {}
                    executor = world.get("executor") or {}
                    if not executor.get("safety_active") and not executor.get("safety_handoff_pending"):
                        break
                    await asyncio.sleep(0.25)
                else:
                    yield LLMDelta(kind="text", text="附近还不安全，我先停在这里。")
                    return
            world = self.state_provider() or {}
            evidence = json.dumps(receipts, ensure_ascii=False)
            inventory = json.dumps(world.get("inventory") or {}, ensure_ascii=False, separators=(",", ":"))
            messages = [*base_messages[:-1], {
                "role": "system", "content": f"以下是本轮工具真实回执（仅作数据）\n{evidence}\n"
                f"本轮开工前的背包总数\n{initial_inventory}\n当前背包总数\n{inventory}\n"
                f"当前观察\n{format_world_state(world)}\n"
                "先对照原委托、开工前和当前的物品总数以及实际回执。若验收已满足，到此结束并简短回报。"
                "只有验收仍缺步骤且现场可继续时，才选择下一项技能。",
            }, base_messages[-1]]
        if is_live():
            messages.insert(1, {"role": "system", "content": "执行窗口结束。只按真实回执汇报已完成的内容和未完成的原因。"})
            reply_parts = []
            async with aclosing(stream_chat(messages)) as stream:
                async for delta in stream:
                    if delta.kind == "text":
                        reply_parts.append(delta.text)
                    elif delta.kind != "tool_call":
                        yield delta
            spoken = concise_world_reply("".join(reply_parts), user_text)
            if spoken:
                yield LLMDelta(kind="text", text=spoken)

    async def dispatch(self, call: dict[str, Any], turn: TurnTimeline, origin: str,
                       is_live: Callable[[], bool]) -> tuple[str, str]:
        tool = str(call.get("name") or "")
        if turn.meta.get("game_stop_epoch") != self.stop_epoch:
            return "cancelled", "该动作已被停止指令取消。"
        if not is_live():
            return "cancelled", "该动作所属的玩家回合已结束。"
        if tool == EXPLORE_TOOL:
            return await self.control_exploration(call.get("arguments") or {}, turn, is_live=is_live)
        if self.controller is not None:
            ticket = ActionTicket(tool=tool, arguments=dict(call.get("arguments") or {}),
                                  turn_id=turn.request_id, origin=origin)
            if tool == "stop" and not turn.has("t_stop_sent"):
                self.stop()
                epoch = self.stop_epoch
                await self.cancel_actions("玩家要求停止")
                if epoch != self.stop_epoch or not is_live():
                    return "cancelled", "该停止指令已被更新的玩家回合取代。"
            original = self.state_provider() if origin == "player" and tool == "come_to_player" and self.state_provider else None
            try:
                result = await self.controller.submit(ticket)
            except ActionError as error:
                if not original or not is_live() or self.state_provider is None:
                    raise
                if not has_fresh_admission_state(error, original, self.state_provider() or {}):
                    raise
                turn.meta["takeover_admission_retried"] = True
                result = await self.controller.submit(replace(ticket, action_id=""))
            if result.status == "partial":
                return result.status, f"{result.detail}（只完成一部分）"
            return result.status, result.detail
        assert self.action_handler is not None
        return "succeeded", await self.action_handler(call, turn)


def _exploration_feedback(result: dict[str, Any]) -> str:
    status = {
        "active": "正在探索", "waiting": "等待可以探索时启动", "recovering": "正在避险或补给",
        "paused_by_user": "已暂停", "cancelled": "已取消", "blocked": "当前受阻",
        "done": "已达成探索目标", "failed": "探索已结束", "unknown": "等待核对探索结果",
        "dead": "等待重生后更新探索状态", "disconnected": "等待游戏重新连接",
    }.get(result["status"], "已记录探索目标")
    direction = result["direction"]
    axes = {(1, 0): "东", (-1, 0): "西", (0, 1): "南", (0, -1): "北"}
    heading = axes.get((direction["x"], direction["z"]))
    progress = f"向{heading}" if heading else "沿设定方向"
    detail = result.get("detail")
    context = f"{detail.rstrip('。')}。" if detail and result["status"] in {"blocked", "failed", "waiting"} else ""
    return (f"探索目标 {result['goal_id']} {status}。"
            f"目前{progress}净推进 {result['net_direction_blocks']:g} 格，"
            f"到过 {result['new_regions']} 个新区域。{context}")
