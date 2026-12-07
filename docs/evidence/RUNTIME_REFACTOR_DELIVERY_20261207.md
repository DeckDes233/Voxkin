# 自主通关与玩家探索的运行时改造

本次改造从 `3aa50f5` 创建独立工作树，分支为 `codex/voxkin-runtime-unification-20261207`。主控负责最终装配，8 个 GPT-6.2-Sol 子智能体以 xhigh 分别负责 Core、探索、导航、采集、战斗、交互、音频和独立验证。文件所有权记录在本地 `work/runs/runtime-refactor/ownership.txt`。生产入口、协议和迁移见[接线表](../GOAL_EXECUTION.md)，HTTP 和游戏内命令见[探索接口](../EXPLORE_API.md)。

## 缺陷复核

| 编号 | 修复后可观测的结果 | 入口回归 |
| --- | --- | --- |
| F01 | 自主生存中说“停止”会中断当前游戏动作并清除自动恢复请求。普通聊天保留原目标，“停止播报”只停止语音。 | `tests/test_game_interaction_routes.py` |
| F02 | 两段都没走通返回 blocked。末段没到、楼层不对且有净移动返回 partial。到达必须在同维度满足三维距离。 | `bridge/tests/navigation_runtime.test.js`，三组前后对照见独立报告 |
| F03 | 容器点击发出后取消，保留已知变动和待确认状态。旧窗口迟到时隔离并回收，点击和打开都不会盲目重发。 | `bridge/tests/harvest_runtime.test.js`、`bridge/tests/action_cleanup_runtime.test.js` |
| F04 | 寻找掩体时从 findBlocks 返回的坐标重新读方块，检查支撑、净空与实际遮挡。找不到会返回受阻原因。 | `bridge/tests/navigation_runtime.test.js` |
| F05 | 跳跃前按实际朝向复核落点，90° 转向经过多次物理更新。跨 ±π 时走短弧。 | `bridge/tests/navigation_runtime.test.js` |
| F06 | 攻击尝试、伤害观察、目标失联、确认死亡和拾取分别记录。目标刚被打就卸载时保留失联状态。 | `bridge/tests/combat_session.test.js`、Blaze 和 Golem 专项入口 |
| F07 | 背包已有 64 个、目标也是 64 个时直接完成，找箱、寻路、打开、点击均为零次。 | `bridge/tests/harvest_runtime.test.js` |
| F08 | 非流式模型返回的工具调用也进入统一解析。覆盖仅工具调用、文字和工具混合、流式参数分片。 | `tests/test_game_interaction_routes.py`、`tests/test_tools.py` |
| F09 | 制作和实际布光分开核验。只放了一部分火把时返回 partial 并报告实际数量。 | `bridge/tests/harvest_runtime.test.js` |
| F10 | 终态及断连清理动作进度，诊断缓存保留最近 64 项。会话或修订不符的回执不消耗在途动作。 | `tests/test_action_receipt_lifetime.py`、`tests/test_explore_http_entry.py` |

## 本机存档与续跑

12 月 5 日留下的原世界已通过 S0–S4。第 37 次续跑对应 episode34 的 S5 任务 6，SQLite 完整性检查通过，检查点记录 `budget_hard_limit`。标准 `--natural-resume 6` 在创建副本前拒绝了来源，最新 Paper 日志缺少正常关服和三个维度存盘的记录。这次核验没有新增续跑次数。旧存档中封闭过夜的独立证据在上一工作树的 `work/natural_s0_s6_20261204_local/episode32_sealed_night.json`。

12 月 7 日另开一个同种子空背包的隔离世界，以 Paper 1.21.1-133 在普通难度按自然生存流程自动运行。第一段通过 S0、S1、S2，进入 S3 后暂停以加载实机暴露的寻路修复，三个维度均正常存盘。第二段从原 S3 任务 4 恢复，两个隔离副本的 Paper UID 相同，Bridge 观察中的世界身份与之吻合。暂停前累计使用 3 个动作，新进程接着第 4 个动作采铁。11:40 粗铁达到 9，随后镐损坏，角色自行制作木棍和新镐。此链的第一次恢复单独计数。

第二段的前 205.63 秒保留了 1,782 帧导航追踪。去重后的普通转向指令共 2,117 次，最高角速度 150°/秒。同一瞄准目标内的最大连续转角为 164.85°，采样期间行走 99.83 格。此窗口没有重现整圈转头。离线重放相同的 1,035 帧，改为只输出新增视角事件后，日志体积从 9.01 MiB 降到 1.37 MiB。这个数字衡量日志大小。

