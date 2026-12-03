# 2026-12-03 并行工作接口

共同基线为 GitHub `develop` 的 `40b0a695b582948f765ce33987e10fa3d4f2cc66`。四个分支从该提交开始。实机数据沿用 Bridge → Core → Studio，正式验收沿用阶段合同和 SQLite。

## 状态、动作和阶段

| 数据 | 生产方 | Studio 与验收接入 |
| --- | --- | --- |
| 连接、位置、维度、生命、饥饿、背包、装备 | Bridge 的世界观察 | `GET /api/bridge/state` 返回 `connected`、`ready`、`age_s` 与 `state`。`/ws` 的 `bridge_state` 用于更新实时显示。 |
| 当前运行、阶段、目标、动作与恢复 | `RunManager`、`GoalSupervisor` 和动作账本 | 保留 `GET /api/run/status` 及现有 `view=studio`。`view=dashboard` 提供 Studio 所需的只读视图。 |
| 执行进度和结果 | Bridge 回执、Core 对账及持久化 | `/ws` 的 `action_progress` 按 `action_id` 关联。用 `session_id`、`state_revision`、`executor_epoch` 区分新旧回执。最终任务和运行状态来自 Core。 |
| 语音、玩家交互与 VKIL | Core 的事件总线和现有 Registry | 复用 `/ws` 的事件类型和行为 ID。动作与接管仍走现有入口。 |

阶段定义和验收规则来自 `src/voxkin/agent/goals.py`。Dashboard 可以并列显示各阶段最近记录。一次连续通关以同一试验、同一世界中的 S0–S6 顺序、阶段真实验收和持久化结果为准。

WebSocket 重连后重新拉取当前快照。时序按 Bridge 会话内 `revision` 或动作回执的关联字段处理。连接断开或维度变化时，清除旧路径和会话内的位置样本。有限窗口内显示日志和轨迹。

## 导航观察

Bridge 通过既有 `/ws/bridge` 发送独立的 `{type: "navigation", session_id, dimension, data}` 帧。Core 在 `/ws` 上发布 `bridge_navigation`。状态查询仅把同一 Bridge 会话及维度、仍有效的导航样本投影到 `GET /api/bridge/state` 的 `state.navigation`。导航帧不推进世界观察的 `revision`，也不刷新世界观察的时效。老 Bridge 可以省略导航帧。该投影用于展示和验收统计。

| 字段 | 语义 |
| --- | --- |
| `sampled_at_ms`, `position` | 实际采样时间（Unix 毫秒）与世界坐标 `{x,y,z}` |
| `yaw_rad`, `pitch_rad`, `travel_yaw_rad` | 视线角度与最近实际水平位移的方向，单位为弧度 |
| `mode`, `target`, `path`, `recent_positions` | 当前运动来源、已知目标、有界的寻路节点、近期实际位置。规划节点与实际轨迹分别显示。 |
| `path_status`, `path_reset_reason` | Pathfinder 实际记录的状态与重置原因 |
| `replans`, `failures`, `revisits`, `distance_walked`, `distance_to_target`, `livelock` | 由 Bridge 的寻路事件和实际移动计算的计数、格数、活锁观察 |

未知值用 `null` 或缺席字段表示，0 仅表示确实测到零。取角度差时使用环绕后的最短角差。诊断验收使用同场景的动作事件和实际轨迹。阶段完成仍由 Core 验收。

## 认知介入与调用账本

Core 按既有预算和中断机制处理故障。沿用 SQLite 任务事件和 `cognitive_calls`，既有 Studio 状态可继续显示 `autonomy`；Dashboard 从只读投影读取最新任务、调用与执行依据。

| 事件 | 关联证据 |
| --- | --- |
| `cognitive_call_skipped` | `layer`、`reason`、`fault`、`event_key`、`interrupt`，以及已经取得的 `request_id`、`session_id`、`revision`、`action_id` |
| `cognitive_diagnosis_selected` | `event_key`、`fault`、`source`、`candidate`、`candidates`、`reason`，以及诊断所用的请求和世界观察标识 |
| `cognitive_recovery_selected`、`cognitive_resume_original` | 保留既有字段，通过 `event_key` 与可用的 `request_id` 续接策略、动作和原目标。恢复结果对应 Core 复核的世界回执。 |

调用账本的原有计数、结果、token 和费用继续有效。新增可选的请求模型、实际模型、提供商、HTTP 状态、首 token 和总耗时以及候选 ID。提供商未报告或传输层未测得的指标留空，历史账本不回填推断值。发出请求、收到选择、通过动作校验、取得实际回执和恢复原目标是分别可查的记录。认证头和密钥留在运行配置内。

## Agent 3 的验收记录

每项记录关联试验编号、受检提交、世界种子和版本、开始与结束时间及证据路径，区分模拟、离线回放、真实 Paper 和真实模型调用。PR 可以先开为草稿，Agent 3 独立为相关版本给出结论。否决记录写出失败条款、可复现步骤和解除条件。最终程序集成后由 Agent 3 再验收。
