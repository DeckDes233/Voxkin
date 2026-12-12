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

## S4 部分下探续接复核

提交 `3e44ec179cde` 从独立源码快照运行 Python 全套，1370 通过、1 跳过、72 警告。S4 与迁移组合 12 项通过，从真实协议解析 `partial` 并使用 `ok=false`、同会话新旧修订和相同 Paper 世界重连的额外复核 8 项通过。Bridge 与 `066db0f2551b` 的 Git 差异为空。日志位于 `stamp-3e44ec179cde/`。

确认的 `partial/no_safe_stair` 可在保留库存变化和已耗预算的同时记为一次安全停步，满足可靠观测时从当前脚位换矿区。原动作未达到的目标深度保持未完成。`natural-04` 的只读 SQLite 检查证实，原动作 `b8ce51e4b3d1` 只启动一次并只入账一次，随后派发换矿区和使用新动作 ID 的下探。原 S4 任务 ID 5 保留，冻结期间的时间按既有显式暂停规则扣除。证据为 `natural-04-s4-recovery-audit.jsonl`，该次复核仅确认续接，未记录 S4 完成。

## 返程阶梯与井底重验

从提交 `5ae15b9ef471d68ede79f324c9641426460fa3ba` 导出的源码，Bridge 799 通过、零失败、零跳过，实际入口加载 49 项动态技能。已安装 Pathfinder 和 Java 1.21.1 物理的专项测试 34 通过，包含开挖三层后从实走阶梯返回、返程支撑消失时停止，以及四向无支撑的旧井底在不同入口下重新避开。支撑回填、未加载区块和本段已落在目标高度时都有各自回归。测试覆盖该次动作已实际走过的返程脚位。

70 项技能的生成清单与提交字节一致，SHA256 为 `7a4af088c8f3a975656da1109a887927c51e9c943350320aaa0a108ea840c7d8`。清单与 Python 工具测试 38 通过。wheel 经隔离安装读取新清单、标签和四个 Studio 资源，内容逐字节对应源码。日志位于 `stamp-5ae15b9ef471/`。

这轮通过 Bridge 返程支撑和井底重验的代码集成。Bridge 最多接收 12 个候选脚位，并在新下探前核对当前已加载方块。由 Core 控制跨动作的世界身份、旧证据接纳和候选选择。全程 S4 实机进展由运行器另行记录。

## S4 井底记忆和旁路回执

从提交 `9788665a8c50` 导出源码，Python 全套 1399 通过、1 跳过、72 警告。该默认跳过项在真实 Edge 下另跑，Studio 浏览器文件 2 项通过。井底记忆、旁路、避险和检查点定向测试 36 项通过。Bridge 与 `5ae15b9ef471` 相同。重新生成的 70 项清单保持相同 SHA256，wheel 隔离安装后的清单、标签和四个 Studio 资源均与源码逐字节一致。日志位于 `stamp-9788665a8c50/`。

Core 只从相同世界和维度的已确认下探回执记录四向皆无支撑的脚位，合并重复点并保留最近 12 个。原版旧检查点中的地表换区点不足以成为井底证据。恢复一段已验收的旱地旁路时，检查原失败、最后一次动作的启动和终态、同一世界的新鲜脚位、库存和剩余硬预算。旁路只消除对应的重复失败告警，原来用过的动作次数、失败项、升级次数和硬截止持续生效。

## 恢复计时与子任务回执

`1314912` 的独立回归通过真实 `RunManager` 恢复 S4 旧退路，等到新的 `strip_mine` 已经开始，再暂停同一任务。旧阻塞原因仍存在时，模拟暂停 120 秒后的硬截止增量实际为零。该版本在这个场景失败，见 `stamp-13149127e84c/active-retreat-clock.log`。`d3222fc9d90c` 修复后，该回归和用户暂停、仍挂起的软阻塞、已耗尽的硬预算、自然续跑预算校验共 33 项通过。保存仍挂起的任务沿用原墙钟，活动任务的玩家暂停保留当时剩余时间，持久化的硬终态拒绝再次恢复。Python 全套 1417 通过、1 跳过、72 警告，隔离 wheel 资源校验通过。日志位于 `stamp-d3222fc9d90c/`。

