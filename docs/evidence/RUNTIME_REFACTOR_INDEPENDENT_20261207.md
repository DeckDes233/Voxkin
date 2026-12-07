# 运行时改造独立验收

基线为 `3aa50f5e33e7671006a2d9bf23627c6fe762f683`，工作树为 `codex/voxkin-runtime-unification-20261207`。测试运行于 Windows 11 build 22631、Python 3.10.0、Node 22.23.4、npm 10.9.8。基线从独立干净的 `release-followups` 运行，磁盘日志位于改造工作树的 `work/runs/runtime-refactor/`。

## 基线和依赖

| 命令 | 基线结果 | 日志 |
| --- | --- | --- |
| `python -m pytest tests -q` | 1295 通过、1 跳过、72 警告 | `base-python.log` |
| 在 `bridge/` 运行 `node --test` | 737 通过 | `base-bridge.log` |
| `node bridge/minecraft_bridge.js --check-modules` | 48 项动态技能加载 | `base-modules.log` |
| 以 `0xff` 填充目标缓冲区，运行协议 767 编码往返 | 4 通过、1 失败。内联纹饰判别字节仍为 `0xff` | `base-protocol-deterministic.log` |

发布包 `minecraft-protocol@1.68.0` 的编译器把内联条目写入位置加一，留下一个未写入的判别字节。旧往返测试遇到零初始化或复用的零字节时会偶然通过。新断言要求明确覆盖非零字节。锁定的源码包将 VarInt `0` 写入该位置，并保留其他字节的独立对照。[修复提交](https://github.com/PrismarineJS/node-minecraft-protocol/commit/c890558d5ffbc6d3c7d0aa1e0e9f2e89c323148f)

用空目录和空缓存执行 `npm ci --registry=https://registry.npmjs.org --cache=../npm-clean-cache --no-audit --no-fund` 成功安装 95 个包。安装前后 lockfile 的 SHA256 均为 `481c108a62cea8f5b6e0e253769bccf7fa0364dcb3c971b14220442c6bcf1313`。`node --test tests/protocol_767.test.js` 的 5 项测试全部通过。日志为 `dependency-ci-official.log` 和 `dependency-protocol.log`。CI 以 `bridge/package-lock.json` 为缓存键并执行 `npm ci`。

## 独立入口验证

| 入口 | 验证 | 证据 |
| --- | --- | --- |
| `Runtime.create` → `StudioServer.build` → HTTP / WebSocket → Arbiter → `RunManager` | 无效方向 400、缺失目标 404、请求 ID 冲突 409。重复创建沿用同一 ID。开始、暂停、向西改向、继续和取消经过同一个目标，取消之后收到重复回执和新世界帧也未再派发。 | `tests/test_explore_http_entry.py` |
| `/ws/bridge` → `ActionDispatcher` → `RunManager` → SQLite | 原目标已停止且 Bridge 已切换会话，拒绝错会话和过期修订的回执，原会话的有效迟到回执仅入账一次。保留真实效果与暂停状态，不推进游标或覆盖新会话库存。 | `tests/test_explore_http_entry.py` |
| 已关闭并重新打开的 SQLite → `RunManager.resume` | 合成 v2 S1、S4、S5 检查点升到 v3，保留原任务、阶段游标、已有资源或站点事实、动作计数、重试计数和过期截止时间。随后按原预算终止，零新增派发。 | `tests/test_legacy_goal_checkpoint.py` |
| 已关闭并重新打开的 SQLite → 新鲜观察 | 显式暂停保持原暂停原因及预算，三次世界修订未启动任务。 | `tests/test_legacy_goal_checkpoint.py` |
| S6 的 v2 投眼检查点 → `RunManager.resume` → Bridge 状态查询 | 新会话无法确认旧动作时，查询同一 action ID 一次，保存原始会话与修订以及投眼和下探事实。再次恢复保持未知副作用，零重投。 | `tests/test_legacy_goal_checkpoint.py` |
| 清单源与生成文件 → Core 模型工具集合 | 路段工具存在于内部清单且不向模型开放。其他公开技能继续与清单做全量覆盖、参数和必填校验。 | `tests/test_skill_manifest.py` |
| `node scripts/dump_manifest.js` | 在隔离目录从源重新生成 70 项技能，生成文件与工作树的清单 SHA256 相同。CI 也从源生成并检查差异。 | `manifest-generator.log` |
| 隔离 wheel → `python -I` | 安装路径实际加载 70 项技能。清单、标签、Studio 的四个资源与源文件逐字节相同。 | `wheel-build-isolated.log`、`wheel-install.log`、`wheel-resources.log` |
| Bridge 真实动态入口 | 49 项动态技能完成加载。 | `working-modules.log` |

三个独立入口测试文件合计 14 通过，命令为 `python -m pytest tests/test_legacy_goal_checkpoint.py tests/test_explore_http_entry.py tests/test_skill_manifest.py -q`，日志为 `independent-entries.log`。HTTP 测试保留真实 Core 和网络接线，测试客户端提供游戏世界帧和 Bridge 回执。迁移 fixture 只包含合成数据。

在独立集成复测开始时，Bridge 全套 767 项通过，零失败、零跳过，实际入口完成 49 项动态加载。日志为 `final-bridge-independent.log` 和 `final-modules-independent.log`。清单可由 `node scripts/dump_manifest.js` 重新生成，工作版本和生成文件的 SHA256 均为 `0572f29ce79ca3fd28e01547a385e8a1aeabb4bb18285ed728cff33365bbf7c1`，见 `final-manifest-independent.log`。

从提交 `2f2248abe3763d0f514f67f9fc574a36765913b0` 单独导出源码复测，Python 1339 通过、1 跳过、72 警告，Bridge 全套 773 通过、零失败、零跳过，实际入口加载 49 项动态技能。该提交的清单重新生成后散列相同，wheel 构建和隔离安装后成功读取全部 70 项技能、标签和四份 Studio 静态资源。对应日志位于 `stamp-2f2248abe376/python.log`、`bridge.log`、`modules.log` 和 `wheel.log`。

从提交 `7238ad7eec28` 单独导出源码复测，Bridge 全套 783 通过，实际入口加载 49 项动态技能。使用实装 Pathfinder 和 1.21.1 物理的导航测试 22 通过，覆盖寻路提前报到达、脚下支撑突变、取消和维度切换。S4 采矿遇安全接管后沿原目标恢复的组合测试 1 通过。对应日志位于 `stamp-7238ad7eec28/`。

从提交 `13d61ea92330d48e02851b4dcc56183ab28058da` 导出的源码，Python 1361 通过、1 跳过、72 警告，Bridge 全套 783 通过、零失败、零跳过，实际入口加载 49 项动态技能。清单生成仍有 70 项且散列保持一致，隔离 wheel 验证通过。日志位于 `stamp-13d61ea92330/`。

从提交 `d2b8cd0c71bc15b348525575cd808631455c111f` 导出的源码，Python 1364 通过、1 跳过、72 警告，Bridge 全套 785 通过、零失败、零跳过，实际入口加载 49 项动态技能。Python 默认跳过的 Studio 浏览器用例，在同一提交配置 `VOXKIN_STUDIO_BROWSER_CHANNEL=msedge` 后独立通过。清单生成散列一致，隔离 wheel 验证通过。日志位于 `stamp-d2b8cd0c71bc/`。

生产提交 `066db0f2551b` 的独立导出复测为 Bridge 789 通过、零失败、零跳过，入口加载 49 项动态技能，清单 70 项与生成源的散列一致。相对 `d2b8cd0c71bc` 仅变更四份 Bridge 生产文件和一份 Bridge 测试。Git 比对确认 Python、Mod、安装包输入、技能清单、标签、npm 清单和锁均无差异，沿用上述 Python、Edge、wheel 和 Java/Gradle 结果。Bridge 与差异证据位于 `stamp-066db0f2551b/`。

## 隔离自然局采集观察

首个从空背包开始的隔离运行中，S0–S2 经阶段验收完成，S3 进入后由显式停止暂停。S2 的 Bridge 日志记录了服务器拾取事件，并报告一次 `mine_collect` 将泥土库存增加 37。S3 被停止的采集动作仍保存已观察到的变化，粗铁 `0 → 0`、泥土 `27 → 30`、圆石 `0 → 12`，共记录 17 次方块尝试。该回执把其中 3 个泥土与 11 个圆石关联到附近开采点，剩下一份圆石只记录库存增加。证据来自只读检查点查询 `natural-01-harvest-audit.jsonl` 和隔离运行的 Bridge 日志 `work/mc/refactor-natural-01/.voxkin-studio/logs/bridge.out.log`。该次回执仍使用连接 UUID，无法验收之后接入的 Paper 世界 UID 跨重启恢复。

第二次隔离验证从已暂停的 S3 检查点起步。原任务 ID 4 保持不变，累计动作从 3 增到 7，隔离复制前后的 `uid.dat` 一致，恢复后新世界观察里的 ID 与 Paper UID 一致。该结果只覆盖跨重启续接与预算累计，见 `natural-02-resume.json`。

## 隔离实机探索

第一次从井底起步，真实 HTTP 创建、重复创建、暂停、改向、继续和取消均控制同一目标，取消后没有新派发。向东和转向北两段的净推进均为 0，报告为 `movement_unverified`。从隔离存档只读取出的地形显示东侧有一格台阶，离线 1.21.1 物理用相同方块和起始位置可跳上该台阶，向前控制延后到第二个物理帧时则失败。见 `explore-01.json`、`explore-01-footing.json` 和 `explore-01-footing-physics.log`。[Minecraft Java 跳跃机制](https://minecraft.wiki/w/Jumping) [区块格式](https://minecraft.wiki/w/Chunk_format)

第二次以明确的露天脚位为起点，同一探索目标先向南净推进 `25.000` 格，暂停后改向东再净推进 `24.801` 格。取消后约 6 秒采样 7 次，确认目标保持取消、无 `pending_action` 且新增动作 ID 为零。露天脚位与原井底地形各自独立，见 `explore-02.json`。

修复后第三次使用相同的井底脚位与方向请求，东向净推进从 `0` 到 `5.911` 格，改向北后从 `0` 到 `1.010` 格。两段各记录 2 个派发 ID，仍由同一探索目标完成，取消后 7 次采样观察到零新动作 ID。对应日志为 `explore-03.json`。该对照验证具体井口场景，实机流畅度及其他地形的跨版本性能仍没有同条件比较。

## 场景审查表

表中列出对应的验收入口和证据边界。最终全套测试计数及实机记录由集成报告汇总。

| 场景 | 确定性、物理或实机证据 |
| --- | --- |
| 显式停止、有旧成功回执、推进空闲计时 | `tests/test_game_interaction_routes.py` 经过 Bridge 对话入口。探索并发停止及重启见 `tests/test_exploration_runtime.py`。 |
| 普通聊天或停止播报 | `tests/test_game_interaction_routes.py` 与 `tests/test_interaction_pipeline.py`。 |
| 等待、转头、跟随、挖掘和窗口的取消 | 执行权与迟到写入见 `bridge/tests/action_ownership.test.js`。窗口发包取消见 `bridge/tests/harvest_runtime.test.js`。每一种操作的真实取消由对应入口单独确认。 |
| 停止与成功回执、重复、乱序、旧会话 | `tests/test_game_interaction_routes.py`、`tests/test_exploration_runtime.py`、`tests/test_action_receipt_lifetime.py`。从存档核对原会话见上节。 |
| 两段失败、末段失败、楼层不符 | `bridge/tests/navigation_runtime.test.js` 的 `safe_travel` 入口。 |
| 90° 起跳、±π 与物理步长 | `bridge/tests/navigation_runtime.test.js`。90° 测试使用 1.21.1 的 Prismarine 物理，覆盖落点。 |
| 路径及手动视角交接 | `bridge/tests/navigation_runtime.test.js` 使用安装的真实 Pathfinder。实机连续角度与整圈转头仍需观察。 |
| 平地、弯道、台阶、半砖、灵魂沙、窄桥、悬崖 | `bridge/tests/navigation_runtime.test.js` 含已加载、未知、水浸、支撑和高度测试。后续 `bridge/tests/navigation_surfaces.test.js` 补充真实寻路与 1.21.1 物理下的直角弯、连续台阶、一格窄桥和支撑消失。搭配 Minecraft 实机的连续路线与真实流畅度仍待同条件回放。 |
| 前方堵塞、支撑变化、敌怪、落水 | 导航与原有干路、渡河、脱险测试提供局部证据。组合场景需实机和当前地形记录。 |
| 定向探索遇墙、山、河 | `bridge/tests/navigation_runtime.test.js` 以实装 Pathfinder 与 1.21.1 物理覆盖墙、山脊和水带，并验证 G1 换矿区使用共享干地路径。`tests/test_exploration_runtime.py` 覆盖绕行未增加净进展。连续山河实机轨迹待观测。 |
| API 与自然语言控制同一目标 | `tests/test_explore_http_entry.py`、`tests/test_game_interaction_routes.py`。 |
| 自动入包、旧掉落、他人拾取和实体消失 | `bridge/tests/harvest_runtime.test.js` 通过 `mine_collect` 入链。 |
| 受阻方向重试、先退再绕 | `bridge/tests/harvest_runtime.test.js` 验证 `strip_mine` 跳过仍受阻的两个方向，并在地形改变后重验。需要先退再绕的实际矿物站位仍需同区域实机对照。 |
| 采矿中遇敌、脱险并继续 | Core 现有 S3/S4 入口测试和迁移 fixture 约束预算。后续 `tests/test_mining_threat_resume.py` 用组合场景确认原库存需求与运行预算沿用。完整实机动作、库存和所有权轨迹仍待观测。 |
| 容器已发包但结果未知、旧窗口迟到 | `bridge/tests/harvest_runtime.test.js` 的真实搬运 handler 和事务边界。 |
| 已有 64、目标 64 | `bridge/tests/harvest_runtime.test.js` 确认找箱、打开、走路和点击均为零。 |
| 敌怪失联与真实死亡区别 | `bridge/tests/combat_session.test.js` 以及 Blaze 专项 handler 回归。 |
| 战斗边缘撤退、侧移和投射物 | 风险和战斗局部测试以模拟世界验证。真实边缘、受伤率和生存能力待实机。 |
| 重启、死亡、重连与旧检查点 | `tests/test_legacy_goal_checkpoint.py`、`tests/test_goal_runtime_migration.py` 与 `tests/test_run_manager.py`。 |
| 非流式工具、部分布光、Studio、音频 flush | `tests/test_game_interaction_routes.py`、`bridge/tests/harvest_runtime.test.js`、`tests/test_audio_delivery.py`。Fabric 编译和物理播放需分别记录。 |

## 可比口径

使用同一组地形与 `walkOnce` 替身比较基线和工作版本的真实 handler。移动目标容差为 1 格，误差取终点到目标的三维欧氏距离。背包和目标数量都为 64 时，从真实取货 handler 统计容器工作。输出存于 `compare-entries.json`，可在仓库根目录运行 `node work/runs/runtime-refactor/compare-entries.mjs <基线工作树> <改造工作树>` 重测。

| 确定性场景 | 实际结果 | 基线回执 | 改造后回执 |
| --- | --- | --- | --- |
| 最后一段不可达 | 离目标 11.511 格 | `succeeded` | `partial` |
| 两段均不可达 | 离目标 23.505 格，原地 | `succeeded` | `blocked` |
| X/Z 接近，位于错误楼层 | 离目标 6.042 格 | `succeeded` | `partial` |
| 已持有目标 64 个，取货 | 库存始终 64 | 报箱子无物品，找箱、走路、打开、关闭各 1 次 | `succeeded`，上述操作和点击均为 0 次 |

判别字节以同一 1.21.1 固定数据和 `0xff` 初值对比。Bridge 动态加载由同一入口计数，基线 48 项，工作版本 49 项；数量的变化仅反映已接线模块。独立入口取消后的旧派发数按收到的 WebSocket `action` 帧计数。重复动作 terminal 消费按 action ID 及 SQLite 记录比对。实际到达误差应按同一维度的三轴坐标计算。非安全静止时间应排除可证实的避险停步，角速度以实际 yaw 最短角差除以采样时间，重规划耗时以 reset 到新路线的区间计。探索净推进使用方向投影和新区域计数，采矿使用净库存变化并区分掉落归因，战斗记录攻击尝试、确认死亡和自身掉血。测试替身的数据仅供契约证据，跨版本真实流畅度、卡顿、受伤率和连续生存差异待实机对照。

## 独立技术复核结论

同一井底存档的前后对照已解除对探索路线修复的否决，脚下支撑、落稳和动作取消的物理回归通过。通过离线、物理回放、G2 隔离实机和安装验证的 `066db0f2551b` 可纳入开发分支。到完整 G1 终点的连续生存、真实玩家客户端音频播放，以及运动流畅度和生存能力的同条件量化需要各自的实机证据。本次独立复核未将这些项目列为已通过。