井底的旧木镐耗尽后，角色换了木镐，却因为采铁工具的门槛被误用在采煤上，继续等待天亮。实测停点的天空光为 0、脚位有顶盖。已把夜间恢复改成一次有界的触及范围复查，并保留原任务计数。标准隔离副本正常关服时已天亮，封闭矿道的旧夜间决策另用保存的观察复测。Java 1.21.1 的真实方块数据也确认木镐能采两种煤矿。[Java 版煤矿](https://minecraft.wiki/w/Coal_ore)

第三段为独立局的第二次续跑。从原 S3 任务 4、累计 8 个动作接回后，角色沿阶梯回到地表，找到木材，以木板作燃料炼出铁锭，自己做了铁镐、铁剑、盾和桶，S3 通过。随后 S4 的第一次下探从 Y72 到 Y71，目标 Y60。Bridge 于修订 198 确认动作已经开始并取得部分进展，报告 `no_safe_stair`。Core 把这次有证据的停步归到了不可重放的未知结果，任务 5 被阻塞。原始记录为 `natural-03-s4-stop.json`。

每段的标准运行命令、阶段、时间和回执保存在本地 `work/runs/runtime-refactor/`。第一段为 `natural-01.json`，恢复的证据为 `natural-02-resume.json` 和 `natural-02.console.log`，旧世界门禁核验为 `original-world-audit.json`、`original-preflight.log`。原始世界和数据库仅保存在本地。

## 玩家探索实机对照

标准入口 `--saved-world-fixture --fixture-explore` 复制已正常关服的世界，调用本机真实 HTTP 接口。第一份矿道口存档先向东、再向北，两段实际净推进均为 0。创建、重复创建、查询、暂停、改向、恢复和取消均作用于同一 ID，取消后的观测窗口内新增派发为 0。现场复现见 `explore-01.json`。

第二份存档从普通难度的草地出发，实机先向南净走 25.000 格，暂停改向后向东净走 24.801 格。两段都有同会话、更新修订的终态位置回执，取消后 6 秒继续观察，新增派发为 0。总用时 26.2 秒，三个维度全部保存。报告为 `explore-02.json`。这两个专项均未给物品、传送角色或改变游戏时间，和 S0–S6 自然局分别计数。

第三次重新复制第一份矿道口原存档，保持相同出生坐标、东→北方向、朝向和验收条件。原版扫描每个方向完整启动 8 次，均停在原地。离线复现确认，原起点有 3 格净空，升一级台阶的角色会受顶板限制跳高并能落到安全脚位。旧风险代码按 1.25 格的理想跳高拒绝了这条路。改为按相邻台面的必要高度检查，保留身体碰撞、支撑和跨沟净空。相同存档复测首段实际向东推进 5.911 格，恢复后向北推进 1.010 格，两个方向各派发 2 个动作。两段都按部分进展报告，取消后 7 次采样无新派发。见 `explore-03.json` 和 `explore-pit-readonly.md`。

## 如何复核

本轮在 Windows 11、Python 3.10.0、Node 22.23.4 做了工作树基线和 Git 提交归档两次独立检查。基线 Python 为 1,295 通过、1 跳过，Bridge 为 737 通过。固定提交 `13d61ea` 的 Python 为 1,361 通过、1 跳过，Bridge 为 783 通过、0 跳过。实际 Bridge 入口加载了 49 项动态技能，生成清单内的 70 项和安装 wheel 的资源校验相符。两种计数的含义不同。Fabric 客户端 clean build 完成 10 个 Gradle 任务。

其后修复了低顶升阶、空探索重复扫描，以及低饱食时短程补给被长期探索门槛拦住的问题。生产提交 `066db0f` 的 Bridge 完整测试 789/789，加载 49 项，清单 70 项且生成文件逐字节一致。其 Python、安装包输入、Mod 与 `d2b8cd0` 相同。后者的 Python 完整测试为 1,364 通过、1 项默认跳过。另启真实 Edge 单独运行该可选测试，1/1 通过。核验归档位于 `work/runs/runtime-refactor/stamp-066db0f2551b/` 和 `stamp-d2b8cd0c71bc/`。

新增回归还沿同一 S4 任务走过采矿、敌情抢占、撤离和恢复，核对了已入包的钻石以及累计的 4 次派发。该例使用真实 Core 调度、模拟 Bridge 观察。半砖、灵魂沙、两级台阶和一格宽的桥使用真实 1.21.1 Prismarine 物理。客户端音频本轮编译并验证协议与 PCM 消费，物理扬声器首音未测。自然局本轮使用本地策略。旧世界的 DeepSeek 配置缺 `HONOR_VOXKIN_PROVIDER_KEY`，模型适配器在联网前返回缺凭据。本轮没有该模型的新实调证据。没有在 HONOR 或 Linux 重跑本分支全套。

GitHub 上较早的 DeepSeek PR 失败记录落在 Windows 的 Python 3.10「运行测试」步骤。12 月 7 日查到的 PR #25–#28 最新提交的 Python 和 Bridge 检查均为成功，未发现已提交的拒绝审查。本轮独立审查曾因矿道和台阶的实际证据否决具体候选，修复并复测后同意集成代码。[较早的 CI 失败](https://github.com/DeckDes233/Voxkin/actions/runs/47229428199) · [DeepSeek PR](https://github.com/DeckDes233/Voxkin/pull/28)

在分支根目录运行以下命令，使用 Windows Python 3.10、Node 22 和 Java 21。Mod 在 Gradle 8.12.1 完成 clean build。完整套件、模块清单、安装资源以及物理与替身证据的范围见[独立审查报告](RUNTIME_REFACTOR_INDEPENDENT_20261207.md)。

```powershell
python -m pytest tests -q
Push-Location bridge
npm ci --no-audit --no-fund
node --test
node scripts/dump_manifest.js
Pop-Location
git diff --exit-code -- bridge/skills/manifest.json
node bridge/minecraft_bridge.js --check-modules
git diff --check 3aa50f5 HEAD
```

复核参考了所安装的 pathfinder 2.4.5 中路径重置及物理事件的实际调用，也用同版本依赖重现旧回调与新动作争用控制键的情况。协议 767 的序列化修复由非零缓冲区往返验证。Minecraft Java 的移动与恢复还受真实饱食度约束，探索在缺食物时只选择已观察到的本地食物或已确认的安全返回点。[Pathfinder 2.4.5](https://github.com/PrismarineJS/mineflayer-pathfinder/releases/tag/2.4.5) · [协议编译器修复](https://github.com/PrismarineJS/node-minecraft-protocol/commit/c890558d5ffbc6d3c7d0aa1e0e9f2e89c323148f) · [Minecraft Wiki 玩家机制](https://minecraft.wiki/w/Player)