`f78f148fcf1c` 的 Python 全套 1419 通过、1 跳过、72 警告。子任务回执、旧检查点、HTTP/Bridge 重复与迟到回执、采矿避险组合复核 19 项通过。子任务以方法和动作 ID 共同匹配，保留已确认的回执终态及是否仍需对账，旧动作回执不能覆盖同一方法的新动作。此修复在旧 v3 检查点上重复加载结果一致。隔离 wheel 的 70 项技能清单、标签和四个 Studio 文件与提交字节一致。日志位于 `stamp-f78f148fcf1c/`。

`1a739b937658` 的 S4 组合专项 36 项通过。策略选择结束后，派发前检查井底坐标是否仍属于当前世界与维度。范围改变时丢弃坐标计划并重新规划，未分配动作 ID 或扣除动作额度。证据为 `stamp-1a739b937658/scope-focused.log`。

`f6930bc998ea` 的 Bridge 全套 800 项通过、零失败、零跳过，真实入口加载 49 项技能，安装的 Pathfinder 和 Java 1.21.1 物理回归 34 项通过。世界观察透传已有的弓手火线判定，区分附近弓手可对角色放箭、未发现此类火线、尚未观察三种状态。日志位于 `stamp-f6930bc998ea/`。

`natural-05` 从原 S4 任务 5 续跑，保留 Paper 世界身份和原预算。随后收到横巷 `partial/safe_stop/hazard`，回执与世界观察确认增加 1 个安山岩、实际向前推进 0 格。危险块是 `(50,51,237)`，角色仍站在 `(50.4998,51,236.7)`。S4 仍待完成。原动作与现场证据见 `natural-05-current-recovery.json` 和 `natural-05-progress.jsonl`。

`c96115da3d4e` 的维护停止、自然续跑墙钟、已有硬终态和活动任务玩家暂停共 37 项通过。保存已因待对账动作受阻的任务后，离线维护时长计入原截止；已经重新开始活动的任务仍可在明确暂停时保留剩余时间。日志为 `stamp-c96115da3d4e/maintenance-stop-focused.log`。

## 进食掩护与横巷危险停步

旧 `f6930bc998ea` 的 Bridge handler 在满血 20、饥饿值 7、14 格处骷髅火线无遮挡时返回成功，撤退次数为零。`e156f9b807b2` 用实际 S2 计划的参数重跑，同一个 Bridge handler 选中弓手并发出撤退。实装 Java 1.21.1 方块与 Prismarine 射线核验了离开火线与干地落脚。保持原地或撤退到无支撑脚位会阻塞，取消会回报取消，现场已安全时只回报观察且零撤退。测试提供确定性的撤退位移，真实 Minecraft 实机另行记录。Agent 3 撤销该场景的否决。复现和修复日志分别为 `stamp-f6930bc998ea/s2-full-health-cover-baseline.log`、`stamp-e156f9b807b2/s2-full-health-cover-recheck.log`。

`e156f9b807b2` 的独立 Bridge 全套 803 项通过、零失败、零跳过，实际入口加载 49 项技能，导航和返程物理专项 34 项通过。70 项清单重新生成后 SHA256 为 `191a73dd4e4f7225647bea5a4a3f1e217d57e5c8e8411589bab541e08ec9e651`，与提交一致。隔离 wheel 读取的清单、标签和四个 Studio 文件均与提交逐字节一致。日志位于 `stamp-e156f9b807b2/`。

`d277eeae85ff` 全量 Python 1466 通过、1 跳过、72 警告，横巷、井底、避险及恢复时钟组合复核 52 项通过。将关闭后的 `natural-05` SQLite 以只读方式复制，再从该提交的标准 `RunManager` 入口恢复任务 5。重连观察来自原终态，更新了 Bridge 会话标识。旧动作只入账一次，安山岩增加 1、已推进 0 格，状态保持部分完成。随后派发了一个新 ID 的东向 8 格有顶短巷，动作计数从 26 到 27，派发从 30 到 31，硬截止精确不变。源数据库散列保持一致。此回放确认调度和对账，短巷实际挖掘由实机负责。对应日志位于 `stamp-d277eeae85ff/independent-s4-saved-horizontal.log`。该提交的 Bridge 与 `e156f9b807b2` 相同，wheel 隔离资源复核通过。

