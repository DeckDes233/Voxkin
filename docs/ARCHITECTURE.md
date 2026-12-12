# Voxkin 架构：当前实现

> 本文描述仓库代码当前实际运行的结构，不把路线图或设计稿画成现状。`已实现` 表示当前代码有对应路径；`部分` 表示只有有限场景或单侧机制；`计划` 表示文档目标，不能据此推断运行时已支持。

## 导航

- [本次生产接线、回执与版本迁移](GOAL_EXECUTION.md)
- [定向探索 HTTP 与游戏指令](EXPLORE_API.md)
- [系统边界、所有权与状态矩阵](MODULE_BOUNDARIES.md)
- [当前运行拓扑](#当前运行拓扑)
- [一次指令的实际链路](#一次指令的实际链路)
- [任务、语音与动作控制](#任务语音与动作控制)
- [协议与进程边界](#协议与进程边界)
- [故障与未确认项](#故障与未确认项)
- [相关文档](#相关文档)

## 当前运行拓扑

下图只画已在代码中找到的调用与连接。方框中的 Python package、JS 技能文件和浏览器脚本不是独立操作系统进程；实线上的 HTTP、WebSocket 与 Minecraft 协议才跨越运行边界。

```mermaid
flowchart LR
    subgraph Client[玩家设备]
        MIC[麦克风/音频设备]
        BROWSER[浏览器 Studio]
        MCClient[Minecraft Java 客户端 JVM]
        MOD[Fabric 音频 Mod<br/>运行在客户端 JVM 内]
        MCClient --- MOD
    end

    subgraph CoreProcess[Voxkin Python Core 进程]
        HTTP[aiohttp StudioServer<br/>HTTP + WebSocket]
        PIPE[ConversationPipeline]
        VOICE[VoiceLoop / VAD / WhisperSTT]
        LLMAD[LLM adapter]
        TTSAD[TTS adapter]
        AUDIO[AudioSink]
        ARB[ActionArbiter]
        DISP[ActionDispatcher]
        RUN[RunManager + GoalRuntime<br/>TaskRunner 用于旧式评测任务]
        BRAIN[DecisionBrain<br/>可选的重大策略选择]
        DB[(TaskStore SQLite<br/>tasks / checkpoints / goal_states)]
        HUB[EventHub / MetricsStore]
        SUP[ServiceSupervisor]
    end

    subgraph BridgeProcess[独立 Node.js bridge 进程]
        MF[mineflayer bot]
        QUEUE[ExecutionController<br/>动作账本 / 队列 / 生命周期]
        SK[技能 registry 与 JS skills]
        OBS[游戏状态快照]
        MF --> QUEUE
        QUEUE --> SK
        MF --> OBS
    end

    MCS[Minecraft Java 服务端]
    LLMService[OpenAI-compatible LLM HTTP 服务]
    TTSService[GPT-SoVITS HTTP 服务<br/>仅选择该引擎时]
    Genie[Genie TTS 库<br/>仅选择该引擎时，在 Core 进程内]

    MIC --> VOICE --> PIPE
    BROWSER <-->|HTTP /api/*、WebSocket /ws| HTTP
    HTTP --> PIPE
    PIPE --> LLMAD -->|HTTP SSE| LLMService
    PIPE --> TTSAD
    TTSAD -->|HTTP 分块音频| TTSService
    TTSAD --> Genie
    PIPE --> AUDIO
    AUDIO -->|WebSocket /ws/audio<br/>JSON 控制帧 + PCM 二进制帧| MOD
    MOD -->|Minecraft 客户端音频 API| MCClient

    MCClient <-->|Minecraft 客户端/服务端协议| MCS
    MF <-->|Minecraft 客户端/服务端协议| MCS
    MF -->|WebSocket /ws/bridge| DISP
    PIPE --> ARB
    RUN --> ARB
    RUN --> BRAIN --> LLMAD
    ARB --> DISP
    HTTP --> DISP
    RUN --> DB
    PIPE --> HUB
    HTTP --> HUB
    SUP -.可选启停配置的外部服务.-> TTSService
```

图中外部 Minecraft 服务端与运行 Voxkin Mod 的客户端是两个不同角色。Bridge 是 mineflayer 登录服务器的客户端，不是服务器端插件；Fabric Mod 加载在 Minecraft 客户端 JVM 中，不是独立的 Voxkin 服务进程。

### 自主生存的策略选择与身体反射

遇到白天安全地表的采木受阻、转移矿区或重生补给，Core 会根据实际库存、已经确认的回执和可以通行的地面生成候选。有至少两条可行路线并且已配置 LLM 时，`DecisionBrain` 才向模型询问策略。模型返回本次请求的 `decision_id` 和一个 `candidate_id`。坐标、技能参数和验收条件都由本地策略生成。提交动作前，`GoalRuntime` 再核对会话、饥饿值、生命、库存和地形。超时或无效回复走本地策略，SQLite 事件 `goal_strategy_selected` 记录决策来源。

Bridge 持续处理游戏事件，查询背包可以与身体动作并行。窄范围采木连续两棵树不可达时，Core 可以提前请求下一次策略，角色同时尝试第三棵。正式分叉只消费与该搜索回执匹配的选择，预取尚未完成时直接执行本地方案。移动、挖掘与避险共享一个角色的控制权，安全反射能抢占正在执行的动作。Core 收到危险通知时会作废当前选择，等更新的世界快照再规划。每个技能的进展由库存、位移或游戏事件确认。

正式验收保留确定的动作与时长预算。Studio 的自主模式使用可续期的无进展窗口，两种模式都保留累计动作数、在途动作对账和单方法失败上限。[实机验证与延迟测量](BENCHMARK_RESULTS.md)

## 一次指令的实际链路

### 输入与语音回合

玩家指令有三条已实现入口：

1. **游戏聊天**：Minecraft 服务端把聊天事件发给 mineflayer；`bridge/minecraft_bridge.js` 的 `bot.on('chat')` 发送 `{type:"chat", player, text}` 到 Core 的 `/ws/bridge`。`StudioServer.bridge_socket()` 收到后创建后台 `ConversationPipeline.respond()` 任务。
2. **麦克风**：Core 进程内的 `VoiceLoop` 从 `Microphone` 取音频，`VadSegmenter` 判定语段，`WhisperSTT.transcribe()` 在工作线程识别，随后调用同一个 `ConversationPipeline.respond()`。
3. **Studio**：浏览器可通过 HTTP `/api/say` 或 `/ws` 的 `say` 消息提交文本。`/ws` 也接收 `interrupt` 命令。

`ConversationPipeline.respond()` 拥有语音回合：构建上下文、启动 OpenAI-compatible 流、增量分句、经 TTS 与所选 `AudioSink` 播放，并将时间线/事件/记忆交给对应组件。响应中的 LLM `tool_call` 会另起后台动作任务，因此语音和 Minecraft 动作并非一个同步函数链。

### 动作与任务

```mermaid
sequenceDiagram
    participant Player as 玩家 / LLM
    participant Pipe as ConversationPipeline
    participant Arb as ActionArbiter
    participant Disp as ActionDispatcher
    participant Bridge as Node bridge
    participant MC as Minecraft 服务端
    Player->>Pipe: 指令 / tool_call
    Pipe->>Arb: ActionTicket(tool, arguments, origin)
    Arb->>Disp: 序列化会改世界的动作
    Disp->>Bridge: WS action(action_id, tool, arguments, timeout_s, priority)
    Bridge->>Bridge: 排队并运行内建动作或注册技能 handler
    Bridge->>MC: mineflayer 游戏操作
    MC-->>Bridge: 游戏协议响应 / 更新
    Bridge->>Disp: WS state（动作后快照）
    Bridge->>Disp: WS action_result(action_id, status, detail, data)
    Disp-->>Arb: 解析并完成等待中的 Future
    Arb-->>Pipe: ActionResult
```

### 目标执行与恢复

```mermaid
flowchart LR
    M[RunManager] --> R[GoalRuntime]
    R --> O[GoalObservation]
    O --> G1[StageGoalPolicy]
    O --> G2[ExplorePolicy]
    G1 --> P[ActionPlan]
    G2 --> P
    P --> A[重新核对现场并准备动作]
    A --> T[TaskStore 同事务保存动作和开始事件]
    T -->|提交成功| B[Arbiter 与 Dispatcher]
    B --> E[Bridge 执行器]
    E --> C[OutcomeReconciler 核对回执]
    C --> V[按目标验收并记录进展]
    V --> R
```

`GoalRuntime` 调用图中的判定模块，统一负责等待、取消、预算和写入。阶段策略可以更新路线账本。世界观察、动作准备和验收使用传入的快照，各自有独立测试。具体接口、旧检查点恢复流程和故障示例见[目标执行](GOAL_EXECUTION.md)和[架构验收记录](evidence/RUNTIME_ARCHITECTURE_20261212.md)。

标准 S0–S6 与玩家定向探索共用 `RunManager → GoalRuntime → ActionArbiter → ActionDispatcher`。阶段验收由 `goals.py::GOALS` 声明。`StageGoalPolicy` 结合世界与检查点选择下一步，探索目标使用 `ExplorePolicy`。`OutcomeReconciler` 关联 action ID、会话和派发修订，`ProgressTracker` 记录净进展与预算。`GoalRuntime` 串行派发并通过 `TaskStore` 持久化。旧导入名 `GoalSupervisor` 指向同一个运行器。S2、S3、S4 使用有限的观察驱动策略；Core 的部分 S6 方法可根据末影之眼 overhead 证据选择有界下探与框架扫描，Bridge `end.js` 提供相应执行路径。Combat 采用有界搜索并检查血量/取消；Nether 已有 portal 进入、到达坐标记录与有界巡逻策略。上述方法已进入生产代码和自动化回归。S4 已从自然存档续跑取得钻石镐，S5–S6 的连续自然通关仍待验证；S6 最终仍须满足末影龙击杀事件与返回主世界的验收条件。S5 已确认过门回执中的 source portal 与 arrival checkpoint 进入 SQLite goal state；换 Bridge session 后恢复为寻路线索，并在穿门前重新读取实际 portal block。刚到达且地形未 ready 时也可保存已确认坐标，但动作准入仍需 ready。普通维度 respawn 包保留 session/revision，死亡和断线才轮换生命周期；此链路已过自动化回归，尚未实机验收。动作描述、函数无异常或进度游标都不能替代目标验收。

`TaskStore` 在 `data/tasks.db` 保存任务、旧式 steps/checkpoints、事件和版本为 3 的 `goal_states` 快照。`goal_states` 保存当前目标状态、方法位置、最后观察、动作预算/计数、恢复原因以及 `pending_action`（含 action ID、会话/观察版本、参数和预期条件）。标准 S0–S6 的恢复以该快照为准；旧 `TaskRunner` checkpoint 仍用于兼容的线性评测任务，不是 GoalSupervisor 的恢复权威。

S2 依据新鲜观察选择下一项准备动作：检查食物/饥饿、材料、床、封闭庇护所、是否白天和附近危险。白天可先准备材料，夜间或危险时先建立安全点；进入夜晚后可在室内睡到天亮，或在无床时安全守夜。最终验收要求主世界、存活、正血量、食物阈值、逐格确认的封闭庇护所、人在庇护所内且可见床位在其内部；一旦观察到夜晚，还需睡眠或守夜完成证据和天亮观察。S2 是基于观察重选动作的有限控制逻辑，不是任意目标的通用规划器。

动作等待超时、断桥、死亡、抢占或未知结果时，Supervisor 保留 action ID 并先对账。Core 只有在最新 Bridge 状态 ready、存活、空闲且会话/观察版本可用时才恢复；Bridge 账本仍显示排队/运行中的旧动作时继续等待。可按新背包/世界观察安全重选的方法会核对当前净缺口；无可观察后置证据的不可重放动作转为持久 blocked。动作预算耗尽也会 blocked。`done` 与用户显式停止是持久状态：完成状态不可被断桥/死亡改写；`paused_by_user` 只能通过明确续跑入口离开。

死亡时，任务总表和目标检查点在同一事务中记为 `dead`。重生后，Core 等待死亡之后的存活观察，再把原目标的首个新动作和 `tasks.status=active` 一起提交。旧存档若仍显示 `dead`，恢复原任务时会从该任务的死亡事件重建观察基线。重复到达的同一次死亡或重生通知仍会得到 ACK。

近身避险动作结束后，Bridge 在下一次物理观察中重新检查触发它的可见威胁。检查期间及威胁持续时，`executor.safety_handoff_pending` 为真，普通动作保持关闭。明确未启动的安全让行仍计入准入尝试总数，实际动作数和方法失败次数保持原值。只有同会话新鲜观察确认可以交接，Core 才继续选下一步。正常的过期版本拒绝仍受连续重试上限约束。

2026-12-03 的 S5 实机记录中，苦力怕打断地下回程。三次新指令分别基于版本 591、595、600，返回的版本 594、598、603 都显示安全反射正在运行。用原 SQLite 的只读副本回放，修正后三次让行均未耗用连续重试次数。额外模拟了“安全动作结束、危险仍在”和“已经确认安全”两帧，前者保持等待，后者只产生一次 `strip_mine(rise=6)`。这两帧的动作由离线测试接收。回归覆盖在 `tests/test_goal_supervisor.py` 和 `bridge/tests/local_reflex.test.js`。

Java 版苦力怕接近玩家三格时会开始蓄爆。Bridge 现有的七格可见威胁检测用于预警，本次修复沿用这一范围。[Minecraft Wiki 的苦力怕行为说明](https://minecraft.wiki/w/Creeper#Behavior)

主世界开矿道和挖上行台阶（`strip_mine`）使用单独的八格警戒区。Bridge 在开工前和采矿途中按同一套实体、掩体和距离条件核对。Core 发现警戒区内有敌怪时，健康角色可以沿有支撑的干地尝试一次八格步行撤离。缺少安全退路时，Core 保留原目标，等待较新观察明确警戒区已清空。换开矿方向或收到相同敌情的心跳都不会重置这次撤离尝试。

S5 续档 `_25` 在 Y=-22 处记录了六次相邻的敌怪停车。用原始六帧回放，苦力怕在 7.017–7.097 格范围期间，首个停车之后只请求了一次步行撤离。在模拟没有干退路的情况下，随后五帧都没有新的动作。另加一帧模拟敌怪离开后，调度器重新请求上行六格。回放在本地拦截了动作。

`TaskRunner` 仍保留给旧式线性步骤任务；它使用 SQLite 检查点，不支持任意工作流图、并行分支、版本快照或持久化协程。

Bridge 通过 `bridge/skills/registry.js` 在进程启动时扫描 JS 模块并合并其 `skills` 导出。`minecraft_bridge.js` 将 Core 动作、跟随/闲逛、护甲维护和本地安全反射交给 `ExecutionController` 管理实际队列、交接与动作账本；安全动作有本地优先级，可抢占普通动作。普通动作的 `ready` 门控还要求 bot 所在位置的区块已就绪，脚下、脚部和头部方块可读，并且没有待处理的生命周期事件或安全动作；spawn/reconnect 等待区块加载后会重新检查位置再放行。Bridge 按 `action_id` 返回进度/结果，并可查询近期动作状态。该账本位于 Bridge 进程内且有界，Bridge 重启后不能当成持久执行历史。模块技能可通过受限的 `ctx.runSkill(skillId, args)` 调用同一注册表中的另一个技能；嵌套调用沿用当前动作上下文，并检查循环、最大深度与当前打断标志，不会变成独立动作或并行任务。Python 的 LLM 工具 schema 则从 `bridge/skills/manifest.json` 生成。技能代码注册与机器可读清单共同构成现有接口，但不是运行中热插拔；修改模块通常需重新加载/重启 Bridge 才会被扫描。

## 任务、语音与动作控制

玩家在采矿时查背包、观察周围或定位实体和方块，Bridge 会在当前已就绪的世界里直接读取，并把结果记入同一本动作账本。只读查询可以读取同一 session 中更新的 revision。携带庇护所坐标的 `observe` 会更新 Bridge 记忆，因此仍经独占队列执行。资源探索和熔炉轮询收到抢占信号后会结束等待，旧动作释放控制权后执行器才启动下一个写入动作。

麦克风在后台回复期间持续读取音频帧。每个麦克风循环最多保有一个回复任务，玩家插话后，下一帧继续进入同一段语音检测。Studio、麦克风和游戏聊天共用语音回合的交接锁，确认语及句子播放由相应回合管理。

标准目标等待条件变化时由 Bridge 的世界观察唤醒。多条通知可以合并为一次重读，调度器检查最新的 session、revision、危险状态和剩余预算。短时间内重复发送状态时，Bridge 复用村庄方块的候选坐标，每次重新读取方块、床位占用和实体。执行补给技能时重新搜索现场。

| 控制对象 | 当前所有者 | 当前语义 | 状态 |
| --- | --- | --- | --- |
| 一轮语音响应、TTS 分句与打断 | Python `ConversationPipeline` | 新回合使旧回合语音失效、取消回合任务、停止 TTS 并 flush 音频 Sink；语音打断本身不等于取消已提交动作 | 已实现 |
| Core 动作准入、请求关联与取消请求 | Python `ActionArbiter` + `ActionDispatcher` | 正式 Runtime 要求有新鲜 ready 状态、Bridge session 与 revision 才发送；按 `action_id` 配对结果/状态回查，拒绝旧 session/revision 覆盖当前观察 | 已实现；Core 保存请求侧状态，不拥有实际游戏执行权 |
| 实际游戏操作、队列、交接与安全抢占 | Node `ExecutionController` | 管理 Core 请求、跟随/闲逛、护甲维护和本地安全动作；维护有界 action ledger；安全动作可优先接管 | 已实现；Bridge 账本不是持久数据库，游戏世界状态仍由服务端拥有 |
| 世界真实状态 | Minecraft 服务端 | 服务端是游戏状态权威；mineflayer 的 bot 状态与 Core 的快照是观察/缓存，不是权威数据库 | 外部权威 |
| 标准 S0–S6 目标/方法/在途动作/预算/恢复 | Core `RunManager` + `GoalRuntime` + SQLite `goal_states` | `goals.py` 单一声明验收；`goal_methods.py` 提供阶段策略、资源选择与验收辅助（无外部 I/O；部分 helper 更新入参 `goal_state` 内存字典）；GoalRuntime 串行调用并持久化，OutcomeReconciler 和 ProgressTracker 提供对账与预算计算。S2/S3/S4 与部分 S6 使用有界观察驱动策略；Combat 与 Nether 路径也有受限方法 | 生产代码与自动化回归已覆盖新增路径；S4 已从自然存档续跑完成，S5–S6 的连续自然通关仍待验证，S6 仍需 `ender_dragon_killed` 事件与主世界返回验收，S5 portal hint 的持久化与跨 session 消费已有自动化覆盖，穿门仍需 fresh blockAt 验证，尚未实机验收 |
| 旧式线性任务步骤/游标/检查点 | Core `TaskRunner` + SQLite `checkpoints` | 兼容评测任务按预定义顺序推进并保存旧式检查点 | 保留；不是标准 S0–S6 的状态权威 |
| 对话原文与摘要 | Core `MemoryStore`（可配置 SQLite） | 持久化对话上下文，不是任务检查点，也不等于技能经验库 | 已实现 |
| 临时事件与指标 | Core `EventHub` / `MetricsStore` | EventHub 为内存异步队列订阅者广播；MetricsStore 聚合有限数量的回合数据 | 已实现，非持久事件总线 |

语音回合 `ConversationPipeline.interrupt()` 只停止当前语音输出，不等同于停止游戏目标。显式 stop（Studio `/api/run/stop`、游戏聊天或语音停止意图）调用 `RunManager.request_stop()`，先将目标持久化为 `paused_by_user` 并镜像任务为 `cancelled`，再请求取消在途动作。是否已停止某个游戏动作，仍需 Bridge 的终态回执；取消/抢占本身不证明没有副作用。只有 `/api/run/resume` 的明确续跑可清除用户暂停，并先对账。

Bridge 负责实际游戏动作队列与本地接管。Core Arbiter 负责 Core 请求的准入、优先级与请求侧关联；Bridge 的 `ExecutionController` 则管理实际执行和本地反射。危险响应不依赖 Core 在线；本地避险可能抢占目标动作，Supervisor 收到事件后按最新世界观察重评目标。该结构提供了 Core/Bridge 间的动作所有权边界，但 Minecraft 服务端仍是世界状态权威。

## 协议与进程边界

| 通道 | 发起方 → 接收方 | 接口与主要载荷 | 状态 |
| --- | --- | --- | --- |
| 玩家聊天 | Minecraft 服务端 → Node Bridge | mineflayer `bot.on('chat')` 事件 | 已实现 |
| 游戏动作 | Node Bridge ↔ Minecraft 服务端 | mineflayer 使用 Minecraft 客户端协议登录并观察/操作世界 | 已实现；服务端版本与具体环境相关 |
| Core ↔ Bridge | Node Bridge ↔ Python Core | WebSocket `/ws/bridge`；含 `session_id`/递增 `revision` 的 ready 世界观察、带观察基线的动作请求、按 action ID 查询状态、动作进度/结果、取消/抢占、死亡/重生事件与 ACK | 已实现；hello/welcome 协议版本字段仍为 `1` |
| Studio 控制 | 浏览器 ↔ Python Core | HTTP `/api/*`；包括状态、说话、打断、麦克风、配置、服务与阶段任务接口 | 已实现；路由见 `StudioServer.build()` |
| Studio 实时事件 | 浏览器 ↔ Python Core | WebSocket `/ws`；客户端 `say`/`interrupt`，服务端接收 EventHub 事件 | 已实现 |
| 语音 PCM | Fabric Mod ↔ Python Core | WebSocket `/ws/audio`；服务端发 JSON `welcome`、每段 `pcm` 元数据后跟 little-endian s16le 单声道 PCM 二进制帧，以及 `flush`；Mod 解析 pong（仓库当前未见 Mod 主动发送 ping） | 代码已实现；真实客户端端到端仍未验收 |
| LLM | Python Core → 配置的模型端点 | HTTP OpenAI-compatible `/chat/completions`；流式时解析 SSE 文本与 `tool_calls` | 已实现适配器；服务端可以是外部服务或本地兼容端点，部署位置由配置决定 |
| GPT-SoVITS TTS | Python Core → 配置的 TTS HTTP API | `/openapi.json` 健康探测与 `/tts` HTTP 流式响应 | 已实现适配器；服务进程可外部启动，也可由 `ServiceSupervisor` 按配置管理 |
| Genie TTS | Python Core 内部 | 通过 Python 库 `genie_tts` 的进程内 API 合成 | 已实现适配器；不是独立 Voxkin 进程 |
| STT | Core 本地音频 → Core 本地模型 | `faster-whisper` 在 Core 进程中加载并识别；耗时调用由 VoiceLoop 放到线程执行 | 已实现，可选依赖/模型 |
| 旧 WAV 文件输出 | Python Core → 配置目录 | `MinecraftFileSink` 写 WAV 文件 | 写入端已实现；当前仓库 Fabric Mod 源码未发现该目录的文件监听/消费实现，端到端消费者未确认 |

Python package 间调用、Node 内各 JS 技能模块间调用都属于**同进程函数/对象调用**，不是 RPC 或事件服务。Core 的 Studio `EventHub` 不等于 Bridge 协议：Bridge 连接由专用 `/ws/bridge` handler 直接处理；音频 Mod 又使用单独 `/ws/audio` 连接。

## 故障与未确认项

- **动作准入与过期观察**：正式 Core Runtime 在没有 ready、session、revision 的新鲜观察时拒绝发送 Bridge action；旧 session/revision 的状态或进度不会覆盖当前世界快照。
- **Bridge 断开或动作超时**：在途动作及 action ID 保存在目标快照中，状态转为等待/恢复/未知；收到新鲜 ready 世界观察后向 Bridge 账本对账。正在运行的动作先等待，不重派；Bridge 没有终态记录时只对允许重选的方法按当前世界净缺口重算。动作没有可观察后置条件时会 blocked，不能把 Core 本地 Future 取消当成 Bridge 已取消的回执。
- **显式目标停止**：用户停止会持久化 `paused_by_user`，自动状态更新不会续跑；停止过程仍保留 pending action，只有明确 `/api/run/resume` 可对账并解除用户暂停。`done` 由 SQLite 事务同时提交目标和任务终态，后续死亡或断桥不会复活目标。
- **语音打断**：取消当前回合及音频输出，但不自动撤销已经进入 Arbiter/Bridge 的世界动作。要停止动作，走 stop/cancel 控制路径。
- **安全抢占与世界状态变化**：Bridge 本地安全动作可抢占普通动作；`preempted` 不等于无副作用。目标层等待本地安全执行结束，读取新鲜状态并核对已有后置条件，再决定继续或重选方法。
- **Fabric 客户端断开**：`/ws/audio` 客户端会自行重连；真实客户端中的播放、重连与游戏效果仍需实机验证。
- **通用动态规划与全流程验收**：S0–S6 按阶段前置与实际观察选择方法；安全的补给和换区分叉可调用策略模型。S4 已取得实机钻石镐，S5–S6 的连续自然通关仍待验收。

没有通过只读代码核验确认的事项：部署时 Minecraft 服务端、Core、客户端是否同机；具体 LLM URL 对应的服务商/进程位置；配置的 WAV 消费者；所有 mineflayer 版本/服务器组合下的协议兼容性。拓扑中的网络连线不代表部署网络一定是本机回环。

## 相关文档

- 当前状态、测试与已知缺口：[STATUS.md](STATUS.md)
- 独立通关验收定义：[MILESTONE.md](MILESTONE.md)
- 阶段计划：[ROADMAP.md](ROADMAP.md)、[plans/INDEPENDENT_RUN_ROADMAP.md](plans/INDEPENDENT_RUN_ROADMAP.md)
- 自主运行目标设计（计划，不代表现状）：[plans/AUTONOMOUS_RUN_ARCHITECTURE.md](plans/AUTONOMOUS_RUN_ARCHITECTURE.md)
- 技能清单与验收：[SKILLS.md](SKILLS.md)、[plans/SKILL_MODULE_CONTRACT.md](plans/SKILL_MODULE_CONTRACT.md)
- 近期自然存档与阶段验收：[11 月 23 日 S4 钻石镐](evidence/SURVIVAL_RERUN_20261123.md)、[11 月 27 日 S0–S6 复测记录](evidence/NATURAL_S0_S6_20261127.md)
- 实机证据：[evidence/GOAL_REFACTOR_20261026.md](evidence/GOAL_REFACTOR_20261026.md)、[evidence/S0_NORMAL_20261022.md](evidence/S0_NORMAL_20261022.md)、[evidence/S1_NORMAL_20261022.md](evidence/S1_NORMAL_20261022.md)
- 评测策略：[plans/EVALUATION.md](plans/EVALUATION.md)、[BENCHMARK_RESULTS.md](BENCHMARK_RESULTS.md)
- 仓库审计与引擎证据：[REPO_AUDIT.md](REPO_AUDIT.md)、[TECH_EVALUATION.md](TECH_EVALUATION.md)
