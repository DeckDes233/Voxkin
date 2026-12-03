# Agent 3 独立实机验收（2026-12-03）

## 否决状态

对本轮集成改动保留合并否决。解除条件是受检集成版本取得同一自然世界连续 S0–S6 的完整证据，以及真实模型、导航、Studio 和玩家接管各自的实机回执。草稿和修复可以继续。此页记录独立验收状态，旧版本的结果保留作对照。

| 影响 | 验收条款 | 当前判定及解除条件 |
| --- | --- | --- |
| 最高 | G1 连续 S0–S6 | 阻塞。旧基线在 S5 结束。`ef611247` 自然轮停在 S4 补铁镐，`713800d` 停在 S3 地表铁矿。`4a2425a` 从另一固定种子经官方入口完成了 S0 和 S1，S2 找羊仍未通过。解除条件是同一受检版本、同一新自然世界完成七阶段。 |
| 高 | DeepSeek 实际执行恢复策略 | `fcba5c3` 已凭同一真实模型请求验证走位及续回原 S5，随后实际采棒仍为 0。解除条件还包括真实库存增加或相关阶段验收。 |
| 高 | Studio 实时证据 | 已实测阶段、下界、轨迹、真模型请求、两次确认走位和回到原任务采集。`_09` 实时浏览器仍显示烈焰棒为 0。 |
| 高 | 导航反复折返和避险 | 固定地图的基础移动与顺路拾取、动态门改道以及单蜘蛛持盾已有实机通过证据。旧版未复现同目标的完整折返，尚缺自然折返和敌情撤退的复核。 |
| 已通过专项 | Studio 连续生存入口 | `713800d` 新世界的正式入口收到一次请求。S0 实际验收后自动开始 S1，取得新实机动作与背包物品。 |
| 已通过专项 | 重启续跑 | `e087d818` 的 Core 重启曾只恢复连接。`3b9839f` 两个新世界分别核验只重启 Core 和只重启 Bridge，均自动续回同一任务并有新的实机回执。 |
| 已通过专项 | G2 玩家拒绝、确认接近及续跑 | `6a6c9a2` 在真实聊天中验证拒绝、接近、同任务恢复及新实物。长稳轮 `e087d818` 另验 600 秒的自然起跑。 |

## 自然通关基线

