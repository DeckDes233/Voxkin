# 基准结果

所有数字来自本机真实运行。标注「本地测试 LLM」的结果不包含真实网络与真实模型的首 token 延迟。

## 玩家版上机语音与 DeepSeek 检查（2026-12-03）

在本机 Windows 暂停无人值守生存评测后，独立启动玩家版 Studio。语音配置使用 faster-whisper small（CPU、int8）、GPT-SoVITS v2Pro 的 Theresa 权重（本机 CUDA、FP16）和 48 kHz 默认扬声器。对话和候选决策都用 OpenCode Go 路由的真实 `deepseek-v4.1-flash`。短样本开启 VKIL、普通对话非思考开关和决策 JSON 校验。

| 检查 | 输入和测量范围 | 实测回执 |
| --- | --- | --- |
| 麦克风设备 | Studio 启动本机输入，加载本地模型 | 麦克风任务持续运行，识别模型已加载 |
| STT | 一条已保存的 16 kHz 合成 WAV，经实际 Studio 识别接口 | “请用一句话介绍月亮。”，解码 1442.6 ms |
| 对话和扬声器 | 一次短文字问题，调用真实模型，用刚启动的 TTS 第一次合成 | 首正文 3217.5 ms，首块可播放 PCM 9642.8 ms，设备首写入口 9643.7 ms。收到 VKIL 和语音播放标记 |
| 结构化决策 | 从两个本地候选中通过实际 `DecisionBrain` 请求选一个，未派发游戏动作 | 1.912 s，经校验返回 `WEST` |
| 玩家世界接入 | 用户开启的 Minecraft Java 1.21.1 Fabric 局域网世界，端口 25565 | Bridge 已连接，实际世界观察 `ready=true`，在主世界看到一名约 3.1 格外的玩家。机器人空闲，等待玩家指令 |

