# VoxKin 认知运行时

VoxKin 有两条同时工作的通道。一条负责听、说和在 Studio 显示角色反馈，另一条负责在 Minecraft 生存、做事和脱险。平时由规则选动作。只有现成办法处理不了的异常，或碰到值得重新选策略的岔路，才问模型。模型只能从当时有效的选项中挑选，游戏里的实际结果由桥接回报。

[VKIL 协议与行为扩展](VKIL.md) · [预算策略](AUTONOMY_BUDGET.md) · [认知中断与经验](COGNITIVE_INTERRUPTS.md) · [真实交互基准](BENCHMARK_RESULTS.md) · [故障注入与生存验收](evidence/COGNITIVE_RUNTIME_TESTS.md)

## 模块与执行权

```mermaid
flowchart LR
    U["玩家输入"] --> P["ConversationPipeline<br/>语音回合与打断"]
    P --> L["OpenAI 兼容流"]
    L --> V["VKIL 增量解析<br/>行为 Registry"]
    V --> M["Studio 表现队列"]
    V --> T["分句与韵律<br/>TTS → AudioSink"]
    P -->|玩家授权的动作意图| A["ActionDispatcher / Arbiter"]
    G["GoalSupervisor<br/>阶段、验收与 SQLite"] --> A
    A <-->|动作准入、回执、观察| B["Minecraft Bridge<br/>反射和技能"]
    B <-->|方块、实体与物理| W["Paper / Minecraft"]
    B --> G
    G --> R["进度窗口<br/>局部恢复"]
    R -->|恢复动作| G
    R -->|有限候选与异常快照| C["DecisionBrain<br/>经验优先，按需询问"]
    C -->|重新核对状态后选路| G
    P --> O["事件与指标"]
    G --> O
```

| 层级 | 实现 | 何时行动 |
| --- | --- | --- |
| L0 反射 | [`bridge/local_reflex.js`](../bridge/local_reflex.js) 与 Bridge 执行器 | 发现缺氧、危险或低生命时优先响应。反射会占用同一角色控制权，原动作等终态回执再恢复。 |
| L1 执行 | [`bridge/skills/`](../bridge/skills/) 与 [`agent/goal_supervisor.py`](../src/voxkin/agent/goal_supervisor.py) | 执行寻路、采集、合成和战斗，并用更近的落脚点、已知回程或备选材料解决局部困难。 |
| L2 异常 | [`progress_monitor.py`](../src/voxkin/agent/progress_monitor.py) 与 [`cognitive_recovery.py`](../src/voxkin/agent/cognitive_recovery.py) | 有同址失败或活锁证据且局部恢复不足时，构建小型异常快照。先查近期已验证经验，再从安全候选中选。 |
| L3 策略 | [`goals.py`](../src/voxkin/agent/goals.py)、[`strategy_choices.py`](../src/voxkin/agent/strategy_choices.py) 与 [`decision_brain.py`](../src/voxkin/agent/decision_brain.py) | 维护阶段验收目标，在已有策略分叉中选择。阶段跨越仍由真实库存、维度或服务端事件证明。 |

G1 验收固定使用 S0–S6 的阶段目标。G2 由对话入口理解玩家目标，经动作仲裁执行并反馈进度。S0–S6 的成功率只反映 G1。角色动画和语音可以与 Minecraft 技能同时工作。真正改变方块、库存或者走位的同一角色动作，只由握有准入权的动作执行。Minecraft 回执校验动作 ID、Bridge 会话、更新版本和当前执行权。取消、抢占和恢复时沿用原账本。 [对话与动作边界](ARCHITECTURE.md) · [桥接消息](../src/voxkin/bridge/protocol.py)

## 从代码与实测定位的瓶颈