`natural-06` 实机接受原停步回执后，东向短巷遇到新的危险，实测仍是零格推进。此时同一有顶脚位已记录南、东两个受阻方向，Bridge 观察显示安全接管已结束。调度器进入 `RECOVERY_FAILED`，余下方向尚未派发。使用同一关闭存档的只读副本与记录的观察，按原存档时间模拟重连，仍是零新派发，发现软截止自动后移约 66.9 秒。硬截止与已用局部恢复次数保持一致。证据为 `natural-06-soft-stop.json`、`natural-06-ground-observation.json`、`natural-06-progress.jsonl` 和 `stamp-d277eeae85ff/independent-s4-paid-recovery-baseline.log`。

## 同一矿点的北侧返程

`3254c341f121` 从已关闭的 `natural-06` Anvil 区域只读解码 Java 1.21.1 方块。四个横向出口均不能平挖。南、西开挖会露水，东侧支撑是水，北侧同高方块是原台阶的承托。提交中的 Bridge 观测找到原路 `(50,51,236) → (50,52,235) → (50,53,234)`。同一份方块数据驱动实装 Prismarine 物理和真实 `walkDryCell`，20 帧后角色落稳在 `(50.49995,53,234.67428)`。区域散列前后一致。日志为 `stamp-3254c341f121/natural-06-anvil.log`。

用以上观测和原 SQLite 的只读副本，在记录的时刻模拟 Bridge 重连。`RunManager` 为同一任务只派一个新 `goto`，目标 `(50,53,234)`，带 `dry_only` 和 `exact_surface`，累计动作从 27 到 28。缺少新几何或换成不同世界时均零派发。三组均保留原来的软、硬截止、动作窗口和已付的一次局部恢复。软截止在正常回放中没有重算。日志为 `stamp-3254c341f121/natural-06-return.log`、`natural-06-missing-terrain.log` 和 `natural-06-wrong-world.log`。动作派发通过离线回放确认，现场完成状态由实机验收。

该版本的独立 Python 全套 1502 项通过、1 项默认跳过、72 项警告。Bridge 全套 806 项通过，零失败、零跳过，真入口加载 49 项动态技能，安装的 Pathfinder 和 Java 1.21.1 物理组合 37 项通过。S2 和 S4 组合 105 项通过，真实 Edge 2 项通过。隔离 wheel 读取 70 项技能及全部 Studio 资源，清单散列、标签和四个文件与提交一致。日志位于 `stamp-3254c341f121/`。

`natural-07` 实机从同一任务执行返程。实际角色爬到 Y52，通用 `goto` 返回 `coordinate_unreachable`，没有达到 Y53。逐格的离线物理与实际派发走的是两种移动入口。用该轮关闭后保存的 Anvil 和实际 Y52 脚位复跑，实装物理的 `walkDryCell` 经 8 帧落稳在 `(50.50146,53,234.59820)`。用同一提交从该轮 SQLite 复演仍零派发，说明旧调度器也没有认出已走到一半的返程。证据为 `natural-07-progress.jsonl`、`natural-07-retreat-stop.json`、`stamp-3254c341f121/natural-07-anvil.log` 和 `natural-07-suffix-baseline.log`。

## 分段返程与部分回执

`31d40d9def96` 的正式逐格返程 handler 使用 N06 和 N07 两份已关闭 Anvil 驱动物理。从 Y51 全程 18 个物理帧，从 N07 实际停下的 Y52 再走 8 个物理帧，均落稳在原 Y53 目标格。仅在测试的内存地图把第二级净空替换为水时，回执准确报告 `partial` 并只记录已站稳的 Y52。真实 Bridge 协议保留 `observed` 中的脚位、目标与逐格记录。三份区域数据的源散列均不变。证据为 `stamp-31d40d9def96/natural-06-handler-anvil.log`、`natural-07-handler-anvil.log` 和 `natural-06-partial-anvil.log`。

通过标准 `RunManager` 对 N07 SQLite 的只读副本复演。原 `goto` 终态和新 handler 生成的嵌套部分回执分别只触发一次同目标 `goto`，带 `mining_return`，从最后已确认的 Y52 脚位继续。错误的已走脚位、缺少新几何、不同世界各为零派发。各组保留原软硬截止、动作窗口和已用局部恢复次数。只在回放副本替换旧回执来验证新协议形状，原 SQLite 散列不变。日志为 `stamp-31d40d9def96/natural-07-legacy-return.log`、`natural-07-bridge-return.log`、`natural-07-bad-steps.log`、`natural-07-no-geometry.log` 和 `natural-07-foreign-world.log`。

