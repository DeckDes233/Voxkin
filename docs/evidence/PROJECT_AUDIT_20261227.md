# Voxkin 全项目复查与修复

2026-12-27 · 基线 `8086f29` · 离线验收

**归并后 100 组问题，共 129 个可复现的失败场景。** 每个反例在基线和修复版运行同一份审计用例。涉及同一行为的成对边界共用编号。后续独立复核的补充用例归入已有领域，不增加问题计数。

| 范围 | 编号 | 问题组 | 旧版失败用例 |
| --- | --- | ---: | ---: |
| 自主目标与阶段验收 | 001–010 | 10 | [13](../../tests/test_audit_policy.py) |
| 玩家指令与任务恢复 | 011–022 | 12 | [14](../../tests/test_audit_actions.py) |
| 移动、采集与地形 | 023–031 | 9 | [14](../../bridge/tests/audit_navigation.test.js) |
| 桥接执行与游戏动作 | 032–042 | 11 | [16](../../bridge/tests/audit_execution.test.js) |
| 语音输入和播放 | 043–056 | 14 | [18](../../tests/test_audit_speech.py) |
| Studio 与桥接状态 | 057–066 | 10 | [13](../../tests/test_audit_studio.py) |
| 服务和测试运行器 | 067–077 | 11 | [15](../../tests/test_audit_ops.py) |
| 记忆、配置、文本与模型流 | 078–100 | 23 | [26](../../tests/test_audit_core.py) |
| 合计 | 001–100 | 100 | 129 |

## 验收边界

| 项目 | 结果 |
| --- | --- |
| 基线加上 8 个审计文件 | Python 99 项失败，Bridge 30 项失败。逐条核对测试名，均在修复版本通过 |
| Python 3.10 全套 | 1894 项通过，包含 Playwright Chromium、临时 SQLite 和本地 HTTP / WebSocket 交互 |
| Node 22 全套 | 869 项通过。Bridge 入口及 49 项动态技能可加载。重新生成的 70 项技能清单与基线逐字节一致 |
| Java 21 客户端 Mod | Gradle 8.12.1 离线构建成功，PCM 回归 2 项通过。Gradle 提示有待迁移的弃用特性 |
| 模型与声音 | 确定性替身、合成 PCM 和本地服务。没有实测 DeepSeek、外部 Decisions API、真实麦克风或扬声器，也没有新增延迟结论 |
| 游戏 | 真实代码配合内存世界、存档事件和回执重放。没有启动 Paper、登录 HONOR 或重新跑连续 S0–S6。实机记录仍见 [STATUS](../STATUS.md) |

独立审查先否决，再验证修复。用真实派发器和 Bridge 的离开庇护所技能接入双墙内存地图，第一次挖开东墙两格后模拟寻路超时。显式恢复只查询原 ID，进度仍停在原步骤，西墙完整。旧探索回合、跟随路径接管、未知昼夜和墙开后人还在屋内均通过单独复核。放行范围为离线交付。

- [不可重放的辅助动作](../../tests/test_auxiliary_resume_guard.py)和[直接语音探索打断](../../tests/test_exploration_turn_guard.py)覆盖已开工失败、回执未知、旧库与交权等待。通用重试用例显式标记模拟动作为可重复执行，新增默认移动网络异常用例确认不会盲重发。
- [Bridge 到 Core 的观测](../../tests/test_policy_bridge_integration.py)和[跟随冲刺交接](../../bridge/tests/follow_sprint_handoff.test.js)覆盖新旧观察格式以及接管方明确写入同值的情况。
- [音频连续性和关停](../../tests/test_audio_resampling_boundaries.py)、[基准回执](../../tests/test_voice_benchmark_receipts.py)和[无声卡启动与对话保留](../../tests/test_runtime_fallbacks.py)覆盖分块时长、关停、设备不可用和中文预算。
- [轮询、断线查询与重连截止](../../tests/test_audit_ops_followup.py)覆盖短时限。命令行配置测试还补齐了运行时关闭替身并断言恰好关闭一次。
- [跨局学习实验](../research/EPISODE_LEARNING_20261227.md)和[Decisions API 评估](../research/DECISIONS_API_20261227.md)分别检查新世界泛化与现有决策机会。保留生产路由。

## 如何复核

