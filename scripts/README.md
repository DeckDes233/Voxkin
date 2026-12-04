# 仓库脚本

从仓库根目录调用。首次安装见[入门指南](../docs/GETTING_STARTED_CN.md)，所有 Minecraft 实机入口先遵守 [AGENTS.md](../AGENTS.md) 的活动 marker 与环境恢复规则。

| 脚本 | 用途与边界 |
| --- | --- |
| `quickstart_player.py` | Windows 玩家互动启动器，启动/复用 Studio 与 Bridge；要求专用 Node 路径、现有服务器和合规的活动 marker |
| `bridge_watch.py` | 快捷启动器使用的 Bridge 监护与恢复辅助，不是通用服务管理器 |
| `eval_stack.ps1` | 独立模式评测进程组的 start/stop/status/restart；默认 Minecraft 25566、Core 8765；不会启动或创建 Minecraft 世界 |
| `run_stage.py` | 阶段评测、隔离复制和任务续跑；涉及服务器与世界操作，先读参数和评测计划 |
| `report_runtime_trials.py` | 只读汇总实机日志和同轮 SQLite 账本，输出阶段完成率、已确认动作、恢复与模型用量。[样本分组与复算命令](../docs/evidence/COGNITIVE_RUNTIME_TESTS.md#复算) |
| `mc_reset.ps1` | 从模板重置专用评测世界，会改动目标目录；不要对用户存档运行 |
| `setup_gpt_sovits.py` | 本地 GPT-SoVITS 准备工具，运行包与模型留在本地 |
| `build_voice_cache.py` | 构建本地预生成语音缓存，需要对应引擎 |
| `latency_scenarios.py` | 延迟场景评测，结果须注明真实/测试 LLM 和音频引擎 |
| `dump_manifest.js`、`dump_labels.js`、`merge_module_skills.js` | 技能清单与标签维护；先读[技能开发说明](../bridge/skills/README.md)，生成后核对 diff |

## 玩家互动快捷启动

此入口针对当前 Windows 工作区，固定使用 `work/runtimes/node-v22.23.4-win-x64/node.exe` 和 `http://127.0.0.1:8765`。新克隆没有该运行时，先按[手动接入流程](../docs/ENTER_MINECRAFT_CN.md)安装配置。

```powershell
.\.venv\Scripts\python.exe scripts\quickstart_player.py --help
```

满足运行前条件后，默认连接本机 `25565`；可通过 `--host`、`--port` 指定目标。`--resume-current` 只用于同一世界已有任务的恢复，不能用来绕过 blocked 或未完成清理。

在已连接真实 Bridge 的玩家模式 Studio 中点击「连续生存」。当前阶段实际验收后，Core 会自行启动下一阶段。自动化检查可向同一入口提交一次请求，端口换成正在使用的本机 Studio 地址。

```powershell
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8765/api/run/survival/start' -ContentType 'application/json' -Body '{}'
```

HTTP 202 表示开始请求已接收。后续在 Studio 或任务账本里查看阶段验收、新任务与动作回执。 [实机跨阶段凭据](../docs/evidence/HEADLESS_VALIDATION_20261203.md#713800d-的-studio-连续生存入口)

## 评测入口

```powershell
.\scripts\eval_stack.ps1 -Action status
.\.venv\Scripts\python.exe scripts\run_stage.py --help
```

`eval_stack.ps1` 依赖本机约定的 GPT-SoVITS 目录；缺少运行包时不会自动安装。其 `stop` 不停止 Paper。`run_stage.py` 的普通评测与隔离/续跑模式对世界和数据库的处理不同，不能把重置测试世界当作恢复旧任务。具体验收见[评测计划](../docs/plans/EVALUATION.md)，产物规范见 [runs](../runs/README.md)。

### 从空背包开始自然生存

标准入口支持从一份现有 Paper 安装生成全新隔离副本。先按 [AGENTS.md](../AGENTS.md) 检查 `work/refactor_validation_20261027/active_progress.json`。现有实机仍活动或 `cleanup_pending` 时，等它停止且确认清理完成。`runtime_blocked` 时保留现场，先根据新证据确认环境恢复，并更新 marker 后再做有界复测。

```powershell
.\.venv\Scripts\python.exe scripts\run_stage.py --natural-start --isolate-from work/mc/eval_server --isolate-target work/mc/natural_s0_s6 --chain-s0-s6
```

目标目录必须不存在。已有世界时，从源世界 `level.dat` 只读取得实际种子，这一步使用 Bridge 的 Node/npm 依赖。源仅有安装时，使用已配置的 `level-seed`。副本复制 Paper 启动所需文件，重新生成三个维度，玩家从空背包出生，Studio 使用新任务数据库和静音适配器。服务器绑定回环，按普通难度、生存模式启动，禁用命令方块。`--natural-start` 不兼容 `--continue-task`、强制三夜脚本或改难度的调用。自然模式不执行评测脚本的时间、天气或物品注入。

自然运行与玩家快捷启动共用 `work/quickstart_player/launch.lock`。运行器在启动前向活动标记加入独立的 `natural_stage_run`，记录所有者、目标目录和三个端口。它在确认自有 Paper、Bridge、Studio 都已退出且端口不再监听后才清除该项，其余活动、暂停和历史字段照常保留。进程异常消失或清理无法核实时，认领仍会阻止新的启动。先核对记录中的目标和端口以及相关后台进程，确认保存和清理完成后，只移除遗留的认领项。

省略 `--stage-timeout` 时，自然模式使用当前阶段的正式墙钟预算，或 `--budget-mode adaptive` 对应的自主硬上限，并留 30 秒读取最终回执。该宽限只用于等回执。需要有界诊断时可显式传 `--stage-timeout 120`，实际外层时限会写入各阶段汇总。

如需启用已配置的 API，可在上一条命令追加 `--brain-config $privateYaml`。该文件由隔离 Studio 子进程读取。只采用 `llm` 和可选的 `brain` 段，凭据不写入副本配置、进程命令行或运行日志。省略参数时，隔离 Studio 不使用上游模型凭据。

原始任务账本在副本的 `.voxkin-studio/data/tasks.db`。Paper 控制台在 `logs/run_stage_console.log`，Bridge 和 Studio 日志在 `.voxkin-studio/logs/`，汇总默认在 `.voxkin-studio/runs/registry/`，也可通过 `--output` 指定路径。

### 复核一轮自然运行

在独立 Git 工作区可用已安装依赖的同一 Python 启动评测。隔离 Studio 使用这次运行的解释器和本工作区的代码。没有本地配置时，自然运行读取仓库的示例配置。Bridge 仍需要本区可解析的 npm 依赖。跨工作区启动前同时核对主项目的活动标记、本次工作区的活动标记和测试端口。

关服后从结果文件复算本轮账本。归档时连同 SQLite 文件、Paper 控制台和回执日志保存，勿修改原件。

```powershell
.\.venv\Scripts\python.exe scripts\report_runtime_trials.py --run paper_headless=work/acceptance/TRIAL_ID/stage_summary.json
```

新汇总保留试验编号、实际 Paper 和 Minecraft 版本、运行前后 commit 与工作区状态、开局观察、逐关正式验收与背包、未启动阶段和结束保存结果。收集统计按有验收回执的动作汇总其已记录的采集进度，完整的物品持有以每关世界观察和阶段验收快照为准。动作次数按账本中的派发 ID 去重。

认知调用行按同轮任务时间窗口读取。可用的请求标识、模型、HTTP 状态、时长及 token 原样保留。历史账本没有的字段保持为空。认知决策是否变成有效的游戏行动，需继续核对动作回执和原目标的恢复记录。

`natural_chain_evidence.complete_evidence` 只核对一轮 S0–S6 的证据是否齐备。它需要同一个自然新世界、空背包开局、七个顺序阶段的验收和持久化证据、受检工作区身份及正常存档。该字段供 Agent 3 独立复核。模拟和离线回放的结果应独立出具。

### 在存档地形上复现单阶段故障

对仍有可用预算的原任务，使用下面的自然续跑入口。需要在同一地形上创建新故障对照时，从已正常保存并关闭的世界复制三界和玩家数据，在副本上建立新任务和 SQLite 账本。例如用过去停在要塞里的存档复现 S5 的选路。

```powershell
.\.venv\Scripts\python.exe scripts\run_stage.py --saved-world-fixture --stage S5 --budget-mode adaptive --isolate-from work/mc/closed_fortress --isolate-target work/mc/fortress_repro --output work/acceptance/fortress_repro/stage_summary.json
```

来源端口必须已释放，Paper 日志必须记录正常停服和三界保存。复现只跑一个阶段，汇总以 `world_start: saved_world_fixture` 区分复制地形的试验。原存档及原任务账本留在原处。需要验证真实 DeepSeek 时，再明确指定准备好的私有 `--brain-config`。受控布景可以重复传 `--fixture-command`。只有本次运行拥有的隔离副本接收命令，每条命令在启动阶段前执行一次。Paper 的原始回执和时间保存在 `fixture_setup` 中。这些试验仍归类为存档故障复现。自然通关入口拒绝此参数。

### 从正常关服的自然世界续跑到 S6

下面以源世界最后一个任务为 4 举例。等 Paper 正常存盘退出、Studio 停止并完成数据库检查点后，再使用同一个启动锁和活动标记启动新副本。

```powershell
.\.venv\Scripts\python.exe scripts\run_stage.py --natural-resume 4 --isolate-from work/mc/natural_s0_s6 --isolate-target work/mc/natural_s0_s6_resume --output work/natural_s0_s6_resume/stage_summary.json
```

来源必须有三界、玩家存档、Paper 正常停止和存盘记录，以及同目录的 `.voxkin-studio/data/tasks.db`。任务 ID 必须对应该世界最后一个可恢复的阶段任务。仍有绝对时间和动作额度的挂起任务可重新核验现场。调度器异常退出前已经保存可重规划动作时，也可继续对账。已完成、硬限用完和账本外置的来源保留作原始证据。旧 `--continue-task` 限 S3 到 S4。

运行器复制保存的世界和账本，沿用原任务的进度、待确认动作和剩余预算。已暂停任务仍按 Studio 原来的规则计算暂停时间。当前阶段完成后，才开始下一阶段，直到 S6。每阶段汇总保留实际任务 ID、起止时间、外层时限和结果，`continuation` 记录来源、副本及复制前的存档指纹与任务状态。可加 `--stage-timeout 120` 缩短诊断等待，或加 `--brain-config $privateYaml` 使用原本的私有模型配置。副本使用上段相同的账本和日志路径。