试验 `agent3_20261203_baseline_03` 运行于 `830ad9050d6595cd2cb8be2e7e5829d618be9012`。相对 GitHub `develop` 基线 `40b0a695b582948f765ce33987e10fa3d4f2cc66` 仅增加任务书。Paper 实际加载 Java 1.21.1，构建 `1.21.1-133-ver/1.21.1@3cb8529`。Temurin 21.0.12.1、Node 22.23.4、真实 Mineflayer Bridge；世界种子 20261022。隔离新世界、空背包起步、普通生存、固定验收预算、本轮无模型配置。按 [Minecraft Wiki 的版本说明](https://minecraft.wiki/w/Java_Edition_1.21.1) 核对 Java 21 与协议版本。

| 阶段 | 任务 ID | 从请求到终态（秒） | 派发／已核验 | 持久化证据 |
| --- | --- | ---: | ---: | --- |
| S0 | 1 | 71.1 | 8／7 | revision 47，背包有木镐和工作台，阶段已通过。 |
| S1 | 2 | 64.7 | 13／4 | revision 121，背包有石镐，阶段已通过。 |
| S2 | 3 | 211.8 | 10／8 | revision 200，封闭庇护所验收通过。该轮无睡觉成功回执，本项仅为当轮 S2 结果。 |
| S3 | 4 | 396.0 | 15／11 | revision 336，背包有铁镐、盾和桶，阶段已通过。 |
| S4 | 5 | 534.2 | 28／17 | revision 552，清点到 1 把钻石镐与 2 颗余钻，阶段已通过。此前在出口下方等待白天，随后继续。 |
| S5 | 6 | 1140.4 | 109／51 | 未通过。重生后补给时 `s5:relocate_material:flint:3:0` 九次物理失败，结束于 `budget_method_attempts`。阶段预算计入 91 个动作。 |
| S6 | — | — | — | 未启动。 |

本机证据目录为 `agent-3/work/acceptance/agent3_20261203_baseline_03/`。22:30:37 到 23:12:27（北京时间）。对已关闭 Paper 的 SQLite 只读复算，七关中五关通过，S6 未启动。Paper 正常保存三界，清理错误为空，来源 `level.dat` 的 SHA256 前后相同。前两次尝试在准备隔离配置与解释器时退出，未启动 Paper，排除于实机统计。复跑入口见 [scripts/README.md](../../scripts/README.md)。

### S5 敌对生物下的真实撤退失败

22:58:43，角色在 (-296.5, 28.0, 208.6) 遭 1.9 格外的僵尸打击，安全反射打断正在执行的 `safe_descend`。首次反击判断三只敌对生物的合计风险过高，尝试撤退。此后约 19.4 秒，Bridge 的 `local_damage`、`local_hostile_nearby`、`local_low_health` 合计调用 `pathfinder.stop` 53 次。最后一次伤害前，角色水平只离开约 0.4 格。22:59:02，Paper 确认角色死于僵尸。重生后继续原 S5 task 6 并恢复部分装备。出入口可达性仍需结合关闭后区块和回放核对。 [僵尸追击和普通难度攻击机制](https://minecraft.wiki/w/Zombie) · [死亡掉落及回收机制](https://minecraft.wiki/w/Die)

## 跟进候选的自然通关

`agent3_20261203_followup_natural_01` 使用完整候选 `f883f9e376624bdafa73b9dbb859d640960dca89`、同样的 Paper 1.21.1、同种子 20261022、新世界、固定验收预算与空背包。S0 task 1 在 57.9 秒通过，8 次派发中 7 次经核验。S1 task 2 在 112.7 秒阻塞，15 次派发有 2 次已验收、9 次真实阻塞、4 次启动前拒绝。S2–S6 未启动。Paper 正常保存三界且退出码为 0。试验报告 `complete_evidence=false`。

S1 的九次真实 `craft stone_pickaxe` 均报告“附近没有地方放工作台”。最后一条 `d8c6b73b7f48` 在 revision 138 回执，角色位于 (0.7, 55.1545, 98.5)，实测水中、非开阔水面、天光 0，未发现附近可用工作台。四格放置扫描完成 2907 次查询，未知 0、可用支撑 0、实际放置尝试 0。关服后复核同 XZ 列的 y47–58 为水源，y59–61 为空气，y62 为石头。九次失败都在同一 XZ 格，水平只变化约 0.12 格，角色曾从约 y52 下沉到 y48，再因低氧回到 y56 附近。存档位置升到 y58.92，仍未落地。解除 S1 阻塞需用新鲜世界观察证明脱离水体、取得稳定工作面并让石镐实物入包。 [水中上浮与空气供应机制](https://minecraft.wiki/w/Water) · [天光机制](https://minecraft.wiki/w/Light) · [工作台合成规则](https://minecraft.wiki/w/Crafting_Table)

本机证据位于 `followup/work/acceptance/agent3_20261203_followup_natural_01/`。原始回执位置在任务最终状态的 `action_history[].result_data.observation` 和 `placement_diagnostics`。关闭后地形来自该轮存档，不用来替代操作发生时的在线回执。

### 5218b09 完整候选停在 S1

`agent3_20261204_integrated_natural_01` 的 commit 为 `5218b0965f7c4e350c8ace988194e38157d29913`。同种子 20261022，新世界，空背包起跑，无模型或地形注入。S0 task 1 于 66.1 秒通过。S1 task 2 曾落到 (0.5001,51.9727,99.5) 水中。普通自救动作 `09c5cd1342cd` 被低氧反射接管。Bridge 随后记录 19 次已恢复呼吸但未找到安全岸边。人工观测窗结束前的 74 条独立湿帧均保持 (x,z)≈(0.5001,99.5)，生命值为 20。

在 S1 持续 819.1 秒后，验收方从本轮 Studio 的正常停止入口结束观察。停止前 revision 286、实际位置 (0.5001,58.6855,99.5)，固定阶段计入 2／120 个动作、14400 秒期限未到。S1 未完成，S2–S6 未启动。Paper 退出 0，保存三界，源世界 `level.dat` 哈希前后一致。本机试验目录在 `natural-live-v3/work/acceptance/agent3_20261204_integrated_natural_01/`，其中 `observer_stop.json` 记录人工终止前的观察，`stage_summary.json` 保存阶段状态。

### ebc8d3b 自然候选从水后重生，补木失败

`agent3_20261204_integrated_natural_02` 使用 `ebc8d3b42c08e8816589fbc91adfeb015d275c48`，固定正式验收预算，同种子 20261022 的新世界、空背包、无模型或注入。S0 49.4 秒完成。S1 task 2 的动作 `55198ac0b0da` 实得 11 块圆石，最低验收 3。01:03:59.384 该动作结束。01:04:00.792 的真实避险帧 revision 63 在 (0.7844,51.3727,98.3)，氧量 8、生命 20。Paper 于 01:04:18 记录溺死，调度器于 01:04:24.912 在同一世界重进同一 task 2。最后一次拾取与低氧之间缺逐帧位置，落水的具体起步动作仍需复现。

重生后，明确换区的动作 `714d0312b247` 真执行并通过移动核验，来源是本地策略，未取得木料。随后 `s1:mine_collect:wood_log` 共九次真实搜索失败。另有两条启动前拒绝未计作物理失败。终点 (60.3035,66,245.5307)，Paper 观察生命 20。S1 在 317.8 秒触及方法尝试上限，阶段计入 17 个动作。S2–S6 未启动。Paper 退出码 0、三界保存，源种子文件哈希一致。本机证据在 `natural-live-v4/work/acceptance/agent3_20261204_integrated_natural_02/`。

### fcba5c3 自然链通过 S0–S3，在 S4 补木时结束

`agent3_20261204_integrated_natural_03` 在 `fcba5c325caee7203f56e63867efb2bdd70b71d3` 运行。新世界种子 20261022，空背包，原固定验收预算，无模型、布景或人工阶段切换。结果来自同一 Paper 和任务账本。

| 阶段 | 任务 | 实际用时 | 真实结果 |
| --- | ---: | ---: | --- |
| S0 | 1 | 41.9 秒 | 通过，revision 41。 |
| S1 | 2 | 202.8 秒 | 通过，revision 108，石镐入包。 |
| S2 | 3 | 136.1 秒 | 通过，revision 172，封闭庇护所。 |
| S3 | 4 | 1021.5 秒 | 通过，revision 496，铁镐和盾入包。 |
| S4 | 5 | 1377.9 秒 | 采到 1 颗钻，未做钻石镐。补木换地触及方法尝试上限。 |
| S5、S6 | — | — | 未启动。 |

S4 的 `b21ec4db26a5` 用真实铁镐取得 1 钻，后续钻矿目标多次未能到达，最后铁镐已不在背包。返回干地后，`04eb4a6c9ef4` 在 64 格内没有采木候选。`154fefe3faca` 在 128 格内试了 (107,68,20)、(-65,63,26)、(-50,63,11) 三处，其后没有原木入包，脚位只变化约 0.03 格。避开这三个目标再扫也没有新候选。普通换区 `03fe8b44712a` 真尝试 12 个落点，都未完成换位。

从 `3e15edd36e2c` revision 937 到 `2fd721718c9b` revision 975，九条真实连通换区以相同脚位 (-7.5222,73,73.5000) 开始和结束。每条的 `attempted_positions=[]`、`dry_ground_extent=16.0534`，要求最少换位 16 格。该处是天光 15 的外坡干地。关闭区块显示东侧可落到 y72，北、西邻格须上两级，南侧须上三级。最后 `s4:wood_search:overworld:-1:9:2:surface:wood_log:relocate:connected` 达 9 次失败上限。终态存活、生命值 20。Paper 退出 0，三界存盘，源种子文件哈希相同。证据在 `natural-live-v5/work/acceptance/agent3_20261204_integrated_natural_03/`。

### db42b54 从自然 S4 旧停点找到木料并补做石镐

`agent3_20261204_s4_wood_saved_01` 在 `db42b5494fba2a45fd8709f4a781acc69eb04923` 复制 `fcba5c3` 自然轮封存的 S4 世界，从 (-7.5222,73,73.5000) 原位另建 S4。角色保留原有 1 颗钻石、盾和水桶，起步无木料或铁镐。无模型、坐标或物资注入。`70762ef13e5b hunt_animal` 先走出旧停点，后续 `a0037acc4b1c` 确认 64 格内未找到木料，`f6a340d9d302` 扩至 128 格后进入林地并实际采得 4 根橡木。`b5a7737edb18` 随后核验石镐入包。短距干地换区分支在这一轮没有触发。

之后 `0acace6f7b77 hunt_animal` 在靠近夜晚时未找到可安全狩猎的动物。601.4 秒专项观察窗结束时，现场仍在等安全食物补给，Paper 存盘日相为 19774，尚未进入次日。终帧 revision 189，脚位 (-70.5,72,216.5)，生命与饥饿为 20 和 18。背包有 2 根剩余橡木与石镐，仍无铁镐，钻石仍为源档的 1 颗，S4 未通过。Paper 正常退出、保存三界，源玩家文件哈希一致。证据在 `s4-supply-live-v6/work/acceptance/agent3_20261204_s4_wood_saved_01/`。 [Minecraft Java 昼夜周期](https://minecraft.wiki/w/Daylight_cycle)

### db42b54 自然 S3 熔炼窗口失败后的实际物资

`agent3_20261204_integrated_natural_04` 在 `db42b5494fba2a45fd8709f4a781acc69eb04923` 的同种子新世界连续运行。S3 在 (-65,63,27) 放置熔炉。`de55fe13e6cc` 核验 revision 322，熔炉被遮挡，背包有 9 个原铁。`638164f0a59f` 核验 revision 337，窗口或周围安全状况变化，背包降至 1 个原铁、0 个铁锭。02:36:20 Paper 自动保存的同区块经只读 NBT 核验，该炉成品槽 2 有 8 个铁锭，原料槽和燃料槽已空。中断没有阻止炉内炼成这批铁锭，角色当时未取回。

同任务后来用 `de8f86db9e09` 再次熔炼并取得制作所需物资，`3e4ded67dad3` 和 `d0e504a83ce1` 分别核验铁镐和盾入包。炉槽及回执的合并证据在 `natural-live-v6/work/acceptance/agent3_20261204_integrated_natural_04/agent3_furnace_read_only_snapshot.json`。

### 同一座熔炉的暂停与续跑

`agent3_20261204_furnace_pause_recovery_01` 使用 `3b9839ff1b75886b9794d671fc1101c402a691b5` 和一个新的隔离 Paper 世界。S0、S1 真做出工具后，专项只加入原铁 16 和煤 2。S3 task 3 放置自用熔炉 (3,64,99)，`68e024f78103` 和 `2977818c477f` 分别正常炼得 8 锭、1 锭，随后角色实际收回这座已空熔炉。

观察器在规定窗口内没有同时捕获同炉在途动作、已扣背包原铁和槽内部分成品。未触发正式暂停，`recover_owned` 本轮未得到实机验收。Paper 正常退出 0、保存三界，原种子哈希和工具摘要前后一致。本机证据在 `cognitive-v7-live/work/acceptance/agent3_20261204_furnace_pause_recovery_01/`。

`agent3_20261204_furnace_pause_recovery_02` 使用 `ef611247d23f2137c221aabd959674f2f7a5c156`，用服务器背包取代熔炼中的客户端背包采样。S3 task 3 实际放置同一炉 (0,64,104)，首次观察到自用炉、动作 `ff453d75a9e0` 与当前执行器相符后，辅助工具未读到预期的炉槽文本并停止。未触发任务暂停。Paper 关服保存的同炉 NBT 确认槽 0 原铁 7、槽 2 铁锭 1，证明炉内确有部分成品。Paper 退出 0、保存三界，原种子哈希一致。本机证据在 `furnace-recovery-live-v8/work/acceptance/agent3_20261204_furnace_pause_recovery_02/`。 [Minecraft Java 熔炉槽位](https://minecraft.wiki/w/Block_entity_format#furnace)

`agent3_20261204_furnace_pause_recovery_03` 用同一精确提交重跑，正式通过熔炉中断专项。新隔离世界中的 S0、S1 实际做出工具，随后只加入原铁 16 和煤 2。04:07:59，Paper 逐槽确认原动作 `87a29f9384f2` 正在自放熔炉 (-2,64,99) 中熔炼，槽 0 原铁 7、槽 2 铁锭 1，角色实际背包剩原铁 8、铁锭 0。Studio 正常暂停同一 S3 task 3，Bridge 回执原动作 `cancelled`。04:09:09，任务仍暂停，Paper 同一炉只剩槽 2 的 8 个铁锭。

恢复后，同任务、同一 Bridge 会话的新 `smelt_batch` 动作 `dac95b31eb12` 带 `recover_owned=true`。动作 04:09:11 实际取得同一自用炉的 8 个铁锭，无新增原料或燃料。SQLite 启动和成功事件为 85、87，终态 revision 110 仍持原铁 8、铁锭 8。Paper 于 04:09:18 退出 0 并保存三界，关闭后独立 NBT 读取确认同一炉物品槽全空、角色原铁 8 和铁锭 8。源种子哈希相同。证据在 `furnace-recovery-live-v8/work/acceptance/agent3_20261204_furnace_pause_recovery_03/`，其中 `result.json` 记录真回执。观察器 SHA256 为 `be6c142510c761c89407772dc7f27ff6bb6e48518e47cb2dbf76cd2071c576f7`。结束条件是取回该批成品，S3 阶段仍未完成。

### db42b54 自然链在地下补桶时结束

同轮固定正式验收预算 120 个动作／14400 秒。S0、S1、S2 在同一世界、同一会话依次于 35.5、71.5、265.3 秒通过，对应验收 revision 39、78、203。S3 task 4 于 1039.9 秒终止，计费 33 次。S4–S6 未启动。Paper 正常退出、保存三界，清理无误，源世界 `level.dat` 哈希一致。

此轮后一次实机熔炼 `de8f86db9e09` 用木板炼成 4 个铁锭，随后做铁镐和盾。S3 末态 revision 577 位于 (-55.4753,42,-2.5)，生命值 18，天光 0，现场回执没有已知近处地表出口。背包有 11 个原铁，铁锭、煤和桶均为 0。较早的地表炉在 (-65,63,27)，终局 Paper 存盘时仍有 8 个可取铁锭。

`2fc5bf3b10ad`、`ad46a98a25bd`、`2768619dc9aa` 的同一方法键为 `s3:surface_route:shelter_anchor`。三个实际动作均以相同坐标 (2,67,104) 为目标，核验半径 3，均因路径超时失败。另外两条因过期观察未启动。旧庇护所地基位于 (2,66,104)，这个远端坐标是庇护所内的高度。第二和第三次失败在几乎相同的洞内脚位结束。终态 `coordinate_unreachable`，调度器没有当前可核验的恢复动作。本机证据在 `natural-live-v6/work/acceptance/agent3_20261204_integrated_natural_04/`。

封存区块显示实际脚下 y41 为石，y42–44 为空气，角色可以在洞内先走另一段干地。用生产逐格步行和 Prismarine 物理从最后脚位回放，模拟角色沿 11 个相邻落脚点走到 (-59.351,53,4.464)，没有到地表。在该局部搜索范围内 52 个可达干地落点的天光均低于 12。本段是关闭世界回放，仍需在 Paper 验证后续回程。 [Minecraft Java 跳跃机制](https://minecraft.wiki/w/Jumping)

### 1323e75 从旧 S3 地下停点实际做桶

`agent3_20261204_s3_cave_saved_01` 使用 `1323e7564884b3c58b457a683eea0983ad453acf`，从 `db42b54` 自然 `_04` 的封存地下脚位另起 S3。真实三界、玩家和出入洞相关区块哈希与原档一致。因另一个独立 Paper 使用了原存档的游戏端口，本轮为中转输入重建了未监听的端口配置，保留相同存档字节。源世界与玩家未变，无模型、位移或物资注入。

`b5674d4bff44` 在地下真实采到煤 1，`9d7aa521c1b9` 用煤炼成 5 个铁锭。随后 `f606b92bb909` 核验铁剑，`db4f4e84e0c5` 核验桶入包。阶段在 84.9 秒、4 次计费动作通过，revision 37，终点 (-54.5,43,-1.4765)，生命值 18，桶 1，剩余原铁 6。新任务的煤炭搜索次数从零开始。依靠洞内燃料完成阶段，未触发旧庇护所回程、短阶返地表或旧炉成品回收。Paper 退出 0、保存三界，清理无误。本机证据在 `s3-cave-live-v7/work/acceptance/agent3_20261204_s3_cave_saved_01/`。

### bda8ad3 自然链在 S3 开阔水停下

`agent3_20261204_integrated_natural_05` 使用 `bda8ad358d392226337c71ce99e7104839364bd7`，同种子 20261022 的新世界、固定验收预算、空背包、无模型及注入。同一世界先后完成 S0、S1、S2，实际 38.3、97.4、234.1 秒，验收 revision 41、84、162。S3 于 714.9 秒因 `budget_method_attempts` 阻塞，S4–S6 未启动。29 次计费动作，保留原 120 个动作和 14400 秒阶段预算。Paper 正常保存三界、退出 0，清理无误，源种子哈希不变。

S3 补木后进入开阔水。`swim_out {shallow_exit:true}` 共 14 次真实失败，各持续 25.65–26.00 秒。另有 4 条因过期观察未启动。两种湿区方法键累计分别为 9 次和 5 次。138 份独立湿帧从 revision 292 至 429，同一 Bridge 会话，水平坐标保持 (-42.5,61.6004)，垂直在 y59.76–62.86 起伏，生命值 20。最终 Paper 存档脚位为 (-42.5,60.9444,61.6004)，生命值仍为 20。

封存区块中，脚位的 y60–62 与四邻均是源水，y63 以上是天光 15 的敞开空气。用生产连接岸线判定复算，半径 12 格内没有合格干岸，最近岸格为 (-56,63,63)，水平距 13.138 格，草方块承托、天光 15。原代码在同地形的 Prismarine 回放中只起伏、水平方向无位移。只在离线回放中将现有半径上限从 12 改到 16 后，模拟角色游至 (-55.4003,63,63.5000) 干岸并站稳，未施工。扩大找岸范围的实际行为仍需 Paper 复核。本机数据在 `natural-live-v7/work/acceptance/agent3_20261204_integrated_natural_05/`。 [Minecraft Java 游泳机制](https://minecraft.wiki/w/Swimming)

### f456a6b 从原封存开阔水实际游到干岸

`agent3_20261204_s3_open_water_saved_01` 使用 `f456a6b3fb3bf4d9bd74c266207211b9d9cebaa9`，从 `bda8ad3` 自然 `_05` 封存世界的原角色位置另起 S3。revision 2 的实际登录坐标为 (-42.5,60.9444,61.6004)，无模型、位移或物资注入。开始时水域观察确认角色在开阔水中；`a6ee19b33979` 实派 `{shallow_exit:true,radius:16,timeout:35}`，随后有原始 `connected_bank_reached` 事件、成功回执及干地观察。revision 13 角色站稳 (-56.2620,63,63.5004)，生命值 20，`dry_footing=true` 且 `connected_land=true`。

角色继续同一个 S3 task 1。搜木过程中有第二次真实落水，`d7b268ae73e3` 在约 (-75.5024,63,62.4003) 再确认相连干岸。后续 `44cdc695969f` 在 128 格搜索范围实际取得原木，`3aad53411734` 实采铁矿，`627c64320514` 炼成 3 锭，`dd790d4a1c1b` 确认铁镐入包。602.4 秒专项窗口结束时，revision 306，生命值 18，现有橡木 14、原铁 6 和铁镐 1，仍缺盾和桶。此轮通过真实开阔水上岸和后续实物进展，S3 阶段未完成。Paper 正常保存三界并退出 0，源玩家哈希一致。本机数据在 `s3-open-water-live-v8/work/acceptance/agent3_20261204_s3_open_water_saved_01/`。

### ef611247 自然链从矿洞返回地面，补铁镐失败

`agent3_20261204_integrated_natural_06` 使用 `ef611247d23f2137c221aabd959674f2f7a5c156`。种子 20261022、新世界、空背包，固定每阶段 120 个动作和 14400 秒。全程由同一 Paper 1.21.1 和 Bridge 会话运行，无模型配置及布景。

| 阶段 | 任务 | 用时 | 计费动作 | 实际验收 |
| --- | ---: | ---: | ---: | --- |
| S0 | 1 | 42.7 秒 | 7 | revision 40，木镐和工作台。 |
| S1 | 2 | 52.0 秒 | 5 | revision 71，石镐。 |
| S2 | 3 | 278.5 秒 | 9 | revision 162，准备过夜目标满足。 |
| S3 | 4 | 355.4 秒 | 12 | revision 286，铁镐、盾和桶。 |
| S4 | 5 | 2178.7 秒 | 64 | revision 1006，1 颗钻石，钻石镐缺失。补铁失败，阶段挂起。 |
| S5、S6 | — | — | — | 未启动。 |

S4 实际动作 `c71ed2fc925f` 有 18 条靠近钻矿日志，17 条矿面路线未验实。03:56:32 拾取 1 钻。随后同动作回执 `diamond_pickaxe_missing`，原生 Bridge revision 358 到 359 观察到铁镐 1→0，生命值仍为 20。03:55:41 Paper 上次存盘的铁镐标记已有 206 点损耗，04:00:41 原生统计累计使用 250、损坏 1、丢弃 0、死亡 0、深板岩钻矿 1。真实铁镐用尽。 [Minecraft Java 铁镐耐久](https://minecraft.wiki/w/Iron_Pickaxe)

最初返地表动作 `626b92611f47` 在 (-18,-7,14) 观测到 `no_safe_ascent`。同一 S4 随后靠实际短台阶从 y−12 向上，04:26:46 在 (-18.499,65,80.558) 留下首次干地、天光 15、邻接地面的新观察 revision 905。进一步回到旧庇护所附近，64 格搜索木料无结果，128 格的 `fec80a994360` 才真实收得 5 根橡木，`8de0dd54cc60` 做出石镐。

补铁的 `88db5d3b2cc0` 和 `bc97b6c4cfd4` 都报告附近候选矿面找到了却无法可靠抵达，两次分别记录 6 和 7 次路线扫描，动作没有新增原铁，背包一直保留原铁 1。两次回执首个被拒矿面为 (-77,67,221)，中间另有一次启动前过期拒绝。终态 (-70.503,75,219.709)，生命值 20、天光 15，`ore_route_stalled` 后缺可派发的恢复动作。Paper 于 04:29:18 保存三界并退出 0，源种子哈希一致。独立报告 `complete_evidence=false`。本机证据在 `natural-live-v8/work/acceptance/agent3_20261204_integrated_natural_06/`，含完整收尾摘要、回执与逐帧只读复核。 [Minecraft Java 铁矿采集](https://minecraft.wiki/w/Iron_Ore)

### 同一原生矿口的铁镐耐久实机对照

`qa_s4_native_pick_old_01` 对 `ef611247d23f2137c221aabd959674f2f7a5c156`，`qa_s4_native_pick_new_01` 对 `713800d7876211b1a61ed73fa8f235f563c62f46`。两轮从同一关服 `_05` 复制只读原区块，保留钻矿 (-17,-11,11) 和原挡岩 (-17,-11,10)。隔离布景把角色放到同一个原生干地脚位 (-16.5,-12,9.5)，装备剩两次使用的铁镐和一把新木镐。该站位是源区块中可用来重现同一矿面的脚位，历史自然轮的实时脚位另见上段。

旧动作 `nav-s4-pick-1-8e4353` 实际挖掉原挡岩和钻矿，Paper 记录铁镐使用 2 次、损坏 1 次、木镐使用 0 次。收到 `diamond_pickaxe_missing`，背包没有新增钻石。新动作 `nav-s4-pick-1-81d2e2` 同样挖掉两块原生方块，Paper 记录木镐和铁镐各使用 1 次、铁镐损坏 0 次，背包保存该铁镐的损耗 249。新回执为 `resource_uncollected`，背包也没有新增钻石。铁镐耐久保护局部通过，真实钻石拾取仍未通过。

两轮均有真实 Paper 前后存盘及三界正常收尾，源模板指纹一致。证据和原始回执在 `agent-4/work/navigation/qa_s4_native_pick_{old,new}_01/`。辅助脚本 SHA256 为 `2f69017292833731d4246e4316a7d15fba33316cdf4e2372a3dbc48ee743106c`。

`qa_s4_native_pickup_03` 在 `139b0b704b6cd4f316e9b36a97fa2d3934768456` 使用同一关服区块、同脚位和同起始两把镐。新动作 `nav-s4-pick-1-239dbc` 返回真实成功。Paper 存盘确认钻石 0→1、深板岩钻矿实际挖掉、铁镐只用 1 次且背包保留损耗 249 的铁镐。木镐用于原挡岩和相邻普通岩石，各用一次。服务端确认相邻 (-17,-12,10) 由深板岩变为空气，脚下承托 (-17,-13,10) 仍为原深板岩。实际终点 (-16.671,-12,10.528)，角色生命值 20，无死亡。

04:55:10 Paper 保存三界、正常退出，源模板哈希相同。该轮通过同矿口的保镐及实物拾取，固定布景与自然 S4 连续运行各自记录。原始证据在 `agent-4/work/navigation/qa_s4_native_pickup_03/`，观察器 SHA256 为 `2f3ba3c367fd515b4825723c11f748ec914dfa34cfb51c3ddb2176eb1bef635a`。

### 713800d 新自然世界于 S3 再现铁矿面和换位阻塞

`agent3_20261204_integrated_natural_07` 使用 `713800d7876211b1a61ed73fa8f235f563c62f46`，同种子 20261022、全新自然世界、固定每关 120 动作与 14400 秒。无模型、布景和人工逐关启动。S0、S1、S2 分别在 40.2、59.8、322.8 秒通过，账本验收 revision 41、78、183。S3 task 4 在 139.7 秒终止，计费 27 个动作。S4、S5、S6 未启动。

S3 自行走出庇护所，`89eef4d1178b` 取得木料，随后 `2b7bf3a60e0b` 从 (-72.315,74,217.500) 开始查找铁矿，回执 `ore_route_stalled`，实际原铁 0。首次失败矿面 (-77,67,221) 与上一候选自然轮的 S4 补铁失败坐标相同。当次查找只有一次路线扫描，真实脚位没有变化。同一任务随后多次实走在 x≈−72.3 与 x≈−65.5 之间，水平探查在第 8 格终止，邻位阶梯下探没有实心支撑。

原任务的地表换位有 9 次真实失败。前四条回执各记录 12、12、12、2 个尝试点，后五条已无候选可尝试，又收到两条启动前过期拒绝。最终 revision 318 位于 (-72.314,74,217.486)，干地、天光 14、生命值 20，背包有石镐、原铁与铁锭均为 0，方法达到物理失败上限。04:41:49 Paper 正常三界保存并退出 0，源种子指纹不变。独立依据在 `natural-live-v9/work/acceptance/agent3_20261204_integrated_natural_07/`，其中 `agent3_closed_recheck.json` 确认 `complete_evidence=false`。

### c5f5932 从 S3 原停点取得铁装备

`agent3_20261204_s3_iron_drop_saved_01` 用 `c5f5932d168dd812dafe24237b90d9ed6735f635` 复制上轮已经关服的真实世界，从同一脚位 (-72.314,74,217.486)、同背包新开一个 S3。隔离中转只调整副本端口、去掉临时凭据。原三界、角色、停点地形和封存 SQLite 前后指纹一致。本轮无需人工传送、资源或模型。

第一条找铁 `789089b81b88` 实际下降到地下、采得原铁 8，石镐用尽，回执 `partial`。同任务 `dac8315b4faa` 真做出替代石镐，`b7f87e8c97b7` 随后续采。Paper 保存统计独立确认累计拾取原铁 13、石镐破损 1、死亡 0。随后两次熔炼实际出铁锭 8 和 1，中间 `717fef0c3641` 从邻近矿面拿到煤。

S3 task 1 在 364.8 秒通过。终态 revision 132 在 (-84.527,46,218.5)，角色生命值 20，铁镐、盾、桶及原铁 4 在包。Paper 05:12:56 正常保存三界并退出 0。第一条找铁已取得实物，其后沿同一任务继续采铁与制备装备，没有派发带 `allow_supported_drop` 的地表换位。本轮证实在该封存地形上 S3 复验通过，地表下降换区仍待实机覆盖。本机证据在 `s3-iron-drop-live-v11/work/acceptance/agent3_20261204_s3_iron_drop_saved_01/`。

### c5f5932 两格下落的真实 Bridge 组件对照

`qa_s3_native_supported_drop_01` 在同一精确提交的隔离 Paper 载入原 S3 停点区块。在两次独立真实 `explore_mining_site` 动作之前将测试角色放到同一出生脚位 (-72.314,74,217.486)，动作期没有传送或地形注入。Paper 先核实原上沿地面和 y72 的落脚空气、下方原生草方块。关闭两格下落选项的对照 `nav-native-drop-1-d75aa3` 没有完成换位，干地图范围 6.814 格，服务器脚位保持。

开启 `allow_supported_drop` 的 `nav-native-drop-2-df4792` 实际从 y74 降至 (-73.7,72,217.500)，同动作到新矿区并返回成功。Paper 最终存盘脚位 (-89.5313,72,217.5006)，水平净移 17.217 格，仍站在支持面，生命值 20、死亡统计不变。实测下方草方块保留。该专项验收 Bridge 的两格下落与换位，涵盖场景指定参数，没有继续 S3 或采铁。

两场真实回执已写入 `agent-4/work/navigation/qa_s3_native_supported_drop_01/receipts.jsonl`，Paper 于 05:22:14 正常保存三界。汇总包装器写完原始回执后遇到字段名错误。字段已修正，`agent3_qa_component_recheck.json` 以原始回执及实际服务端位置独立复算，并读取成功动作的 36 条原始导航帧。 [Minecraft Java 下落伤害机制](https://minecraft.wiki/w/Fall_damage)

### 从同一个水穴复测 S1

`agent3_20261203_recovery_s1_water_01` 用 `6e7487b825b48746e36febefffbb82ac9119d96d` 从上轮关闭的世界复制三界和玩家，单开原预算的 S1。23:36:40 从 (0.7, 58.9201, 98.3) 原位登入。两次 `swim_out` 都被低氧避险抢占，Bridge 两次报告恢复呼吸但没到安全岸。中间还在 revision 28 派发了 `fe6a1547fe47` 合成，终态 revision 32 仍为水中，3053 次查询得 0 个支撑、0 次放置。派发事件未保存完整 revision 28 地形；危险状态确证来自同一动作终态。

23:38:14，真的 Paper 死亡消息为溺水。角色重生后通过采集、补料和制作，S1 阶段于 398.2 秒完成，有石镐入包。水中脱险判定仍然失败；返回干地发生在重生后。Paper 退出码 0，三界保存，原始玩家存档哈希前后相同。来源、动作证据和本次结果保存在 `recovery-candidate/work/acceptance/agent3_20261203_recovery_s1_water_01/`。

### 12 月 4 日同水穴重测

| 版本／试验 | 实际结果 |
| --- | --- |
| `fd398e46`／`recovery_s1_water_02` | 8 次实际 `swim_out` 均命中 `blockIsWater is not defined`，第 9 次在低氧避险下未启动。角色溺亡，重生后的采木触发同一个首要运行错误，S1 58.0 秒未通过。 |
| `48457e6`／`recovery_s1_water_03` | 水检测绑定修复，实际进入 `swim_out`；在约 (0.3,57.2,99.5) 的水体被困，再次溺亡。重生后独立收集与合成得到石镐，阶段于 315.3 秒通过。水穴脱险仍失败。 |
| `653f879`／`agent3_20261204_recovery_s1_water_04` | 原动作 `ac4387cbbcc6` 被低氧接管。00:17:58，Bridge 本地自救确认靠岸。随后同会话 revision 36 在干燥石台 (1.7,59,98.7)，生命值和水中起步相同。动作 `40e927593b29` 确认石镐入包，随后制作石剑和炉，S1 于 94.2 秒通过。Paper 没有记录该角色死亡。 |

三轮 Paper 均退出 0 并保存三界。原始 Paper 日志、任务账本与回执分别在 `s1-live-v2`、`s1-live-v3` 和 `s1-live-v4` 的对应试验目录。v4 的水下起点约 (0.7,56.96,98.3)，是原存档恢复后角色实际所在位置。v4 确认这一进场点的本地避险与干地合成。

### 从 5218b09 水穴停点复验

`agent3_20261204_natural_stop_s1_v5_01` 用 `5cfc7c3a9daa23afb3b76d2c60d6d8a6aba0435d` 从上轮关闭的三界和原玩家位置复制，单开 S1。11 次派发内两次因过期观察未启动。另九次 `swim_out` 都实际出发，均在约 25 秒确认恢复呼吸但未到安全岸，最终以 `budget_method_attempts` 在 236.3 秒结束。最后动作 `42307c211898` 的终态 revision 89，(0.5001,58.7906,99.5)，仍在非开阔水体、天光 0、生命值 20。85 条独立帧的水平坐标不变，未制作石镐，Paper 无死亡记录。Paper 保存三界，源玩家存档哈希一致。证据目录是 `s1-natural-recovery-v5/work/acceptance/agent3_20261204_natural_stop_s1_v5_01/`。

复核关闭后的两次区块数据，未通过的自然世界与 v5 副本在这片水穴内方块一致。它们与先前通过 v4 的源地形有 24 处局部差异，水面旁的石壁和空气柱位置不同。在自然世界封存方块上，Prismarine 回放给模拟角色满氧或没有氧量字段，均能恢复呼吸，均未移动到干地。该回放定位了两个保存点的差异。真实 Bridge 没有在这些 WS 帧上报氧值，当前不能据此判定实际氧量元数据是否丢失。解除此阻塞需从当前封存脚位实机验证换位、干地及后续合成。 [Minecraft Java 1.21.1 水中机制](https://minecraft.wiki/w/Water)

### v6 从同一持久化水穴成功靠岸

`agent3_20261204_natural_stop_s1_v6_01` 用 `ebc8d3b42c08e8816589fbc91adfeb015d275c48` 从相同的自然失败存档复制。普通 `831776acca9e swim_out` 从 revision 4 开始，Bridge 观察起始氧量 18，01:01:53 确认实际靠岸。只读比较 Paper 停服前后的区块副本，(0,58,100) 从水源变为圆石，(0,59,100) 从泥土变为空气，(0,60,101) 从空气变为工作台。

同一会话 revision 9 开始 `94b5509c67e4`，实际石镐入包，此后做出石剑和炉并完成 S1。终态 revision 27 位于 (0.5001,59,100.3708)，生命值 20。阶段请求至终态 15.9 秒，运行器记录 16.0 秒。Paper 保存三界，退出码 0，未记录角色死亡，源玩家哈希不变。缺失氧量元数据的对照来自闭服模拟。Paper 证据在 `s1-supported-shore-v6/work/acceptance/agent3_20261204_natural_stop_s1_v6_01/`。

### 原局补木末点重开 S1

`agent3_20261204_wood_saved_01` 用 `3c636053d43385b3261f2dae3bef08de20ddd99c` 从上次完整自然候选最终停点 (60.3035,66,245.5307) 复制。关闭后的实际区块中，离这个点最近的已保存地面橡木约 67.1 格。新的单阶段试验先遇到一次动作抢占，之后用 `4901dd576eef` 自主找到树林、取得原木，再用 `770d87a0024e` 真做出石镐。S1 于 135.5 秒通过，同会话终态 revision 75 在 (16.3,61,291.3430)。找到原木的动作参数仍为 64 格，因此这轮验证了原停点另起后的真采木和制作，128 格的分支仍待实机触发。Paper 正常保存三界。证据目录 `s1-wood-live/work/acceptance/agent3_20261204_wood_saved_01/`。

### 自然采石储备的同种子对照

`agent3_20261204_integrated_natural_03`（`fcba5c325caee7203f56e63867efb2bdd70b71d3`）与专项 `agent3_20261204_stone_reserve_natural_02`（`61e7b315ea44dce9c6521273e4cdf81d94d44b77`）各自从种子 20261022 的隔离新世界空背包起步。两轮均用真实 Paper 1.21.1、正常生存、固定验收预算，无模型或布景。采石从约 (0.5,71,101.5) 开始，均要求 32 储备、3 最低，动作终帧都在 (0.5,65,99.4439) 的有覆盖干地，生命值 20。

| 版本与真实动作 | 达到 3 块 | 最后一块后的同量上报 | 最后一块到回执 | 总动作时长 |
| --- | ---: | ---: | ---: | ---: |
| `fcba5c3`／`ebd1952fa7c4` | 15.697 s | 10 块之后 45 条 | 132.950 s | 171.470 s |
| `61e7b31`／`2eb1d1bb1e83` | 15.835 s | 11 块之后 3 条 | 8.891 s | 43.535 s |

两个样本均成功取得石镐，S1 段分别在 202.8、63.3 秒完成。61e7b31 的 S0 用时 40.8 秒，S2 用时 205.3 秒，两阶段均有实际通过回执。其运行器验证完 S0–S2 后从正常入口结束观察，S3 已自动启动，属于专项窗口人工终止，S4 未启动。Paper 退出 0 保存三界，源种子文件哈希一致。证据在 `natural-live-v5/work/acceptance/agent3_20261204_integrated_natural_03/` 和 `stone-reserve-live/work/acceptance/agent3_20261204_stone_reserve_natural_02/`。 [运行基准记录](../BENCHMARK_RESULTS.md)

### S2 原庇护所阻塞点通过

`agent3_20261204_shelter_red_tulip_01` 在 `d6aa38cc5891e8caa5b0762bd55ecf4804f84099` 用先前真实失败的 S2 保存点另开阶段。无地形、物品或玩家位置注入。角色重新采木并找工作点，`17150f2f0b2b` 从 revision 17 开始真实搭棚，回执 `succeeded`，在 (186,66,349) 新放 23 格泥土、复用 17 格。终态 revision 31 记录庇护所已封闭、角色在内、缺块 0、危险块 0，S2 于 51.1 秒完成。只读存盘区块确认旧坐标 (198,66,338) 的红郁金香仍在，新棚有白床。Paper 退出 0 保存三界，源玩家存档哈希一致。本机证据在 `s2-shelter-live/work/acceptance/agent3_20261204_shelter_red_tulip_01/`，本次只验 S2。

### S5 原燧石停点的局部通过

`agent3_20261204_flint_saved_01` 在 `48457e6d9b5d97488806589f4bf9617b4257e4fa` 上从自然基线封存的 (102.3048,61,27.5369) 原位另建 S5。无模型、无地形或物资注入。两次换位被窄地形阻止后，真实 `153419990ab8` 执行 `strip_mine {rise:1,prefer_connected_surface:true,fill_gaps:true}` 成功。回执证实脚位升至 (102.5264,62,28.4508)，天光 15，连接的干地范围指标为 24 格。之后五次换区实际移动，`b2cabacbdcfc` 在 (98.5,63,95.5001) 采到一枚燧石。同一任务确认合成打火石并入包。核定旧窄点的燧石缺口已经恢复。

这轮 S5 仍未通过。420 秒专项观察窗在 421.7 秒结束，当时运行摘要计入 35／120 个固定验收动作。正式的 14400 秒阶段预算未用完。角色完成打火石后重新取得铁镐并实际寻找钻矿，终帧在 (94.3885,-13,108.3230) 且生命值为 2。同一秒，Paper 确认角色死于普通蜘蛛。保存玩家已重生回出生点。观察窗内无钻石、钻石镐或黑曜石入包，也未派发黑曜石采集或建门。Paper 保存三界，退出码 0。证据在 `s5-flint-live/work/acceptance/agent3_20261204_flint_saved_01/` 与其隔离世界的任务账本。

### S5 同洞普通蜘蛛实机复测

`agent3_20261204_s5_spider_original_03` 在 `3c636053d43385b3261f2dae3bef08de20ddd99c` 运行。源档中的角色已经重生。首次复制试验读不到旧普通蜘蛛，未触发实际避险，故障复现条件未成立。随后另从原存档隔离复制，通过 Paper 命令复建剑盾和当时的部分工具补给，回到旧脚位 (94.3885,-13,108.5)，在旧蜘蛛位置 (95.7,-13,108.7433) 实际召出普通蜘蛛。Paper 因登录保护拒绝降低生命值，服务器和 Bridge 均核到生命值 20。

真 `hostile_nearby` 在距蜘蛛 1.334 格接管。revision 8 真移动到 (96.6694,-13.7685,109.6071)，与蜘蛛实际拉开到 4.448 格。revision 10 已到 (98.5364,-15,110.5222)，近敌列表为空，执行权已释放。原 S5 随后真实执行 `c5de92ef9439`，取得 3 颗钻石，并以 `4a2aeebbfa5b` 合成钻镐。角色没有死亡。后续阶段因缺少地下已知庇护所锚点在 104.9 秒阻塞。Paper 保存三界，退出 0。本机证据为 `s5-spider-live/work/acceptance/agent3_20261204_s5_spider_original_03/`。本轮验证实机移开并继续执行原任务，低血逃生的专门路径仍待实机验收。 [Minecraft Java 普通蜘蛛机制](https://minecraft.wiki/w/Spider)

### S5 真低血量的普通蜘蛛撤离

`agent3_20261204_s5_spider_low_health_04` 使用 `0e74fe6ce9855d5e7f8cc3ad7fbb93e60282224a` 的隔离 Paper 副本。夹具通过真实 Paper 伤害把出生点角色生命值从 20 降到 6，服务端和 Bridge 数值一致。随后回到原洞脚位 (94.3885,-13,108.5)，Paper 再读到生命值 6，此时才在原记录位置召出普通蜘蛛。原始证据在同轮的 `low_health_setup.jsonl`。

02:10:35.580，真实蜘蛛距角色 1.348 格，生命值 6.83。低血反射沿经核验的两级干地撤至 (94.5116,-15,106.2830)，02:10:36.201 真实间距 3.386 格、生命值 8。Bridge 报告已拉开，随后释放执行权。同一蜘蛛紧接着追到 1.433 格并再次咬中。此后多次伤害关联该蜘蛛，另一次回执没有来源。02:10:44 Paper 记角色死于蜘蛛，临死实际生命值 0.33。重生后，原 S5 task 1 又收到 `6f3505df3614 hunt_animal` 的真实成功回执。该轮在专项外窗 212.0 秒停止，S5 未验收。Paper 退出 0、保存三界，源玩家文件哈希一致。首段低血退避已经实机触发，持续脱离和活着继续原任务的条件未满足。本机数据在 `doorway-c64-live/work/acceptance/agent3_20261204_s5_spider_low_health_04/`。

`agent3_20261204_s5_spider_low_health_05` 使用 `6fbfe6e72ef0b01bea87bae225ffd2d99a494b8d`，从相同来源按同一夹具流程复验。Paper 与 Bridge 都在入洞前确认生命值 6；Paper 回读实际召出的普通蜘蛛。角色在真实活体追击下沿干地爬升，到 revision 54 的 (89.509,-1.580,123.700) 时与蜘蛛距离 7.653 格。revision 56 附近敌情列表短暂没有上报蜘蛛，无脱险回执。到 revision 57 的 (91.459,-3,133.684) 时，蜘蛛实距 6.718 格，生命值 3.17。此后角色约两秒停留在相同落脚范围。`hostile_nearby`、`low_health`、`damage` 交替接手，交还执行权一直未确认。Bridge 多次报告实际继续撤离干地，最后的伤害仍来自 `spider#222`。revision 70 敌距 1.419 格、生命值 1.17。02:35:08，Paper 确认角色死于蜘蛛。

重生后原 S5 task 1 恢复并实际派发 `2ec4d587b2ff hunt_animal`，真实回执 `partial`。211.0 秒观察窗结束时，原任务仍在等安全的户外补给，S5 未验收。Paper 退出 0、保存三界，源玩家文件哈希一致。本机证据为 `spider-safety-live-v6/work/acceptance/agent3_20261204_s5_spider_low_health_05/`。本次已实测更长的干地撤退，持续脱险仍失败。 [Minecraft Java 普通蜘蛛机制](https://minecraft.wiki/w/Spider)

`agent3_20261204_s5_spider_low_health_07` 使用 `e087d8185637a083fb6e83f1b1288a588870a9a6` 再从原始源复制，以相同脚位和相同的真实 HP6 夹具验证。Bridge 和 Paper 均确认入洞前生命值 6。实际普通蜘蛛 232 在 (94.4327,-13,108.5442) 距角色 1.283 格，角色从东侧下至 (100.0402,-24,103.6592)，再走到 (102.4994,-16,122.4748)，拉开至 6.233 格。该蜘蛛随后近至 1.652 格，最后一次伤害前角色生命值 1.33。Paper 02:51:58 记录角色死于蜘蛛。场景未到 `_05` 的终点 x91、z133.7，旧点绕弯没有在这一轮得到实机验证。追击段位置来自持久安全事件与 Bridge 日志，额外的逐帧观察器在重生后才接入。

重生后同一 S5 task 1 执行 `f26208593c32 hunt_animal`，实机结果为 `partial`。211.3 秒专项窗结束时没有通过 S5。Paper 退出 0、保存三界，源玩家哈希一致。本机证据在 `spider-corner-live/work/acceptance/agent3_20261204_s5_spider_low_health_07/`。

`agent3_20261204_s5_spider_low_health_08b` 使用 `bda8ad358d392226337c71ce99e7104839364bd7` 从同一原始源复验。隔离中转输入保留三界、玩家及洞区字节，因独立自然试验占用原档端口而重建未监听端口配置。真实 Paper `Inventory[{Slot:-106b}].id` 回读 `minecraft:shield`，Paper 与 Bridge 均确认初始生命值 6。全段取得实时观察。

普通蜘蛛 237 自原洞脚位追击，角色到 (86.766,-4,112.481) 时实距 7.077 格。真实避险期间也有苦力怕进入控制范围。此后同一蜘蛛追至 (107.628,-19,114.5)，03:10:10 Paper 确认角色死亡。全程没有举盾反射或 status 29 格挡回执，封存角色的副手盾承伤统计与源档同为 690。此次证实装备、实际多敌撤退和死亡，未激活单蛛盾兜底。重生后原 S5 task 1 的 `ffdbf34338b8 hunt_animal` 实机回执成功。211.5 秒专项观察结束，S5 未通过。Paper 退出 0、保存三界，原始主世界和角色哈希一致。日志及逐帧记录在 `spider-shield-live/work/acceptance/agent3_20261204_s5_spider_low_health_08b/`。前一次 `_08` 在源端口校验时退出，未启动 Paper。

`qa_solo_shield_02` 使用 `ef611247d23f2137c221aabd959674f2f7a5c156`，在独立正常难度 Paper 的封闭通道中，服务端核实初始生命值 6 和副手盾，近处只有一只实际移动的试验蜘蛛。该布景没有 Core 阶段或模型。03:44:24 角色举盾，03:44:26.867 收到自身真实格挡状态 29。Paper 与 Bridge 均确认此时生命值 6，关服盾格挡统计值 0→20。该毫秒的导航证据关联 `reflex-hostile_nearby-c61d276f-bc02-4c86-90e6-a203a4075b44`。随后进入另一回合反射，严格验收仍为 `accepted=false`。本轮验证实际举盾与一次格挡，持续同一次避险和完成脱险仍待验收。独立世界三界正常保存，原始回执在 `agent-4/work/navigation/qa_solo_shield_02/`。前一次 `qa_solo_shield_01` 在布景的 Paper 计数返回空值时提前结束。

`qa_solo_shield_03` 使用 `39652f27593cf1e699553151f6e838f226ebe27c` 原样复验。03:51:24.106 同一普通蜘蛛触发角色的真实格挡状态 29，Paper 盾格挡统计仍有 0→20 的新增。格挡前 4 毫秒（revision 26）和后 73 毫秒（revision 27）同会话、同一 `reflex-low_health-d5c137de-85c2-440b-b0a4-399367f566fd` 执行器动作，`safety_active=true`、`ready=false`、角色存活且生命值为 6。Paper 在该格挡之后也实际读到生命值 6。这次直接验证了格挡前后保留同一次持盾反射。原辅助工具额外要求近敌交还标记 `safety_handoff_pending=true`，所以保留 `accepted=false`。格挡后一秒的连续观测和自然混合追击的实际安全仍缺证据。世界正常保存三界，原始记录在 `agent-4/work/navigation/qa_solo_shield_03/`。

`qa_solo_shield_04` 在同一精确提交的独立 Paper 1.21.1 正常难度世界通过单蜘蛛持盾验收。布景确认只有一只带真实 AI 的普通蜘蛛，角色生命值 6 且副手装备盾牌。03:59:28.261 和 03:59:29.256 收到两次角色自身的服务端格挡状态 29。自首次格挡起，6 帧跨 1.094 秒维持同一会话和同一 `reflex-low_health-6996ad74-8b24-4519-a836-1e2603cf177f` 动作，导航跟踪与动作一致，避险持续占用执行器。Paper 和 Bridge 末态皆见角色仍有生命值 6，Paper 也确认唯一的试验蜘蛛仍有生命值 16。关服角色统计中盾牌格挡量由 0 增至 40。

Paper 于 03:59:33 正常保存三界。原始摘要和逐帧证据在 `agent-4/work/navigation/qa_solo_shield_04/`，观察器 SHA256 为 `b372985934a3d363d5b4f893c4dbfa73ddb744df9cf9f7dd52b2f552f5514031`。本轮覆盖故障布景中的站定持盾，旧洞穴的混合追击及脱险后续回原阶段仍待验收。

## 玩家空闲与接管

试验 `idle_proof_v1` 运行 GitHub `develop` 基线 `40b0a69`，使用独立 Paper Java 1.21.1 世界（种子 20261022）、真实机器人和第二个 Mineflayer 玩家。真实时标观察到空闲 600.8 秒后启动 S0。玩家拒绝接管后，S0 task 1 继续运行。玩家确认后，task 1 暂停为 `paused_by_user/player_interaction`。

确认后的实际接近命令 `come_to_player` 因 Bridge revision 已过期，在启动前被拒绝，玩家接管全链路未通过。300 秒到达时，本地避险仍占用执行器，迟至空闲时标 347.7 秒才续回原 S0 task 1。该时点已确认恢复调度。采到的动作计数仍为 1，运行器随即清理，旧任务尚缺续跑后的新动作回执。300 秒时执行器仍在避险。反复的 `local_hostile_nearby` 停止调用单列为行为缺陷证据，不算导航改善。Paper 正常关服存盘，退出码 0，清理错误为空。

本机证据位于 `integration/work/acceptance/idle_v1/` 的 `result.json` 和 `observations.jsonl`。下一轮需在候选版本上用真实玩家确认接管动作有实际回执，再检查同一任务续跑和避险释放。

### 实际走向玩家的跟进试验

`handoff_fresh_observation_02` 使用 `6e7487b825b48746e36febefffbb82ac9119d96d` 和真实游戏内聊天，主动开始 S0，单独验证接手。玩家拒绝时 task 1 继续。23:48:07，第一次接近派发 `e421493f74` 因旧 revision 未执行；同一次确认重新派发 `73b787ee52` 后，真实 Bridge 回执 `succeeded`，距离玩家 1.4 格。此次接近功能通过。

23:53:08，确认后空闲时标到 301.6 秒，任务 1 恢复到 `recovering`，累计次数仍 1。观察到 23:54:53 清理为止，未取得续跑后的新成功动作回执，继续保持该项未验收。Paper 保存结束并退出 0。证据在 `handoff-live/work/acceptance/handoff_v2/observations.jsonl` 与同目录结果文件。

### 跟进版本确认接近、续跑与库存增加

`handoff_natural_navigation_03` 使用 `6a6c9a298056d5d1101c175787fe863d66bf3469`。真实 Paper、同种子独立世界、真实第二玩家游戏聊天，语音适配器使用 SilentTTS。此轮主动启动 S0。拒绝后原任务继续。同意后 `c99ef88669` 因过期观察未启动，同次确认重新派发 `679fe9092e`，实际到玩家 1.5 格。空闲 300.8 秒后恢复原 S0 task 1。新动作 `98a93a3ccdd8 mine_collect` 有真实成功回执，橡木入包 5 根，达到动作的 1 根最低验收，未达到 8 根储备目标。Paper 保存三界、退出 0，无清理报错。本机证据为 `handoff-live-v3/work/acceptance/handoff_v3/`。600 秒自启动仍引用基线独立试验。

### e087d818 空闲起跑、暂停和 Core 重启

`agent3_20261204_long_stability_01` 使用 `e087d8185637a083fb6e83f1b1288a588870a9a6`，种子 20261022 的真实 Paper 新世界。没有提前请求启动或发物资。独立单调钟与 Core 空闲钟核对，末次无任务样本 599.6 秒，首次观察自然 S0 task 1 时 Core 显示 601.0 秒。实际 `88b143476db5 mine_collect` 随后取得真实 Studio WebSocket 成功回执。首次起跑分项通过。

同任务从正常 Studio 入口暂停 10 秒。期间持续收到同会话新鲜观察，没有新的目标派发。正常续跑接口恢复后，同 task 1 真实制作工作台，动作 `8232a13c87cd` 经持久化账本和 Studio WebSocket 双核。暂停续跑分项通过。

下一动作 `e5c5fc99f5d9` 已派发后，只重启 Core。原 HTTP 入口确实停止，新 Core PID 从 45716 更为 48708，Paper、Bridge 进程与 Bridge 会话均保持。恢复连接时 task 1 仍显示旧 checkpoint `goal_status=active` 和旧 pending，`running=false`，最终 SQLite 任务状态为 `cancelled`。120 秒内未出现恢复事件或新物理动作，最后的账本事件仍是重启前事件 16。Core 重启分项未通过，Bridge 单独重连分项因本轮运行器转入清理而未启动。Paper 保存三界、退出 0，源模板哈希一致。运行器的成功动作 `status=succeeded` 覆盖了分项标签 `passed`，前两项由独立结果和实机回执判定。本机证据在 `long-stability-live/work/acceptance/agent3_20261204_long_stability_01/`。

### 3b9839f Core 与 Bridge 真实重启复验

对 `3b9839ff1b75886b9794d671fc1101c402a691b5` 另建两个种子 20261022 的真实 Paper 新世界。两个专项通过正常入口主动开始 S0，以便扰动已派发的真动作。两次都检查同任务的后续动作、世界观察、SQLite 与 Studio WebSocket。

| 试验 | 扰动与实机结果 |
| --- | --- |
| `agent3_20261204_stability_core_retry_02` | 暂停保持同一 task 1 和会话，期间没有派发；恢复后 `4617f37f08f0` 实际采木。专项随后停止在途 Core，原 HTTP 入口临时不可用，Core PID 47284→54088，Paper 与 Bridge 进程、Bridge 会话 680ed95851fd 保持。正常进入原 task 1 的自动恢复，并取得新动作 `dafe6042316e craft` 的真实成功回执，旧在途动作 ID 为 `3b5c134bcb04`。两项通过。 |
| `agent3_20261204_stability_bridge_retry_03` | 单独停止在途 Bridge，原 task 1 显示 `disconnected`。新 Bridge PID 60724→46940，会话标识 39b03ba30df1→2426ba2301b1，Paper 和 Core 进程保持。同 task 1 自动恢复后，取得 `8f380cf63ad1 mine_collect` 的真实成功回执，旧在途动作 ID 为 `eac3094db23f`。分项通过。 |

两轮 Paper 均正常保存三界，退出 0，源模板哈希一致。实机记录在 `stability-retry-v2/work/acceptance/` 的两个试验目录。原 600 秒行为的实机证据仍为 `long_stability_01`。

### 713800d 的 Studio 连续生存入口

`agent3_20261204_studio_survival_01` 使用 `713800d7876211b1a61ed73fa8f235f563c62f46`，种子 20261022 的新隔离 Paper，玩家模式 Bridge 首次就绪时空背包、无任务。在 04:37:21.809 用 Studio「连续生存」按钮的正式接口 `POST /api/run/survival/start` 请求一次，收到 HTTP 202。后续阶段启动由 Core 的玩家空闲调度器自行派发。

04:38:06.989 S0 task 1 持久化验收事件 27，revision 40，取得木镐和工作台。产品随后在同一世界、同一 Bridge 会话自行开始 S1 task 2，内建预算模式为 `adaptive`。04:39:18.748，新的 `ba6d9ac0b6b6 mine_collect` 收到真实 Studio WebSocket 成功回执，SQLite 对应派发和终态事件 34、53，revision 67 的真实背包有圆石 12。至此结束专项观察，S1 整关尚未验收。

04:39:26 Paper 保存三界并退出 0，源种子文件与观察器指纹一致，无清理错误。证据在 `studio-survival-live-v9/work/acceptance/agent3_20261204_studio_survival_01/`。本轮验收的是单次产品入口的起跑与跨关，固定预算的全链验收仍以完整自然试验为准。

### bddffc1 新种子的连续生存在 S2 阻塞

`agent3_20261204_studio_continuous_seed_20261204_01` 使用 `bddffc136cc65a6491d1694d7eb774152d15e7cf`。从没有存档的 Paper 模板生成全新世界，服务端 04:54:03 首次自动存盘的 Java NBT 核实种子 20261204、DataVersion 3955。04:49:08 以官方 Studio 入口提交一次请求，首次就绪时空背包、无任务。产品自行使用 `adaptive`，无模型和布景。

S0 task 1 的 SQLite 验收事件为 27，revision 40，取得木镐和工作台。S1 task 2 自行启动，实际动作 `a6c0b72952bf` 有真实成功回执，S1 账本验收事件为 77，revision 81。随后自动进入 S2 task 3。S2 共派发 17 条找羊毛动作，其中 15 条真实返回 `partial`，另两条因观察过期未启动。实际搜寻中有四条换位和一条普通移动动作确认成功。原任务仍无羊毛或床，在 (-123.437,69,27.562) 用尽当前恢复次数。

实际过夜期间骷髅箭、苦力怕爆炸各击杀角色一次，僵尸击杀四次。Paper 的死亡统计总量 6、各生物来源与服务端日志一致。同 S2 发生九次重新检查，每次回到 `goal_blocked`，没有新的目标动作派发。日出后到第 1 日 tick 2451，角色 (-22.5,68,9.5) 存活、生命值 20，Studio 仍显示 `survival_requested=true`、`survival_blocked`，S3–S6 未启动。

验收方于 05:11:10 通过 Studio 正常停止入口结束观察，05:11:15 Paper 正常保存三界并退出 0，源配置与辅助脚本的指纹一致，清理错误为空。证据在 `studio-new-seed-live-v10/work/acceptance/agent3_20261204_studio_continuous_seed_20261204_01/`，`agent3_observer_stop.json` 保留停止前的真实任务状态。 [Minecraft Java 羊的生成与羊毛](https://minecraft.wiki/w/Sheep)

### 4a2425a 新种子实际扩大找羊范围，S2 仍阻塞

`agent3_20261204_studio_continuous_seed_20261204_02` 使用 `4a2425a4a8916290189216b341725b67caeacc51`，从无世界的模板生成新 Paper Java 1.21.1 世界。`level.dat` 独立核验种子 20261204、DataVersion 3955。首次就绪空背包、无旧任务。验收方只发一次官方 Studio 连续生存启动请求，内建预算 `adaptive`。S0 task 1 在 revision 41 完成，事件 29。S1 task 2 自动开始并在 revision 82 完成，事件 79，石镐与熔炉已入包。同世界自动进入 S2 task 3。

S2 计入 20 个实际动作。17 次找羊毛派发中，15 次实际返回 `partial`，另两次观察过期未启动，四次换区和一次普通移动成功。`7eadd93adb45` 的七个实扫脚位原样交给下一条 `59b2bcc4dfd6`。同一 Bridge 会话中，后者先实际走出 17.82 格，再报告新扫到的区块 (-4,-2)、(-5,-2)、(-6,-2)。另一条 `f936eb1820f7` 继承 26 个已扫脚位，终态 revision 145 确认五个新实扫脚位，其中含区块 (-9,-1)。两次采集回执均为 0 羊毛。最后一条 `94554a460803` 仍返回至少一个先前未扫区块，实际背包仍无羊毛和床。05:36:27，事件 154 记录同一任务以 `budget_recovery_exhausted` 阻塞。S3–S6 未启动。

Paper 分别在 05:43:47 和 05:44:53 记录两次僵尸击杀，存盘玩家统计与日志一致。观察期内没有新的任务动作或唤醒。05:47:36 停止前，世界仍在第 0 日 tick 20951，角色已重生、生命值 20，Studio 仍请求连续生存且 task 3 阻塞。随后验收方通过正常 Studio 停止入口结束这一观察窗。05:47:41 Paper 保存三界、退出 0。停止前状态、最终摘要和账本位于 `studio-new-seed-live-v11/work/acceptance/agent3_20261204_studio_continuous_seed_20261204_02/` 及同轮 world 子目录。实拍图在 Agent 2 的同试验号 `survey-carryover/official-studio-s2-live.png`，取自官方 Studio。这轮确认了真实新搜索覆盖，S2 物资和自然通关仍缺证据。

## DeepSeek 存档故障复现

以下三轮均运行冻结候选 `7610737208033747fea0c325b2159848d605444a`，Paper Java 1.21.1 与真实 Bridge，模型配置为 DeepSeek V4.1 Flash。每轮从原位置复制三界并新建单独 S5 任务，未注入地形、坐标或物资。这不是自然空背包通关数据。

| 试验尾号 | 实际结果 | DeepSeek 调用 |
| --- | --- | ---: |
| `_26_01` | S5 12.8 秒未通过。两次认知升级都只剩本地 `camp_spawner`。一次被过期观察阻止启动，另一次实际执行后因新烈焰人距伏击点约 4.36 格而未通过，原任务未恢复。 | 0 |
| `_29_01` | S5 8.9 秒未通过。7 条派发中 6 条在开始前拒绝，近处真实 Blaze 触发 `unsafe_context`，安全门拒绝模型。 | 0 |
| `_30_01` | S5 未通过。真实 `REPEATED_SEQUENCE` 升级后安全观察仍不合适，账本记录 `unsafe_context`。 | 0 |

证据目录为 `candidate/work/acceptance/agent3_20261203_candidate_cognition_{26,29,30}_01/`。旧产品曾用 `_22` 的原始要塞地形完成模型直选并走位，仍未达到阶段 S5 完整验收。当前轮继续使用新的实时回执核对。

### 本地恢复准入的受控实机复测

`60a97c3490393a418f95d39153f61c2827180dfd` 加入准入重验改动。用未布景的 `_22` 起点观察到真实 `NAV_LIVELOCK` 后，因要塞敌情记为 `unsafe_context`，调用 0。

`agent3_20261203_retry_cognition_29_controlled_01` 在副本中用 Paper 命令把两处真实刷怪笼首次刷新延后 1800 tick，移除原场景 16 格内现存的 17 只烈焰人；清理旧掉落的指令返回附近没有物品实体。角色库存、方块、难度及后续刷新规则保持原值。之后从相同脚位用真 Bridge 新开 S5，239.8 秒后挂起。真回执确认两次因旧 revision 未开始的恢复动作被新观察重验：`d5e7e5e70c2b → 965bc205a32f → 7841772eaa2c` 使用同一事件键。之后该键指派的实际动作 `d5837ae4859c` 为 `partial`。两次重验能复用已选的本地候选，实际模型请求数为 0，原目标仍未恢复。该试验报告 `fixture_setup` 保留四条 Paper 回执。Paper 退出码 0，保存三界，来源玩家 NBT 哈希保持一致。

另用 `60a97c3` 从旧稀木 `nov27_full_1145` 原位复制，开始实际 S2 缺木对照 `agent3_20261203_cognition_s2_wood_01`。从 (139.35,64,225.35) 实走到 (198.5,65,337.5)，已产生若干真实采集和换地回执，两次认知升级让位于 `local_safety_priority`，实际请求数 0。任务最终 `budget_recovery_exhausted`，S2 未通过。选择阶段和世界副本均明确单列，不合计进自然通关。

同提交另跑 `agent3_20261203_cognition_branch_corridor_01`。Paper 副本的地形布景、初始烈焰人清除和刷新延时均有原始回执。新 S5 的普通候选耗尽后，真实 DeepSeek HTTP 200 返回 `observe_here`，只有这一次请求。它在回写时被 `observation_changed` 作废。新鲜观察下，本地选择同名补查，真实 Bridge `cda8cf39d162`、revision 181 确认执行成功。API、模型决策、本地补查分别有证据，模型物理派发和原目标恢复未验收。请求实测数字见 [基准记录](../BENCHMARK_RESULTS.md#s5-受控要塞真实模型诊断2026-12-04)。

同一套十条 Paper 布景命令在 `11144c6a886b8db93acfc85889d9f8877f9b8170` 复跑 `agent3_20261204_cognition_branch_corridor_02`，用于检查允许健康上升的原地补查重验。365.4 秒后，真实 S5 累计 8 个计费动作、1 次 `REPEATED_FAILURE` 升级。Bridge 在最终门控前报告看到了烈焰人，任务记 `unsafe_context`（revision 117）。独立观察采到 revision 115 和 120，未取到 117 全帧。模型请求 0，烈焰棒增加 0，Paper 正常保存并退出。该轮没有达到补查重验的条件。证据在 `cognitive-fixture-v2/work/acceptance/agent3_20261204_cognition_branch_corridor_02/` 与对应账本。

### 封闭安全点的模型请求复验

`11144c6a886b8db93acfc85889d9f8877f9b8170` 用 Paper 布置两格封闭的下界驻足点并在启动前移动测试角色。剩余命令和 Paper 回执保存于 `fixture_setup`。两轮日志中清理均未找到近处的旧烈焰人或掉落物。选点距两个已知刷怪笼超过 16 格，保留原难度、刷怪规则和安全门。真正的重复路径失败由 Bridge 自己产生，布景未写任务账本。 [Minecraft Java 刷怪笼机制](https://minecraft.wiki/w/Monster_Spawner)

- `agent3_20261204_cognition_closed_corridor_03` 在 `NAV_LIVELOCK` 后真测安全驻足点，回执 `254d9370e518`（revision 30）没有可走候选。真实请求 `59195608ce7e` 到窗未返回模型。随后本地 `observe_here` 以相同请求关联的动作 `630d5925272d` 在 revision 32 得到真 Bridge 核验，任务未恢复。
- `agent3_20261204_cognition_closed_corridor_05` 保持相同夹具和时限。真实 DeepSeek 请求 `0975ce1816a4` 收到 HTTP 200。模型给出 `suspend_goal`，在 revision 31 经安全复核后以 `source=llm` 挂起原任务，未派发新的物理补查。两轮都没有烈焰棒增加。耗时和 token 记录见 [实际 API 基准](../BENCHMARK_RESULTS.md#16-受控要塞安全停点的真实模型请求2026-12-04)。本机数据在 `cognitive-fixture-v3/work/acceptance/` 的对应试验目录。

### ebc8d3b 双走廊模型与动态门时序

`agent3_20261204_cognition_branch_options_06` 用 `ebc8d3b42c08e8816589fbc91adfeb015d275c48` 在隔离 Paper 真实构建带顶砖走廊。第一次异常只剩一个未走的北端，模型调用账本记 `single_candidate`。本地 `survey_corridor` 的真动作 `e55108c60717` 到达 (271,57,244)，并由原账本验证。后续真实 DeepSeek `fe9e75e507dc` 获 HTTP 200，选择 `suspend_goal`。本地走位与模型挂起分属不同事件，烈焰棒没有增加。

动态门试验 `agent3_20261204_cognition_dynamic_gates_07` 使用同一冻结候选。开始时两扇门实体封闭。在第三次真实受阻回执后，只通过隔离 Paper 一次打开四个门格。真侦察 `d74ce4b2cd3f` 的确证 rev30 仍在开门前，报告目标 0。开门晚于该次侦察约 0.54 秒。已发出的请求 `31cd41ff48f9` 返回 HTTP 200 与 `suspend_goal`，这轮未观察到开门后的新侦察或物资增加。原始记录在 `cognitive-route-live/work/acceptance/` 的两个试验目录，`dynamic_gates.jsonl` 记录门操作与触发回执。相关真实调用计时记录见 [实际 API 基准](../BENCHMARK_RESULTS.md#ebc8d3b-走廊受控复验)。

### fcba5c3 实际模型选择路线并走到目标

`agent3_20261204_cognition_dynamic_pre_scout_08` 使用 `fcba5c325caee7203f56e63867efb2bdd70b71d3`，隔离 Paper 中两扇实体门起初封闭。在两次实际 RAID 失败后，第三次同路尝试尚在进行时按预定条件开门，Paper 真回执四格变为空气。开门回执早于第三次实际失败约 0.085 秒，早于成功的只读侦察派发约 1.27 秒。真实侦察 `9bdf3644a1b5` 在 revision 32 看到两个可走砖廊，候选为 `survey_corridor` → (276,57,247) 和 `survey_side_passage` → (266,57,247)。

真实 OpenCode DeepSeek 请求 `cbc4fd7ed402` 返回 HTTP 200，选择向东的 `survey_corridor`。同一请求和事件键经安全复核后派发 `67b7a8368379 goto`，Bridge 确认从 (271.5,57,247.5) 到 (276.4210,57,247.5016)，终态 revision 37。账本记录 `cognitive_resume_original` 的 `verified=true`，证据范围 `scope=action`。原 S5 之后真派 `c4b5b90978e5` 继续采棒，回执 `partial` 且未得烈焰棒。该轮 71.2 秒、12 个计费动作、2 次升级，最后耗尽恢复尝试。Paper 关闭保存三界，原玩家文件哈希不变。证据在 `cognitive-fcba-live/work/acceptance/agent3_20261204_cognition_dynamic_pre_scout_08/` 和同轮任务账本。 [真实 API 时间](../BENCHMARK_RESULTS.md#fcba5c3-预先开门的真实模型复验)

### fcba5c3 两侧原生出口的实机复验

`agent3_20261204_cognition_native_exits_09` 使用同一冻结 `fcba5c325caee7203f56e63867efb2bdd70b71d3`。只打开试验壳体的 (266,57–58,248) 和 (276,57–58,248)，分别与原有的下界干地接通。中央两门在真实失败后按先前规则打开。保留原刷怪与玩家背包。Paper 命令和回执均在本轮证据中。

第一次真模型请求 `8e87d7f20d15` 的候选为 `approach_spawner` 和 `survey_corridor`。它选后一项，动作 `ef1b2aa18008` 将角色从 (271.5,57,247.5) 带到西侧原生干地 (266.5098,56,250.2300)（revision 36）。第二次真实请求 `2e268bcf9fb5` 取得 `survey_corridor` 和 `camp_spawner` 两项，选前一项。动作 `a66a653d7751` 真走到 (272.2715,57,247.5001)（revision 49）。两次在各自的请求键下均有 `action_verified` 和原任务重开回执。

原 S5 后续 `8c769a977397` 真实收棒回执为 `partial`，最终仍为 0。第二次移动对应的 `scope=original_resource` 结果为 `failure`，库存 0→0。S5 69.2 秒结束于恢复尝试耗尽，16 个计费动作与 2 次认知升级。Paper 退出 0、三界保存、源玩家哈希不变。原始数据在 `cognitive-fcba-live/work/acceptance/agent3_20261204_cognition_native_exits_09/`。 [实际 API 与移动时间](../BENCHMARK_RESULTS.md#fcba5c3-两处原生出口的模型复验)

### 6fbfe6e 两侧原生出口的模型准入重验

`agent3_20261204_cognition_native_exits_10` 使用 `6fbfe6e72ef0b01bea87bae225ffd2d99a494b8d`，重新复制 `_09` 的原始 Paper 存档与双原生出口布景。第一次位置调整及两个隔断的开门指令均记录了实际 Paper 回执。沿用 S5 自适应预算、初始原背包和刷怪规则，未人工补怪或发棒。第三次真实试探 `420f4316a80e` 还在执行时打开隔断，`d74acc2db57b` 之后取得当前真实落点，选择列表为 `approach_spawner` 与 `survey_corridor`。

真实请求 `3d6b566092de` 得到 HTTP 200，选择 `survey_corridor`。以旧观察派发的 `d72076d418e9` 因 revision 过期未启动。同一请求和事件键的新派发 `84631e6bdcd4` 真实成功，从 (271.5,57,247.5) 到达西侧原生干地 (266.4938,56,250.4620)，revision 38。账本记录 `cognitive_resume_original`，核验范围为该动作。

原 S5 随后真实侦察见到要塞，继续查路的 `362d466f2a05` 确认当前位置还在烈焰人火线内。此处新请求因 `unsafe_context` 未发。此次模型走位后未再派发采棒，库存始终为 0。S5 在 23.4 秒时阻塞并挂起；Paper 退出 0，保存三界，源玩家文件哈希一致。本机证据在 `spider-safety-live-v6/work/acceptance/agent3_20261204_cognition_native_exits_10/`。 [真实 API 基准](../BENCHMARK_RESULTS.md#6fbfe6e-两侧原生出口的模型重验)

### 3b9839f 两侧原生出口继续实测收棒

`agent3_20261204_cognition_native_exits_11` 使用 `3b9839ff1b75886b9794d671fc1101c402a691b5`，同一原始 `_29` 存档、双原生出口和 S5 自适应预算。Paper 确认两个实际受阻回执后打开两道隔断，四格变化有原始回执。`52afec6b1f14` 真侦察成功，`cf14fb14d26c` 实际采集烈焰棒，回执 `partial`、库存 0。该次采集后又实际开始侦察 `1390065713cc`。同期安全事件记录烈焰人距角色约 3.40 格。后续收棒动作 `3380791838f2` 在途时，Paper 确认角色被僵尸猪灵击杀。

角色重生后仍在同一 S5 的现场恢复，主世界又出现四次僵尸死亡。实际模型请求 0，烈焰棒始终 0，本轮没有覆盖模型恢复的再次准入。在 451.5 秒专项观察窗结束，Paper 正常保存三界、退出 0，源玩家哈希一致。本机记录在 `cognitive-v7-live/work/acceptance/agent3_20261204_cognition_native_exits_11/`。

### 139b0b7 原场复验遇敌后的准入阻塞

`agent3_20261204_cognition_native_exits_12` 使用 `139b0b704b6cd4f316e9b36a97fa2d3934768456`，同一 `_29` 存档、同九条前置、同 450 秒外层及原 S5 自适应预算，配置真实模型。Paper 在两次真实要塞侦察阻塞及第三次派发后确认打开四格门。该次派发 `afd866fcac7f` 随后因观察版本过期未启动，接替的 `0e1a2094ea05` 才是真实成功的侦察。

后续实际采棒 `c9a8107b4509` 走到 (252.450,59,250.336)，确认四次命中，烈焰棒 0、无击杀，回执 `partial`。再次侦察前实际遭烈焰人 242 击中，六次派发因观察过期未启动。`STALE_ADMISSION` 后 Core 以 `unsafe_context` 跳过模型，真实请求 0。终态 revision 57 在下界，生命值约 18.33，角色存活、烈焰棒仍为 0。S5 在 35.7 秒结束且未通过。Paper 于 05:00:00 保存三界、退出 0，所有源指纹前后一致。本机证据在 `cognition-native-live-v10/work/acceptance/agent3_20261204_cognition_native_exits_12/`。

### 僵尸猪灵伤源复验识别正确，撤退失败

`agent3_20261204_piglin_controlled_01` 使用 `39652f27593cf1e699553151f6e838f226ebe27c` 从同一 `_29` 关服原档复制，保留原脚位、装备与原生实体。隔离副本加入一只带正常 AI 的僵尸猪灵和一只固定位置的烈焰人，再用真实 Paper 命令施加一次由角色引发的猪灵伤害。实际随后参与追击的还包括原生生物。 [Minecraft Java 僵尸猪灵受击与仇恨](https://minecraft.wiki/w/Zombified_Piglin)

04:12:29，实际受击事件识别伤源为僵尸猪灵 120，同时附近有另一只猪灵 200 和烈焰人。Bridge 为 `reflex-damage-6617a933-e9d2-4673-b02d-841bff0ffbd8` 明确选择避开伤源 120。独立观察自 revision 15–23 核对脚位从 (269.503,56,251.454) 到 (266.474,56,258.391)，净离初次受击点约 7.57 格。该动作真实终态为 `blocked`。同一伤源后来再度接近，下一次受击后血量降到约 3，04:12:37 Paper 确认角色死于僵尸猪灵。识别和追踪真实伤源已通过专项，撤离后保持存活和返回原任务均未通过。

同一 S5 task 1 在 76.2 秒外层观察结束时未验收，模型实际请求 0、烈焰棒 0。04:13:44 Paper 正常保存三界、退出 0，清理错误为空，源三界、玩家及要塞区块指纹一致。已封存的试验摘要、账本、Bridge 日志和逐帧记录从 `piglin-retreat-live-v9/work/acceptance/agent3_20261204_piglin_controlled_01/` 索引。

`agent3_20261204_piglin_controlled_02` 使用 `bddffc136cc65a6491d1694d7eb774152d15e7cf` 复用同一关服来源、同五条布景命令和 75 秒外层观察窗。Paper 确认加入一只僵尸猪灵与一只烈焰人，真实激怒猪灵。初次近敌反射先从原位置向南行走到 (266.450,56,268.398)。04:46:02 在该处受真实猪灵 210 击中，Bridge 选定 `reflex-damage-06653b04-35d9-4497-9433-78c6f72dd3bf`。独立帧 revision 15–16 维持同一脚位，生命值 20→15，行动回执为 `blocked`。本轮未观察到首个反射走成经过确认的干地避火路线，同布景的实际受击点较上一轮偏向南侧。

04:46:05–06 后续真实伤源为猪灵 125，Paper 确认角色被猪灵击杀。S5 同任务未验收，本轮仍是 0 根烈焰棒、0 次模型请求。04:47:16 Paper 正常保存三界、退出 0，清理错误为空，源三界、玩家和要塞区块指纹一致。独立证据在 `piglin-retreat-live-v10/work/acceptance/agent3_20261204_piglin_controlled_02/`。

### 88c29e9 固定受击点布景未触发，真实烈焰人打断 S5

`agent3_20261204_s5_anchored_piglin_01` 使用 `88c29e94b2dcd17c2fe8d87518a977d94c966d27`，复制同一归档要塞。在建立新 S5 前，只将测试角色定位到旧受击点 (269.50314,56,251.45398) 一次，保留装备和地形。独立观察器 05:25:40.355 确认 revision 10、生命值 20、真实 `3f93bfeba2d7 collect_blaze_rods` 在同一脚位执行。Paper 随后的准确脚位召唤条件没有命中，两个实体及原脚位角色均未获得服务器回读，未执行人工增怒。后续新鲜帧已观察到角色移至 z≈255.5。固定脚位猪灵机制本轮未覆盖。

原采棒动作随后真正被烈焰人 116 的伤害抢占。同一 S5 task 1 重做侦察 `401ae23e8fe9`，之后 `d1a6b583b7eb` 采用本地策略并实际走到恢复位，两个动作均成功。返回原采棒的 `4be95afdd280` 因观察过期没有开始，烈焰棒 0。账本没有出现 `fortress_safety_wait` 恢复事件，亦无实际模型请求。24.3 秒后 S5 挂起，角色生命值 20、存活。Paper 于 05:26:06 保存三界并正常退出，源指纹一致。证据在 `s5-anchor-piglin-live-v11/work/acceptance/agent3_20261204_s5_anchored_piglin_01/`。

### 4a2425a 延迟旧要塞侦察触发真实安全拒绝

`agent3_20261204_s5_fortress_safety_wait_01` 运行 `4a2425a4a8916290189216b341725b67caeacc51`，由关服的 `_29` 原要塞复制，在原脚位与原背包开启新的 S5 task 1。测试只从正常 Core 与 Bridge 的传输中保留一条已有的普通侦察，在 Paper 副本原脚位前方加入一只标签烈焰人。未改变玩家位置和物资。`a7e48252b2bc` 从 revision 4 原样延迟 1.032 秒，转发前后 SHA256 一致。同会话真实 revision 6 确认近敌距离 3.898 格、生命 20、角色未移动。Bridge 在 revision 7 确认旧动作未启动，返回 `safety_active`，本地反射当时确实持有执行权。SQLite 事件 3 和确认回执记录 `safety_handoff`，计费重试为 0。

该候选的要塞专项等待只接受 `stale_observation`。本轮未进入 `s5_fortress_safety_wait`，也未执行十秒专项等待测试。观察器随即移除唯一标签怪。原 S5 task 1 的新 `165835a3a463` 侦察收到了真实成功回执，后续三次实际采棒均为 `partial`，总烈焰棒为 0。

随后在独立于前述近敌窗口的异常中，真实模型请求 `656d02f160e6` 收到 HTTP 200，返回 `suspend_goal`。SQLite 事件 35 确认 revision 77 的决策来自模型，未据此派发物理动作。78.8 秒后 S5 以 `budget_recovery_exhausted` 结束。Paper 于 05:41:12 保存三界，清理错误为空，源三界、玩家及要塞区块指纹一致。试验文件在 `s5-safety-wait-live-v11/work/acceptance/agent3_20261204_s5_fortress_safety_wait_01/`。 [真实 API 基准](../BENCHMARK_RESULTS.md#4a2425a-要塞准入拒绝后的真实模型请求)

### 4b5bd0a 实际进入要塞安全等待并恢复同一任务

`agent3_20261204_s5_fortress_safety_wait_02` 使用 `4b5bd0a29110621186411aa51931de7e95ebc964` 与同一关服来源、原脚位和原背包。只延迟一条普通侦察 `595b94feab72` 的网络消息 1.547 秒，逐字核验原样放行。Paper 加入一只标签烈焰人。真实 Bridge revision 6 与 7 确认敌距 3.898 格、角色生命 20，旧动作收到可重验的 `safety_active` 准入拒绝，未开始执行。账本事件 3 保留同一任务和会话，进入 `fortress_safety_wait`，计费重试为 0。

事件 4 在 1.100 秒后由同会话 revision 9 解除等待。其间账本无新目标派发、无模型调用。原 S5 task 1 以新动作 `3b62834b7c8d` 真执行侦察，事件 5–8 验证成功。观察器的十秒判定仍为 `partial`，因为任务在十秒前已经凭新鲜观测解除等待。

后继 `ebdc4ad59b43` 实际发起采棒并确认四次命中、击杀实体 211。安全事件 2 同样标识实体 211，掉落实体 227 正位于本轮标签怪的生成坐标 (266.5,56,255.5)，真回执确认拾取且背包 0→1。Paper 的烈焰人击杀累计 3→4、拾棒累计 0→1、死亡 0→0。十秒时 Paper 清理指令返回未找到该标签实体。这一根来自布景加入的怪，由角色实际取得，与自然刷怪和模型决策分开。

S5 在 75.1 秒仍以 `budget_recovery_exhausted` 结束，模型请求 0。Paper 于 05:50:33 保存三界，清理无误，源三界、玩家和要塞区块指纹一致。证据在 `s5-safety-wait-live-v12/work/acceptance/agent3_20261204_s5_fortress_safety_wait_02/` 与同轮账本。更长的持续受敌等待仍缺实机覆盖。

### 原门框保存点的第二格与真实命中

`agent3_20261204_blaze_doorway_saved_01` 使用 `0e74fe6ce9855d5e7f8cc3ad7fbb93e60282224a` 从 `_09` 已关服的世界直接复制，另起 S5。无模型与布景。原档人物在下界 (315.4640,56,250.3810)，有原剑盾。最近被保存的烈焰人位于 (319.2351,57.5953,252.2433)，生命值 14。

`cc521e03f52f` 的真实 `blaze_combat.visited` 依次含 (315,56,251)、(316,56,251)、(317,56,251)。Bridge 记录实际持盾抵达门洞剑距，并核验对目标 104 挥剑 1 次且命中 1 次。稍早动作 `dcafe7954cd4` 对同一目标另有 1 次确认命中。目标后退超出剑距后，`cc521e03f52f` 实际返回掩体，回执 `partial`。

以关服存盘的实体 UUID 关联前后区块，原烈焰人仍在，生命值从 14 降到 7。两条命中回执均无死亡、无烈焰棒掉落观察或拾取，库存 0→0。S5 80.8 秒，12 个计费动作、2 次升级后耗尽恢复尝试。角色存活，生命值 12。Paper 退出 0、三界保存，源玩家文件哈希一致。本机证据在 `doorway-c64-live/work/acceptance/agent3_20261204_blaze_doorway_saved_01/`。本轮验收真实门框走位与近战命中，原 S5 物资仍未验收。

### 同门框续算剑距与实际收棒

`agent3_20261204_blaze_doorway_saved_02` 使用 `6fbfe6e72ef0b01bea87bae225ffd2d99a494b8d`，从 `_09` 相同的关服存档原位复制，单开 S5。无模型、传送、刷怪或补物资。`31ab346a5357` 在持盾到 (316,56,251) 后重新计算剑距路线，实走 (317,56,251)、(318,56,251) 一直到 (321,56,251)，对烈焰人 104 挥剑并确认命中 3 次。该动作最终退回掩体，烈焰人未死亡、烈焰棒未入包。

同一 S5 后续独立动作 `dba60099c697` revision 71 对烈焰人 104 再命中 1 次并确认死亡。掉落实体 351 有一次目击和一条实际拾取回执，背包 0→1。Paper 关服存盘独立确认角色新增 1 次烈焰人击杀、1 次烈焰棒拾取，背包真实保留 1 根，角色存活。S5 在 144.0 秒后因 `REPEATED_SEQUENCE` 挂起，目标需 2 根，阶段未通过。Paper 退出 0、保存三界，源玩家文件哈希一致。本机证据在 `spider-safety-live-v6/work/acceptance/agent3_20261204_blaze_doorway_saved_02/`。 [Minecraft Java 烈焰人掉落规则](https://minecraft.wiki/w/Blaze)

## S6 原生末地保存点的独立复验

`agent3_20261204_s6_native_dragon_01` 使用 `4a2425a4a8916290189216b341725b67caeacc51`。从历史 `_head_15` 正常关闭的 Paper Java 1.21.1 副本原位开启新 S6 task 1，原脚位 (-13.5719,63,-0.6774)、生命 20、原剑盾、熟牛排 42、末影珍珠 8。原档有一条活龙，生命 30.5657，末地 `DragonKilled=0`、玩家 `seenCredits=0`。关闭前的旧任务账本仅用来核对来源。此轮固定验收预算、外层 895 秒，无传送、物资注入或模型。

真战斗 `788c0c41037a` 在角色生命降到约 6.60 时被低血反射抢占。原任务完成进食 `64daeb97f2d7` 后继续 `5a1b1ea7c4ea`。Bridge 真确认两次击中龙头，末影龙生命 30.5657→24.5657→18.5657。第二条战斗约 280 秒后返回 `partial`，当时角色生命 20、仍在末地。

接下来真 `b282a9b6922e` 被安全反射阻止。安全占用解除后，`2a847ea2f2de`、`7eda43cb5a4b`、`7a9f6d3c5421` 因版本过期均未启动。三条回执的角色实际脚位近似 (-13.5452,63,-5.7069)，相同会话与执行器 epoch 28，均 `ready=true`、无安全占用，生命从 16.43 恢复到 17.50。请求／准入当时的现有 revision 分别为 163／165、166／168、169／170。账本事件 21 在 353.0 秒报 `budget_admission_retries`，原 S6 阻塞。新的观察与战斗派发在该时段如何交错仍需进一步确认。

Paper 于 05:52:02 正常保存三界，所有已核对的源指纹一致。原生玩家统计累计死亡 1→1，末影龙击杀 0→0，世界 `DragonKilled=0`，玩家 `seenCredits=0` 并仍在末地。实际铁剑耐久消耗 2，熟牛排 42→39。未取得击龙、回门、主世界终态或 S6 验收回执。复验需在同一新任务核验击龙、激活返回门与真实返回主世界。证据位于 `s6-native-live-v11/work/acceptance/agent3_20261204_s6_native_dragon_01/`。 [Java 末影龙击杀、激活返回门和回到主世界](https://minecraft.wiki/w/Ender_Dragon)

## 固定导航与浏览器

独立复核 Agent 4 的 Paper 导航对照原始物理帧和结果。对照报告在导航分支 `d6d3c19` 的 `docs/evidence/NAVIGATION_NATURAL_MOTION_20261203.md`。旧 `e1e6c8b` 与新 `256dba9` 各有 13 个标准场景符合场景期望，包括封闭目标应失败。下界同高直走按最短角差复算的相邻物理帧最大转向由约 90° 降至 15°，两轮都实走到目标。该场新轮耗时 4.791 秒，旧轮 3.936 秒。交替跟随两轮都折返 8 次，新轮减少采样停顿但累计转向增加。另用 `3af28d6` 单场复测顺路挖矿，真实换点约 8.8 格，本轮服务端存盘确认原铁、钻石各 1，Bridge 回执一致。

使用 `e1e6c8b9db1a98078578f6703852f828517bde0f` 和 `39652f27593cf1e699553151f6e838f226ebe27c` 进行固定目标动态门对照。两版在首次布景 `qa_fixed_goto_abab_old_01`、`qa_fixed_goto_abab_new_01` 都到达目标，但动态场的唯一请求被 Paper 碰撞条件挡下，两道门的状态保持，因此两轮只覆盖原通路。

第二对照 `qa_fixed_goto_abab_old_02`、`qa_fixed_goto_abab_new_02` 同时将两道门各移到支路第二格。两版静态场都到达同一个目标 (26,212,0)。动态场只派发一次 `goto`，两版在相同 Paper 脚位 (9.04255,212,0.7) 触发首次实际切门。每次记录成功时均有 Paper 确认克隆 20 个方块及实际开关状态读回。旧轮 `nav-fixed-2-8435d7` 在首次切门后失败，收尾 (9.37536,212,0.5)，轨迹未形成来回四步。

新轮 `nav-fixed-2-7d176c` 发生四次真实切门，58 帧保持同会话、同一动作和同一目标。独立脚位和 Bridge 都在 1.423 秒观察到 A–B–A–B，之后同一动作到达 (25.5,212,0.5)，Paper 核实距目标约 0.7 格。启动动作后无传送或新导航动作。该轮通过受控动态障碍下的同任务改道和完成验收。两版可比的是首次同条件变门后的结果，旧版缺少四次变门的轨迹。四份原始证据均在 `agent-4/work/navigation/qa_fixed_goto_abab_*`，Paper 均正常存盘，源种子哈希一致。第二布景辅助脚本 SHA256 为 `18951bea24f30735c49ed20d4747d456a2e7f72912ef8214576c8fe76c8c18db`。 [Minecraft Java 克隆命令](https://minecraft.wiki/w/Commands/clone)

Agent 2 在真实 Paper 数据下截图核对 `7610737` 的阶段、下界、实时位移轨迹、视线与移动方向。后续实机 `agent3_20261204_cognition_branch_options_06` 的只读浏览器通过 :8933 取得真实请求 `fe9e75e507dc` 的等待、HTTP 200 与挂起状态，页面使用 `71fe9b9` 的本地静态看板。图为 `agent-2/work/screenshots/agent3_20261204_cognition_branch_options_06/fe9e75e507dc-03-disposition.png`。再次打开两侧原生出口的真实运行中，Agent 2 以 `63c1afc` 浏览器静态看板实时核对 `8e87d7f20d15`、`2e268bcf9fb5` 与各自实际走位。第二张实际结果截图也显示原 S5 正在收棒，18 个独立库存样本均为 0。图在 `agent-2/work/screenshots/agent3_20261204_cognition_native_exits_09/` 的 `8e87d7f20d15-04-result.png`、`2e268bcf9fb5-04-result.png`。

`db42b54` 自然试验 `_04` 的官方 Studio 页面在 :8983 原样运行。截图 revision 105 显示 S0、S1 已完成，S2 task 3 正在实际狩猎，有当前坐标、轨迹与动作时间线。独立复核截图与同一世界账本一致，文件在 `agent-2/work/screenshots/agent3_20261204_integrated_natural_04/official-studio-stage-and-bridge.png`。

## 复现与证据类型

- 模拟和离线回放独立标记。Runner 与报告的 72 项定向自动化验证使用测试替身、临时账本和历史格式样本，不是实机次数。
- 已正常停服的要塞存档可用于真实固定场景。历史 `_13`、`_26`、`_30` 的三界都已保存，种子 20261022，旧任务硬预算已过期。只读 NBT 抽查 `_26` 的玩家保存位置为下界 (259.357, 55, 253.5)，脚下为地狱砖、脚部与上方为空气，生命和饥饿均为 20。使用 `--saved-world-fixture` 另建副本和单阶段任务，原账本不变。该类场景在报告标作实机故障复现。
- 真实 API 请求、模型决策经校验、游戏动作回执、后续原目标进展分别记录。仅有真实请求成功或补充观察，仍缺整条恢复的验收证据。
