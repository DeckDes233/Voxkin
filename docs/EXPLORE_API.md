# 定向探索

长时间探索使用和自主生存相同的任务执行器及 SQLite 检查点。HTTP、游戏聊天、Studio 和麦克风指令都可以控制同一个探索目标。新建时选定主要方向，允许绕行时会寻找安全路线。Java 版坐标的 X 正向为东，Z 正向为南，方向向量在保存前会归一化。[Minecraft 官方坐标说明](https://www.minecraft.net/en-us/article/exploring-minecraft)

## 本地 API

请求发到 Voxkin Studio 的监听地址。以下 PowerShell 示例使用默认端口。

```powershell
$base = 'http://127.0.0.1:8765'
$request = @{
    request_id = 'explore-east-001'
    mode = 'directional'
    direction = @{x = 1; z = 0}
    allow_detours = $true
    risk_policy = 'survival'
    return_anchor = 'start'
    stop_policy = 'player_cancel_or_resource_limit'
} | ConvertTo-Json -Depth 3

$goal = Invoke-RestMethod "$base/api/goals/explore" -Method Post -ContentType 'application/json' -Body $request
$url = "$base/api/goals/$($goal.goal_id)"
Invoke-RestMethod $url
Invoke-RestMethod "$url/pause" -Method Post
Invoke-RestMethod "$url/direction" -Method Post -ContentType 'application/json' -Body '{"direction":{"x":-1,"z":0}}'
Invoke-RestMethod "$url/resume" -Method Post
Invoke-RestMethod "$url/cancel" -Method Post
```

创建成功或重复提交均返回 HTTP 200。用相同的 `request_id` 和等价参数重试会返回原目标。不同参数复用同一 ID 返回 HTTP 409。方向必须包含有限数值 `x`、`z`，且至少一项非零。锚点可选 `start`、`home` 或 `none`。使用 `home` 时需要先观察到已封闭的庇护所。可选的 `target_distance_blocks` 指定有限目标，达到主方向净距离后完成。省略该字段会持续推进，直到取消或达到安全与资源预算。

成功响应始终包含当前目标状态。下面展示初始响应的一部分。

```json
{
  "goal_id": 42,
  "request_id": "explore-east-001",
  "status": "waiting",
  "direction": {"x": 1.0, "z": 0.0},
  "intent_revision": 1,
  "position": null,
  "position_is_current": false,
  "net_direction_blocks": 0.0,
  "new_regions": 0,
  "block_reason": "await_world_observation"
}
```

缺食物时，角色会先考虑附近观察到的干地猎物，步行接近，按实际入包结果决定能否进食。没有合适猎物时，会考虑 24 格以内、同一世界中已核验的补给位置或返回锚点。重复经过同一区域不会累加方向净进展。

查询会返回当前确认的位置或最近检查点中的位置，可通过 `position_is_current` 区分。净进展和新区域数来自实际位置与检查点。暂停保留目标、已使用的动作预算和暂停前的剩余时间。改向保留同一目标 ID 和已访问区域，按新方向重新计量净推进。终态取消后无法恢复。

HTTP 400 表示参数无效，404 表示探索目标不存在，409 表示当前目标状态、执行权、世界或请求 ID 有冲突，503 表示任务执行器不可用。错误响应含稳定代码 `error` 和可读说明 `detail`。

## 玩家指令

- “一直向北探索”创建目标。
- “暂停探索”暂停。“继续”恢复当前可恢复的探索。
- “改向西”更新同一目标的主方向。
- “探索进度”查询真实状态和净进展。
- “取消探索”或“停止”结束探索。“停止播报”只中断当前语音。

自主生存期间，玩家明确要求开始探索时，运行器先暂停生存目标并保存检查点，等原动作交还执行权后再开始探索。独立 HTTP 创建请求遇到已有目标占用执行权时返回 409。

模型也可以使用 `control_exploration` 调用相同的生命周期接口。短路段技能 `explore_segment` 由运行器使用。
