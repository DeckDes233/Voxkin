from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from voxkin.agent.goal_methods import _fresh_terminal_state
from voxkin.bridge.protocol import safety_holds_executor

ObservationVersion = tuple[str, int]


class TerminalObservation(NamedTuple):
    fresh: bool
    reason: str
    # 由运行器把回执基线写入检查点。
    baseline: ObservationVersion | None = None


def maybe_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _version(observation: dict[str, Any]) -> ObservationVersion | None:
    session_id = str(observation.get("session_id") or "")
    revision = maybe_int(observation.get("revision"))
    if not session_id or revision is None:
        return None
    return session_id, revision


def s4_fresh_terminal_observation(
    pending: dict[str, Any], status: str, state: dict[str, Any], data: dict[str, Any],
) -> dict[str, Any] | None:
    # 观察到目标高度时脚底可能仍悬空。后续落地只供重规划，不能补签原动作成功。
    if data.get("reason") == "stair_landing_unconfirmed":
        return None
    for observation in (state, data.get("observation")):
        if isinstance(observation, dict) and _fresh_terminal_state(pending, status, observation):
            return observation
    return None


@dataclass(frozen=True, kw_only=True)
class GoalObservation:
    require_protocol: bool = True
    allow_world_change: bool = False
    last_observation: dict[str, Any] = field(default_factory=dict)
    pending_respawn: dict[str, Any] = field(default_factory=dict)
    recovery: dict[str, Any] = field(default_factory=dict)
    # 无计时器的旧调用按即时快照处理。已配置计时器却缺少样本时传入 None。
    age_s: float | None = 0.0

    def known_world_changed(self, state: dict[str, Any]) -> bool:
        if self.allow_world_change:
            return False
        old_world, new_world = self.last_observation.get("world_id"), state.get("world_id")
        # 无服务器世界身份时，Bridge 退回会话 ID。重连只会刷新这种临时标识。
        return (
            isinstance(old_world, str) and bool(old_world) and old_world != self.last_observation.get("session_id")
            and isinstance(new_world, str) and bool(new_world) and new_world != state.get("session_id")
            and old_world != new_world
        )

    def state_usable(
        self, state: dict[str, Any], *, after: tuple[str, int | None] | None = None,
    ) -> tuple[bool, str]:
        if not state:
            return False, "缺少世界观察"
        if self.known_world_changed(state):
            return False, "goal_world_changed"
        strict = self.require_protocol or "session_id" in state or "ready" in state
        if strict and safety_holds_executor(state):
            return False, "等待本地安全反射确认脱险并交还执行权"
        if strict and state.get("ready") is not True:
            return False, "Bridge 尚未 ready"
        if state.get("alive") is not True:
            return False, "角色未确认存活"
        try:
            health = float(state.get("health"))
        except (TypeError, ValueError):
            return False, "血量观察无效"
        if not math.isfinite(health) or health <= 0:
            return False, "角色血量无效"
        if strict:
            position = state.get("position") or {}
            try:
                valid_position = all(math.isfinite(float(position[axis])) for axis in "xyz")
            except (KeyError, TypeError, ValueError):
                valid_position = False
            if not valid_position:
                return False, "位置观察无效"
            executor = state.get("executor") or {}
            if executor.get("safety_active") is not False:
                return False, "Bridge 安全执行器仍在工作"
            if "active_action_id" not in executor:
                return False, "Bridge 未报告 active_action_id"
            if executor.get("active_action_id"):
                return False, "Bridge 仍有动作在执行"
            revision = maybe_int(state.get("revision"))
            if revision is None:
                return False, "缺少单调状态 revision"
            session_id = str(state.get("session_id") or "")
            if not session_id:
                return False, "缺少 Bridge session_id"
            last_version = _version(self.last_observation)
            if last_version is not None and session_id == last_version[0] and revision < last_version[1]:
                return False, "观察早于已使用的同会话 revision"
            death_revision = maybe_int(self.pending_respawn.get("revision"))
            if (state.get("session_id") == self.pending_respawn.get("session_id")
                    and death_revision is not None and revision <= death_revision):
                return False, "等待死亡事件后的存活观察"
            if after is not None:
                previous_session, previous_revision = after
                if previous_session == session_id and previous_revision is not None and revision <= previous_revision:
                    return False, "等待 revision 前进后的观察"
        if self.age_s is None or not math.isfinite(float(self.age_s)) or float(self.age_s) > 15.0:
            return False, "世界观察已过期"
        return True, "ready"

    def fresh_reconciliation_observation(
        self, pending: dict[str, Any], state: dict[str, Any],
    ) -> tuple[bool, str]:
        fresh, reason = self.observation_after_pending_action(pending, state)
        if not fresh:
            return False, reason
        return self.state_usable(state)

    def terminal_reconciliation_requires_fresh_observation(
        self,
        pending: dict[str, Any],
        state: dict[str, Any],
        result_data: dict[str, Any],
    ) -> bool:
        admission = result_data.get("admission") if isinstance(result_data, dict) else None
        if (
            isinstance(admission, dict)
            and admission.get("started") is False
            and admission.get("retryable") is True
            and admission.get("reason") in {"stale_observation", "safety_active", "mining_hostiles"}
        ):
            return False
        if self.require_protocol:
            return True
        # 保留非协议调用方的旧终态回执兼容路径；RunManager 始终启用协议校验。
        receipt_observation = result_data.get("observation") if isinstance(result_data, dict) else None
        sources = (pending, state, self.recovery, self.last_observation, receipt_observation)
        return any(
            isinstance(source, dict)
            and (
                bool(str(source.get("session_id") or ""))
                or source.get("revision") is not None
                or source.get("ready") is not None
            )
            for source in sources
        )

    def fresh_terminal_receipt_observation(
        self,
        pending: dict[str, Any],
        result_data: dict[str, Any],
        current: dict[str, Any],
        *,
        status: str,
    ) -> TerminalObservation:
        terminal = result_data.get("observation") if isinstance(result_data, dict) else None
        if not isinstance(terminal, dict):
            return self._fresh_terminal_receipt_without_observation(pending, current, status=status)
        fresh, reason = self.observation_after_pending_action(pending, terminal)
        if not fresh:
            return TerminalObservation(False, f"终态 observation 无效：{reason}")
        terminal_executor = terminal.get("executor")
        if not isinstance(terminal_executor, dict) or "active_action_id" not in terminal_executor:
            return TerminalObservation(False, "终态 observation 缺少 executor.active_action_id")
        terminal_session = str(terminal.get("session_id") or "")
        dispatch_baseline = self.dispatch_action_baseline(pending)
        if (dispatch_baseline is not None and terminal_session != dispatch_baseline[0]
                and status not in {"dead", "disconnected"}):
            if current.get("session_id") == dispatch_baseline[0]:
                return TerminalObservation(False, "当前 observation 仍是原动作 session；终态 receipt observation 属于其他 session")
            return TerminalObservation(False, "当前 session 与终态 receipt 不一致，且 receipt 不属于原动作 session")
        terminal_version = _version(terminal)
        if str(terminal_executor.get("active_action_id") or "") == str(pending.get("action_id") or ""):
            return self._fresh_terminal_receipt_without_observation(
                pending, current, status=status, receipt_session=terminal_session or None, baseline_update=terminal_version,
            )

        usable, reason = self.state_usable(current)
        if not usable:
            return TerminalObservation(False, reason, terminal_version)
        fresh, reason = self.observation_after_pending_action(pending, current)
        if not fresh:
            return TerminalObservation(False, f"当前 observation 无效：{reason}")
        current_version = _version(current)
        if terminal_version is None or current_version is None:
            return TerminalObservation(False, "当前或终态 observation 缺少 session_id/revision")
        _, terminal_revision = terminal_version
        current_session, current_revision = current_version
        if current_session == terminal_session and current_revision < terminal_revision:
            return TerminalObservation(False, "当前 observation 早于 Bridge terminal receipt 的终态 observation", terminal_version)
        if current_session != terminal_session:
            dispatch_baseline = self.dispatch_action_baseline(pending)
            dispatch_session = dispatch_baseline[0] if dispatch_baseline is not None else ""
            if terminal_session != dispatch_session:
                if current_session == dispatch_session:
                    return TerminalObservation(False, "当前 observation 仍是原动作 session；终态 receipt observation 属于其他 session")
                return TerminalObservation(False, "当前 session 与终态 receipt 不一致，且 receipt 不属于原动作 session")
        return TerminalObservation(True, "ready")

    def _fresh_terminal_receipt_without_observation(
        self,
        pending: dict[str, Any],
        current: dict[str, Any],
        *,
        status: str,
        receipt_session: str | None = None,
        baseline_update: ObservationVersion | None = None,
    ) -> TerminalObservation:
        fresh, reason = self.observation_after_pending_action(pending, current)
        if not fresh:
            return TerminalObservation(False, f"当前 observation 无效：{reason}", baseline_update)
        usable, reason = self.state_usable(current)
        if not usable:
            return TerminalObservation(False, reason, baseline_update)

        current_session = str(current.get("session_id") or "")
        dispatch_baseline = self.dispatch_action_baseline(pending)
        dispatch_session = dispatch_baseline[0] if dispatch_baseline is not None else ""
        if status in {"dead", "disconnected"} and current_session and current_session != dispatch_session:
            if receipt_session and receipt_session not in {dispatch_session, current_session}:
                return TerminalObservation(False, "dead/disconnected receipt 与当前 session 都不同于原动作 session", baseline_update)
            return TerminalObservation(True, "新 Bridge session 的 ready/alive/idle observation 已越过 dead/disconnected 回执", baseline_update)
        if baseline_update is not None:
            baseline_session, baseline_revision = baseline_update
        else:
            baseline = pending.get("terminal_receipt_baseline")
            if not isinstance(baseline, dict):
                return TerminalObservation(
                    False, "終态回执没有 observation；等待回执之后的新 revision 或新 session", _version(current),
                )
            baseline_session = str(baseline.get("session_id") or "")
            baseline_revision = maybe_int(baseline.get("revision"))

        current_revision = maybe_int(current.get("revision"))
        if not current_session or current_revision is None:
            return TerminalObservation(False, "当前 observation 缺少 session_id/revision", baseline_update)
        if current_session != baseline_session and baseline_session != dispatch_session:
            return TerminalObservation(False, "当前 session 与回执基线不一致，且回执 session 不属于原动作 session", baseline_update)
        if current_session == baseline_session and (baseline_revision is None or current_revision <= baseline_revision):
            return TerminalObservation(False, "等待 Bridge terminal receipt 之后的 revision 前进", baseline_update)
        return TerminalObservation(True, "ready", baseline_update)

    def pending_reconciliation_baseline(self, pending: dict[str, Any]) -> ObservationVersion | None:
        receipt_baseline = pending.get("terminal_receipt_baseline")
        if isinstance(receipt_baseline, dict):
            version = _version(receipt_baseline)
            if version is not None:
                return version
        return self.dispatch_action_baseline(pending)

    def dispatch_action_baseline(self, pending: dict[str, Any]) -> ObservationVersion | None:
        session_id = str(
            pending.get("session_id")
            or self.recovery.get("baseline_session_id")
            or self.last_observation.get("session_id")
            or ""
        )
        revision = maybe_int(pending.get("revision"))
        if revision is None:
            revision = maybe_int(self.recovery.get("baseline_revision"))
        if revision is None:
            revision = maybe_int(self.last_observation.get("revision"))
        if not session_id or revision is None:
            return None
        return session_id, revision

    def observation_after_pending_action(
        self, pending: dict[str, Any], state: dict[str, Any],
    ) -> tuple[bool, str]:
        baseline = self.dispatch_action_baseline(pending)
        if baseline is None:
            return False, "原动作缺少 session_id/revision 基线，无法证明当前观察新鲜"
        observed = _version(state)
        if observed is None:
            return False, "observation 缺少 session_id/revision，无法证明相对原动作的新鲜度"
        baseline_session, baseline_revision = baseline
        observed_session, observed_revision = observed
        if observed_session == baseline_session and observed_revision <= baseline_revision:
            return False, "等待原 session revision 前进后的观察"
        return True, "ready"