| 现象 | 现有观察与改动 |
| --- | --- |
| 语音第一句发得晚 | LLM 首 token 后还要等分句、TTS 头块和播放端。短首段、并行准备 TTS 和先处理行为头分别对应这些等待。历史测试的真实 API 结果与本地测试模型差异很大，最新 A–D 分开报告。 [实际时序与样本](BENCHMARK_RESULTS.md) |
| 过期动作被重新派发 | 回执显示一批请求只差两个观察版本。旧的空护甲检查仍改变执行器版本，而状态更新也可能来自真实险情。桥接跳过无可穿戴项的定时动作，其余失配保留独立准入重试。 [拒绝事件与修复](evidence/NATURAL_S0_S6_20261202.md#复查完整日志后的补充修复) |
| 地图上走了很多，目标仍未前进 | 一次仅靠距离判断的换区让机器人沿原阶梯返回同一个断口。行走、补粮、掉落捡回和真正验收有不同意义。进度按任务检查，例如资源净增、可核验的新地形条件、维度回执。活动轨迹和失败签名只提供异常证据。 [断口对照](evidence/NATURAL_S0_S6_20261129.md) |
| 一类材料没找到便用完阶段动作 | 普通生存的旧 S5 曾在备羽毛和地形间消耗 120 个动作。日常模式用独立的停滞窗口、方法重试、局部恢复、升级与绝对上限来处理。固定阶段模式提供可以比较的分母。 [12 月 3 日现场](evidence/NATURAL_S0_S6_20261202.md#12-月-3-日空背包复测) |

## 表现协议和时序

模型生成的是 L2 短文本头。增量解析把它变成 L1 的已注册行为对象，后续文字随到随读。表现对象关联回合与序号，动画和音频反馈共用同一回合时间基准。渲染回执经过当前回合校验，音频计时区分生成、写入输出端和实际设备出声。一次转变可在语音分句边界把韵律传到后续片段。Registry 同时服务 Prompt、解析器和 `GET /api/persona/registry`。真实 Minecraft 技能继续使用自己的 Manifest、参数和状态校验。 [协议与回退规则](VKIL.md) · [Studio 事件入口](../src/voxkin/server.py)

现有交互通道使用 HTTP 流和 WebSocket，应用层验证版本、指令边界、类型与权限。L0 二进制帧及 CRC 可以等到出现自定义不可靠字节流需求时再评估。当前每条控制信息在本地独立消费，模型输出后无需等一整轮校验码。Prompt 使用固定行为字典，保留模型对外部工具的单次调用和需要结果回传的流程。约束输出需根据提供方实测，服务支持 JSON 并不保证请求的 schema 会被强制执行。 [OpenCode 推理 API](https://opencode.ai/docs/console/api/inference/) · [DeepSeek 流式与工具接口](https://api-docs.deepseek.com/api/create-chat-completion/)

GPT-SoVITS 适配器可按句提交文本并读取流式 PCM。启用提前连接时用同一会话做准备，单个请求仍有文本边界。Genie 按自身真实能力调度。评测分别注明本地测试模型或真实 API，也区分实际设备放音与 PCM 写入端。 [GPT-SoVITS HTTP 服务实现](https://github.com/RVC-Boss/GPT-SoVITS/blob/main/api_v2.py) · [适配器能力](../src/voxkin/tts/)

## 进度、恢复与回滚

1. 普通模式新任务明确选择 `adaptive` 时写入预算策略版本 2。初次窗口为 24 个动作或 30 分钟整段无新进展，硬限制为 384 个动作或 6 个小时。现有检查点沿用保存的模式、截止和预算。正式阶段模式选择 `acceptance`，S2 为 48 动作和 30 分钟，其余为 120 动作和 4 小时，默认每方法最多 9 次实际失败。观察失效、传输恢复和安全抢占分别处理。 [预算声明](../src/voxkin/agent/goals.py)
2. 进度监控读取已验收动作、库存高水位和限定区域证据。每 8 个动作检查这批的有效进展与失败，必要时提前换路。记录末端地块、移动方法与目标，识别重复落点和 A–B–A–B。监控从终态回执计数，长采矿、熔炼和待天亮持续受原动作时限约束。恢复流程记录 `PROGRESSING`、`STAGNATING`、`RECOVERING`、`ESCALATING` 或 `SUSPENDED`。 [进度窗口](../src/voxkin/agent/progress_budget.py) · [异常监控](../src/voxkin/agent/progress_monitor.py)
3. 真实位移是安全换区的验收条件之一。遇到重复失败时先选局部干地撤离，重新检查风险、同会话和目标距离，回到原目标。异常调用有冷却、熔断和任务上限。模型返回时再核对任务、版本和候选前置条件。恢复成功写入带版本和到期时间的 SQLite 经验；复用前重新检查上下文。 [经验与认知预算](COGNITIVE_INTERRUPTS.md)
4. `interaction.vkil_enabled`、`interaction.adaptive_segments` 和 `interaction.tts_preconnect` 默认关闭，可分别启用和停用。停用整套模型选路用 `brain.enabled: false`，仅停 L2 模型询问用 `brain.interrupts_enabled: false`。对照运行可以新建固定预算的验收任务。旧数据库保留原有动作、回执和检查点，新认知表按需创建。 [配置与兼容性](../config/README.md)

## 对照项目与取舍

| 项目 | 可借鉴的设计与当前取舍 |
| --- | --- |
| ROS 2 Nav2 | 规划和控制各有局部恢复，失败可升级到轮换恢复动作，再回原目标。VoxKin 复用这个分层，用当前库存与已确认世界变化补足纯位移监控，避免把采矿和熔炼判为活锁。 [官方行为树说明](https://docs.nav2.org/jazzy/getting_started/nav2_behavior_trees/detailed_behavior_tree_walkthrough/detailed_behavior_tree_walkthrough/) · [Progress Checker 源码](https://github.com/ros-navigation/navigation2/blob/main/nav2_controller/plugins/simple_progress_checker.cpp) |
| Voyager | 将环境反馈、失败与自检结果用于迭代，验证后保存可复用技能。VoxKin 以预注册技能和验证过的候选 ID 经验实现复用。模型只做受限选择。 [作者代码与运行说明](https://github.com/MineDojo/Voyager) |
| Mineflayer Pathfinder | 提供动态目标、部分路径和 `path_reset` 原因。VoxKin 沿用已有寻路器、具备安全检查的 Bridge 技能和移动回执。区分路径算法的状态、角色实走和阶段验收。 [Pathfinder 事件合同](https://github.com/PrismarineJS/mineflayer-pathfinder#events) |
| Baritone | 移动成本、区块缓存、分段和路径续接值得对照。服从当前 Mineflayer 和 Paper 的执行结构，实现有落脚支撑的一小段和每步确认。 [Baritone 功能与算法](https://github.com/cabaletta/baritone/blob/1.21.4/FEATURES.md) |
| BehaviorTree.CPP | 慢动作用可取消的异步状态，反应式选择可及时让路。VoxKin 用现有异步协程、动作仲裁和回执状态机实现同类调度。 [官方异步节点指南](https://www.behaviortree.dev/docs/guides/asynchronous_nodes/) |

## 待验收

- 已清除水晶的旧战斗存档通过击龙与返程。空背包世界到末地的连续验收仍在 S5，优先补齐烈焰棒、珍珠与返程证据。
- 旧 Paper 结果没有逐寻路节点、L2 费用账本或版本 2 监控字段。当前报告使用里程碑和可复核的回执计数，新的长稳定性测试应使用同种子配对运行，并记录实际重算次数、活锁识别时刻和恢复后的验收。
- Studio 可以反馈表现绘制时刻。Minecraft 角色可见动画、现场麦克风到设备实际出声与双向文本/音频 TTS 的收益需要各自实测。按引擎能力逐项启用。