该版本的独立 Python 全套 1519 项通过、1 项默认跳过、72 项警告，真实 Edge 另跑 2 项通过。Bridge 全套 818 项通过、零失败、零跳过，实际入口加载 49 项动态技能，实装物理组合 49 项通过。S2 与 S4 专项 97 项通过。70 项清单重新生成后的 SHA256 为 `20e9fd1fc06df6a100dee96b3f660fa36d2d1e3bca6a6901fc5d13e0de15283d`，与提交一致。隔离安装的 wheel 读取清单、标签和四个 Studio 文件，均与该提交逐字节相同。日志位于 `stamp-31d40d9def96/`。

## S4 地表续跑与验收门槛

`dd6aba80fa4c` 的正向回放使用 N07 原 SQLite 的只读副本、完整的世界观察，以及离线采集到的实际换区、上行和落脚帧。标准 `RunManager` 依次派发北侧返程、连通换位到 Y56、两次向北上行到 Y72、走向 Y73 出口、沿露天干路换位约 24 格，再恢复打井。原任务的硬截止、一次局部恢复和两次升级均保留。动作数从 28 增至 35，派发数从 32 增至 39。正向回放在对应动作真实落脚后更新软窗口，源数据库散列不变。日志为 `stamp-dd6aba80fa4c/independent-surface-chain.log`。

Agent 3 否决 `dd6aba80fa4c` 的验收门槛。用实测 Y64 与 Y72 脚位构造当前观察，旧会话终态、当前脚位不同、当前已死亡和明确未准入的回执仍会被判成功。更换 Bridge 会话后旧终态把账本抬到 Y72 并刷新软截止。计划后日落或者出口不再可观察时仍会派发 `goto`。缺回执已能拒绝，Y72 只有干燥落脚时没有被当作封闭地点等待天亮。日志为 `stamp-dd6aba80fa4c/independent-surface-guard-replay-baseline.log`。

该提交的 Python 全套 1516 项通过、11 项失败、1 项跳过。S5 的堡垒重新准入分支把步骤类型变量覆盖为坐标列表，随后成员判断抛出 `TypeError`。Bridge 全套 820 项通过，入口加载 49 项技能，实装物理和观察专项 71 项通过。wheel 隔离安装的清单、标签和四个 Studio 文件逐字节匹配。日志位于 `stamp-dd6aba80fa4c/`。

## S4 干岸续接与 S5 碉堡重新准入

从 `0dde0c9f394ab49ecb7552aefd788d2e2bd2af9f` 导出源码，Bridge 全套 829 项通过，零失败、零跳过，实际入口加载 49 项技能。针对先前 11 个失败的 S5 堡垒重新准入用例，11 项全部通过。Python 测试的导入路径指向该提交的源码快照，Bridge 复用同一锁文件已安装的依赖。日志位于 `stamp-0dde0c9f394a/`。

同一提交通过此前 S4 验收门槛的 14 个独立回放场景。旧会话、旧修订、异世界、脚位变化、死亡和未开始的回执均不入账。重连后的旧回执保留 Y64 及软硬截止，日落或出口观察消失时零派发、零扣动作。有效干燥落脚仍可验收。N07 的正向回放保留原硬截止、一次局部恢复和两次升级，依同一任务执行原 7 步，源 SQLite 散列不变。Agent 3 撤销 `dd6aba80fa4c` 上述验收门槛的否决。日志为 `independent-surface-guard-replay.log` 和 `independent-surface-chain.log`。

按 N08 原检查点时间进行离线回放，同一任务从干燥脚位 `(54,56,219)` 派出向南上行 8 格。缺少已确认的脱险交接时零派发。首次回报未通过准入时，用新动作 ID 再派一次，只扣实际开始的一次动作。三组均保留原软硬截止、局部恢复次数和升级次数，源 SQLite 散列不变。日志为 `natural-08-historical-bank.log`、`natural-08-historical-no-handoff.log` 和 `natural-08-historical-stale-admission.log`。

按 2026-12-12 的实际系统时间，从 N08 原 SQLite 的只读副本调用标准 `RunManager` 恢复任务 5。硬截止为北京时间 2026-12-07 18:13:23。调度器保留原软硬截止、32 次动作和 41 次派发，返回 `blocked/budget_hard_limit`，新增派发为零。源数据库散列不变。同一时段直接调用实机启动前的只读验证入口，旧存档配置的 Paper 端口正在使用，验证在端口检查处拒绝且没有创建目标目录。日志分别为 `natural-08-wall-clock-runtime.log` 和 `natural-08-wall-clock-refusal.log`。