STT 单次识别使用文件。播放按声卡写入时标计。文字回合、WAV 识别和决策请求并行发起，每项各一条，并于游戏接入前完成。配置和原始回执保存在 `work/quickstart_player/playable_dec03/`，音频与模型样本见 `voice_probe.json`，连接观察见 `join_receipt.json`。[路由说明](https://opencode.ai/docs/console/go/)

### 真人可加入的 Minecraft 世界

17:18 北京时间，Voxkin 用常规玩家身份进入用户开放的 Minecraft Java 1.21.1 Fabric 局域网世界 `127.0.0.1:25565`。Bridge 确认主世界区块可见，状态为 `ready`，出生位置 `(-1.5, 102, 8.5)`，血量和饱食均为 20。17:19 的现场快照看到一位真人角色，Studio 仍开启麦克风和扬声器。未派发阶段任务，角色可接收玩家的普通聊天。连接回执在同目录 `join_receipt.json`，具体行动由玩家在世界里发起。

### 玩家现场交互回执

复核至北京时间 17:26:22 的 Bridge 控制台及同一 Studio 会话第 1–17 回合。指标原表有 22 条记录，同一回合的早期动作回执与语音终态重复计数。按回合去重，有 14 条麦克风输入产生了可播放 PCM。语音结束至首块 PCM 的中位数为 5.40 秒，识别、模型首正文与正文送 TTS 至首块 PCM 的中位数分别为 2.13、2.04、1.30 秒。最慢的一轮为 24.02 秒，其中从 VAD 封句到识别完成用了 18.88 秒。指标止于 PCM 或设备时标，原始口语音频没有保留。

| 玩家尝试 | 实际回执 | 已定位原因 |
| --- | --- | --- |
| 砍树 | 17:21:26 确认 9 块橡木原木入包 | 实际采集成功，个别掉落物寻路重试后停止 |
| 跟随 | 17:22:09、17:22:15、17:23:15 三次均以 5 秒超时结束 | 前台等整个跟随结束才回执。一次本地快路和模型重复派发，空参数去重键尾部的分隔符被当成参数 |
| 挖煤、补做镐子 | 17:23:30 找到附近五个煤矿。随后查到 9 块原木和 2 根木棍 | 当轮工具结果加入后续对话的最近动作记录。查矿或查库存结束后，当前指令没有续做制作与采矿。1.21.1 的普通煤矿可用木镐采集。[煤矿机制](https://minecraft.wiki/w/Coal_ore) |
| 做、放工作台 | 17:25:58 入包 8 块木板，17:26:21 放置因缺少工作台被拒 | 木板是中间材料，终态未达到工作台入包 |
| 游戏聊天 | YSM 的模型切换提示进入一次文字对话 | Mineflayer 的默认文本匹配可将系统消息送到 `chat` 转发入口，现场包来源未留存 |

代码已修复跟随启动的回执边界、空参数重复派发及早期回执重复计数。用确定性替身复核了跟随在模拟 7 秒后仍能移动、收到新动作后取消、被安全动作抢占。现场会话继续运行，新版跟随待上机验证。去重后的采样回执在 `work/quickstart_player/playable_dec03/interaction_audit.json`。

### 玩家任务续做与持续避险（2026-12-03）

| 场景 | 验证环境 | 观察结果 |
| --- | --- | --- |
| 进服问候和闲逛 | 用户的 Java 1.21.1 Fabric 局域网世界，原 Minecraft 进程继续运行 | 18:02:33 进服，18:02:35 发出游戏内问候，18:02:37 开始闲逛。18:03:00 的动作实际走了约 4.7 格，观察血量 20。 |
| 用一根橡木做工作台 | 真实 DeepSeek V4.1 Flash，桥接库存、动作与音频使用隔离夹具 | 首次直接合成工作台被材料回执挡住。模型接着做木板，再合成工作台并得到入包确认。共 4 个工具步骤，整轮 15.95 秒。 |
| 存 3 个苹果并核对箱内数量 | 同一真实模型与隔离夹具 | 修正了储物工具参数，最后存入并读取箱子，终态确认 3 个苹果。共 8 个工具步骤，整轮 39.94 秒。 |
| 连续撤退 | 使用生产撤退调度和确定性敌人与位移夹具 | 第一段移动完成后仍能观察到追兵，继续执行到第三段。连续观察到目标脱离后才结束该安全动作。 |
| 挖三填一 | 生产封洞逻辑和内存方块、库存与位移夹具 | 下方为空洞时拒绝开挖。完整土层逐格下到第三格，确认站稳及封顶。真人局中的封洞和出洞仍需实际遇敌样本。 |

玩家任务续做共用游戏技能清单。模型每轮选择一个技能，下一轮看到该技能的真实结果和更新后的世界状态。隔离探针使用实际 DeepSeek 回复与模拟游戏回执，侧重验证按回执纠错和组合技能。原始结果见 `work/quickstart_player/playable_dec03/g2_deepseek_probe.json` 与 `restart_receipt.json`。[苦力怕机制](https://minecraft.wiki/w/Creeper) · [应急庇护所机制](https://minecraft.wiki/w/Tutorial%3AShelter_types#Emergency_shelter)

### 玩家版空闲调度与工作台回收（2026-12-03）

18:50 重载玩家版后，Voxkin 回到原 Java 1.21.1 Fabric 局域网世界。Studio 确认麦克风和本地 Whisper 已就绪，沿用 GPT-SoVITS 与真实 `deepseek-v4.1-flash`。以首次可用世界观察为计时起点，记录 Bridge 的终态与背包。运行证据位于 `work/quickstart_player/playable_dec03/`。

| 检查 | 验证环境 | 回执 |
| --- | --- | --- |
| 60 秒补给 | 原生存世界，空闲计时器自然触发 | 18:51:16 搜索猎物，在黄昏且附近没有找到可猎动物时停止。18:51:17 开始砍树，18:51:58 库存确认增加 4 个金合欢原木。两项终态均进入后台日志。 |
| 300 秒庇护所 | 同一世界，空闲计时器自然触发 | 18:55:16 启动建造。首次缺材料，补土入包后重试。18:56:19 完成 3×3 小庇护所，观察确认人在屋内、结构封闭、缺失方块为 0。 |
| 600 秒自主生存 | 同一世界，空闲计时器自然触发 | 19:00:17 第一份轮询回执看到 S0 正在合成，空闲计时 601.5 秒。SQLite 确认 S0 和 S1 都已验收，随后进入 S2。 |
| 玩家打断和续做 | 同一世界验证打断和重载，确定性时钟验证续做 | Studio 输入一条背包查询后，任务 3 在 S2 暂停并保存检查点。Core 重载后读回同一任务。用确定性时钟验证下一次空闲满 600 秒时恢复该任务。 |
| 工作台归属与放置 | 同一世界及 Bridge 回归测试 | 首轮 S0 从屋内够不着墙后的台子。修复后先核对支撑面可见与距离，再放下工作台。19:12 完成一条真人服 Studio 文字委托，石镐从 3 把变为 4 把。工作台从放下后 0 张回到 1 张，合成回执确认回包。同轮只有一次合成派发。[工作台机制](https://minecraft.wiki/w/Crafting_Table) |
| 输出校验 | 确定性协议和故障输入，当前 Studio 注册表启用 VKIL v1 | 覆盖非法 ID、错误参数、指令冲突、重复与跳号、取消后的旧帧，以及 DeepSeek 决策候选和游戏会话回执。[校验说明](VKIL.md#线上传输l0与验证) |

第一条真人服石镐试验中，工作台两次成功回包，模型因回执仅列出合成结果、背包按格重复显示物品而多做一把。复测前把开工前和当前的背包数量按物品 ID 合计，并把已拾回的自放工作台写入同一回执。新一条试验仅合成一把。可比对 `player_table_receipt.json` 和 `player_table_retest.json`。计时器实测记录在 `idle_reload_receipt.json`、`idle_wall_receipts.json` 与同目录运行日志。

当前工作区回归结果为 Python 1,026 项、Bridge 591 项通过。

### 荣耀本 S0–S6 五轮上机评测（2026-12-03）

批次 `honor_dec03_real5_verified` 使用开发快照 `7641b7a`、Paper Java 1.21.1 和同一种子 20261022。每轮从新世界与空背包起步。卡点恢复配置打开真实 `deepseek-v4.1-flash`，首次连接预检使用与生产一致的流式 JSON，返回 HTTP 200。截至 20:42 的只读快照，SQLite 中前三轮的阶段模型调用均为 0。

| 轮次 | 已验收 | 动作数 | 下一项 |
| --- | --- | --- | --- |
| 1 | S0–S4 | S5 64 个动作 | S5 在水洞边反复找不到安全换位，同一方法失败 9 次，正常保存。 |
| 2 | S0–S3 | S4 77 个动作 | S4 在矿道出口下方遇到敌怪，找不到可安全开挖的撤离路线，同一方法失败 9 次，正常保存。 |
| 3 | S0–S3 | 进行中 | 已进入 S4。S3 用 12 个动作。 |
| 4–5 | 待启动 | 待运行 | 荣耀本独立进程按顺序启动。 |

前两轮正常清理。截至此次读取，未查到批次开始之后的 Kernel-Power 41 或 WER 1001。回执快照位于 `work/sol_retest_20261129/honor_dec03_real5/`，包括 `summary.json`、`trial_1/result.json` 和 `trial_2/result.json`。

## S5 空候选诊断的真实模型回放（2026-12-03）

北京时间 22:52，复用 `local_dec03_live_cognitive_13` 的确认回执和相邻干地掩体。回放缺少已验收的走廊侦察，新建短时离线任务。`tools/bench_cognitive_fork.py --diagnostic` 向 OpenCode Go 的真实 `deepseek-v4.1-flash` 发出 **1** 次流式 JSON 请求。OpenCode 报告 HTTP 200 和模型 `deepseek-v4.1-flash`。模型选择 `survey_routes`，请求 Bridge 再测一次脚位附近可达的走廊。Core 接受该意图。

| 首个可见正文 | 请求结束 | 输入 / 输出 / 合计 token | 报告余额扣款 | 游戏派发 |
| ---: | ---: | ---: | ---: | ---: |
| 2706.14 ms | 2754.37 ms | 558 / 20 / 578 | USD 0 | 0 |

数据来自离线任务的 SQLite 调用账本。原任务存档只读。这次实测覆盖真实模型收到异常快照并选择补查。游戏派发为零，Paper 动作、资源入包和原目标恢复尚待独立复测。单次值仅描述该请求。脱敏账本在认知分支的 `work/cognitive-20261203/diagnostic-provider-fresh-replay.json`。 [OpenCode 计费字段](https://opencode.ai/docs/console/api/inference/#cost)

## S5 受控要塞真实模型诊断（2026-12-04）

`agent3_20261203_cognition_branch_corridor_01` 跑在提交 `60a97c3490393a418f95d39153f61c2827180dfd`、真实 Paper Java 1.21.1 和 Mineflayer。由隔离副本在要塞实景中布置可观察走廊，Launcher 用真实 OpenCode Go 的 `deepseek-v4.1-flash`。本轮实际只有一次 L2 请求。

| 请求 ID | HTTP | 首 token | 完成响应 | 输入／输出 token | 提供商费用 | 候选 |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `6e5fac3078df` | 200 | 3.375 s | 3.454 s | 636／22 | 0 USD | `observe_here` |

在模型响应后，Core 记录 `observation_changed`，该请求没有触发 Bridge 动作。此后新观测下由本地选择同名补查，实机观测验收成功，仍未恢复原 S5 目标。本行记录单次请求及分阶段结果。Paper、请求账本和实机回执的核验口径见 [Agent 3 实机验收](evidence/HEADLESS_VALIDATION_20261203.md)。

## S5 两种恢复策略的真实模型对照（2026-12-03）

读取 Paper 存档 `local_dec03_live_cognitive_13` 的 S5 失败观察，在离线回放中将角色放在相邻的实测掩体 `(270,56,250)`。生产调度器从“先到连通要塞走廊巡查”和“守刷怪笼，确认新棒入包”中选择。三次分别使用同一真实模型 `deepseek-v4.1-flash`，每行一次 API 请求，游戏派发均为 0。耗时从进入调度器选择函数计到取得可执行候选，包括模型、传输、验证和回退。结果适用于此次回放。

| 决策参数 | 等待上限 | 实际等待 | 调度器结果 | 输入 / 输出 tokens | 费用 |
| --- | ---: | ---: | --- | --- | --- |
| 原文本生成参数 | 4 s | 4.005 s | 超时，本地选走廊 | 未知 / 未知 | 未知 |
| 原文本生成参数，加长等待 | 20 s | 12.530 s | 输出达到 800 上限，校验无有效候选，本地选走廊 | 421 / 800 | 未知 |
| 决策专用非思考、JSON 输出 | 4 s | 2.014 s | 模型返回 `survey_corridor`，调度器通过校验 | 395 / 22 | 未知 |

12:11 北京时间用同一存档和模型另发一次请求，验证费用落账。等待上限 8 秒，2.254 秒收到合法的 `survey_corridor`，共 413 tokens，游戏派发 0 次。SQLite 记录余额费用 **USD 0**、未知费用条数 **0**。这一次走 Go 订阅，余额扣款和套餐额度分别统计。前三个旧结果缺少余额费用字段。原始报告位于 `work/cognitive_probe_dec03/actual-cost-reread-1210.json`。[服务端计费定义](https://opencode.ai/docs/console/api/inference/#cost)

原始结果分别位于 `work/cognitive_probe_dec03/real_fortress_k269vasx/`、`real_fortress_8p7msihj/`、`real_fortress_h12av45r/` 中的 `result.json` 和 SQLite `cognitive_calls`。可用自己的配置重跑下列命令，原模式加 `--legacy`，延长该次等待再加 `--timeout 20`。每次运行会向指定模型发起一次请求。[认知中断与候选条件](COGNITIVE_INTERRUPTS.md)

```powershell
.\.venv\Scripts\python.exe tools\bench_cognitive_fork.py --config <模型配置路径> --task-db work\live_adaptive_20261122\local_dec03_live_cognitive_13\core\data\tasks.db
```

## 角色交互的四种输出方式（2026-12-03）

本次使用 OpenCode Go 已配置的真实 `deepseek-v4.1-flash`、本机 RTX 4060 上的 GPT-SoVITS v2Pro 和 Windows 默认 PortAudio 输出。每轮用相同文字请角色温柔地说「别着急，我们可以先把桌上的彩笔排好，再一起画出你喜欢的小花。」不加载记忆、动作工具或预录语音。GPT-SoVITS 先实际合成一次「你好」预热。浏览器使用无头 Edge 155，实际加载 Studio 页面、样式和角色渲染器，通过本机 WebSocket 接收表演并回传带请求 ID 的绘制回执。

| 模式 | 首次表现和语音的来源 |
| --- | --- |
| D，原有文本 | 使用兼容配置，模型直接流式输出，沿用原有分句，输出语音。 |
| A，短指令 | 模型输出表演头和台词。运行时在控制头闭合后驱动角色，按首段短、后段长的策略提交 TTS。 |
| B，一次工具调用 | 工具参数同时包含行为与台词，等参数收全、校验通过后交给同一运行时。 |
| C，完整工具循环 | 先校验工具参数并提交表演，再把本地结果发回模型，第二个流提供台词。 |

四种模式共用 SSE 计时客户端、温度 0、256 输出 token 上限和真实 TTS/播放器。B/C 是基准用的对照适配器。计时从 Core 收到文字开始，TTFT 取首个非空正文或工具名/参数片段，TTFI 取第一条有效表演指令，TTFA 取第一块可播放 PCM，TTFM 取 Core 收到浏览器双 `requestAnimationFrame` 回执的时刻。声卡写入开始取扬声器线程准备提交首块 PCM 的回调，续写下溢取 PortAudio 的真实返回值。此轮未采集麦克风回录或测量物理屏幕光子。

每种模式各尝试 4 回合，顺序以 DABC、ABCD、BCDA、CDAB 轮换。下表单位为毫秒，每格依次列出 P50 / P95 / P99，按排序样本线性插值。D 的有效延迟样本为 3，其余三种均为 4。D 的第三轮 HTTP 200，256 个生成 token 全部用于推理，未返回可朗读文字。表中高分位只描述这次小样本。

| 模式（有语音 / 尝试） | 首个外部输出 TTFT | 首个有效行为 TTFI | 首个浏览器绘制回执 TTFM | 首块可播放音频 TTFA | 首次声卡写入开始 |
| --- | --- | --- | --- | --- | --- |
| D（3/4） | 2265 / 2501 / 2522 | 无表演 | 无表演 | 4324 / 4492 / 4507 | 4327 / 4496 / 4511 |
| A（4/4） | 2500 / 4502 / 4779 | 2519 / 4527 / 4808 | 2524 / 4544 / 4826 | 4666 / 6642 / 6888 | 4670 / 6645 / 6891 |
| B（4/4） | 1677 / 2544 / 2655 | 2015 / 2842 / 2927 | 2023 / 2848 / 2933 | 3901 / 5084 / 5207 | 3905 / 5088 / 5210 |
| C（4/4） | 1723 / 1847 / 1847 | 1828 / 1973 / 1974 | 1833 / 1979 / 1980 | 6419 / 6750 / 6793 | 6423 / 6754 / 6797 |

| 模式 | 调用数 | 输入 / 输出 token 总数 | 其中推理 / 命中缓存 token¹ | 服务返回的 list_cost / allowance 总和² | 非法表演帧 / 收到帧 | 本地 VKIL 解析中位数 | 续写下溢 / 续写次数 |
| --- | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| D | 4 | 324 / 773 | 716 / 0 | 0.00102480 / 0.00061488 | 0 / 0 | 不适用 | 0 / 12 |
| A | 4 | 576 / 634 | 545 / 256 | 0.00085834 / 0.00051500 | 0 / 4 | 0.079 ms | 0 / 16 |
| B | 4 | 1728 / 506 | 222 / 1152 | 0.00078690 / 0.00047214 | 0 / 4 | 0.043 ms | 0 / 15 |
| C | 8 | 2180 / 851 | 623 / 1792 | 0.00114834 / 0.00068900 | 0 / 4 | 0.098 ms | 0 / 16 |

¹ 推理属于输出，缓存命中属于输入。缓存读数来自 `prompt_tokens_details.cached_tokens`，测试共用固定系统前缀，未人为强制冷缓存。² OpenCode Go 将本组所有调用的 `usage.cost` 报为 0；表中另列服务返回的标价与套餐额度用量，月订阅费用单独计收。B/C 的解析耗时只覆盖本地 VKIL，时间不含上游网络收集工具参数。所有 15 个有声音的回合都正确返回了指定台词。Realtek MME 以 48 kHz 播放，首次写入下溢为 0/15。续写下溢衡量的是声卡报告的供音不足，实际听感未测。[订阅路由](https://opencode.ai/docs/console/go/) · [DeepSeek 前缀缓存](https://api-docs.deepseek.com/guides/kv_cache/) · [GPT-SoVITS 流式响应接口](https://github.com/RVC-Boss/GPT-SoVITS/blob/main/api_v2.py)

本组 B 的首音中位数最低，C 虽先收到绘制回执，首音仍要等第二次模型调用。四种模式的首音均超过 800 ms，单靠控制头的解析优化无法填平这个差距。复现需安装 Python 可选依赖 `playwright`、`sounddevice`，准备 Edge、已运行的 GPT-SoVITS、参考音频和可用的兼容模型配置。示例命令如下，输出文件必须是新文件。原始 16 条记录在 `work/interaction_dec03/main.jsonl`。

```powershell
.\.venv\Scripts\python.exe tools/bench_interaction.py --llm-config "私有配置.yaml" --tts-url http://127.0.0.1:19880 --rounds 4 --output work/interaction_rerun.jsonl
```

### Studio 本地确认表情（文字提交）

在本机无头 Edge 打开正常 Studio 首页，启用 `interaction.vkil_enabled` 和 `interaction.studio_local_ack`；通过正式 `/api/say` 和 WebSocket 提交同一条文字 20 次。固定模型替身在约 330 ms 后发出表演帧，用来观察界面交接。音频使用测试替身。这组数据只衡量浏览器本地确认，无法用于估计真实模型或音频时延。

| 测量区间 | P50 ms | P95 ms | 样本范围 ms |
| --- | ---: | ---: | ---: |
| 浏览器点击发送 → 本地表情双帧回调 | 14.4 | 16.7 | 12.1–17.0 |
| 服务端收到文字回合 → 本地表情回执返回服务端 | 15.3 | 18.6 | 11.1–20.3 |

双帧回调给浏览器一次绘制机会，未测物理屏幕。浏览器还验证了模型接手、用户打断，以及旧回合的开始、结束和取消事件无法覆盖复用 `request_id` 的新回合。上表不包含 VAD 或 STT。语音回合的 `studio_local_ack_ms` 使用 VoiceLoop 估算的最后有声帧为起点，会包含静音尾与识别耗时，本组未测该语音指标。原始结果和截图在 `work/studio_local_ack_bench/`。

同机另测了关闭本地确认时的乱序事件。在一个回合收到完成、失败、取消或打断后，才发该回合的第一张表情。改动前，四种情况都错误显示了 B05；修复后四种都保持中性。已结束回合的迟到音频也不会再点亮播放器提示。人为延迟角色注册表时，先到的 B03 能在加载后显示；复用同一请求编号的新回合也能显示自己的 B02。该组使用真实 Edge 和 Studio WebSocket 注入事件。附带 5 次正常点击的确认时间 P50 为 13.7 ms，P95 为 14.2 ms。原始对照在 `work/studio_persona_validation/late-before.json`、`late-after.json`，含注册表延迟的复跑在 `work/studio_persona_lifecycle_1236/result.json`。[复跑工具](../tools/bench_studio_local_ack.py)

安装 Python `playwright` 和 Microsoft Edge 后，从仓库运行以下命令。工具默认使用 Edge 的 `msedge` 通道，也可用 `--edge` 指定可执行文件。输出目录必须是新目录。工具启动独立的本地 Studio，固定模型和静音 TTS，无需配置 API 密钥或连接 Minecraft。

```powershell
.\.venv\Scripts\python.exe tools/bench_studio_local_ack.py --rounds 20 --output work/studio_local_ack_rerun
```

### 合成语音经 VAD、识别、模型和声卡的完整回合

同一套配置另有一组独立的语音输入测试。Windows Huihui SAPI 离线生成 4 条中性中文 WAV，按 16 kHz、每帧 512 样本和真实时间送入生产 `VoiceLoop`。VAD 以最后判为有声的帧估算说话结束，其后设 640 ms 静音阈值。本机 faster-whisper small 以 CPU/int8 识别，真实模型回复含 VKIL，GPT-SoVITS 的 PCM 送往 Realtek。4/4 次生成语音，4 次首写与 11 次续写均无下溢。原始逐轮时标、输入和输出 WAV 见 `work/studio_voice_bench/result.json` 同目录，复现脚本为 `voice_bench.py`。

| 4 条合成语音，全程实时时钟 | P50 ms | P95 ms | P99 ms |
| --- | ---: | ---: | ---: |
| 最后有声帧 → VAD 宣告结束 | 640.2 | 640.5 | 640.6 |
| VAD 结束 → STT 解码完成 | 1576.6 | 1767.4 | 1778.8 |
| STT 解码完成 → 首个 LLM 正文片段 | 2541.2 | 2833.0 | 2845.2 |
| 最后有声帧 → 首条有效表演指令 | 4787.6 | 5175.0 | 5176.0 |
| 最后有声帧 → 首块可播放 PCM | 6105.5 | 6638.8 | 6672.5 |
| 最后有声帧 → 设备首写入口 | 6106.6 | 6639.9 | 6673.6 |

#### 普通对话的 DeepSeek 非思考开关

2026-12-03 03:28–03:31 UTC，使用上述四条内容及 SHA-256 全部相同的 WAV。每组复用生产 `VoiceLoop`、CPU/int8 faster-whisper small、同一真实 OpenCode Go `deepseek-v4.1-flash` 路由和同一个本地 GPT-SoVITS 进程。音频通过 48 kHz Realtek 输出，每组 4 次首写、两组共 23 次续写，均未报告下溢。先开后关各一轮四条，未随机交错，开组首条包含刚重启的 TTS 第一次合成。首写时标来自驱动写入入口。默认模式和关闭开关均由上游选择思考模式。

| 测量区间 | 关闭 P50 / P95 ms | 开启 P50 / P95 ms |
| --- | ---: | ---: |
| STT 完成 → 首个 LLM 正文片段（TTFT） | 3788.4 / 4903.6 | 1752.2 / 2142.9 |
| 最后有声帧 → 首块可播放 PCM（TTFA） | 7268.6 / 8265.9 | 5458.3 / 6939.3 |
| 最后有声帧 → 设备首写入口 | 7269.4 / 8266.8 | 5459.3 / 6940.6 |

两组均 4/4 生成正文和语音。API 报告的逐轮推理 token 从 109、92、84、255 降为 0、0、0、0。新对照中，开启后 TTFT 中位数缩短约 2.04 秒，TTFA 中位数缩短约 1.81 秒。与上面的非同期基线相比，开启组的 TTFA 中位数也更短（5.46 对 6.11 秒），P95 多约 0.30 秒，开组最长一轮主要耗在 TTS 首块合成（3.10 秒）。样本量仅四条，尾部结果受单次启动和模型回包波动影响，不据此推断稳定收益。逐轮时间、usage、输出 WAV 和复测脚本在 `work/studio_voice_deepseek_non_thinking/` 和 `work/studio_voice_deepseek_default/`。 [开关配置](../config/README.md) · [DeepSeek 思考模式](https://api-docs.deepseek.com/guides/thinking_mode/)

#### LLM 连接复用

2026-12-03 12:28 北京时间，i9-14900HX、Windows build 22631、Python 3.10.0、aiohttp 3.11.11。对同一 OpenCode Go 订阅和真实 `deepseek-v4.1-flash` 发短中文代码审查状态请求，仅改变客户端是否允许 HTTP/1.1 连接复用。每种模式独占一个贯穿测试的 ClientSession，共享模型、会话头、温度 0、24 输出 token 上限和关闭思考的参数。各预热一次，后续三对按关/开、开/关、关/开依次发出。每次均收到指定短句，API 报告 16 输入、4 输出 token，余额扣款 USD 0。全程没有调用 STT、TTS 或游戏。[OpenCode Go 路由](https://opencode.ai/docs/console/go/) · [aiohttp 连接追踪事件](https://docs.aiohttp.org/en/v3.11.11/tracing_reference.html#connection-acquiring)

| 轮次 | 关闭：握手 / 首正文 ms | 允许复用：建连情况 / 首正文 ms |
| --- | ---: | ---: |
| 1 | 新建 334.4 / 1688.7 | 新建 321.4 / 1776.2 |
| 2 | 新建 343.9 / 1744.3 | 新建 332.8 / 1834.8 |
| 3 | 新建 347.8 / 1679.8 | 复用 / 2018.7 |
| 首正文 P50，N=3/种 | **1688.7** | **1834.8** |

「建连」为客户端连接创建开始至完成，含必要的 DNS、TCP 和 TLS。首正文从发起请求计到解析出第一个含非空正文的 SSE 片段。在允许复用的预热与第 1 轮，收到 `[DONE]` 时 HTTP 消息还没有结束，客户端及时退出并释放未读流。第 2 轮收齐 HTTP 消息，第 3 轮触发真实的连接复用事件。这一轮省去了建连，首正文仍较慢。三对样本没有显示首正文改善，无法用于估算语音首音。原始脱敏时间戳与 usage 在 `work/llm_transport_dec03/go-flash.json`。测试脚本退出时，Windows 异步 TLS transport 报一次事件循环已关闭。八条回执均已完整写入。复测脚本现在在关闭 TLS 会话后留出 250 毫秒收尾，另用本机 HTTPS 服务在两种模式下各发两次请求，验证了关闭过程无警告。[复现脚本](../tools/bench_llm_transport.py) · [aiohttp 的 TLS 关闭说明](https://docs.aiohttp.org/en/v3.11.11/client_advanced.html#graceful-shutdown)

同机额外启动回环 aiohttp HTTP 服务，直接记录服务端观察到的客户端源端口。两种模式各收到 13 次 POST，无重复请求。关闭时用了 13 个源端口，开启时用了 5 个。完整 HTTP EOF 后的下一请求复用了原端口，包括缺少 SSE `[DONE]` 但 HTTP 正常收尾的兼容情形。已收到 `[DONE]` 但服务端保持 HTTP 消息未完成、读到半途取消、读超时和分块响应异常截断，四种情形下下一请求都使用新端口。原始端口在 `work/llm_transport_dec03/local-ports.json`。2026-10-21 的提交同时给 LLM 和 TTS 设置了 `force_close=True`，提交与同期基准均没有注明当时针对的故障。默认继续逐请求关闭，显式选择复用时由 aiohttp 管理连接生命周期。[原提交](https://github.com/DeckDes233/Voxkin/commit/96b9bb2e15ccb6410dbc2c31b291d948effa0007) · [回环回归](../tests/test_llm_connections.py) · [aiohttp 响应释放规则](https://docs.aiohttp.org/en/v3.11.11/client_reference.html#aiohttp.ClientResponse.release)

#### 真实 GPT-SoVITS 下行断流

2026-12-03 03:51 UTC。生产对话管线使用两句确定性中文文本驱动，同一台本地 GPT-SoVITS 实例和同一 Realtek MME 48 kHz 输出贯穿两轮。没有发起真实 LLM 请求。独立回环代理透传真引擎的 WAV 头和首块 16,384 字节单声道 32 kHz PCM，其中 6,015 个样本非零。收到第一轮设备写入入口的回执后，代理只断开当前下游 TCP 连接，未发送 HTTP 流结束标记。

| 回合 | 送给播放端的真实 PCM | 文本提交到首个 PCM / 首个设备写入 | 回执 |
| --- | ---: | ---: | --- |
| 断流回合 | 16,384 字节，0.256 秒 | 2921.3 / 2922.0 ms | 断开后约 0.6 ms 发出 `tts_failed`，随后以 `degraded=true` 结束文本回合 |
| 恢复回合 | 337,920 字节，5.280 秒 | 3048.5 / 3050.9 ms | 原实例上的新合成请求成功，语音无错误 |

服务端日志只有两次成功收到的 `POST /tts`，每轮一次。管线没有重试第一轮。两轮送给播放端的 PCM 哈希各自等于代理透传的上游字节，第一轮没有 PCM 在第二个请求发起后入队。Realtek 共 2 次首写和 3 次续写，均未报告下溢。该测试观察的是本机下行断流和设备写入，未测声学回环，也未关闭 TTS 进程模拟服务崩溃。复现脚本、事件/PCM 账本、两轮 WAV 和真实引擎日志位于 `work/studio_voice_gptsovits_disconnect/`。 [GPT-SoVITS 流接口](https://github.com/RVC-Boss/GPT-SoVITS/blob/main/api_v2.py)

#### HTTP 正常结束时的 WAV 完整性与恢复

2026-12-03 12:46 北京时间，在同一台 Windows 22631、CPython 3.10.0、aiohttp 3.11.11 上，用上节真实 GPT-SoVITS 的恢复录音回放。文件含 337,920 字节单声道 32 kHz PCM，SHA-256 为 `5a30a1882e8cf59136107c3cdb12bcb544c63596d906bf948cb146612da7099b`。本机的 `api_v2.py` 先发空 WAV 头（RIFF 长度 36、data 长度 0），再陆续发原始 PCM。回放服务据此构造流头，还构造了含奇数长度附加块的标准 RIFF 文件。测试使用真实 HTTP 回环、生产适配器和内存采样收集器，未发起 LLM 请求、重新合成或写入声卡。[GPT-SoVITS 流接口](https://github.com/RVC-Boss/GPT-SoVITS/blob/main/api_v2.py) · [Microsoft RIFF 块与对齐](https://learn.microsoft.com/en-us/windows/win32/xaudio2/resource-interchange-file-format--riff-)

| 同一音轨和包形，每种实现 12 次请求 | 修改前 | 修改后 |
| --- | --- | --- |
| 固定长度 WAV、api_v2 零长度流头 | 2/2 完整 | 2/2 完整 |
| 头部分片且包含 `JUNK`、`LIST`，或 `data` 后有附加块 | 前者在头部报错，后者多输出了 12 字节 | 2/2 输出的 PCM 与源哈希一致 |
| HTTP 正常结束，分别发送半个头、仅流头、半个尾采样、短于声明长度的 PCM | 4/4 静默结束 | 4/4 报合成错误，各保留 0、0、64、64 字节有效 PCM |
| 四种错误后，各发一次完整的新请求 | 4/4 完整 | 4/4 完整，未重新请求旧音频 |

在四种合法包形中，服务端发完一整个采样和下一个采样的首字节后，等待客户端交付音频才放行余下数据。新适配器四次都先交付了一个完整采样，最终输出均为 168,960 个采样。读取头部最多使用 64 KiB。对于长度未知的 api_v2 流，如果生成端恰好在完整采样后正常结束，接收方无法仅凭 WAV 判断原句是否说完。

另用仓库断流代理接入同一段回放，在确认内存输出接收第一轮的 16,384 字节后切断连接，第二轮从带附加块的完整 WAV 收到 337,920 字节。管线记下首轮 `tts_failed`，次轮恢复，代理两轮的音频哈希都与内存输出匹配。回放脚本、旧实现快照和逐请求账本在 `work/tts_wav_replay_dec03/`。合成测试波形的回归用例可用 `python -m pytest tests/test_gpt_sovits_wav.py tests/test_interaction_pipeline.py -q` 复跑。[流式解码测试](../tests/test_gpt_sovits_wav.py)

#### 从仓库复跑

准备外部 YAML、已运行的 GPT-SoVITS 服务和每个文件只有一句话的 16 kHz 单声道 16 位 PCM WAV。YAML 由工具独立读取，包含本地语音模型、参考音频与所需的 LLM 配置。密钥可沿用环境变量。参数 `--tts-url` 指向本次要测的实例。参数 `--device` 可显式选择 PortAudio 输出设备，省略时使用 YAML 或系统默认。报告记录输入文件名和哈希、模型与设备、时间线和首写统计，无需保存原始语音或模型对话正文。

```powershell
# $privateConfig、$ttsEndpoint 和各 WAV 为本机已有路径或地址。
.\.venv\Scripts\python.exe tools\bench_voice.py voice --config $privateConfig --tts-url $ttsEndpoint --mode both --wav sample1.wav sample2.wav sample3.wav sample4.wav --output work/voice_rerun.json
.\.venv\Scripts\python.exe tools\bench_voice.py disconnect --config $privateConfig --tts-url $ttsEndpoint --output work/tts_disconnect_rerun.json
```

`--mode both` 先按默认请求跑一遍，再开启非思考模式跑同样的输入；每份 WAV 每组各用一个模型回合。只跑一组可选 `default` 或 `fast`。如果只需用一个 WAV 冒烟并检查识别、TTS 和设备写入，用 `--mode default --fixed-reply "[B00]收到测试。"`，这不会发起付费请求。断流命令使用固定文本和临时回环代理，不启动也不关闭上游服务。选择带真实 GPT-SoVITS 的端点，才能复验真实引擎恢复。 [复跑工具](../tools/bench_voice.py)

新入口用一条合成 WAV 通过实际 VAD、faster-whisper、固定文本、GPT-SoVITS 和 Realtek 冒烟。再用同一 TTS 实例验证断流选项，首轮转发 16,384 字节后断开，次轮完成 134,400 字节 PCM，哈希和回合隔离校验通过。两个命令均无付费模型调用。输出记录为 `work/bench_voice_cli_smoke/voice.json` 和 `work/bench_voice_cli_smoke/disconnect.json`。

### 词表和服务端约束

用 DeepSeek-V4.1-Flash 官方 `tokenizer.json` 对控制头独立编码，关闭自动添加特殊 token。同时让上述真实模型逐字复述每个控制头，6/6 次原样返回。每个控制头测一次；表内输出计数来自服务端 usage。「非推理」为输出计数减去已报告的推理计数。它和本地对可见文本的分词数有时相差 1，接口没有进一步拆分。[官方词表](https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash/blob/main/tokenizer.json)

| 控制头 | 词表 token | API 输入 | API 输出 | 其中推理 | 非推理 |
| --- | ---: | ---: | ---: | ---: | ---: |
| `[3]` | 3 | 47 | 25 | 21 | 4 |
| `[B03]` | 3 | 48 | 22 | 19 | 3 |
| `[reassure]` | 5 | 49 | 27 | 22 | 5 |
| `[REASSURE]` | 6 | 50 | 114 | 107 | 7 |
| `[listen]` | 3 | 47 | 19 | 16 | 3 |
| `[H8,N]` | 4 | 49 | 24 | 20 | 4 |

对同一个只允许 `{"behavior":"B03"}` 的工具，交替提交 `strict:false` 和 `strict:true`。两组各 3/3 次通过本地校验，非流式完整请求的中位数分别为 1952.4 ms 和 1993.5 ms。另一次 `response_format=json_schema` 严格请求返回 HTTP 200，内容符合 schema，用时 2118.7 ms。路由接收这些参数且样本均合法；观测接口没有提供底层 grammar 或 token 屏蔽轨迹。测试仍依赖本地校验。独立词表的 SHA-256 为 `c90dfa01249db1be4245780a052ede752e1361c612ac6d08e2bdada7d599476b`。复现用 `tools/bench_interaction.py --llm-config 私有配置.yaml --probe-tokenizer tokenizer.json --output work/probes_rerun.json`，原始样本在 `work/interaction_dec03/probes.json`。[上游工具调用与 strict 模式](https://api-docs.deepseek.com/guides/tool_calls/)

## Minecraft 状态快照与进度查询（2026-11-27）

### Bridge 地下出口观察

在 Windows i9-14900HX 上使用 Node 22.23.4、`--jitless` 和 CPU 亲和掩码 `0xFF000000`。同一进程分别加载提交 `ddc7205` 和工作区版本的 `createObservation`，各自在相同内容的 Java 1.21.1 Prismarine 内存区块上执行。角色站在 (8.5, 62, 8.5)，地板在 Y=61。地下场景在 Y=87 加一层石顶，岩层场景另在 Y=65–86 填石。每个场景先核对两个完整快照一致，两版各预热 35 次，随后交替调换执行顺序，各测 11 批、每批 120 次。耗时取 11 个批次单次平均值的中位数。

| 地形 | 基线 ms/快照 | 本次 ms/快照 | 完整方块读取次数（基线 → 本次） | 类型索引读取次数（基线 → 本次） |
| --- | ---: | ---: | ---: | ---: |
| 地下空腔 | 1.401 | 0.212 | 242 → 7 | 0 → 120 |
| 地下岩层 | 0.623 | 0.223 | 132 → 7 | 0 → 120 |
| 露天地表 | 0.135 | 0.140 | 22 → 22 | 0 → 0 |

地下扫描先按类型筛出可能有支撑的落脚点，再读取完整方块验证碰撞、头部空间与天光。露天地表继续使用原有的提前返回路径。运行脚本与逐批样本保存在 `work/nov27_observation_bench/compare.cjs` 和 `work/nov27_observation_bench/result.json`。这组数据衡量本地观察函数，测试期间未运行 Minecraft 服务端、LLM 或 TTS。

### Core 运行进度查询

使用同机 Windows build 22631、CPython 3.10.0、SQLite 3.35.5。以 SQLite backup 从封存的 `work/live_adaptive_20261122/nov27_wood_1113/core/data/tasks.db` 创建两份独立的磁盘副本，分别执行 `ddc7205` 和本次实现，后者先运行初始化建立局部索引。两版返回值一致。每个方法预热 10 次，随后在同一进程用 `perf_counter_ns` 测量 101 对样本并交替调换顺序。表内为单次调用耗时的中位数。

| 存档任务 | 历史记录 / 目标完成事件 | 目标状态 JSON 字节 | 完成事件查询 ms（基线 → 本次） | RunManager.status ms（基线 → 本次） |
| --- | ---: | ---: | ---: | ---: |
| S3，任务 4 | 573 / 6 | 305798 | 2.3930 → 0.0834 | 6.7368 → 3.2617 |
| S4，任务 5 | 748 / 0 | 390306 | 3.5662 → 0.0759 | 7.5075 → 3.7291 |

复现脚本与原始纳秒样本分别在 `work/task_store_20261127/measure.py` 和 `work/task_store_20261127/measurements.json`。本组只调用本地查询，未启动 Minecraft、LLM 或 TTS。

### Studio 阶段面板轮询

在上述 S3、S4 存档的 SQLite 副本上，用同一份角色观察请求默认 `GET /api/run/status` 和 Studio 的 `?view=studio`。两端均走本机 aiohttp HTTP 服务，每个视图预热 10 次，再交替请求 101 对。字节数是未压缩的实际响应正文，耗时从客户端发起 GET 到读完整个正文。用 Chromium 运行仓库中的 Studio，逐项比较阶段面板文字及启动、续跑、停止按钮的可用状态，两份存档的新旧视图显示一致。

| 存档 | 完整响应（字节） | Studio 响应（字节） | 本机 HTTP 中位耗时（完整 → Studio） |
| --- | ---: | ---: | ---: |
| S3，任务 4 | 322466 | 477 | 7.209 → 3.344 ms |
| S4，任务 5 | 412995 | 489 | 8.851 → 4.340 ms |

Studio 每 1.5 秒读取一次阶段面板，另一个每 3 秒的引擎状态请求现在只读取该面板用到的引擎信息。上表只计阶段面板请求。此测试未启动 Minecraft、LLM 或 TTS。复现脚本与样本为 `work/task_store_20261127/studio_response.py` 和同目录 `studio_response.json`。

### Core 阶段观察验收与 SQLite 提交

使用上述 S3、S4 存档，两份磁盘副本都已建索引，并使用相同的完成事件查询实现。基准将任务恢复为 active，向 `GoalSupervisor.run` 中的观察验收代码重复传入同一份末次观察。计时覆盖验收判断和 SQLite 提交，两版各预热 10 次，再交替测量 101 对样本。两版返回的完成状态和原因一致，持久化的目标状态仅更新时间戳有差异。

| 存档任务 | 每轮提交次数（基线 → 本次） | 基线中位数 ms | 本次中位数 ms |
| --- | ---: | ---: | ---: |
| S3，任务 4 | 2 → 1 | 35.3091 | 17.5224 |
| S4，任务 5 | 2 → 1 | 46.8555 | 23.8199 |

本次计时在派发、网络调用和等待之前结束，未启动 Minecraft、LLM 或 TTS。复现脚本与逐次样本保存在 `work/task_store_20261127/measure_observation.py` 和 `work/task_store_20261127/observation_measurements.json`。

### 普通生存中的策略决策与并发背包查询

2026-11-27 在本机运行无头 Paper 1.21.1、Temurin 21.0.12.1 和 Node 22.23.4（`--jitless`，进程亲和掩码 `0xFF000000`）。S0 从种子 `20261022` 的全新普通难度生存世界开始，关闭 LLM，使用静音 TTS。采木动作 `37b6c2bcae4f` 执行时，通过 Core 的动作仲裁器发起背包查询。查询返回空背包，提交前、回执内和返回后的执行器记录均为同一采木动作。随后角色收获 5 块橡木原木，7 个动作后持有工作台和木镐，S0 验收通过，生命值为 20。记录保存在 `work/live_adaptive_20261122/nov27_body_ci_s0/result.json`。

S2 使用先前普通生存存档 `nov27_full_1145` 的副本，新建独立的自适应预算任务。起点在白天的干地，生命值 17、饥饿值 12，背包里有 3 块白色羊毛、4 块羊肉和 16 块泥土。角色实际搜索 64 格后报告找不到树。Core 在准备扩大到 128 格时请求策略，回环 HTTP 测试服务从继续搜索、换区采木和先吃东西中选择了 `relocate_wood`。该服务返回带有本次决策 ID 的固定 JSON，响应前人为等待 300 ms。角色沿干地从 (139.35, 64, 225.35) 走到 (156.41, 64, 225.50)，水平移动 17.1 格，SQLite 记录动作成功。专项运行在核实换区后停止，S2 的阶段验收仍待完成。

| 实机观察点 | 背包查询往返时间 | 回执中观察到的状态 |
| --- | ---: | --- |
| 入服后首次 64 格采木搜索期间提交 | 4,208.15 ms | 搜索已结束，查询返回完整背包 |
| 第一次重大决策等待回复期间提交 | 44.10 ms | HTTP 测试服务仍在处理同一决策请求 |
| 换区途中提交 | 550.92 ms | 查询前、回执内和返回后均为同一换区动作 `a6ec65aa384c` |

用 `perf_counter` 测量从提交 `inventory` 到收到 Core 动作结果的间隔，每行各一次。首次查询处于入服区块加载期，Bridge 先写出采木失败日志，约 2.5 秒后写出查询成功日志。换区到达后又出现一次同样的策略请求，两次请求依据相同，中间没有新的采木搜索。这轮记录用于追查启动时查询延迟和重复决策。S0、S2 均正常保存，Java 退出码为 0。S2 的原始查询、决策和移动记录位于 `work/live_adaptive_20261122/nov27_brain_ci_wood2/result.json`，同目录保存 `bridge.log`、`paper.log` 和 `core/data/tasks.db`。

修复重复决策后，用同一源存档和 HTTP 测试服务重新运行 S2，同时采集 Bridge 的 V8 CPU profile。真实 64 格搜索失败回执 `6b72da8eff77` 对应一次模型请求，决策记录包含一次本地方法失败及其动作 ID，`prefetched=false`。角色再次走了 17.1 格，随后在新位置开始 128 格采木，直到确认新采集动作仍在执行时，模型请求总数始终为 1。

| 修复后的观察点 | 背包查询往返时间 | 查询回执 |
| --- | ---: | --- |
| 首次 64 格搜索期间提交 | 335.06 ms | 搜索已结束 |
| 决策等待回复期间提交 | 56.02 ms | 决策请求仍打开 |
| 换区途中提交 | 71.85 ms | 换区动作仍在执行 |
| 换区后 128 格搜索期间提交 | 345.80 ms | 采木动作 `7386ad47f352` 仍在执行 |

两次运行的初始查询由 Core 观察到活跃动作后触发，提交时刻受首次入服状态报文到达时间影响。这次 64 格采木从 Bridge 启动动作到返回失败历时约 4.1 秒；表中的 335.06 ms 只计查询提交后的时间。各阶段均为单次样本。实机和决策回执位于 `work/live_adaptive_20261122/nov27_brain_ci_wood3/result.json`，同目录的 `cpu/` 保留约每 2.5 秒一份的原始采样。

将周边资源站点、工作台和要塞门框观察改为按观察半径筛选方块后，再从同一存档和物品状态启动 S2。角色再次根据一条失败回执换区一次，接着开始 128 格采木。64 格搜索从启动到失败约 120 ms，轮询未捕获可提交背包查询的窗口。等待决策时一次查询用时 5.46 ms，换区过程中用时 53.54 ms，换区后的第一次采木查询用时 49.31 ms。随后每次查询返回后间隔 500 ms，共测两组。

| 背包查询条件 | 五次往返耗时（ms） | 中位数（ms） |
| --- | --- | ---: |
| 128 格采木过程中，五次回执都显示同一采木动作 | 49.74、3.21、3.65、13.43、3.65 | 3.65 |
| 主动暂停目标后，五次回执均显示执行器空闲 | 3.33、3.41、3.69、3.45、18.75 | 3.45 |

以两次剖析中首次实际启动采木为起点，比较随后 4.124 秒内的 V8 样本。按采样间隔加权、包含子调用，快照函数 `buildStateObservation` 由约 1098 ms 降至 18 ms。旧快照中的 `bot.findBlocks` 约 1086 ms，新快照中的 `findObservedBlocks` 约 9 ms。同一窗口内处理 Minecraft 数据包的 `serializer._transform` 由约 2607 ms 变为 2829 ms。两次运行在窗口内实际执行的动作和收到的数据包有所不同。首次入服协议处理仍占用较多 Bridge 执行时间。最新查询、日志和原始 CPU 记录位于 `work/live_adaptive_20261122/nov27_brain_ci_wood4/`，模型仍为上述本地 HTTP 测试服务。

S4 从普通生存存档 `nov27_resume_1052` 的副本启动。两次 64 格采木分别遇到两棵走不到的树，角色继续尝试路径时就发出了策略预取请求。请求中的来源动作 ID 与当时仍在执行的采木动作相同，等待两次回复时的背包查询分别为 36.65 ms 和 23.50 ms。第二次预取匹配了正式决策点，本地 HTTP 测试服务仍在模拟 300 ms 回复延迟。决策记录为 `prefetched=true`、`source=local`、`choice=continue_task`，角色直接开始 128 格采木。该次专项验证结束时 S4 仍在进行。原始动作和策略记录位于 `work/live_adaptive_20261122/nov27_brain_ci_canopy_s4/result.json` 与同目录 `core/data/tasks.db`。

## 1. 环境

| 项 | 值 |
| --- | --- |
| 机器 | ASUS TUF Gaming F16，Windows |
| CPU | Intel Core i9-14900HX，24 核 32 线程 |
| GPU | NVIDIA RTX 4060 Laptop，8188 MiB，驱动 610.62 |
| 内存 | 32 GB |
| Python | 3.10.0（Core），3.9.13（GPT-SoVITS 运行包） |
| torch | 2.0.0+cu118（GPT-SoVITS），2.4.1+cpu（转换工具） |
| TTS | GPT-SoVITS v2pro-20250604，`xiaote` 权重，`cuda`，`is_half: true` |
| 识别 | faster-whisper 1.1.1，small，int8，CPU |
| 音频输出 | Realtek 扬声器，48 kHz，`sounddevice` |

## 2. TTS 原始流式延迟

请求：`POST /tts`，`streaming_mode=true`，`media_type=wav`，参考音频 `xiaote.wav`。

| 场景 | 首字节 | 总耗时 | 音频时长 | RTF |
| --- | --- | --- | --- | --- |
| 冷启动（首次请求） | 7470.5 ms | 7623.1 ms | 5.34 s | 1.428 |
| 预热后 | 2388.2 ms | 2526.3 ms | 5.30 s | 0.477 |
| 预热后（重复） | 2471.3 ms | 2615.1 ms | 5.50 s | 0.475 |

说明：`cut0` 时首字节要等整句合成完；`cut5` 会在标点处分块。

同一段两句话文本的切分方式对比：

| 切分 | 首字节 | 总耗时 |
| --- | --- | --- |
| `cut0` | 3073.2 ms | 3210.1 ms |
| `cut5` | 1173.0 ms | 3619.4 ms |
| `cut5`（重复） | 1427.1 ms | 4240.2 ms |

## 3. 端到端语音管线

条件：5 轮连续对话；LLM 为 `tools/dev_llm_server.py`（每 2 字间隔 20 ms 的本地 SSE）；TTS 为真实 GPT-SoVITS；输出为真实扬声器；每轮文本相同，回复约 60 字。

| 指标 | p50 | p90 | 最小值 | 最大值 |
| --- | --- | --- | --- | --- |
| LLM 首 token | 1.5 ms | 1.7 ms | 1.3 ms | 1.8 ms |
| 首个可朗读句子 | 67.2 ms | 67.5 ms | 58.9 ms | 67.6 ms |
| TTS 首段音频 | 725.8 ms | 827.0 ms | 400.6 ms | 894.1 ms |
| 首次可听 | 964.1 ms | 1285.4 ms | 681.2 ms | 1438.1 ms |

逐轮首次可听：790.4、1438.1、964.1、1056.3、681.2 ms。

同条件复测（代码加入后台动作通道后再跑 5 轮）：

| 指标 | p50 | p90 | 最小值 | 最大值 |
| --- | --- | --- | --- | --- |
| LLM 首 token | 1.4 ms | 2.0 ms | 1.0 ms | 2.3 ms |
| 首个可朗读句子 | 63.1 ms | 68.1 ms | 59.1 ms | 68.7 ms |
| TTS 首段音频 | 888.9 ms | 1161.9 ms | 755.9 ms | 1343.5 ms |
| 首次可听 | 1173.5 ms | 1500.8 ms | 951.9 ms | 1562.0 ms |

两次五轮测试的首次可听中位数分别为 964.1 ms 与 1173.5 ms，差异来自 TTS 单次请求的抖动（400-1343 ms），不是管线结构变化。

解读：

- 语音结束到开始播放的链路开销约 1 秒，其中 TTS 首段占 0.7 秒左右。
- 本地测试 LLM 的首 token 只有 1.5 ms；实际模型与网络会增加额外时间。OpenCode Go 的 `deepseek-v4.1-flash` 数据见第 5 节；直接调用官方 DeepSeek API 的结果未测。
- 每个短句单独请求 TTS 时存在约 0.4-0.9 秒的固定开销；首句越短，出声越早。

## 4. 语音识别

| 场景 | 耗时 | 音频时长 | RTF |
| --- | --- | --- | --- |
| 模型加载 | 12.16 s | — | — |
| 识别第 1 次 | 2863.3 ms | 9.88 s | 0.290 |
| 识别第 2 次 | 2605.2 ms | 9.88 s | 0.264 |
| 识别第 3 次 | 2576.0 ms | 9.88 s | 0.261 |

识别文本与参考音频内容一致（中文，无标点）。对 3 秒左右的日常短句，识别约 0.8 秒；加上 640 ms 的最短静音判定，语音结束到最终文本约 1.4 秒。

## 5. 真实 LLM（OpenCode Go）

条件：经 OpenCode Go 订阅路由 `https://opencode.ai/inference/go/openai/v1` 调用模型 `deepseek-v4.1-flash`，请求头包含 `x-opencode-session`；3 轮，真实 GPT-SoVITS 与扬声器。这不是直接调用官方 DeepSeek API 的测量。

| 指标 | p50 | p90 | 最小值 | 最大值 |
| --- | --- | --- | --- | --- |
| LLM 首 token | 2594.7 ms | 2881.4 ms | 1710.7 ms | 2953.1 ms |
| 首个可朗读句子 | 2781.6 ms | 2919.0 ms | 1990.8 ms | 2953.4 ms |
| TTS 首段音频 | 1141.3 ms | 1548.5 ms | 915.5 ms | 1650.3 ms |
| 首次可听 | 3870.7 ms | 4322.1 ms | 3134.9 ms | 4434.9 ms |

逐轮首次可听：3870.7、4434.9、3134.9 ms。同一份代码在本地测试 LLM 下是 964–1173 ms，两者之差主要来自真实网络与模型首 token（1.7–3.0 秒）。

加载工具定义后，真实模型在游戏内聊天「沃心，帮我挖三块泥土」时返回 `collect_blocks` 调用，桥接执行并回报「挖到 3 个 泥土」；该轮语音为「好的，我这就去。」与「好了，挖到 3 个 泥土。」，动作开始 3489 ms，动作完成约 10 秒。

## 6. Minecraft 端到端

环境：Paper 1.21.1 build 133，Temurin JRE 21.0.12.1，`online-mode=false`，视距 4；桥接机器人 `Voxkin`，测试玩家 `Steve`；LLM 为本地测试服务，TTS 为真实 GPT-SoVITS，音频输出为扬声器。

| 轮次 | 玩家消息 | 首次可听 | 动作开始 | 动作完成 | 结果 |
| --- | --- | --- | --- | --- | --- |
| 1 | `ACTION 去砍点木头` | 1219.0 ms | 156.8 ms | — | 失败：32 格内没有 `oak_log`，桥接如实返回 |
| 2 | `ACTION 去挖点泥土` | 975.5 ms | 151.7 ms | — | 桥接日志：挖到 3 个 `dirt` |
| 3 | `ACTION 去挖点泥土` | 1494.5 ms | 150.8 ms | 6108.1 ms | 指标中 `t8` 完整，桥接日志：挖到 3 个 `dirt` |

观察：

- 语音回合在动作开始后 1 秒内已经出声，动作持续约 6 秒，期间语音通道没有等待。
- 动作失败会以 `action_errors` 记录，`t8` 不会写入。
- 动作完成时间通过 `MetricsStore.update` 回填到同一 `request_id` 的记录。
- mineflayer 在 1.21.1 上对部分物品包报 `PartialReadError`（`ArmorTrimMaterial`），不影响连接与动作执行。

## 7. WebSocket 音频与记忆

音频推送：用真实 TTS 合成一句回复，客户端通过 `/ws/audio` 接收。

| 指标 | 结果 |
| --- | --- |
| 二进制总字节 | 412160 |
| 折算时长 | 6.44 秒（32 kHz、单声道、16 位） |
| 分块数 | 4 |
| 与语音时长的比例 | 1.0（字节数与音频时长一致） |

记忆压缩：连续 4 轮真实对话（8 条消息）后，等待 10 秒空闲，数据库从 8 条消息、1 条摘要增长到 16 条消息、2 条摘要。4 轮对话的首次可听分别为 3076.8、3928.6、3070.8、5313.9 ms，摘要没有占用对话请求。

## 8. 麦克风对话

条件：Realtek 麦克风阵列，输入增益 4；用扬声器播放 3.5 秒的问题音频模拟玩家说话；真实模型与 GPT-SoVITS。

| 指标 | 结果 |
| --- | --- |
| 识别文本 | 沃西，你能听到我说话吗（“沃心”被听成“沃西”） |
| 识别耗时 | 1957.2 ms |
| 首次可听 | 4541.6 ms |
| 回复 | 能听到，这回清楚多了，没有回音了…… |

第二次用 Studio 的麦克风面板启停（`POST /api/mic/start`，播放问题音频）：识别文本「沃辛,你能听到我说话吗?」，识别耗时 1577.3 ms，回复「听到了，还是把名字念得有点偏，不过没关系，我知道你在叫我。」，文本与音频都正常返回。

回声处理：修复前，音箱播放的回复会被麦克风再次识别并触发新回合，形成连续自问自答。加入「实际播放状态 + 播放结束后的冷却」后，同一测试只产生一轮回复。冷却时间最初为 0.9 秒，实测仍有尾部音频被收进去，当前默认 1.5 秒。

## 9. 语音快路与缓存的结构自检

条件：`scripts/latency_scenarios.py`，脚本化模型与等幅 PCM 替身；无真实网络、无真实 TTS、无真实服务器。

| 场景 | 确认语来源 | 合成调用 | 动作 | 音频块 | 缺失观测点 |
| --- | --- | --- | --- | --- | --- |
| `cache_miss` | dynamic | 3 | 1 | 6 | 无 |
| `cache_hit` | cache | 2 | 1 | 5 | 无 |
| `action_success` | cache | 2 | 1 | 5 | 无 |
| `action_failure` | cache | 2 | 1 | 5 | 无 |
| `stop` | dynamic | 3 | 1 | 6 | 无 |
| `tts_unavailable` | cache | 2 | 1 | 1 | 无 |

这张表只能证明结构，不能当延迟结论：

- `cache_hit` 的合成调用比 `cache_miss` 少一次，差额正好是确认语本身，说明缓存命中时确认语不经过 TTS。
- `tts_unavailable` 仍然有 1 个音频块，确认语来自缓存；动态部分如实降级，整轮没有崩。
- 六种场景的观测点都齐全，缺一个观测点脚本就以非零码退出。
- 合成场景里的毫秒数不可信：Windows 事件循环的定时粒度会把 5 毫秒等待压成零点几毫秒，所以脚本刻意不制造真实延时，只看顺序与调用次数。

缓存命中时的首音延迟、真实 TTS 下的缓存收益、真实扬声器的可听延迟都还没有测量，见下一节的未测量项。

## 10. 未测量的部分

- 官方 DeepSeek API 直连的首 token 与网络往返：未测；当时没有官方接口的可用凭据/费用授权。第 5 节已记录经 OpenCode Go 订阅路由调用 `deepseek-v4.1-flash` 的真实模型测量，两种 provider route 不混为一项结果。
- 游戏内 Mod 播放：没有运行 Minecraft 客户端，空间音效与端到端时间未测。
- 真人对着麦克风实时说话：当前用扬声器回放问题音频驱动采集链路，未做真人实时说话测量。
- 多人空间音频、YSM 联动：未实现。
- 旧系统 60-120 秒的原始测量：来自用户描述，本仓库没有复现。
- 语音快路（本地意图 + 缓存确认语）的真实首音延迟：未测量。缓存已在 `work/voice_cache/` 生成时才能测，当前仓库没有带缓存的真实运行记录。
- 缓存命中相对动态合成的真实收益：未测量。

## 11. 复现

```powershell
# 终端 A：本地测试 LLM
.\.venv\Scripts\python.exe tools\dev_llm_server.py --port 8799 --delay-ms 20

# 终端 B：GPT-SoVITS
cd work\gpt_sovits_full\GPTheresaV3.2\GPT-SoVITS-v2pro-20250604
runtime\python.exe api_v2.py -a 127.0.0.1 -p 9880 -c GPT_SoVITS\configs\tts_infer.yaml

# 终端 C：基准
cd D:\AI-Workspace\Voxkin
.\.venv\Scripts\python.exe -m voxkin bench --turns 5 --json work\bench.json

# 语音快路与缓存的结构自检（不访问外网）
.\.venv\Scripts\python.exe scripts\latency_scenarios.py --json work\latency_scenarios.json

# 生成确认语缓存（需要终端 B 的 GPT-SoVITS 在跑）
.\.venv\Scripts\python.exe scripts\build_voice_cache.py
```

## 12. Paraformer 流式 STT 同音频回放（2026-10-26）

这是一项独立 STT 研究，不调用 LLM，也未接入 Voxkin 的生产 STT 适配器。Paraformer 使用 FunASR v1.4.16、固定权重 `apache-2.0-20260804`，在单独的 Python 3.9.13 / torch 2.0.0+cu118 环境测量；CPU 固定 4 线程。硬件为 i9-14900HX、32 GB RAM、RTX 4060 Laptop 8,188 MiB（driver 610.62）。

输入来自带人工参考文本的 Google FLEURS `cmn_hans_cn/validation` 真人朗读 WAV，而非现场麦克风录音：row 87 短句 3.66 秒、row 11 中英 WiFi 混合句 5.58 秒、row 295 长句 27.72 秒。每个样本各重复 3 次，并按 600 ms 节奏提供 16 kHz 单声道 float32 音频块。表中 Paraformer RTF 仅计模型调用耗时除以音频长度；首非空文本从回放开始计，包含等待音频块到达。末块时间为最后有效音频尾部到 final 模型调用结束。

| 样本 | Paraformer CUDA：RTF / 首非空 / 末块尾延迟 / CER | Paraformer CPU：RTF / 首非空 / 末块尾延迟 / CER | Faster-whisper small：整段耗时 / RTF / CER |
| --- | --- | --- | --- |
| 短句 3.66 s | 0.126 / 1.266 s / 59 ms / 0.000 | 0.240 / 1.349 s / 173 ms / 0.000 | 1.460 s / 0.399 / 0.000 |
| 中英 WiFi 句 5.58 s | 0.105 / 1.901 s / 71 ms / 0.143 | 0.194 / 1.922 s / 123 ms / 0.143 | 1.386 s / 0.248 / 0.000 |
| 长句 27.72 s | 0.106 / 3.677 s / 87 ms / 0.224 | 0.215 / 3.761 s / 134 ms / 0.224 | 2.546 s / 0.092 / 0.035 |

所有 CER 均按去空白/标点、英文小写后计算。WiFi 句漏掉 `W`；长句错误包括将年份和数值写成汉字数字，另有“戴维→代为”“人质→认质”。仅对该长句做样本特定的中文数字到阿拉伯数字归一后，Paraformer CER 为 0.035；这不是通用评分。三个样本无法代表一般识别准确率。

Faster-whisper 对照为同一音频的整段离线调用（CPU/int8/4线程、`language=zh`、`beam_size=1`、VAD off），之后做 OpenCC 简体归一并算 CER。该接口不产生流式 partial，必须等待完整录音后调用，因此整段 RTF 与 Paraformer 首增量时间不是同一指标。Voxkin VAD 单独校准的数字零值静音端点为 640 ms；此值未包含在 Paraformer 的首增量/模型时间内。未做真实麦克风、背景噪声或多人并发测试。

GPU 模型峰值 allocated 显存约 874 MiB，整卡采样峰值 2,146 MiB（含桌面/后台），未 OOM。数据、逐块时序、识别文本、CER 计算方式、快照校验、环境快照和复现命令见 [研究报告](research/PARAFORMER_STREAMING_20261026.md)。主要 raw JSON：`work/stt_paraformer_20261026/results/paraformer_gpu_realtime.json`、`paraformer_cpu_realtime.json`、`faster_whisper_cpu_compare.json`、`faster_whisper_cpu_compare_simplified.json`、`vad_endpoint_calibrated_realtime.json`。

## 13. Qwen3-TTS-GGUF 隔离 PCM 探针（2026-10-26）

这不是 Voxkin 正式适配器或扬声器延迟测试。环境为 Windows 11、RTX 4060 Laptop 8,188 MiB、32 GB RAM、独立 CPython 3.14.0rc2 / torch 2.14.1+cpu venv。上游发布页没有可校验的预导出模型 ZIP；本次 Talker Q5_K 与 Predictor Q8_0 由官方 Qwen 1.7B Base 固定 revision `fd4b254389122332181a7c3db7f27e918eec64e3` 在上游提交 `74feb581bc8cefb835fc608107e857036d7580a1` 导出。GGUF 走 llama.cpp b10621 Vulkan，ONNX decoder 走 CPUExecutionProvider。DirectML decoder 在 `Reshape` 节点失败。没有修改 Voxkin `.venv` 或 `src/voxkin/tts`。

文本固定 seed，每个新进程执行 engine/stream/voice 初始化；warmset 在同一 engine/stream/reference voice 上先合成预热文本，然后每条正式文本生成 3 次。合成时间从 `clone()` 调用到完整 WAV 完成；首 PCM 是第一个含非零值的 decoder PCM 块到达时间，不是首 token，也不是声卡/扬声器输出时间。

| 用例 | WAV 时长 | Warmset 中位生成耗时（范围） | 中位 RTF | 首 PCM 中位（范围） |
| --- | ---: | ---: | ---: | ---: |
| 短句 `好的，我这就去。` | 2.72 s | 1.841 s（1.812–1.842） | 0.677 | 0.645 s（0.617–0.661） |
| 长句 | 9.04 s | 6.598 s（6.587–6.710） | 0.730 | 0.691 s（0.641–0.716） |
| 游戏领域句 | 5.44 s | 4.007 s（3.947–4.150） | 0.737 | 0.766 s（0.695–0.774） |

新进程短句第一次成功运行用时 6.533 s、首 PCM 5.154 s、RTF 2.402；warmset 后另起新进程短句用时 1.978 s、首 PCM 0.892 s、RTF 0.727。原因未核实，不能将两者差异归因于某个算子或缓存。新进程长句用时 6.164 s、首 PCM 0.877 s、RTF 0.682，但首 PCM 块 RMS 只有 0.000284；不能把它称为可听首音。实际播放设备与 Voxkin AudioSink 均未参与。

进程峰值 Working Set 3.52 GB、Private Usage 5.28 GB；`nvidia-smi` 采样到整卡峰值 2,358/8,188 MiB（包含桌面/后台进程），未发生 OOM。上游 API 同步返回完整 `TTSResult`；内部每 12 个 codec code 调用一次 decoder，但不提供增量文本输入或已验证的协作式取消。Python 3.14 与 Core Python 3.10 不兼容，若继续集成需要独立 worker/subprocess 方案与取消/PCM 队列验证。未进行主观音质评分。

逐轮指标、模型与导出文件 SHA-256、WAV 与 GPU CSV 路径、DirectML 失败摘要和源码核对见 [Qwen3-TTS-GGUF 本机评估](research/QWEN3_TTS_GGUF_20261026.md)。主要原始记录：`work/tts_qwen3_20261026/results/run_cold_short.json`、`run_cold_long.json`、`run_warm_warmset.json`、`postwarm-short-process/run_cold_short.json`；GPU 采样：`work/tts_qwen3_20261026/results/gpu_warm_set.csv` 与同目录冷启动 CSV。

### Qwen3-TTS 语气指令样音（2026-12-03）

从本机向官方托管的 Qwen3-TTS Demo 提交两次真实合成。模型选 1.7B CustomVoice，两次均用 Vivian 普通话朗读「我找到回家的路了，我们一起走吧。」，改变语气和语速指令。两份返回都通过 24 kHz、单声道、16-bit PCM 和 SHA-256 校验。[官方演示](https://huggingface.co/spaces/Qwen/Qwen3-TTS) · [模型卡](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice)

| 指令 | 音频时长 | 平均电平 | 提交至完整 WAV 写入 |
| --- | ---: | ---: | ---: |
| 平静、温柔、慢说 | 4.00 s | −15.46 dBFS | 7.95 s |
| 开心、兴奋、抑扬顿挫 | 2.40 s | −15.43 dBFS | 8.26 s |

耗时包含远端排队、合成和客户端下载。演示未固定随机种子，两条样音供试听，表格只报告听得到的信号时长和电平。原始 WAV 和指标在 `work/qwen_emotion_20261203/official-demo/`。玩家版当前使用本机 GPT-SoVITS。

## 14. GoalSupervisor 实机阶段运行与受控抢占观测（2026-10-26–27）

本节记录 Paper 隔离世界里的阶段完成/阻断用时和受控路径，不是语音、LLM、TTS 或 STT 性能基准。S0/S1、r14、r15、r16、r17、r18b、r20、r22、r23、r24 均直接调用阶段运行接口，没有发起 LLM 请求。r05 由 `fault_injection.py` 直接调用 `/api/run/start`，隔离配置没有 API key、LLM base URL 指向不可达的 `127.0.0.1:1/v1`，且 TTS 设为 `silent`，没有调用 LLM 或 TTS。

| 运行 | Paper 场景 | 阶段时间 | 结果 | 记录 |
| --- | --- | --- | --- | --- |
| r11 | Normal 难度，S0→S1 链式回归，单次 | S0 48.5 s；S1 89.0 s；全链 137.5 s | S0、S1 均 5/5，`stage_complete=true` | `work/refactor_validation_20261026/r11_s0_s1_result.json`、`r11_s0_s1_console.jsonl` |
| r12 | Normal 难度，S0→S1 链式回归，单次 | S0 42.5 s；S1 80.7 s；全链 123.2 s | S0、S1 均 5/5，`stage_complete=true`；S1 两个 stale-observation 准入拒绝各被记录一次，`admission_retries` 终值为 0 | `work/refactor_validation_20261026/r12_s0_s1_result.json`、`r12_s0_s1_console.jsonl` |
| r14 | Normal 难度，同一新鲜隔离世界 S0→S1→S2；runner 启动时设置 `time set day`，阶段内未强制设夜，无天气/库存/地形注入 | S0 52.6 s；S1 94.8 s；S2 运行 502.8 s 后断连；全链 650.2 s | S0、S1 均 5/5；S2 未完成，`shear_sheep` 搜索期间 Bridge 断连。阶段时间是实机运行时长，不是 LLM/语音延迟 | `work/refactor_validation_20261026/r14_natural_s2_result.json`、`r14_natural_s2_console.jsonl`、`r14_s2_disconnect_snapshot.json` |
| r15 | 受控库存夹具 S2，白天存活场景；只注入物品，不预放床/庇护所 | 阶段计时 32.1 s，包含库存注入与 Bridge 状态确认；GoalSupervisor 从启动到阻断约 27.3 s | `craft_bed` 成功，`make_shelter` 40/40 且 sealed/inside；玩家站在床脚目标格 `(9,75,68)`，Bridge 记录 3 次服务端拒放及 1 次 stale-observation admission rejection，最终 `budget_method_attempts` 阻断。没有睡眠/夜间验收 | `work/refactor_validation_20261026/r15_controlled_inventory_s2_result.json`、`r15_controlled_inventory_s2_console.jsonl`、`refactor_validation_20261026_r15_controlled_inventory_s2_fixture.jsonl` |
| r16 | 两个受控库存夹具 S2 目标；任务 1 仅注入物品，任务 2 另设夜间条件 | 两任务链 213.9 s；任务 1 阶段计时 44.8 s（含夹具注入）；任务 2 运行 169.1 s（含 RCON 夜间设置与等待） | 任务 1 `stage_complete=true`，床/封闭庇护所成功；任务 2 `night_required=true`，程序未确认睡眠/时间推进，`sleep_confirmed=false`。之后观察到白天，不据此断定服务器未睡。Node 22 在等待下一夜时以 `0xC0000005` 清理前退出，无 fatal stack | `work/refactor_validation_20261026/r16_controlled_inventory_s2_result.json`、`r16_controlled_inventory_s2_console.jsonl`、`r16_night_failure_snapshot.json` |
| r17 | 两个受控库存夹具 S2 目标；Node 24.19.0，任务 1 仅注入物品，任务 2 另设新夜间条件 | 两任务链 59.5 s；任务 1 阶段计时 49.2 s（含 POST 前夹具注入/观察）；任务 2 10.3 s（含夜间注入和新鲜状态确认） | 两任务均 `done/stage_complete=true`。任务 1 床合成、40/40 sealed/inside 庇护所和床位放置成功；任务 2 `night_required=true`，`sleep_confirmed=true`，睡眠后观察到白天。不是自然采矿或多夜生存；Node 24 进程在 stop cleanup 后退出，不是崩溃 | `work/refactor_validation_20261026/r17_controlled_inventory_s2_result.json`、`r17_controlled_inventory_s2_console.jsonl`、`refactor_validation_20261026_r17_controlled_inventory_s2_node24_fixture.jsonl`、`r17_source_hashes.json`、`r17_source_server_hashes_after.json` |
| r18a | S0→S2 自然链启动前置失败 | 未发起 S0 `/api/run/start`，没有阶段时间 | wrapper 漏了原有的限次 RCON 重试，首次连接失败后退出；不能记为阶段失败或通过 | `work/refactor_validation_20261026/r18_natural_s0_s2_console.jsonl` |
| r18b | Normal 难度，自然资源采集 S0→S1→S2 白天准备；源时钟、天气、daylight 和 gamerules 保持默认，无库存/地形注入 | S0 42.5 s；S1 76.7 s；S2 352.7 s；全链 471.9 s | 三个阶段均 `done/stage_complete=true`。RCON 仅设置已为 normal 的难度，其余为只读检查：`keepInventory=false`、`doMobSpawning=true`、`doDaylightCycle=true`、time=15；Bridge 起始观察 time=9/day/clear。S2 首次 shear 被 `critical_hunger` 抢占并消耗已有苹果，之后恢复并剪取 1 只白羊，white wool 总量达到 3。最终 alive、health=20、food=12、overworld、白天；40/40 sealed/inside 庇护所与床放置成功。`night_required=false`、`sleep_confirmed=false`，故不构成夜间或多夜验收。上述阶段用时不是 LLM/语音延迟或动作单次时延 | `work/refactor_validation_20261026/r18b_natural_s0_s2_result.json`、`r18b_natural_s0_s2_console.jsonl`、`refactor_validation_20261026_r18b_natural_s0_s2_node24_fixture.jsonl`、`r18b_source_hashes.json` |
| r20 | 从 r18b→r19 保存世界与 SQLite 目标库副本续跑的自然 S2 夜间目标；Node 24.19.0；无库存、时间、天气、地形注入 | S2 189.8 s，含约 182 s 自然昼夜等待；GoalSupervisor 的创建至终态窗口约 6.6 s | 在 fresh observation `time=13061,is_day=false` 后启动 task 4；`sleep_safe` 成功，观察到白天后 `night_required=true`、`sleep_confirmed=true`，goal `done/stage_complete=true`。仅为单次阶段/观察用时，不代表性能或重复运行分位数；R19 未发起阶段任务 | `work/refactor_validation_20261027/r20_s2_result.json`、`r20_s2_console.log`、`refactor_validation_20261027_r20_continue_s2_s6_node24_fixture.jsonl`、`r20_s2_loaded_source_hashes.json` |
| r21 | 从 R20 保存副本继续自然 S3，Node 24.19.0 | runner 汇总 167.7 s；task 5 创建至终态约 163.9 s；fresh `strip_mine` action 约 120.7 s | 首次准入因 stale observation 在动作开始前拒绝；fresh retry 后动作执行，最终 blocked，原因 `没有安全的阶梯落点`。该次为单样本阶段阻塞用时，不是性能基准；未采到 iron ore | `work/refactor_validation_20261027/r21_s3_s6_result.json`、`r21_s3_s6_console.log`、`refactor_validation_20261027_r21_continue_s3_s6_node24_fixture.jsonl`、`r21_s3_s6_loaded_source_hashes.json`、`r21_saved_world_manifest.json` |
| r22 | 从 R21 保存世界与 task 5 继续自然 S3；Node 24.19.0；未注入库存/时间/天气/地形 | Runner JSON 的单次 S3 `duration_s=262.4 s` | 已知旧 `strip_mine` blocked terminal 被迁移且未重放；随后新 `mine_collect` 目标 9 raw iron。Bridge 日志有 3 次 raw_iron 拾取事件，保存的 playerdata 为 raw_iron×3；最后 Bridge/Core observation 未含这项库存，动作仍无终态回执。Node 24 在清理前 `0xC0000005` 退出，导致阶段 `disconnected`、`stage_complete=false`；单次运行时间不是性能基准 | `work/refactor_validation_20261027/r22_s3_s6_result.json`、`r22_s3_s6_console.log`、`refactor_validation_20261027_r22_continue_s3_s6_node24_fixture.jsonl`、`refactor_validation_20261027_r22_continue_s3_s6_node24_recovery.jsonl`、`r22_saved_world_manifest.json` |
| r23 | 从 R22 世界/DB 副本继续 S3 task 5；Node 24.19.0 `--jitless`；除副本外无物品、世界、时间、天气或地形注入 | S3 22.4 s | fresh observation 对账确认 raw_iron×3；旧 action `3a68c1652ba7` 标记 `reconciled_for_replan`，没有成功回执。地下 Y=47 时需补木料，三次 `mine_collect(oak_log,count=1)` 均在 64 格内未找到橡木，task blocked (`budget_method_attempts`)、`stage_complete=false`。Node 本次短运行没有 crash 或 restart；22.4 s 是单次阻断用时，不是性能或长期稳定性结论 | `work/refactor_validation_20261027/r23_s3_result.json`、`r23_s3_console.log`、`refactor_validation_20261027_r23_continue_s3_s6_node24_fixture.jsonl`、`r23_s3_loaded_source_hashes.json`、`r23_saved_world_manifest.json` |
| r24 | 从 R23 世界/DB 副本继续 S3；Node 24.19.0 `--jitless`；**诊断运行，时钟条件不合规** | CLI S3 `duration_s=181.4 s`；只记录该次阶段运行时间，不是性能基准 | 启动器漏传 `PRESERVE_SOURCE_CLOCK`；fixture 在 `1793041936.831033` 执行 `time set day`，将 R23 副本源时间 9176 改为 1000。因此不能作为无新增时间注入或保留时钟续跑证据。S3 以 `disconnected`、`stage_complete=false` 结束，0/8 步完成；断连时 pending action 为新 session 上的 `goto`，存档 inventory `raw_iron=3`、health=20、food=18。Node PID 23496 首次 `0xC0000005` 后，官方 runner 成功重启为 PID 71756，并在新 session 恢复 goto；replacement 再次 `0xC0000005`。第二次退出后 QA 按明确要求调用 API stop，因此没有观察未中断情况下 runner 会否再次重启；不得据此归因 runner 缺陷。goal `paused_by_user` 是该显式 stop 后状态，更新时刻 `1793042118.188677` 早于 RCON stop `19:15:18.282Z`；Paper 保存后 exit 0。`--jitless` 未避免该次 native exit，根因仍未归因。后续 R25 从有效 R23 副本续跑，结果见下行。 | CLI result `work/refactor_validation_20261027/r24_s3_result.json`；wrapper stdout 仅在 exec session 85937 返回、未存为独立文件；RCON fixture/recovery/journal 误落在 `work/refactor_validation_20261026/`：`refactor_validation_20261027_r24_continue_s3_s6_node24_fixture.jsonl`、`refactor_validation_20261027_r24_continue_s3_s6_node24_recovery.jsonl`、`processes.jsonl`、`refactor_validation_20261027_r24_continue_s3_s6_node24_source_world_hashes_before.json`、`refactor_validation_20261027_r24_continue_s3_s6_node24_copied_world_hashes_before.json`、`refactor_validation_20261027_r24_continue_s3_s6_node24_source_world_hashes_after.json`；Paper/Bridge/Studio/DB 在 `work/mc/refactor_validation_20261027_r24_continue_s3_s6_node24/` |
| r25 | 从 R23 world/DB 副本继续 task 5 的 S3；Node 24.19.0 `--jitless`；没有新增物品、时间、天气或地形写入 | S3 40.5 s；单次阻断运行，不是性能基准 | R23 source 最后 time=9176，副本首次观察 time=9237（期间自然 ticking）；只读 gamerule 查询与最终 `stop`。目标在 `s3:surface_route:shelter_anchor` 的三次 method-attempt 后 `budget_method_attempts` blocked，0/8、`stage_complete=false`；alive/overworld、health=20、food=18、raw_iron=3。Bridge PID 72004、71072、34268 均清理前以 `0xC0000005` 退出，官方 runner 三次均成功 restart；第四个 PID 65168 未再 C5，在目标阻断后由 owned cleanup 结束。restart count=3/limit3、`restart_budget_exhausted=false`；不把 method-budget block 写成 runner failure，也不由此推断 Node 稳定性或 native 根因。Paper exit 0；R25 保存世界及 DB 晋升为下轮 source | `work/refactor_validation_20261027/r25_s3_result.json`、`r25_wrapper_console.log`、`processes.jsonl`、`refactor_validation_20261027_r25_continue_s3_s6_node24_fixture.jsonl`、同前缀 `_recovery.jsonl`、`_source_world_hashes_before.json`、`_source_world_hashes_after.json`、`_copied_world_hashes_before.json`、`r25_saved_world_manifest.json`、`r25_s3_source_hashes_after_run.json`；Paper/Bridge/Studio/DB 在 `work/mc/refactor_validation_20261027_r25_continue_s3_s6_node24/` |

### 生产代码回归快照（2026-10-27）

这些是代码回归结果，不是 Minecraft 游戏时长或动作延迟。root 独立执行 Python 全量命令 `$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD='1'; .\.venv\Scripts\python.exe -B -m pytest -p pytest_asyncio.plugin --assert=plain --noconftest tests -q --tb=short`，结果 444 passed、54 warnings、66.42 s、exit 0；当时生产快照已含 S4 策略、部分 S6 搜索/下探、combat/Nether 路径及 transport/method 预算调整。Windows Node 24.19.0 `--jitless` Bridge 全套为 210 passed、0.67 s、exit 0。Ruff F821/F823 与 `git diff --check` 通过。Python 3.10 collection access violation 根因仍未知；`--noconftest` 因仓库没有 `conftest.py`，只是跳过未使用的 conftest discovery，不能视为根因修复。自动化通过不代表 S4–S6 Minecraft 实机阶段通过。R26/R26b 没有进入 Paper 或产生动作，因此没有阶段时长。R27 的 v3 archive 在 Windows 1.83 秒内完整读取 6,640 entries/599,633,870 bytes，但只读 Linux ext4 Python tar stream 在 1,792 个成员/70,227,142 bytes 后停滞；没有启动游戏进程，也没有阶段时长或 benchmark 样本。该差异记录为宿主/WSL runtime 诊断，不据此推断 Node、硬件或项目代码根因。

表中是完整阶段运行时间或失败/阻断前的已运行时间，不是模型首 token、动作单次执行延迟或重复运行的分位数；每个阶段各只有一次样本。r15/r16/r17 阶段计时包括 fixture 注入与初始状态确认；r16 的任务 2 还包括 RCON 夜间设置和等待，r17 的任务 2 包括夜间注入和新鲜状态确认；r20 的 189.8 秒包含约 182 秒自然时间等待，GoalSupervisor 执行窗口按 goal `created_at` 至终态 `updated_at` 计算，约 6.6 秒；r21 的 167.7 秒是 runner 汇总，163.9 秒是 task 5 创建至终态，120.7 秒是 Bridge action 日志的开始/终态间隔；r22 的 262.4 秒是 runner JSON 的 S3 单次运行区间；r23 的 22.4 秒是 S3 阶段阻断时间；r24 的 181.4 秒是受错误时钟条件影响的诊断阶段时间；r25 的 40.5 秒是保留时钟 continuation 的单次阻断阶段时间，均不作为性能数据。r18b/r20/r21/r22/r23/r25 阶段运行保留世界时钟状态，r24 不满足保留源时钟条件，单独排除。这些时间不用于推导游戏动作性能。原始 JSON 的阶段字段用于区分各阶段时长，顶层 `duration_s` 是整条链的总时间。r14 使用的 Core 源码快照早于库存净缺口修正，起始库存为空，因此该运行不验证该修正；r15–r17 为库存夹具，不是自然采矿路线验证。

### r05 受控受袭与安全抢占

为使时间口径可复核，故障注入时刻定义为 RCON `summon_near_bot` 命令成功返回并记入日志的时间；“安全接管”定义为后续轮询首次观察到 `executor.safety_active=true`；“恢复目标”定义为轮询首次同时观察到 Bridge ready、bot 存活、安全状态结束且新 action ID 已成为 active action。按该定义，从僵尸召唤命令返回到首次观察到安全接管为 3.275 s，到首次观察到新目标动作派发为 17.468 s。两者都是包含状态轮询间隔的受控观察间隔，不是精确游戏帧时延，也不代表一般场景性能。

原始记录：`work/refactor_validation_20261026/refactor_validation_20261026_r05_attack_rcon.jsonl`（注入时间）、`refactor_validation_20261026_r05_attack_assertions.json`（条件时间与断言）、`refactor_validation_20261026_r05_attack_observations.jsonl`（状态轮询）。7 项受控断言验证旧 `mine_collect` 被抢占、安全动作结束后按新观察派发新目标动作。世界预置了白羊毛、木板和工作台，并注入了 Zombie；bot 通过抗性效果避免死亡。因此该计时只适用于此夹具。

### 2026-12-03 自然 S2 采泥土

`local_dec03_fresh_adaptive_31` 使用真实 Paper 1.21.1、Node 22.23.4 和配置的真实 LLM（adaptive）。单动作区间取 SQLite 的派发与终态，库存按 Bridge 回执核对。

| 动作 | 背包 | 时间 | 同一动作内的细节 |
|---|---|---|---|
| `157c8e2bdef6`，目标 31 | 0 → 31，挖 39 格 | 158.512 s，每块净增 5.11 s | 首块 8.021 s，39 条挖后进度，其中 12 段库存未增或减少，间隔合计 61.474 s |
| `51fe75f4ef55`，目标 29 | 27 → 29，挖 2 格 | 22.307 s | 首块 19.601 s，第二块间隔 2.677 s |

原始数据在 `work/mc/local_dec03_fresh_adaptive_31/.voxkin-studio/`，`data/tasks.db` 事件 101–142、154–158，另见 `logs/bridge.out.log`。Bridge 在 04:59:45.268、05:01:13.517 UTC 两次报泥土拾取寻路超时，分别在 0.205 和 0.213 秒后输出拾取日志。S3 两次生铁超时至拾取日志分别相隔 0.216 和 2.448 秒。拾取日志在函数收尾时汇总，无法还原物品进背包的准确时刻。旧代码每块都重扫全范围。寻路返回后固定等待 400 毫秒，即使已收到库存增加仍请求全包刷新。Java 版泥土硬度 0.5，这些动作时间还包括寻路、拾取和对账。[Minecraft Wiki 泥土](https://minecraft.wiki/w/Dirt)

程序回放在 Node 22.23.2 使用 Mineflayer-pathfinder 的实际 `goto` 和替身库存事件。第 25 毫秒安排一次入包，路径本身一直等待。五组对照中，旧路径等到设置的 250 毫秒超时，实际返回范围 250.758–280.508 毫秒，新路径在库存增量后返回，范围 31.292–47.955 毫秒。另一个无移动的 39 格替身采集回放，候选扫描 39 次降至 1 次，仍核对 39 块库存。原始输出 `work/replay_s2_pickup31.json`。程序回放未使用 Paper、真实移动、网络或 LLM，未测量新代码的实机改善。[拾取回归](../bridge/tests/pathfinder_control.test.js) · [采集回归](../bridge/tests/gather.test.js)

## 15. 玩家原存档自主通关与交互（2026-12-03）

本机 Minecraft Java 1.21.1 Fabric 世界，Node 22.23.4。沿用玩家原存档和阶段任务，未注入物品、时间或地形。阶段记录取自任务库，游戏动作以 Bridge 回执和背包观察验收。接手回复使用真实 GPT-SoVITS，本地直接生成短句，该回合未调用 LLM。

| 检查 | 游戏证据 | 回归覆盖 |
| --- | --- | --- |
| 转圈、原地往返、走走停停 | 旧日志中，同一次前往砂砾有 1 次无路、7 次空路径误报到达，空路径均未通过站位验收。更新后原地等待期间保持通关任务，停掉了重复闲逛。 | Java 1.21.1 方块碰撞数据回放覆盖连走、台阶与假到达。玩家视角的转动幅度没有逐帧记录。 |
| 清理树苗和腐肉 | 原存档核对时背包仍有空位，保留了树苗。 | 空格剩 2 格或更少时才清。保留应急储备，离开掉落物并核对空格实际增加。 |
| 羊肉接着烧铁 | 旧版实机拆炉两次，同地点重新放炉烧铁。 | Java 1.21.1 炉窗协议回放，同一个炉先烧 4 块羊肉，再用余火烧 1 块铁；第二批没有新增燃料。 |
| 就近采铁和钻石 | 原存档 S3、S4 已完成。旧版的专门采集分别确认 11 块粗铁、6 颗钻石。 | Java 1.21.1 方块与掉落事件回放覆盖约 3 格内顺手采掘、保留承重脚下块，以及背包实增和漏拾分别记录。 |
| S5 卡住后恢复 | 原任务 6 沿有支撑的干台阶实际从 Y=1 上行至 Y=55。旧版随后连发 9 次出口移动，水平位置相同，实际还差 17 格高度。20:55 按玩家要求关闭角色和 Studio，保留 Minecraft 世界和任务检查点。 | 新版 `goto` 核对三维脚位。Core 记录未达到出口的回执，回放原存档后改为上行至 Y=61。河岸采集覆盖水面以上的砂砾，要求实际燧石入包。该轮未进入 S6。 |
| 600 秒起跑、确认后接手、300 秒续跑 | 实机上行期间，真实语音回复 `我在沿台阶往上走，要我现在过来吗？`，拒绝后说 `好，我继续。`。角色仍在原动作中，从 Y=43 走到 Y=47，空闲钟未重置。 | 可控时钟验证 599.9/600 和 299.9/300 秒边界、同一玩家确认才暂停，以及每关验收后立即启动下一关。Studio 明确停止后保留任务，即使随后收到新世界观察也保持暂停。 |

发布工作树的 Python 1,042 项、Bridge 613 项均通过。独立安装 wheel 后核对了 69 项技能和 Studio 4 个资源文件，Bridge 入口成功加载 48 项动态技能。

原始记录在 `work/quickstart_player/playable_dec03/`，包括 `bridge.out.log`、`data/tasks.db`、`continuous_survival_river_route_receipt.json`、`survival_handoff_active_live.json` 和 `user_paused_for_revision_receipt.json`。炉窗回放细节见 [回归证据](evidence/COGNITIVE_RUNTIME_TESTS.md)。

机制核对见 [步行](https://minecraft.wiki/w/Walking)、[交互距离](https://minecraft.wiki/w/Interaction_range)、[掉落物](https://minecraft.wiki/w/Item_%28entity%29)、[腐肉](https://minecraft.wiki/w/Rotten_Flesh)、[树苗](https://minecraft.wiki/w/Sapling)、[烧炼](https://minecraft.wiki/w/Smelting)、[铁矿石](https://minecraft.wiki/w/Iron_Ore)、[钻石矿石](https://minecraft.wiki/w/Diamond_Ore)、[燧石](https://minecraft.wiki/w/Flint)、[砂砾](https://minecraft.wiki/w/Gravel) 和 [河流](https://minecraft.wiki/w/River)。

## 16. Paper 固定导航场景（2026-12-03）

同种子隔离 Paper Java 1.21.1-133 + 真实 Mineflayer Bridge，每种场景旧版 `e1e6c8b`、新版 `256dba9` 各一次。试验端通过实际 Bridge 动作协议派发，不调用 LLM。下表的角度和停顿取 Bridge 物理轨迹采样，抵达与采矿入包分别取 Paper 坐标或玩家存盘。角度变化采用圆统计，首尾截断与采样相位影响小差值。

| 场景 | 到达或库存 | 轨迹与耗时（旧→新） |
| --- | --- | --- |
| 主世界平地直走 | 两版走到目标 2 格范围内，净位移 24 格 | 5.48 s → 5.41 s，单次差值不作为提速证据 |
| 动态墙 | 两版各重规划 1 次，实际到达 | 6.27 s → 6.26 s |
| 交替变向的玩家目标 | 两版到达终点跟随范围，均折返 8 次 | 抽样停顿 2.96 s → 1.83 s，累计转向 1440° → 1530°；未观察到固定目标活锁 |
| 下界满格干地同高直段 | 两版进入目标格，净位移约 16.8 格 → 16.9 格 | 最大相邻帧转向 90° → 15°；总耗时 3.94 s → 4.79 s，抽样停顿 0.12 s → 0.86 s |
| 朝新矿区移动时顺路采集 | 旧版移动未入包；新版移动后确认原铁 1、钻石 1 | 包含挖掘、拾取和返回落点，采样 2.04 s → 5.32 s |

上下台阶、小障碍、窄矿道、绕水、绕大型建筑和多路径选择均通过目标脚位核对，封闭目标均报告未到达。每项只有固定场景单次样本。详见 [导航实现、完整矩阵与原始路径](evidence/NAVIGATION_NATURAL_MOTION_20261203.md)。

## 17. GPT-SoVITS 单句推理模式（2026-12-03）

12 月 3 日 22:44（北京时间），使用本机运行的 GPT-SoVITS v2pro 20250604、生产 HTTP WAV 适配器及相同的参考音频。两种 `parallel_infer` 各热身一次后，交错发出四对固定短句（两条各两对），每对固定随机种子、流式 WAV、`cut5`、批大小 1。直接用固定测试文本，无 LLM 或 STT 请求。首块时间从发起合成测到适配器拿到第一块 PCM，同一块含达到阈值的非静音采样；未测扬声器首写和声学首音。

| 试验 | 并行首块 ms | 串行首块 ms | 每对 PCM SHA-256 |
| --- | ---: | ---: | --- |
| 7 字短句 1 | 1208.42 | 790.17 | 相同 |
| 24 字短句 1 | 1373.78 | 1027.45 | 相同 |
| 24 字短句 2 | 1102.09 | 1037.67 | 相同 |
| 7 字短句 2 | 1070.09 | 936.29 | 相同 |
| **中位数** | **1155.26** | **981.87** | 相同 4/4 |

这组本机样本首块中位数提前约 173 ms。只覆盖该引擎版本、单句和当前参考音频。原始逐轮时标和 PCM 哈希保存在本机试验目录 `work/tts_dec03_pilot/result.json`。已有部署可在 `tts.parallel_infer` 显式选择 `false`，字段省略时沿用已安装服务的默认值。

### 真实 WebSocket 首块复测

2026-12-04 03:35（北京时间），复用同一本地 GPT-SoVITS、参考音频、`cut5`、批大小 1 和固定随机种子。生产 `ConversationPipeline` 收到固定文本替身的回复，生产 `WebSocketAudioSink` 通过回环 WebSocket 发送 32 kHz PCM。两个模式分别预热一次，交错测量 6 对短回复，包含 2 对双句。客户端核对每个分块的字节数，并以同一 WebSocket 的有序结束标记确认收到整轮。

| 指标中位数 | `parallel_infer: true` | `parallel_infer: false` |
| --- | ---: | ---: |
| 合成开始到首 PCM | 846.3 ms | 670.2 ms |
| 文本提交到回环客户端首 PCM | 847.3 ms | 671.2 ms |
| 文本提交到回环客户端末 PCM | 1681.2 ms | 1442.7 ms |

6 对整段 PCM 的 SHA-256 全部逐对相同。本机这组样本的回环首块中位数相差 176.1 ms。入口是固定文字，输出时标来自回环客户端，不含 STT、真实 LLM 或声卡首音。原始分块统计和摘要保存于本机 `work/tts_ws_pairs_20261204/result.json`。

## 18. 受控要塞安全停点的真实模型请求（2026-12-04）

Paper Java 1.21.1、真实 Bridge、OpenCode Go 的 DeepSeek V4.1 Flash。两次用同一冻结代码 `11144c6a886b8db93acfc85889d9f8877f9b8170` 与相同隔离故障布景。每次只发 1 个真实请求，无测试模型服务。数据来自本轮 SQLite `cognitive_calls`。

| 试验尾号／请求 | 结果 | 首 token | 总时长 | 输入／输出 token |
| --- | --- | ---: | ---: | ---: |
| `closed_corridor_03`／`59195608ce7e` | 请求超时，无 HTTP 状态、无模型结果 | — | 4225.29 ms | — |
| `closed_corridor_05`／`0975ce1816a4` | HTTP 200，选择 `suspend_goal`，供应商记录 USD 0 | 2033.35 ms | 2192.81 ms | 772／22 |

超时后真实 Bridge 的成功补查由本地选择，成功调用后执行的是挂起。两轮都未取得原目标物资。两次观测单列，不估计常态延迟或成功率。 [独立实机复核](evidence/HEADLESS_VALIDATION_20261203.md#封闭安全点的模型请求复验)

### ebc8d3b 走廊受控复验

两次使用完整候选 `ebc8d3b42c08e8816589fbc91adfeb015d275c48`、相同供应商及真实 Paper，两个布景及实际门时序见 [独立实机复核](evidence/HEADLESS_VALIDATION_20261203.md#ebc8d3b-双走廊模型与动态门时序)。每轮各一个请求。

| 试验／请求 | 模型选择 | 首 token | 总时长 | 输入／输出 token |
| --- | --- | ---: | ---: | ---: |
| `branch_options_06`／`fe9e75e507dc` | HTTP 200，`suspend_goal` | 1888.02 ms | 2280.47 ms | 763／22 |
| `dynamic_gates_07`／`31cd41ff48f9` | HTTP 200，`suspend_goal` | 2166.59 ms | 3142.84 ms | 775／22 |

以上请求都挂起了原任务，未产生相关游戏移动或新增烈焰棒。双走廊场景较早的真实移动由本地选择。

### fcba5c3 预先开门的真实模型复验

`agent3_20261204_cognition_dynamic_pre_scout_08` 用真实 Paper Java 1.21.1 和配置的真实 OpenCode Go DeepSeek V4.1 Flash，共 1 个请求。`cbc4fd7ed402` 返回 HTTP 200，选择 `survey_corridor`。首 token 为 2429.32 ms，模型回合用时 2626.75 ms，输入／输出 845／22 token，供应商记录 USD 0。

同请求的 Bridge 动作 `67b7a8368379` 用时 1.554 秒，真走约 4.92 格，按动作范围核验。后续同一 S5 重新采集烈焰棒时没有物资增加，阶段未通过。 [独立核验](evidence/HEADLESS_VALIDATION_20261203.md#fcba5c3-实际模型选择路线并走到目标)

### fcba5c3 两处原生出口的模型复验

`agent3_20261204_cognition_native_exits_09` 使用真实 Paper Java 1.21.1 和真实 OpenCode Go DeepSeek V4.1 Flash。SQLite 的两次真实请求均返回 HTTP 200。下表的游戏动作根据同一请求键和真实 Bridge 回执关联。 [独立核验](evidence/HEADLESS_VALIDATION_20261203.md#fcba5c3-两侧原生出口的实机复验)

| 请求 | 首 token | 总时长 | 输入／输出 token | 同请求游戏动作 |
| --- | ---: | ---: | ---: | --- |
| `8e87d7f20d15` | 3052.82 ms | 3213.35 ms | 835／24 | `ef1b2aa18008`，2.476 s，位移核验通过 |
| `2e268bcf9fb5` | 2131.16 ms | 2321.05 ms | 826／23 | `a66a653d7751`，2.501 s，位移核验通过 |

两次供应商费用均列 USD 0。第二次动作有对应原资源复核，库存维持 0，结果为失败。

### 4a2425a 要塞准入拒绝后的真实模型请求

在 Paper Java 1.21.1 实机试验 `agent3_20261204_s5_fortress_safety_wait_01` 中，OpenCode Go 的 `deepseek-v4.1-flash` 实际请求 `656d02f160e6` 返回 HTTP 200。SQLite `cognitive_calls` 记录首 token 1494.90 ms、总时长 1608.86 ms、输入 909 token、输出 22 token、供应商账本 USD 0。模型选择 `suspend_goal`，账本以此挂起。该请求发生在标记烈焰人已清理、侦察恢复和后续真实采棒失败之后。该轮没有模型派发的物理动作，也没有烈焰棒增加。 [独立实机证据](evidence/HEADLESS_VALIDATION_20261203.md#4a2425a-延迟旧要塞侦察触发真实安全拒绝)

### 0a2f675 双原生出口的真实模型复验

Paper Java 1.21.1 实机试验 `agent3_20261204_cognition_native_exits_13` 只发送一次真实 OpenCode Go `deepseek-v4.1-flash` 请求。`3b6f1e86a3a5` 返回 HTTP 200，SQLite 实测首 token 1765.02 ms、完成响应 1872.23 ms、输入 846 token、输出 26 token，供应商账本 USD 0。模型选择 `survey_corridor` 后，真实 Bridge `2af30429ab35` 在 2.477 秒核验走位成功。原任务另一次实际采棒 `5b17c6e6b4a5` 的真实库存 0→0，恢复证据为失败。 [独立证据](evidence/HEADLESS_VALIDATION_20261203.md#0a2f675-真实模型再次改道原任务物资为零)

### 8901de9 提前开门的真实模型复验

Paper Java 1.21.1 实机试验 `agent3_20261204_cognition_native_exits_14` 与 `agent3_20261204_cognition_native_exits_15` 的 SQLite `cognitive_calls` 有三条真实 OpenCode Go `deepseek-v4.1-flash` 响应，均返回 HTTP 200，供应商账本均为 USD 0。

| 试验 | 请求 | 首 token | 总时长 | 输入／输出 token | 实际结果 |
| --- | --- | ---: | ---: | ---: | --- |
| `_14` | `68d6b2beab86` | 1367.22 ms | 1471.79 ms | 847／23 | 选择 `suspend_goal`，无物理动作。 |
| `_15` | `1dd39134db08` | 2375.40 ms | 2463.12 ms | 922／21 | 同请求实际走约 1.90 格，未到所选走廊，Core 拒绝核验。 |
| `_15` | `956810bb5fb0` | 1416.86 ms | 1529.41 ms | 929／20 | 选择 `survey_routes`，补查在启动前被 Bridge 拒绝。 |

两轮烈焰棒库存均为 0。 [独立世界和动作证据](evidence/HEADLESS_VALIDATION_20261203.md#8901de9-提前开门的真实模型复验)

### cdc9223 模型到达实际走廊的真实请求

Paper Java 1.21.1 试验 `agent3_20261204_cognition_native_exits_16` 的真实 OpenCode Go `deepseek-v4.1-flash` 请求 `fd6c4d756cf1` 返回 HTTP 200。SQLite 核验首 token 1653.54 ms、总时长 1773.54 ms、输入／输出 844／23 token，供应商账本 USD 0。真实动作 `acf7f3c6e027` 从派发到持久化成功回执约 2.549 秒，实际到达模型选中的干地。原 S5 后继同请求采棒 0→0，原物资恢复证据为失败。 [独立证据](evidence/HEADLESS_VALIDATION_20261203.md#cdc9223-模型选中的走廊真实到达接续采棒仍为零)

### 6fbfe6e 两侧原生出口的模型重验

真实 Paper Java 1.21.1 试验 `agent3_20261204_cognition_native_exits_10` 共发一次真实 OpenCode Go DeepSeek V4.1 Flash 请求。`3d6b566092de` 得到 HTTP 200，首 token 3212.10 ms，总时长 3361.98 ms，输入／输出 845／22 token，供应商账本 USD 0。

同请求的旧观察在动作启动前被拒，重验后 `84631e6bdcd4` 从启动到持久化成功回执用时 2.820 秒。实际走到选定干地并恢复原 S5。后续侦察确认火线，库存仍为 0。 [独立核验](evidence/HEADLESS_VALIDATION_20261203.md#6fbfe6e-两侧原生出口的模型准入重验)

### bb9d789 真实玩家接管后恢复原任务

Paper Java 1.21.1 实机试验 `agent3_20261204_handoff_natural_navigation_04` 使用真实第二玩家聊天和 `SilentTTS`，无外部模型。玩家确认至原 S0 task 1 恢复的独立单调时钟为 300.812 秒，Core 计空闲 301.1 秒。随后 `4a47dedc4b68 mine_collect` 的实际成功在恢复约 34.6 秒后被观察到，原生背包橡木 4。实测不含 600 秒初次自然起跑。 [接管与库存证据](evidence/HEADLESS_VALIDATION_20261203.md#bb9d789-真实第二玩家接管后恢复原任务)

## 19. 自然世界 S1 的圆石储备等待（2026-12-04）

`agent3_20261204_integrated_natural_03` 使用 `fcba5c325caee7203f56e63867efb2bdd70b71d3`，相同种子 20261022，真实 Paper Java 1.21.1 与 Mineflayer，未连接外部模型。S1 的 `ebd1952fa7c4` 在 01:24:39.977 发出，实际背包于 01:24:55.674 达到最低 3 块圆石，于 01:25:18.497 拾到第 10 块后停止增长。

该动作在 01:27:31.447 返回成功。同一会话继续制成石镐、石剑和熔炉并进入 S2。

使用同一种子和原验收预算，`61e7b315ea44dce9c6521273e4cdf81d94d44b77` 的独立自然试验 `agent3_20261204_stone_reserve_natural_02` 在相同出发区域执行 `2eb1d1bb1e83`。两次请求的最低目标均为 3，储备目标均为 32。收尾脚位都在主世界 (0.5,65,99.44) 一带，两次 S1 均连续制作工具并完成。

| 版本 | 采石动作总时长 | 末次入包到回执 | 末次入包后零增量回报 | 动作结束圆石 |
| --- | ---: | ---: | ---: | ---: |
| `fcba5c3` | 171.47 秒 | 132.95 秒 | 45 | 10 |
| `61e7b31` | 43.54 秒 | 8.89 秒 | 3 | 11 |

每版各一次真实 Paper 测量。计时采用任务账本的派发、进度和成功事件，原始记录分别在两份自然世界副本的 `.voxkin-studio/data/tasks.db`。