在仓库根目录准备现有 Python 开发环境、Playwright Chromium、Node 22、Bridge 依赖及 Java 21。基线对照使用独立目录展开 `git archive 8086f29` 的结果，仅复制上表链接的 8 个新测试文件到对应位置，并使用同版本依赖。在该目录单独运行 6 个 Python 审计文件和 2 个 Bridge 审计文件。下列命令用于修复版全量验收。

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
$env:VOXKIN_STUDIO_BROWSER_CHANNEL = 'chromium'
python -m pytest tests -q
node bridge/minecraft_bridge.js --check-modules
Push-Location bridge
node --test --test-concurrency=3
Pop-Location
Push-Location mod
.\gradlew.bat --offline build
Pop-Location
```

下面每个场景给出成因、改动位置和对应的回归测试。涉及游戏机制的链接用于核对规则，代码缺陷和修复以本仓库的复现为依据。

## 自主目标与阶段验收

### 001　动作对账的执行状态和截止时间

- **执行中回执导致目标重发动作。** 即时返回 running 等在途状态时，运行器沿终态失败路径清空预约并重新规划，旧动作还可能持有执行器。把在途状态保存为待对账，保留原动作 ID 和预约。 [`goal_runtime.py`](../../src/voxkin/agent/goal_runtime.py) · [回归第 45 行](../../tests/test_audit_policy.py#L45)
- **动作状态查询可越过对账时限。** 对账时限只控制轮询间隔，每个异步查询都可无限等待，包括发出的第一次查询。限制初查和后续查询的等待时长，查询超时后保留已知的执行中状态。 [`outcome_reconciler.py`](../../src/voxkin/agent/outcome_reconciler.py) · [回归第 65 行](../../tests/test_audit_policy.py#L65)

### 002　决策和验收使用过时的世界状态

- **重连后将新会话观察认作旧动作终态。** 待对账的不可重放动作属于旧会话时，只要回执观察和当前观察同属一个新会话，恢复流程就会采信动作成功。一般终态的观察必须属于原动作会话，错属的证据按未知结果对账，死亡和断线继续使用既有传输恢复规则。 [`goal_observation.py`](../../src/voxkin/agent/goal_observation.py) · [回归第 85 行](../../tests/test_audit_policy.py#L85)
- **同会话旧快照仍可用于阶段决策。** 世界观察仅比较显式传入的基线，普通决策仍可能读取比已用记录更早的库存或脚位。同会话拒绝低于最后使用版本的观察，同时容许相同版本和新会话的有效基线。 [`goal_observation.py`](../../src/voxkin/agent/goal_observation.py) · [回归第 106 行](../../tests/test_audit_policy.py#L106)

### 003　正式阶段动作时限可超过阶段剩余时间

- 派发只给自适应或几个特例截断动作超时，正式阶段最后几秒仍可启动默认几分钟的动作。正式阶段也按剩余时间限制动作超时，剩余时间短于 Bridge 最小动作时限时终止派发。 [`goal_dispatch.py`](../../src/voxkin/agent/goal_dispatch.py) · [回归第 117 行](../../tests/test_audit_policy.py#L117)

### 004　庇护所和昼夜证据不完整就通过验收

- **庇护所内外未知时误判已离开。** 缺少观测或拆开墙壁后，原流程仅凭封闭状态就能签发离开回执。单独检查脚位与庇护所的几何边界，证据不足时继续等待。 [`method_verifier.py`](../../src/voxkin/agent/method_verifier.py) · [回归第 141 行](../../tests/test_audit_policy.py#L141)
- **昼夜未知时提前验收过夜阶段。** S2 仅在明确观测夜间时添加过夜要求，昼夜观测缺失时可直接以床和庇护所验收。要求明确的昼夜观察，随后按已有的日间或过夜证据规则验收。 [`goals.py`](../../src/voxkin/agent/goals.py) · [回归第 166 行](../../tests/test_audit_policy.py#L166)

### 005　S1 背有合用石料仍去挖圆石

- 早期配方规划只统计圆石。背包有充足的深板岩圆石或黑石时，仍派采集甚至重造前置镐。早期配方复用石工具和熔炉的可用石料库存检查。 [`goal_methods.py`](../../src/voxkin/agent/goal_methods.py) · [回归第 150 行](../../tests/test_audit_policy.py#L150) [机制资料](https://minecraft.wiki/w/Cobbled_Deepslate)

### 006　安全交权未完成时仍可触发策略咨询

- 共享危险判断只查看 safety_active，忽略仍在交接执行权的 safety_handoff_pending。沿用 Bridge 的安全持权判定，待安全控制完整交权后恢复策略咨询。 [`goal_methods.py`](../../src/voxkin/agent/goal_methods.py) · [回归第 159 行](../../tests/test_audit_policy.py#L159)

### 007　下界返门改道只凭距离判成功

- 一般返门改道只检查水平位移和维度，角色尚未站到安全干地时也会被记为走通。验收检查 Bridge 报告的实际下界落脚点，并响应计划要求的净空证据。 [`method_verifier.py`](../../src/voxkin/agent/method_verifier.py) · [回归第 177 行](../../tests/test_audit_policy.py#L177)

### 008　黑曜石恢复误用另一世界的缺水记录

- 旧缺水和熔岩耗尽记录只靠动作类型和说明归类，相同位置的其他服务器世界记录仍可触发改道。拥有明确世界身份时，拒绝使用不同世界的失败落点。 [`s5_obsidian_policy.py`](../../src/voxkin/agent/s5_obsidian_policy.py) · [回归第 201 行](../../tests/test_audit_policy.py#L201)

### 009　独立验收失败的子任务仍显示成功

- 动作回执成功但观察条件未满足时，子任务索引照抄 Bridge 状态，恢复后也无法显示验收失败。保留 Bridge 回执，并在子任务索引持久化独立验收失败的状态和原因。 [`goal_progress.py`](../../src/voxkin/agent/goal_progress.py) · [回归第 219 行](../../tests/test_audit_policy.py#L219)

### 010　恢复额度用尽时仍刷新软预算

- 自适应审查在确认没有升级额度之前就重开窗口。目标挂起后，这个未经支付的新窗口仍在检查点里。先检查可用额度，再为实际获准的恢复更新窗口。 [`progress_monitor.py`](../../src/voxkin/agent/progress_monitor.py) · [回归第 240 行](../../tests/test_audit_policy.py#L240)


## 玩家指令与任务恢复

### 011　旧玩家回合能继续提交世界动作

- 在确认语和事件广播的异步等待期间切换回合后，最终派发只核对停止代数，仍允许旧委托修改世界。在实际派发和等待停止取消之后检查当前回合。 [`game_interaction.py`](../../src/voxkin/agent/game_interaction.py) · [回归第 38 行](../../tests/test_audit_actions.py#L38)

### 012　动作结果未知时委托仍会继续执行

- Bridge 没确认当前动作时，玩家工具循环把 unknown 当作普通反馈送模型继续选动作，可能在第一次效果未明时再次改动世界。收到 unknown 后停止本轮委托并回报原始详情。 [`game_interaction.py`](../../src/voxkin/agent/game_interaction.py) · [回归第 53 行](../../tests/test_audit_actions.py#L53)

### 013　发送阻塞会让动作对账超出时限

- 对账先等待 WebSocket 写入，回执超时只从发送完成后才开始计时。把发送和等待回执纳入同一个超时窗口，超时后清理该次查询。 [`actions.py`](../../src/voxkin/agent/actions.py) · [回归第 77 行](../../tests/test_audit_actions.py#L77)

### 014　异常或乱序消息损坏进度

- **迟到的进度会覆盖较新动作进度。** 进度只与派发时的世界版本比较，较旧但仍晚于派发版本的回报能覆盖本动作最新进度。同时核对本动作最近一次进度的执行代数和世界版本，拒绝倒退。 [`actions.py`](../../src/voxkin/agent/actions.py) · [回归第 89 行](../../tests/test_audit_actions.py#L89)
- **无效的 NaN 进度会显示为已完成。** 浮点进度未经有限值检查就截到区间内，NaN 经 min 运算被当成 1。在百分比截断前把非有限进度按无有效进度处理。 [`protocol.py`](../../src/voxkin/bridge/protocol.py) · [回归第 104 行](../../tests/test_audit_actions.py#L104)

### 015　非整数世界版本会被截断用于动作准入

- 把 Bridge 观察版本直接转为 int，2.9 被接受后会生成带版本 2 的动作请求。仅用非负整数作为协议版本，保留上一帧有效观察。 [`actions.py`](../../src/voxkin/agent/actions.py) · [回归第 109 行](../../tests/test_audit_actions.py#L109)

### 016　辅助任务超时后会重做未确认的动作

- 辅助步骤的本地等待超时与确定失败走相同重试分支，即使 Bridge 可能已经产生效果。派发前保存动作身份。超时或已经开工的不可重放动作中断时，恢复必须先用原 ID 对账。 [`runner.py`](../../src/voxkin/agent/runner.py) · [回归第 117 行](../../tests/test_audit_actions.py#L117)

### 017　辅助任务在暂停或交权时仍能派发

- **暂停期间取消的辅助步骤仍会派发。** 辅助任务只在进入暂停等待前检查取消，收到取消后直接跳出等待并执行步骤。暂停等待结束后重新检查取消及中断状态，再决定是否执行步骤。 [`runner.py`](../../src/voxkin/agent/runner.py) · [回归第 132 行](../../tests/test_audit_actions.py#L132)
- **安全动作交接未结束就恢复辅助任务。** 辅助执行器在确认抢占结束时只看 safety_active，忽略仍有未完成交接的 safety_handoff_pending。使用统一的执行权检查，等交接完和世界观察前进后才恢复。 [`runner.py`](../../src/voxkin/agent/runner.py) · [回归第 149 行](../../tests/test_audit_actions.py#L149)

### 018　过期模型回复被记成成功决策

- 模型完成回调先写成功账本，再检查 deadline。回调先于超时定时器运行时会记入已过期的候选。写账本前检查截止时间，过期结果按超时记账且清空候选。 [`decision_brain.py`](../../src/voxkin/agent/decision_brain.py) · [回归第 163 行](../../tests/test_audit_actions.py#L163)

### 019　重启后较新的终态任务遮住已领取的队列所有者

- 恢复只看最新任务，另一个已结束任务会遮住此前领取但尚未完成的队列项，队列无法换人也无法恢复。当前任务已释放执行权时优先恢复持久化的在途队列所有者。 [`run_manager.py`](../../src/voxkin/agent/run_manager.py) · [回归第 188 行](../../tests/test_audit_actions.py#L188)

### 020　同一秒的同阶段辅助任务混写一份日志

- 日志文件名仅由阶段和秒级时间组成，下一项辅助任务可在同秒开始并追加到上一项的记录。在日志文件名中加入持久任务 ID。 [`run_manager.py`](../../src/voxkin/agent/run_manager.py) · [回归第 206 行](../../tests/test_audit_actions.py#L206)

### 021　模型用量汇总可能溢出并中断查询

- 每条计数可单独存入 SQLite INTEGER，多个有效计数的 SUM 可超过有符号 64 位上限并让查询失败。用 Python 整数累加 token，并保留成本和未知用量统计。 [`tasks.py`](../../src/voxkin/agent/tasks.py) · [回归第 229 行](../../tests/test_audit_actions.py#L229)

### 022　观察暂不可用时停止命令也被拦住

- 协调器和派发器把 stop 走普通动作的观察准入，Bridge 连接正常但观察过期时无法通过此入口停止。保持连接检查并允许 stop 在缺少最新世界观察时直接走 Bridge 已有停止分支。 [`arbiter.py`](../../src/voxkin/agent/arbiter.py) · [回归第 241 行](../../tests/test_audit_actions.py#L241)


## 移动、采集与地形

### 023　寻路漏检从脚下方块伸出的围栏

- 净空循环从脚 Y 所在格开始。Java 围栏的碰撞箱可高达 1.5 格，脚下一格的围栏可挡住身体，原判定却批准穿越。把脚下相邻一层纳入实际碰撞范围检查，脚以上继续执行危险方块判定。 [`navigation_risk.js`](../../bridge/navigation_risk.js) · [回归第 49 行](../../bridge/tests/audit_navigation.test.js#L49) [机制资料](https://minecraft.wiki/w/Fence)

### 024　跟随目标变化后未正确交接移动状态

- **跟随的临时冲刺设置会干扰接管路径。** 跟随直接改写共用冲刺设置，旧路径退出时既可能将临时值遗留给新路径，也无法用数值比较识别接管方写入相同的值。将冲刺覆盖值绑定到跟随目标。共用配置保留其他动作的写入，新的目标生效后立即释放旧跟随的覆盖值。 [`pathfinder_control.js`](../../bridge/pathfinder_control.js) · [回归第 59 行](../../bridge/tests/audit_navigation.test.js#L59)
- **近处铁门打开后停住的跟随不重寻路。** 跟随监听只比较方块类型 ID。Java 铁门开合只改变方块状态 ID，停住的角色收不到可以重寻路的地形信号。优先比较方块状态 ID，越过类型不变的门和其他方块更新时可重新规划。 [`pathfinder_control.js`](../../bridge/pathfinder_control.js) · [回归第 72 行](../../bridge/tests/audit_navigation.test.js#L72) [机制资料](https://minecraft.wiki/w/Doors)

### 025　撤退时回溯安全脚位出错

- **击退后撤退跳过最近的历史安全脚位。** 撤退路点选择始终跳过最后一条记录，假定它是当前脚位。角色被击退离开已记录的位置后，这会误丢最靠近的有效退路。按从近到远遍历所有历史点，用与实际脚位的距离判断应排除哪些点。 [`retreat_route.js`](../../bridge/retreat_route.js) · [回归第 88 行](../../bridge/tests/audit_navigation.test.js#L88) [机制资料](https://minecraft.wiki/w/Melee_attack)
- **撤退路径取消后仍试更早的旧路点。** 撤退把寻路的取消、抢占和换世界错误，与单段找不到路一样当作可重试结果。遇取消、抢占或世界变化立即停止这次撤退回放，保留普通路径失败时尝试下一路点的行为。 [`retreat_route.js`](../../bridge/retreat_route.js) · [回归第 93 行](../../bridge/tests/audit_navigation.test.js#L93)

### 026　下界觅食缓存继续上报已经采走的蘑菇

- 下界觅食缓存只按距离、会话、世界和过期时间校验，直接返回已变化或卸载的方块坐标。在复用缓存前重读已报告的资源方块，坐标失效时重新扫描并选取仍在场的候选。 [`resource_sites.js`](../../bridge/resource_sites.js) · [回归第 108 行](../../bridge/tests/audit_navigation.test.js#L108) [机制资料](https://minecraft.wiki/w/Red_Mushroom)

### 027　缺失轴坐标被当成世界原点

- 地形准备检查先用 Number() 转换坐标，null 或其他可强制转换的空值变成 0，导致查询错误的三格并错误报告已加载。只接受有限数字坐标，任何无效轴都在查询方块前标记地形不可读取。 [`world_readiness.js`](../../bridge/world_readiness.js) · [回归第 121 行](../../bridge/tests/audit_navigation.test.js#L121)

### 028　安全出行缺少可靠的到达证据

- **安全出行把目标范围内的悬空判为到达。** 出行的提前结束与最终验收只比对三维坐标，角色仍在下落或跳跃时即可跳过寻路并报告成功。只有确认站稳、未处于水或岩浆且脚位满足范围时才通过到达验收。 [`movement.js`](../../bridge/skills/movement.js) · [回归第 131 行](../../bridge/tests/audit_navigation.test.js#L131) [机制资料](https://minecraft.wiki/w/Java_Edition_protocol/Packets#Set_Player_Position)
- **安全出行接受同维度新世界的目标坐标。** 分段移动只核对维度名称，同名维度的世界或角色替换后会把新脚位当作原路线的到达证据，并可能恢复到新寻路器的参数。在分段前后核对原世界与角色身份。身份变化时报未知且不提供旧路线续接证据，移动参数只恢复到原对象。 [`movement.js`](../../bridge/skills/movement.js) · [回归第 143 行](../../bridge/tests/audit_navigation.test.js#L143)

### 029　干地的危险和支撑判断出错

- **水中自救把带凋零玫瑰的落点当成安全干地。** 脱水仅用空碰撞箱识别脚位和头部通行，凋零玫瑰等无碰撞箱危险方块可以通过验收并让风险控制提前退场。在碰撞箱检查外复用寻路危险判定，身体位置接触危险方块时继续保留避险控制。 [`water_escape.js`](../../bridge/water_escape.js) · [回归第 166 行](../../bridge/tests/audit_navigation.test.js#L166) [机制资料](https://minecraft.wiki/w/Wither_Rose)
- **实际站上低矮泥巴后丢失干地支撑。** 干地脚位只认识灵魂沙一个低于整格的支撑。Java 泥巴的碰撞顶面同样低于整格，向下取整却把角色误放在支撑块里面。根据已加载的完整横向支撑面与实际小数脚高，把低于整格的支撑映射到上方通行格。 [`dry_footing.js`](../../bridge/dry_footing.js) · [回归第 184 行](../../bridge/tests/audit_navigation.test.js#L184) [机制资料](https://minecraft.wiki/w/Hitbox)

### 030　直射天光回退误把洞穴空气当作遮挡

- 光照切片缺失时的通天柱检查只把普通空气状态视为空，Java 的洞穴空气状态会让开口看起来有遮挡。读取 Java 注册表中的各类空气状态 ID，在已加载列的直射天光回退检查中统一识别空气变体。 [`water_escape.js`](../../bridge/water_escape.js) · [回归第 172 行](../../bridge/tests/audit_navigation.test.js#L172) [机制资料](https://minecraft.wiki/w/Air)

### 031　采集中断时返回错误的结果

- **采集排序等待期间取消后仍交付旧候选。** 资源迭代器在扫描后按异步回调排序，等待返回到下一次 yield 之间没有再次校验取消状态。在异步选择完成和交出每个候选前验证当前动作令牌、取消状态和连接。 [`resource_search.js`](../../bridge/resource_search.js) · [回归第 192 行](../../bridge/tests/audit_navigation.test.js#L192)
- **采集先拾取再受阻时丢失实际库存进度。** 错误分支只有尝试挖块、记录失败或推进巷道时会整理采集回执，途中实际拾取的物品没有进入错误证据。失败时读取当前可核对的净库存变化。确认拾取但没做完目标时保留回执并按条件报告部分完成。 [`harvest_task.js`](../../bridge/harvest_task.js) · [回归第 203 行](../../bridge/tests/audit_navigation.test.js#L203)


## 桥接执行与游戏动作

### 032　动作终态的投递与补查不可靠

- **等待发送回执会阻塞后续避险。** 动作归还执行权后，队列仍 await 回执投递。投递 Promise 挂起时，即使危险动作已入队也无法开始。先保存最终回执，再独立发起结果投递。普通动作、取消的排队动作、避险任务共用同一失败处理。 [`execution_controller.js`](../../bridge/execution_controller.js) · [回归第 19 行](../../bridge/tests/audit_execution.test.js#L19)
- **回执查询缺少行动效果和续办证据。** 执行器只把 result.data 放进账本，顶层 reason、observed、effects、continuation 要等回执回调转换。如果转换或网络回调中断，查询状态无法找回这些字段。统一提取结构化证据，先随动作结果持久到内存账本，再调用回执回调。 [`execution_controller.js`](../../bridge/execution_controller.js) · [回归第 60 行](../../bridge/tests/audit_execution.test.js#L60)

### 033　停止指令会把死亡动作重新变成可清理

- 角色死亡时动作进入 dead 并撤销窗口清理权。原任务尚在收尾时收到玩家停止，会被改成 cancelled，重新允许写窗口。禁止普通停止覆盖已确认的 dead 或 disconnected 状态，让死亡后的窗口继续禁止旧动作写入。 [`execution_controller.js`](../../bridge/execution_controller.js) · [回归第 37 行](../../bridge/tests/audit_execution.test.js#L37)

### 034　布尔值能伪装成有效观察版本

- 准入逻辑用 Number 转换任意消息字段。当前版本为 1 时，true 被当作同一个版本。0 时 false 或空字符串也可以通过。只有非负安全整数能参与版本匹配或读取最新状态。保留旧客户端省略版本字段的兼容。 [`action_response.js`](../../bridge/action_response.js) · [回归第 73 行](../../bridge/tests/audit_execution.test.js#L73)

### 035　旧连接仍处理断开后到达的生命周期事件

- end 仅切换 session_id，仍保留旧客户端 respawn 和旧角色 death 监听。迟到的回调可让桥接对当前全局角色执行重生处理或再次旋转会话。断开时移除旧角色的 spawn、death 与旧客户端的 respawn 监听，令 end 只处理一次。 [`session_lifecycle.js`](../../bridge/session_lifecycle.js) · [回归第 79 行](../../bridge/tests/audit_execution.test.js#L79)

### 036　可堆叠物品的槽位容量计算出错

- **同一物品的多个可叠放槽被误判为满。** 箱子规划把同名物品全部相加后再按单叠上限减一次。两叠各 32 块圆石的满格箱子被报告没有任何可用容量。存取按用户请求数量交给窗口事务，由真实格位及堆叠兼容性决定可搬运数量。 [`storage.js`](../../bridge/skills/storage.js) · [回归第 154 行](../../bridge/tests/audit_execution.test.js#L154) [机制资料](https://minecraft.wiki/w/Inventory)
- **一个无法叠放的自定义堆会挡住同名的普通堆。** 窗口事务先挑源堆，再检查目标格。如果第一堆带自定义组件且不能放入任何格，整个同名物品搬运直接退出，连其他兼容源堆也不试。选源堆时先为该堆检查可用目标格，继续寻找后面的兼容堆，保留组件不兼容的源堆。 [`window_transaction.js`](../../bridge/window_transaction.js) · [回归第 165 行](../../bridge/tests/audit_execution.test.js#L165) [机制资料](https://minecraft.wiki/w/Inventory)

### 037　窗口点击失败后回执丢失窗口编号

- 异常封装先生成带 window_id 的未知回执，再用只有 pending_click 的对象覆盖 observed。如果点击后原始错误不是窗口异常，回执的顶层观察就丢失原窗口编号。合并原观察和当前窗口的编号后再附加待确认点击，给库存对账完整的定位依据。 [`window_transaction.js`](../../bridge/window_transaction.js) · [回归第 177 行](../../bridge/tests/audit_execution.test.js#L177)

### 038　库存检查点误执行或误签完成

- **检查点数量超额却回报已经达标。** 库存检查点约定目标数量精确相等，也会尝试搬走多余库存。但最终只核对不足，取不走多余堆叠时仍然返回成功。用最终目标数量和已确认库存的带符号差值验收，分别显示缺多少或多多少。 [`storage.js`](../../bridge/skills/storage.js) · [回归第 190 行](../../bridge/tests/audit_execution.test.js#L190)
- **库存检查点模式拼错会执行默认存放。** 只有 withdraw 和 report 被特殊识别，其他字符串都会进入 store 分支。拼错只读 report 时，可能真的在箱子和背包之间搬动物品。在寻找箱子前校验显式模式，只接受 store、withdraw 和 report。 [`storage.js`](../../bridge/skills/storage.js) · [回归第 200 行](../../bridge/tests/audit_execution.test.js#L200)

### 039　后续一炉中断后此前已确认的熔炼结果丢失

- 分批熔炼只在全部完成时返回 furnace_batches。后续一炉抛出错误后，已取入背包的前几炉没有结构化回执。将前几炉的已验收记录合并到异常数据，并保留中断状态与原错误。 [`craft.js`](../../bridge/skills/craft.js) · [回归第 206 行](../../bridge/tests/audit_execution.test.js#L206)

### 040　战斗避险错误识别威胁

- **1.21.1 敌情漏掉沼骸和旋风人。** 共享敌对实体列表没有 bogged 和 breeze。两种远程敌怪在警戒、接敌评分和自动反击中可能完全消失。将两种实体列入敌对和远程威胁，为可偏转箭矢的旋风人跳过普通远程射击分支。 [`combat_encounter.js`](../../bridge/combat_encounter.js) · [回归第 224 行](../../bridge/tests/audit_execution.test.js#L224) [机制资料](https://minecraft.wiki/w/Java_Edition_guides/Tricky_Trials)
- **中立蜘蛛会无故触发主动战斗撤退。** 桥接日常警戒已有蜘蛛亮度和激怒检查，战斗会话只接入遮挡筛选。多个未被激怒的白天蜘蛛能把狩猎误判为群怪威胁并掉头。让战斗会话沿用桥接同一个蜘蛛威胁谓词。当前显式目标仍按原本的战斗规则处理。 [`combat_session.js`](../../bridge/combat_session.js) · [回归第 274 行](../../bridge/tests/audit_execution.test.js#L274) [机制资料](https://minecraft.wiki/w/Spider#Behavior)

### 041　要塞交点误选接近反向平行的投掷

- 估算函数选数值最大的夹角，导致 171° 压过 90°。方向稍有误差时，接近反向平行的两条射线使交点漂移更大。优先选最接近直角的有效交点，保留原始夹角供观察。 [`end.js`](../../bridge/skills/end.js) · [回归第 233 行](../../bridge/tests/audit_execution.test.js#L233) [机制资料](https://minecraft.wiki/w/Eye_of_Ender)

### 042　下界门跨维度坐标和楼层判断出错

- **下界换算回执把 Z 当成高度。** 坐标格式化两处用 targetZ 填 Y，反算一行还把已除以 8 的下界坐标写成另一次换算的输入。在两个方向中保留输入的 Y，分别把同一组坐标作为相应维度的换算输入。 [`nether.js`](../../bridge/skills/nether.js) · [回归第 242 行](../../bridge/tests/audit_execution.test.js#L242) [机制资料](https://minecraft.wiki/w/Nether_Portal#Coordinate_conversion)
- **找记录中的下界门漏算楼层差。** 返回传送门锚点用 X/Z 二维距离判定是否需要移动。角色和门水平位置一致但上下几十格时，桥接留在原地复扫失败。用三维距离判定是否靠近锚点，在已记录的楼层复核真实门方块。 [`nether.js`](../../bridge/skills/nether.js) · [回归第 249 行](../../bridge/tests/audit_execution.test.js#L249) [机制资料](https://minecraft.wiki/w/Nether_Portal#Portal_search)


## 语音输入和播放

### 043　TTS 与输出采样率不同时语速和音高错误

- 动态、缓存和独立播报把采样原样交给输出，输出以自己的输入采样率解释一组实际采样率不同的 PCM。按真实采样率和累计帧数连续转换，保留扬声器旧的 32 kHz 输入方式。 [`pipeline.py`](../../src/voxkin/pipeline.py) · [回归第 44 行](../../tests/test_audit_speech.py#L44)

### 044　回合刚开始报错时留下语音任务

- 回合初始化之后，事件发送、玩家指令处理等准备工作发生在回合清理范围外。准备阶段异常时 TTS worker 永远在等队列。把已创建回合的准备阶段纳入同一个取消和清理范围，清空回合所属队列和子任务。 [`pipeline.py`](../../src/voxkin/pipeline.py) · [回归第 56 行](../../tests/test_audit_speech.py#L56)

### 045　打断后独立播报仍阻塞在合成迭代器

- 直接播报只在收到 PCM 后检查回合代数，合成等待首块时中断入口没有其任务可取消。记录独立播报的合成任务，中断或新回合取消它，并显式关闭异步迭代器。 [`pipeline.py`](../../src/voxkin/pipeline.py) · [回归第 71 行](../../tests/test_audit_speech.py#L71)

### 046　麦克风一次溢出后停止采集

- PortAudio 回调收到状态标志就抛异常，回调中断且当时提供的采样也被放弃。接受回调仍提供的当前采样块，让后续回调继续运行。 [`capture.py`](../../src/voxkin/audio/capture.py) · [回归第 99 行](../../tests/test_audit_speech.py#L99)

### 047　麦克风初始化失败后没有释放资源

- **麦克风启动失败后无法重试。** 输入流还未成功启动就被保存为活动句柄，启动异常时既没有关闭它，也会让下一次启动提前返回。仅保存启动成功的流，失败时关闭局部句柄。 [`capture.py`](../../src/voxkin/audio/capture.py) · [回归第 106 行](../../tests/test_audit_speech.py#L106)
- **校准失败后语音循环遗留麦克风句柄。** 麦克风打开和校准在清理范围以外，且运行退出从不负责关闭设备。语音循环在校准、监听和取消的退出路径统一关闭设备，并等待在后台启动中的设备。 [`loop.py`](../../src/voxkin/voice/loop.py) · [回归第 123 行](../../tests/test_audit_speech.py#L123)

### 048　结束录音时丢掉最后一个不完整的音频帧

- VAD 的 flush 只拼接完整帧，未处理完的采样仍留在内部并会进入下一条输入。在有效语句的尾部拼接剩余采样，再清除剩余缓冲和时间偏移。 [`vad.py`](../../src/voxkin/stt/vad.py) · [回归第 133 行](../../tests/test_audit_speech.py#L133)

### 049　语音端点检测的时长边界错误

- **正好达到语句时限时 VAD 仍继续等待。** 最长语句检查使用严格大于，并且原来的语音激活帧直接跳过检查。在当前帧处理后以达到或超过时限为结束条件。 [`vad.py`](../../src/voxkin/stt/vad.py) · [回归第 142 行](../../tests/test_audit_speech.py#L142)
- **非整帧静音时长会导致语音提前结束。** VAD 将要求的静音采样数除以帧长后取整，实际观察的静音比设置值短也会触发。使用累计静音采样数直接比较配置换算出的最短采样数。 [`vad.py`](../../src/voxkin/stt/vad.py) · [回归第 148 行](../../tests/test_audit_speech.py#L148)

### 050　无汉字的日语、韩语和阿拉伯语识别结果被判为标点

- 识别过滤器只把基本汉字、ASCII 英文字母和数字当作实际文字。使用 Unicode 字母与数字判断文本是否包含文字，保留原有噪声规则。 [`filter.py`](../../src/voxkin/stt/filter.py) · [回归第 156 行](../../tests/test_audit_speech.py#L156)

### 051　缓存接收不兼容或损坏的语音

- **有校验值但截断的 WAV 能阻断整个缓存预载。** 缓存通过哈希比对后对 WAV 做波形解析，但忽略了读取不完整时的 EOFError 及帧长度。将 WAV 解析、长度或元数据错误归到条目损坏并继续加载其它文件。 [`cache.py`](../../src/voxkin/voice/cache.py) · [回归第 163 行](../../tests/test_audit_speech.py#L163)
- **缓存写入绕过合成引擎和参考录音校验。** 预载校验缓存来源，但 put 会直接把任何来源写入磁盘并登记为内存命中。写入和预载使用相同来源校验，在产生缓存文件前拒绝不匹配。 [`cache.py`](../../src/voxkin/voice/cache.py) · [回归第 177 行](../../tests/test_audit_speech.py#L177)

### 052　扬声器启动未确认指定设备实际可用

- **扬声器设备设置不会改变实际输出。** 扬声器只检查是否有设备名字匹配，然后调用 PortAudio 打开默认输出，且可能误匹配输入设备。选择名字匹配且可输出的设备，把对应设备索引传给输出流。 [`sinks.py`](../../src/voxkin/audio/sinks.py) · [回归第 185 行](../../tests/test_audit_speech.py#L185)
- **扬声器启动失败时调用方仍收到成功。** PortAudio 流在后台线程启动，调用方随即返回。线程启动音频设备时抛出的异常无法被调用方捕获。通过事件循环回传启动结果，启动失败时释放流和线程并传播原异常。 [`sinks.py`](../../src/voxkin/audio/sinks.py) · [回归第 204 行](../../tests/test_audit_speech.py#L204)

### 053　GPT-SoVITS 预连接失败时 HTTP 会话泄漏

- 初始化建好 HTTP 会话后，预连接异常直接离开，降级流程随后替换该适配器。初始化失败或取消时关闭自己创建的客户端会话，并报告真实就绪状态。 [`gpt_sovits.py`](../../src/voxkin/tts/gpt_sovits.py) · [回归第 221 行](../../tests/test_audit_speech.py#L221)

### 054　完整的定长 WAV 还会等待 HTTP 连接结束

- 合成适配器产出已声明的全部音频后仍继续拉取响应，中间代理或分块传输推迟 EOF 时会拖住合成锁。HTTP 未声明长度时，定长 WAV 达到 RIFF 总长度即结束。HTTP 明确给出长度或 PCM 长度未知时仍等待 EOF，以发现截断。 [`gpt_sovits.py`](../../src/voxkin/tts/gpt_sovits.py) · [回归第 242 行](../../tests/test_audit_speech.py#L242)

### 055　Minecraft 文件输出中断后仍发布等待中的旧片段

- 文件输出的节流睡眠与 flush 无关，旧片段醒来后仍将 WAV 交给目录监听器。让等待按播放代数观察 flush 通知，并串行安排同一输出的片段。 [`sinks.py`](../../src/voxkin/audio/sinks.py) · [回归第 252 行](../../tests/test_audit_speech.py#L252)

### 056　WAV 目录输出永久保留已经写盘的 PCM

- 文件输出为每次播放在字典里保存完整 NumPy 数组，但是没有任何路径读取或清理这些数组。写出文件后释放采样数组引用，保留原有文件序号。 [`sinks.py`](../../src/voxkin/audio/sinks.py) · [回归第 272 行](../../tests/test_audit_speech.py#L272)


## Studio 与桥接状态

### 057　桥接接口把尚未就绪的角色报为就绪

- 状态接口用有无位置推断就绪。角色等待执行器恢复时仍会上报位置，接口因此给出错误的 ready。用 Bridge 的 ready 状态、连接状态和角色存活状态判断，同时继续返回用于观察的位置。 [`server.py`](../../src/voxkin/server.py) · [回归第 46 行](../../tests/test_audit_studio.py#L46)

### 058　续跑参数损坏后可能启动另一项任务

- JSON 解析失败会退回默认续跑，带小数的 task_id 也会被截成另一个整数。校验续跑请求体的结构和任务 ID。保留无请求体时续跑最近任务的入口。 [`server.py`](../../src/voxkin/server.py) · [回归第 57 行](../../tests/test_audit_studio.py#L57)

### 059　无法解码的录音导致转写接口返回 500

- SoundFile 无法识别损坏的上传文件时，解码异常直接离开 HTTP 处理器。把解码失败和无样本的录音作为输入错误返回 400，并提示用户提供有效音频。 [`server.py`](../../src/voxkin/server.py) · [回归第 69 行](../../tests/test_audit_studio.py#L69)

### 060　被拒绝的新会话帧会阻断当前会话的更新

- Bridge 在校验新会话帧之前就将旧会话放进退役集合。新帧缺少有效 revision 时，旧会话后续的有效帧也被丢弃。等待调度器接受新会话状态后，再把前一会话标为退役。 [`socket.py`](../../src/voxkin/bridge/socket.py) · [回归第 79 行](../../tests/test_audit_studio.py#L79)

### 061　断线清理出错后 Bridge 无法重新连接

- Bridge 等待仲裁器取消动作后才释放发送器。取消操作抛出异常时发送器仍占用连接。将释放发送器、清空导航缓存和广播断线放进 finally，以便重新连接。 [`socket.py`](../../src/voxkin/bridge/socket.py) · [回归第 90 行](../../tests/test_audit_studio.py#L90)

### 062　不完整的 Studio 对话指令会中止 WebSocket

- Studio 的 WebSocket 直接索引 say 指令中的 text。缺字段时读取任务抛出 KeyError，事件转发随之停止。校验指令类型和非空文本，跳过不完整的指令并继续处理连接。 [`server.py`](../../src/voxkin/server.py) · [回归第 102 行](../../tests/test_audit_studio.py#L102)

### 063　聊天输入在提交前后丢失或误发

- **聊天发送被拒绝时草稿消失。** 页面在发出请求前清空输入框，且没有处理 HTTP 错误，用户无法看到失败原因或重发草稿。等待 HTTP 确认后清除原草稿，在失败时显示错误并保留输入。 [`app.js`](../../src/voxkin/studio/app.js) · [回归第 145 行](../../tests/test_audit_studio.py#L145)
- **中文输入法的确认键会提前发送聊天。** 聊天输入框将每次 Enter 都当成发送操作，包含输入法仍在组字时的候选词确认。过滤组字中的 Enter，并兼容以键码 229 表示组字的浏览器。 [`app.js`](../../src/voxkin/studio/app.js) · [回归第 155 行](../../tests/test_audit_studio.py#L155)

### 064　旧试听未及时退出和释放

- **较慢的旧试听会覆盖最新试听。** 每次试听请求都可以更新播放器。先发起的请求最后完成时，会用上一段录音覆盖当前选择。请求新试听时取消上一请求，并在播放前检查该请求是否已被替代。 [`app.js`](../../src/voxkin/studio/app.js) · [回归第 205 行](../../tests/test_audit_studio.py#L205)
- **反复试听会累积旧录音的 Blob URL。** 播放器替换 src 时遗留上一段录音的对象 URL，浏览器会继续保留它所引用的 Blob。跟踪正在使用的对象 URL，切换成功后释放上一段录音的 URL。 [`app.js`](../../src/voxkin/studio/app.js) · [回归第 216 行](../../tests/test_audit_studio.py#L216)

### 065　面板把缺失的实时状态当作有效值

- **桥接离线后面板仍显示上一条实时回执。** 面板清空世界状态时漏掉 Bridge 的实时动作回执，离线画面延续旧连接的结果。清空当前世界视图时清理实时回执，由任务账本提供已有的持久化结果。 [`dashboard.js`](../../src/voxkin/studio/dashboard.js) · [回归第 235 行](../../tests/test_audit_studio.py#L235)
- **背包字段缺失时面板误报物品丢失。** 增减计算把缺失的背包字段替换成空对象，从而把先前所有物品计算为扣减。仅在两帧都提供背包时计算增减，缺测时清理差值并显示等待观察。 [`dashboard.js`](../../src/voxkin/studio/dashboard.js) · [回归第 249 行](../../tests/test_audit_studio.py#L249)

### 066　寻路图刷新后悬停坐标停在上一帧

- 地图重新投影时更新了采样点，悬停提示却只响应指针移动，导致提示与当前画面不一致。记录指针位置，随着地图重新投影立即重新查找该位置附近的采样点。 [`route.js`](../../src/voxkin/studio/route.js) · [回归第 258 行](../../tests/test_audit_studio.py#L258)


## 服务和测试运行器

### 067　引擎进程所有权和运行状态失真

- **并发启用同一个引擎会启动两个子进程。** 两个启动请求都能在首次进程创建返回前通过运行状态检查，后返回的进程覆盖前一个进程的引用。为每个服务加生命周期锁，用同一把锁串行启动、停止和重启。 [`services.py`](../../src/voxkin/services.py) · [回归第 26 行](../../tests/test_audit_ops.py#L26)
- **引擎自行退出时服务状态漏报退出码。** 服务只在显式停止成功后记下退出码，进程崩溃后状态仍显示空值或上一次退出码。读取服务状态和启动替代进程前，从已退出的子进程同步实际退出码。 [`services.py`](../../src/voxkin/services.py) · [回归第 49 行](../../tests/test_audit_ops.py#L49)

### 068　一个引擎停止失败会跳过其余引擎的清理

- 关闭循环在任何一个服务抛错时立即结束，后续服务仍可能继续运行。尝试停止所有在运行的服务，最后抛出最早的清理错误。 [`services.py`](../../src/voxkin/services.py) · [回归第 57 行](../../tests/test_audit_ops.py#L57)

### 069　引擎可执行文件缺失时 Studio 的启动接口返回未处理错误

- 启动子进程抛出原始系统异常，Studio 服务动作入口只捕获 ServiceError。将打开日志和创建进程的系统异常包装成包含服务名与原因的 ServiceError。 [`services.py`](../../src/voxkin/services.py) · [回归第 74 行](../../tests/test_audit_ops.py#L74)

### 070　Studio 端口绑定失败后跳过运行时和 HTTP 清理

- 保护清理的 try 块在监听成功之后才开始，启动失败跳过 runtime.close 和 runner.cleanup。从 Runtime 启动前开始管理其生命周期，并让 runner 清理在 Runtime 关闭失败时仍能运行。 [`__main__.py`](../../src/voxkin/__main__.py) · [回归第 85 行](../../tests/test_audit_ops.py#L85)

### 071　命令行语音任务异常结束时资源未释放

- **命令行合成结束时没有关闭 TTS 适配器。** tts 子命令只初始化和遍历音频流，在完成或出错后都没有调用适配器的 close。使用 finally 关闭适配器，先保留生成 WAV 所需的采样率。 [`__main__.py`](../../src/voxkin/__main__.py) · [回归第 129 行](../../tests/test_audit_ops.py#L129)
- **限时麦克风任务故障时延迟暴露并遗漏运行时关闭。** 计时模式只睡固定时长，清理时再次等待已失败的麦克风任务会跳过 Runtime 关闭。等待任务完成或到达时限，及时传播麦克风故障，并在外层 finally 关闭 Runtime。 [`__main__.py`](../../src/voxkin/__main__.py) · [回归第 150 行](../../tests/test_audit_ops.py#L150)

### 072　doctor 把自定义配置报告成默认文件

- 命令行已按 --config 加载配置，但 doctor 始终输出固定默认路径。将入口选定的配置路径传给诊断报告。 [`__main__.py`](../../src/voxkin/__main__.py) · [回归第 188 行](../../tests/test_audit_ops.py#L188)

### 073　评测请求重试没有区分读写

- **阶段轮询遭遇暂时的 Studio 故障会中断整轮评测。** 单次读取状态的重试耗尽后，异常直接退出阶段等待，即使运行器墙钟预算尚有余量。阶段轮询、重试和断线恢复共用剩余时间，停止请求有独立时限。 [`run_stage.py`](../../scripts/run_stage.py) · [回归第 201 行](../../tests/test_audit_ops.py#L201)
- **Studio 回执丢失时会重放阶段启动等写请求。** HTTP 帮助函数对 GET 和 POST 使用同一套重试，服务端已接受的动作在响应丢失后会被再次请求。只重试读取请求，写请求的失败直接交给调用方处理。 [`run_stage.py`](../../scripts/run_stage.py) · [回归第 246 行](../../tests/test_audit_ops.py#L246)

### 074　未核实服务端退出就认定关服成功

- **隔离评测在 Paper 完成保存前就把关服视为结束。** 停止函数只等游戏端口关闭，仍在保存三界的 Paper 进程存活时就交回控制权。确认游戏端口释放后，在关服预算内等待本轮拥有的 Paper 进程退出。 [`run_stage.py`](../../scripts/run_stage.py) · [回归第 218 行](../../tests/test_audit_ops.py#L218)
- **报告将 Paper 非正常退出计为干净关服。** 阶段汇总只根据清理错误数组判定关服状态，并把已保存的 Paper 退出码丢弃。把实际退出码带入报告，并将非零退出或明确未完成存档标记为关服不完整。 [`report_runtime_trials.py`](../../scripts/report_runtime_trials.py) · [回归第 310 行](../../tests/test_audit_ops.py#L310)

### 075　偶数轮成功评测的 P50 被报高

- 选取排序后的靠后中间值，遗漏偶数样本中位数需要对两个中间值取均值。用标准库 median 计算成功轮时长的 P50。 [`run_stage.py`](../../scripts/run_stage.py) · [回归第 232 行](../../tests/test_audit_ops.py#L232)

### 076　RCON TCP 响应头分片时丢失服务器回执

- 单次 recv 被当成完整四字节头，收到正常的短 TCP 片段时把回执解析为空。按所需字节数循环读取包头和正文，连接提前断开时报告读取失败。 [`run_stage.py`](../../scripts/run_stage.py) · [回归第 260 行](../../tests/test_audit_ops.py#L260)

### 077　旧实机汇总把阶段结束后的账本动作算入本轮

- 旧事件日志读取 SQLite 时只应用起点，后续恢复对同一任务的写入会混进此前阶段。根据启动绝对时间与阶段结果的相对时间设定读取上限，同时排除结果之后的导航样本。 [`report_runtime_trials.py`](../../scripts/report_runtime_trials.py) · [回归第 292 行](../../tests/test_audit_ops.py#L292)


## 记忆、配置、文本与模型流

### 078　另一会话的对话被标记为已总结

- 旧更新只按自增 ID 匹配。限定当前 session_id。 [`memory.py`](../../src/voxkin/memory.py) · [回归第 38 行](../../tests/test_audit_core.py#L38)

### 079　长对话末尾的玩家指令从摘要中消失

- 只发送前 4000 字却标记整批已处理。按轮次和说话人分段，收到全部摘要后才提交。 [`memory.py`](../../src/voxkin/memory.py) · [回归第 46 行](../../tests/test_audit_core.py#L46)

### 080　摘要提交缺少原子性和并发保护

- **摘要写入一半失败留下孤立记忆。** 摘要插入和对话标记分两次提交。把两项写入放进同一事务。 [`memory.py`](../../src/voxkin/memory.py) · [回归第 57 行](../../tests/test_audit_core.py#L57)
- **并发整理同一对话产生重复摘要。** 两个生成者都在模型返回前读取了同一批行。写锁内重验全批仍未处理，已消费的批次直接丢弃。 [`memory.py`](../../src/voxkin/memory.py) · [回归第 68 行](../../tests/test_audit_core.py#L68)

### 081　历史截断破坏上下文预算或问答关系

- **召回长记忆挤爆上下文。** 预算仅约束近期对话，长期记忆未扣除。按汉字个数估算预算。先为最近一组完整问答留出空间，再从余量召回旧记忆。 [`memory.py`](../../src/voxkin/memory.py) · [回归第 76 行](../../tests/test_audit_core.py#L76)
- **截断历史后只剩孤立的助手回答。** 按行倒取可能截掉最早问题。从首个保留下来的用户发言开始提供历史。 [`memory.py`](../../src/voxkin/memory.py) · [回归第 86 行](../../tests/test_audit_core.py#L86)

### 082　错误的 YAML 段落被当成默认配置

- 列表能通过字段成员检查而忽略预期选项。校验主文件、本地覆盖和子段的映射类型。 [`config.py`](../../src/voxkin/config.py) · [回归第 94 行](../../tests/test_audit_core.py#L94)

### 083　开关填字符串 false 仍会启动外部进程

- 带引号的非空字符串在条件里为真。按配置声明严格检查全部布尔字段。 [`config.py`](../../src/voxkin/config.py) · [回归第 101 行](../../tests/test_audit_core.py#L101)

### 084　启动命令被拆成单个字符

- 传入字符串时服务构造把它转换为字符列表。接受参数列表，托管时校验可执行文件项。 [`config.py`](../../src/voxkin/config.py) · [回归第 110 行](../../tests/test_audit_core.py#L110)

### 085　采样率为零也能保存到配置

- 错误推迟到音频设备初始化或分帧计算时暴露。加载和更新时校验采样率为正整数。 [`config.py`](../../src/voxkin/config.py) · [回归第 117 行](../../tests/test_audit_core.py#L117)

### 086　负的记忆条数导致读取整段历史

- SQLite 的负 LIMIT 不限行数。在配置入口检查记忆条数与摘要边界。 [`config.py`](../../src/voxkin/config.py) · [回归第 124 行](../../tests/test_audit_core.py#L124)

### 087　非数值置信度绕过动作阈值校验

- NaN 和零的大小比较为假。只接受 (0,1] 范围内的数值。 [`config.py`](../../src/voxkin/config.py) · [回归第 131 行](../../tests/test_audit_core.py#L131)

### 088　整段模型回答超过 TTS 单次长度限制

- 非自适应模式先按标点截取，跳过更早的长度边界。在标点和长度之间选择有效分段。 [`text.py`](../../src/voxkin/text.py) · [回归第 138 行](../../tests/test_audit_core.py#L138)

### 089　英文句尾的数字使下一句话粘连

- 数字后的句点一律按小数处理。结合下一字符识别分句并等待跨帧小数。 [`text.py`](../../src/voxkin/text.py) · [回归第 146 行](../../tests/test_audit_core.py#L146)

### 090　硬切分后的最后一个汉字没有读出

- 最短长度把剩余单字当作独立噪声。分段时记录是否为上一句的延续。 [`text.py`](../../src/voxkin/text.py) · [回归第 152 行](../../tests/test_audit_core.py#L152)

### 091　历史指标会被后续改写

- 记录保留嵌套元数据的可变引用。入库和对外读取时复制快照。 [`events.py`](../../src/voxkin/events.py) · [回归第 158 行](../../tests/test_audit_core.py#L158)

### 092　请求零条近期指标返回整份历史

- 负零切片等价于从首项读取。非正上限直接返回空列表。 [`events.py`](../../src/voxkin/events.py) · [回归第 167 行](../../tests/test_audit_core.py#L167)

### 093　队列溢出后等待清空一直不结束

- 丢弃队首事件时未释放队列的未完成计数。淘汰事件时将它标记完成。 [`events.py`](../../src/voxkin/events.py) · [回归第 173 行](../../tests/test_audit_core.py#L173)

### 094　模型流异常结束仍可放行工具调用

- **模型流中途报告错误仍被当成完成。** 错误事件缺少 choices，原实现直接跳过。统一识别错误信封并报告 LLMError。 [`openai_compat.py`](../../src/voxkin/llm/openai_compat.py) · [回归第 202 行](../../tests/test_audit_core.py#L202)
- **未完成的模型流能触发游戏动作。** 连接提前结束时也会放行当前可解析的工具参数。只有收到结束标记或合法终止原因才放行工具。 [`openai_compat.py`](../../src/voxkin/llm/openai_compat.py) · [回归第 208 行](../../tests/test_audit_core.py#L208)

### 095　一批工具参数损坏时前面的动作已发出

- 解码一条即交付一条。先校验整个批次，再交给动作层。 [`openai_compat.py`](../../src/voxkin/llm/openai_compat.py) · [回归第 216 行](../../tests/test_audit_core.py#L216)

### 096　同一流式序号可把已有参数换给另一工具

- 分片直接覆盖函数名，未核对调用标识。拒绝同一序号的冲突名称和调用 ID。 [`openai_compat.py`](../../src/voxkin/llm/openai_compat.py) · [回归第 224 行](../../tests/test_audit_core.py#L224)

### 097　多行 SSE 消息解析中断

- 把每个 data 字段当作独立 JSON。按事件边界拼接数据字段。 [`openai_compat.py`](../../src/voxkin/llm/openai_compat.py) · [回归第 231 行](../../tests/test_audit_core.py#L231)

### 098　工具参数中溢出的坐标可进入动作层

- JSON 解析大指数后得到无穷大。递归检查嵌套参数值的有限性。 [`openai_compat.py`](../../src/voxkin/llm/openai_compat.py) · [回归第 236 行](../../tests/test_audit_core.py#L236)

### 099　上游回显的凭据进入错误日志

- 请求失败时直接拼接响应正文。保留 HTTP 状态，去除未经处理的上游错误正文。 [`openai_compat.py`](../../src/voxkin/llm/openai_compat.py) · [回归第 242 行](../../tests/test_audit_core.py#L242)

### 100　任务管理器关闭失败后语音资源未释放

- 串行退出被第一个异常打断。通过异步退出栈逐个释放所有者并传递异常。 [`runtime.py`](../../src/voxkin/runtime.py) · [回归第 260 行](../../tests/test_audit_core.py#L260)