`e8acb47146d23a09f212379509561dd28a122740` 的 Bridge 专项 9 项通过。已加载水格、干燥实心支撑、空气和未知块分别回报。指定方向的有顶短巷在第一次开挖失败和同一路径的缓存拒绝两种情况下均停步，旁边存在可挖候选也没有改向。修正世界后同一入口沿指定方向验收真实脚位和步数。日志为 `stamp-e8acb47146d2/water-bridge-focused.log`。

## 含水层短巷和恢复下探

从 `e8acb47146d2` 导出的 Bridge 全套 831 项通过，实际入口加载 49 项技能。70 项生成清单的前后 SHA256 均为 `90f982e9223f13b3061540b2917ccb129eec84f4f9a2b10d2d248ec23f868c16`。用 N08 原 Anvil 地形及实装 Java 1.21.1 物理回放上行、换矿区和重新下探。角色在 `(75,50,234)` 因相邻方向的四处下一级支撑均为水而停步。两个有顶短巷沿同一个南向各推进 8 格，到达 Z242 和 Z250，随后观测到南侧碎石支撑，并用标准下探到达 Y38。915 个物理帧中无一帧进水，区域与玩家文件散列不变。证据位于 `stamp-e8acb47146d2/` 的 `bridge.log`、`modules.log`、`manifest.log` 和 `water-physics-independent.json`。

从 `60555ffd0f5f` 导出的 Core 使用上述实测地形、脚位和 Bridge handler 回执数据。标准 `GoalRuntime` 实际选择并派发安全停步、两次定向短探和恢复下探四个动作，经协议解析后分别入账。前 3 个动作扣除实际动作数，软硬截止、动作窗口、已验证进展和已达深度段数保持原值。第四步经回执与当前落脚确认后才增加一个已达深度段和一项进展。硬截止、局部恢复次数和升级次数全程保持原值。水层、干岸、地表续跑和清单专项合计 96 项通过，其中包含查询旧 action ID 后续接而不重放、变更脚位及部分进度降级、无干支撑时转回原换区。日志为 `stamp-60555ffd0f5f/water-core-physics-replay.log` 和 `water-core-focused-nvme.log`。Agent 3 的水层接线验收通过。

## 工作台候选与测试磁盘复核

从关闭的 Dec12 第一轮 SQLite 只读检查任务 2，另用保存的 Anvil 和玩家文件驱动 `c93295174eb4` 的工作台重居中逻辑。9 次已启动的工作台合成失败和 7 次未启动的石镐合成都属于同一任务，累计 11 次计入执行的动作与 18 次派发，保存状态无在途或未对账动作。原站位与唯一落点 `(1,65,101)` 的放置碰撞盒重叠。重居中在 2 个物理帧内清除重叠，脚位始终在原干格 `(1,65,102)`。三份源文件的散列保持不变。日志为 `dec12-station-ledger-independent.log`、`stamp-c93295174eb4/station-physics-independent.json`。这轮复演验证移动和落点，合成回执由实机另行核验。

`0dde0c9f394a` 全量 Python 最初使用 F 盘的临时数据库。S0 决策夹具在本机 loopback 超时，`dd6aba80fa4c` 单项也在同一环境超时，关闭第三方 pytest 插件后仍可复现。把同一夹具的 SQLite 依次置于 F 盘文件、内存、F 盘文件，结果分别为超时、通过、超时。记录将大部分等待定位到 SQLite 同步事务与建表，F 盘映射 USB 磁盘。保持源码和归档在 F，后续按授权把 pytest 临时数据库放在 D 盘 NVMe 的新忽略目录。使用内存数据库的诊断不计入功能验收。证据为 `stamp-0dde0c9f394a/loopback-sqlite-diagnosis.log`、`python-experience.log`、`python-experience-minimal-plugin.log` 和 `stamp-dd6aba80fa4c/python-experience-dec12.log`。

Dec12 实机释放 Paper 端口后，重新调用 `0dde0c9f394a` 的预检入口，按实际墙钟拒绝 N08 的自然续跑并报告没有剩余预算。没有创建目标目录，源数据库散列不变。日志为 `stamp-0dde0c9f394a/natural-08-wall-clock-refusal-after-port-release.log`。
