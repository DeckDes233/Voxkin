# 目标调度、工作站与 S4 落地恢复

2026-12-12，Asia/Shanghai。代码对照基线为 `5d5fc90`。本次 Bridge 提交为 `c9e44a5`，Core 提交为 `496dd0a`，在同一开发工作树接续[原有改造](RUNTIME_REFACTOR_DELIVERY_20261207.md)。测试用的源码副本来自基线的 Git 归档，交付前逐文件核对差异和散列。

## 生产路径

- 通关和玩家定向探索都由 `RunManager._launch_goal` 进入 `GoalRuntime.run`。通关进入 `_plan_stage_action`，定向探索用 `ExplorePolicy`。两条路径经 `_resolve_decision` 处理等待、刷新和动作计划，沿用同一个派发队列。旧线性评测保留原入口。
- 运行器提供观察时长、任务时间和动作 ID。`GoalObservation` 校验世界与观察基线，`ActionPlan` 对照现场重新检查计划，`prepare_action` 生成在途记录与事件。`ProgressTracker` 和运行器共同维护原预算。写入失败或已保存暂停时丢弃未提交的预约，游戏收到的动作数为零。
- `OutcomeReconciler` 区分正式回执、结构化异常和旧派发返回值。`MethodVerifier` 核对阶段步骤的实际效果。`goals.py` 继续定义各阶段通过条件。确认某次移动发生、确认可重新规划和确认步骤成功分别记账。
- S5 黑曜石和要塞路线分别在 `s5_obsidian_policy.py` 和 `s5_fortress_policy.py` 计算。`StageGoalPolicy` 读取证据并更新原路线字段。`terrain_policy.py` 复用地形判定。`runner.StepSpec` 重新导出 `step_spec.StepSpec`。
- `minecraft_bridge.js` 创建工作站服务。采集、合成和熔炼在原执行令牌下使用 `workstations.js`。取消、换角色或会话变化时原操作失效。回收只处理可确认由当前角色放置的设施。

运行器仍负责阶段恢复、异步等待和持久化。此次没有修改 SQLite 版本、HTTP 或 WebSocket 协议、依赖锁和用户配置。旧检查点没有落地证据时可以继续读取。只有满足身份、回执和新观察约束的记录才会写入可选字段 `s4_last_resolved_footing`。

| 同一统计方法 | 基线行数 | 交付行数 |
| --- | ---: | ---: |
| GoalRuntime.run | 455 | 312 |
| GoalRuntime._execute_step | 505 | 48 |
| goal_runtime.py | 5742 | 5151 |
| goal_policy.py | 2040 | 1497 |
| minecraft_bridge.js | 4890 | 4552 |

方法行数按 Python AST 首尾行统计，文件行数按换行统计。新增模块和测试另计。这些数字只反映职责转移，未测得运行速度或通关率变化。

## 真实游戏与副本回放

本机新自然局使用 Paper 1.21.1-133。第一次续跑加载 `5d5fc90`，接续同一角色和任务，保留累计失败与预算。S1 的 `station_reposition` 有成功回执，S2 和 S3 也已通过。SQLite 的 `cognitive_calls` 分别在任务 2 和 3 记录 1 次 `deepseek-v4.1-flash` 的 HTTP 200 完成记录。旧两局的 37 次和 7 次续跑单独计数。

| 任务 | 实机状态 | 计入动作 | 派发次数 |
| --- | --- | ---: | ---: |
| 1 · S0 | 通过 | 8 | 13 |
| 2 · S1 | 通过 | 16 | 23 |
| 3 · S2 | 通过 | 13 | 13 |
| 4 · S3 | 通过 | 29 | 33 |
| 5 · S4 | 未确认落脚，保留原动作 | 12 | 13 |

查阅 [Minecraft Wiki 的阶梯采矿](https://minecraft.wiki/w/Tutorials/Mining) 和[碰撞机制](https://minecraft.wiki/w/Collision) 后，对照 Java 1.21.1 的实测位置、Bridge 回执和执行器状态。以下版本号与等待上限是 Voxkin 的观察与恢复规则。

任务 5 的动作 `9238bf174a02` 从 Y=11 开始。派发时版本 709，版本 721 的部分回执记录 Y=0，原因是 `stair_landing_unconfirmed`。独立现场观察 1311 在同一列确认角色站稳于 (71, -1, 18)。原运行器把这张回执留作未决。当前代码等待新观察最多 5 秒，同时受任务期限和玩家取消约束。进水、身份矛盾或还在等待落地时不签收目标深度。

只读打开原数据库，使用 SQLite backup 在临时目录复制，再让正式 `RunManager.resume(5)` 读取该副本和现场观察。原动作只登记了一次 `goal_action_recovered`，保持 `partial`、`verified=false`，已达深度段仍为 5。新计划为制作一把石镐。测试派发器在收到该动作后返回 `unknown`，因此仅副本的动作及派发计数变为 13 和 14，硬截止未变。没有向游戏发送新指令。本版还没有 S4 通过或连续 S0–S6 的实机证据。

## 复核

本地证据目录为 D 盘项目下的 `work/runs/architecture-20261212/`。临时数据库、完整观察和日志不入库。

| 检查 | 结果 | 本地证据 |
| --- | --- | --- |
| Python 3.10，含 Studio 浏览器 | Chromium 全套 1741 项通过，零跳过。测试用本地 LLM 服务产生 72 条 aiohttp AppKey 警告。最初 Edge 在打开页面前退出，另 1740 项通过。 | `arch-full-chromium.log`、`arch-full-final.log`、`arch-chromium.log` |
| Node 22.23.4，测试文件按进程隔离 | 835 项通过，入口加载 49 项动态技能，重新生成 70 项技能清单散列不变 | `bridge-full.log` |
| S4 落地与派发 | 78 项通过，覆盖部分、失败和阻塞回执，暂停、取消、切换会话、等待超时、进水及重复投递 | `arch-legacy-2.log` |
| 独立验收 | 原有 133 项与新增专项 88 项通过，实时复演 3 项，重启复演 6 项 | `independent-final/review.md` |
| 实测数据回放 | 原动作没有重发，只产生一次新计划 | `s4-resume-check.json` |

Agent 3 初审否决了在目标高度进水仍可能给失败回执增加进度的实现。主控也复现了失败。修复后，三种未确认落脚回执均不能作为下探完成证据。Agent 3 重跑实时与重启复演后解除否决。入口测试使用隔离的世界观察、回执或网络替身。浏览器测试使用本地 HTTP 和 WebSocket 测试服务。

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
$env:VOXKIN_STUDIO_BROWSER_CHANNEL = 'chromium'
.\.venv\Scripts\python.exe -B -m pytest tests -p no:cacheprovider -q
node scripts/dump_manifest.js
git diff --exit-code -- bridge/skills/manifest.json
node bridge/minecraft_bridge.js --check-modules
Push-Location bridge
node --test --test-concurrency=3
Pop-Location
```
