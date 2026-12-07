# 目标执行、回执与兼容迁移

玩家委托与自主通关共用一个动作执行器。玩家可以改向或结束探索。自主通关仍由 `goals.py` 中的世界事实和阶段条件验收。

| 生产入口 | Core 和 Bridge 的接线 | 接管、恢复与验收 |
| --- | --- | --- |
| 连续生存、标准 S0–S6 | RunManager → GoalRuntime → StageGoalPolicy → Arbiter / Dispatcher → ExecutionController | GoalRuntime 保存唯一检查点。ProgressTracker 记录实际效果和累计预算。旧 GoalSupervisor 导入沿用同一实现。 |
| 玩家口令、模型工具、探索 HTTP | GameInteraction 或 Explore HTTP 路由 → RunManager → GoalRuntime / ExplorePolicy → explore_segment | 重复请求复用同一目标。路段从真实脚位出发，支持绕行，有限距离目标按主方向净位移验收。[请求、响应与错误](EXPLORE_API.md) |
| goto、safe_travel、跟随、矿区转移与撤退 | movement / exploration / survival → NavigationSession → Mineflayer pathfinder 或干地微控 | 按维度、目标几何和新鲜脚位判定到达。路况变化会记录重规划原因。转头使用同一视角所有者，起跳前复核方向与落点。 |
| 采矿、采木与拾取 | mine_collect（含 collect_blocks 别名）、strip_mine、深采与 pickup_items → HarvestTask | 保存起始库存、需求、处理过的方块、失败边与掉落观察。默认 count 指最终库存，additional 指相对起始库存的增量。库存到账、附近新掉落和采前旧掉落分别记录。 |
| 存取箱子、搜刮、制作、熔炼 | storage / scavenge / craft / furnace → WindowTransaction、协议 767 window_sync | 同时检查原窗口、来源、目的地和光标。已发点击但确认丢失时保留 unknown 与对账信息。目标库存已满足时直接返回。 |
| 普通攻击与特殊战斗 | attack_target / attack_nearest → CombatSession，Blaze、Enderman、Golem 和 Dragon 复用攻击与观测原语 | 每次攻击关联具体实体及会话，按实际装备属性计算冷却。死亡事件、目标消失、受伤和掉落到账各自记录。 |
| 语音与音频 | ConversationPipeline → AudioSink → WebSocket → Fabric AudioRuntime / PcmStream | 回执按连接、代次和序号核对。客户端收齐、声音引擎开始消费各有时间点。设备实际发声时间需另行测量。 |

## 回执

`action_id` 关联一次派发，`goal_id` 与 `intent_id` 关联上层目标。`session_id` 与 `state_revision` 标记发起动作时使用的观察。回执里的 `data.observation` 带自己的新修订。读取世界和动作账本可以在长动作执行期间返回。

| 字段 | 读法 |
| --- | --- |
| status、ok | 明确的 status 优先。succeeded 表示该动作完成。partial 保留已验证效果和遗留需求，兼容旧端的两种 ok。未知显式状态按 unknown 处理。旧端只发 ok 时沿用原有映射。 |
| started、reason | started 区分排队即取消与实际启动。reason 是机器可用的原因，如 stale_observation、arrival_unverified、pickup_not_confirmed。旧端缺失 started 时保持未知。 |
| observed、effects | observed 保存实际看到的情况，effects 保存能归因的效果。库存数量以观察到的净变化为准。目标阶段仍由 Core 独立核验。 |
| continuation | 有界的后续线索，例如位置、失败边或待核对的库存变化。恢复时重新检查世界、脚位与相关能力。 |

ExecutionController 按动作串行授权，pathfinder 的物理回调、手部操作和容器写入均受原所有者约束。取消使旧业务写失效。已经发出的包仍可能在服务器生效。短时清理只对该动作持有的窗口或手部资源有效，后续由 OutcomeReconciler 对账。

## 恢复已有任务

采矿中断时，运行器分别核对角色实际站位、巷道净推进和库存变化。遇水可能已经挖到材料，同时前进了零格。相同世界中的危险方向保留在任务里。井底的恢复还会对照实走记录和当前方块，保护返程台阶，选择仍可通行的路线。保存已受阻且有动作待对账的任务时，停机时间继续计入原硬截止。

TaskStore 在原 SQLite 数据库内升级旧检查点，沿用原任务 ID、暂停原因、原截止时间、预算、已确认阶段事实和待确认动作。任务状态与检查点在同一事务记录。已处理的 action ID 支持重复或乱序投递。投眼、制作、搬运等动作结果未知时先查原账本及世界证据。

独立 Paper 测试通过主世界的 `uid.dat` 识别同一份存档。手动连接时可将 `VOXKIN_WORLD_ID` 设为该存档的稳定标识。缺少可信的跨连接标识时只使用当前会话，本次会话结束后重新验证位置。存档 UID、维度和现场观测共同约束坐标的复用。

旧线性演练继续使用 TaskRunner。普通聊天、仅停止播报、暂停游戏和终止探索各有独立入口。交互默认仍为首次空闲 600 秒、普通接手后 300 秒，显式停止清除自动恢复请求。
