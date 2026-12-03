# Studio 自主运行看板

运行常规 Voxkin Core 后打开 Studio 首页。运行总览在上方，对话、试听与诊断在同一页。连续生存、运行单阶段、续跑与暂停沿用原有 Core 入口。暂停回执来自 Core，旧任务仍可以核对检查点后续跑。如果玩家接管后 Bridge 拒绝前往玩家的动作，页面分别显示自主任务的暂停状态和动作回执。

## 数据与组件

| 区域 | 数据 |
| --- | --- |
| 连接、位置、生命、饥饿、装备 | Bridge 世界帧。打开页面或重新连接时读取 `/api/bridge/state`。有持续的新世界观察时使用既有 `/ws` 更新。新鲜世界帧中的 `ready=false` 表示暂不能派发新动作，位置、生命与安全恢复状态仍可显示。未上报世界名、指标或阶段证据时显示缺测。 |
| 阶段和验收 | `/api/run/status?view=dashboard` 从任务 SQLite 读取同账本各阶段最近的任务。活动任务优先。验收条件直接用 `GOALS`，完成证据用已保存的验收观察与事件。切换阶段不会派发动作。 |
| 实时行为与资源 | Core 在途任务、Bridge 执行器、已收到的动作进度与回执。背包数来自世界帧，变化来自连续观察差值。表格只比较当前验收明确要求的物品数量，清理、制作和熔炼记录来自回执。 |
| 寻路与视角 | Bridge 可在正常世界帧中携带 `navigation`，也可使用同一 Bridge WebSocket 的导航帧。计划节点、实走采样、目标和视角以 X/Z 坐标绘制。重复标记表示样本重新进入同一坐标格，重访计数等指标用 Bridge 实报。画布坐标网格用于读图。 |
| 认知 | 监控器状态、未调用原因、策略选择、恢复回执和 `cognitive_calls` 台账。HTTP 状态、实际模型、首字及请求耗时在台账提供时显示。旧账本缺失字段仍可读取。模型建议与 Runtime 决定分别显示，按请求编号查证模型建议的作废记录。 |
| 时间线 | 当前任务最近 48 条账本事件、模型尝试与连接期间收到的世界、导航、Bridge 和玩家事件。最多保存 140 条，支持类型筛选、搜索及 JSON 展开。 |

`app.js` 保留原有语音、配置与运行入口。`dashboard.js` 处理上方看板和事件列表，`route.js` 绘制地图坐标系上的轨迹。`studio_dashboard.py` 做只读投影，前端显示 Runtime 的判断。

单独的高频寻路帧匹配当前 Bridge 会话和维度后才转发。`/ws` 上使用 `bridge_navigation`，`/api/bridge/state` 仅叠加新鲜样本。高频帧不修改调度器用于动作准入的世界观察或 revision。

视线箭头遵循 Mineflayer 的 X/Z 方向计算，角度为 Mineflayer yaw 转成度数。实走采样和可选移动方向由 Bridge 数据决定。[Mineflayer physics.js](https://github.com/PrismarineJS/mineflayer/blob/master/lib/plugins/physics.js#L359)

## 验证

运行 API 检查：

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_studio_dashboard.py -q
```

浏览器检查使用 Playwright，Edge 已安装时可以直接指定 `msedge`：

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
$env:VOXKIN_STUDIO_BROWSER_CHANNEL = 'msedge'
.\.venv\Scripts\python.exe -m pytest tests/test_studio_dashboard.py -q
```

浏览器测试运行真实 Studio HTTP 和 WebSocket 服务，通过临时账本与测试 Bridge 发送确定性样本。覆盖阶段详情、库存变化、导航帧与世界 revision 隔离、流断线重连、轨迹跨维度重置、筛选、时间线容量、暂停反馈和 390 px 宽布局。该用例不运行 Minecraft 和外部模型。

Paper 1.21.1 基线 `agent3_20261203_baseline_03` 用只读方式预览了新页面。截图记录真实 S3 坐标及 `smelt_batch`，并展开真实 S2 完成证据。截图对应 Bridge 世界观察 #291 与 S2 验收观察 #200，存于 Agent 2 工作区的 `work/screenshots`。该基线 Bridge 没有新导航协议，也没有该快照的模型请求。完整集成候选需另在 Agent 3 负责的实机轮次核验。
