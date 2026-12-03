# 配置说明

[入门指南](../docs/GETTING_STARTED_CN.md) · [配置实现](../src/voxkin/config.py)

| 文件 | 用途 | Git |
| --- | --- | --- |
| `voxkin.example.yaml` | 可复制的公共示例，不含凭据或模型文件 | 提交 |
| `voxkin.yaml` | 当前主机运行配置 | 忽略 |
| `local.yaml` | 密钥、私有接口和本机覆盖 | 忽略 |
| `secrets.yaml` | 预留的私有文件名；当前加载器不会自动读取 | 忽略 |

首次配置时只在目标不存在时复制示例，避免覆盖已配置的引擎路径。

加载顺序为：配置类默认值 → 主配置 → 仓库 `config/local.yaml` 递归合并。`--config` 只替换主配置路径，**仍会读取仓库的 local.yaml**。CLI 的全局参数放在子命令前：

```powershell
.\.venv\Scripts\python.exe -m voxkin --config config\voxkin.yaml doctor
```

`llm.api_key` 非空时优先于 `llm.api_key_env` 指向的环境变量。`.env` 不会由当前加载器自动读取。配置导出会省略 `llm.api_key` 和 `llm.headers`，私有值放在 `local.yaml`。Studio 的配置表单通过 `POST /api/config` 更新启动时选定的主文件，保留原有的其他字段。重启时重新加载这些设置，再应用私有覆盖。旧主文件可以继续使用，缺少的 `interaction` 开关默认关闭。

`llm.reuse_connections` 默认关闭。设为 `true` 后，后续 LLM 请求可以复用同一服务已完整收完响应的 HTTP 连接。SSE 发出 `[DONE]` 后仍没有结束 HTTP 消息时，客户端立即交回结果并关闭这条连接。OpenCode Go 的三组短回复对照只复用了一次，首正文中位数未缩短。[连接对照](../docs/BENCHMARK_RESULTS.md#llm-连接复用)

| 配置段 | 负责内容 |
| --- | --- |
| `llm` | OpenAI 兼容地址、模型、凭据、生成与超时参数 |
| `brain` | 重大决策时使用 LLM 的开关、超时与结果有效期 |
| `tts` | `gpt_sovits` / `genie` / `silent`、模型与参考音频、服务管理 |
| `stt` | faster-whisper、模型、设备、VAD 与输入增益 |
| `audio` | `speaker` / `wav_dir` / `minecraft_file` / `websocket` 输出 |
| `server` | Studio 与 WebSocket 监听地址和端口 |
| `persona`、`memory` | 角色提示、历史和 SQLite 记忆 |
| `voice_cache`、`fast_path` | 预生成语音缓存与快速响应策略 |
| `interaction` | 流式角色表现、分段、语音预连接和普通对话模型模式 |

`interaction.studio_local_ack` 默认关闭。它与 `vkil_enabled` 一起启用时，Studio 在 Core 接纳回合后先显示「认真倾听」，随即让模型表演接手。确认只影响 Studio 表现，单独记录绘制回执。改回 `false` 并重启 Core 即可关闭。[协议与计时](../docs/VKIL.md)

从仓库根目录运行，便于解析示例中的相对模型与数据路径。模型、录音、数据库不随配置提交。配置字段的完整定义以 `src/voxkin/config.py` 为准，示例只包含常用字段。

`interaction.deepseek_non_thinking` 默认关闭。将它设为 `true` 后，兼容的 DeepSeek Flash 线路在普通对话请求中携带 `thinking.type=disabled`。支持 DeepSeek 官方 `deepseek-flash` 和 `deepseek-v4-flash`，以及已验证的 OpenCode Go `deepseek-v4.1-flash`。能由本地规则识别的游戏指令继续走原路，自主决策由 `brain` 独立配置。改回 `false` 即恢复模型默认模式。[实测记录](../docs/BENCHMARK_RESULTS.md) · [DeepSeek 说明](https://api-docs.deepseek.com/guides/thinking_mode/)

`tts.parallel_infer` 将推理模式传给 GPT-SoVITS。示例为单句使用 `false`，本机 v2pro 的四组短句对照中首个 PCM 块更早到达，每组的音频数据完全一致。已有配置省略该项或设置 `null` 时采用服务端默认值。[实测对照](../docs/BENCHMARK_RESULTS.md#gpt-sovits-单句推理模式2026-12-03)

## 自主任务

在 Studio 的“自主任务”面板选择阶段和运行方式。通过 HTTP 调用时，向 `POST /api/run/start` 发送 `{"stage":"S4","budget_mode":"adaptive"}` 即可启动相同任务。

玩家版快速启动会开启 `interaction.player_idle_enabled`。第一次安静满 600 秒后开始自主通关，每关验收后接着跑下一关。玩家讲话时，角色先说当前在做的事，并问要不要过来。当发出请求的玩家肯定答复后，角色保存阶段检查点，再尝试走到玩家身边。之后从最后一次玩家交互算起，安静满 300 秒就续做。需要立即开始时调用 `POST /api/run/survival/start`，正在运行的阶段可在 Studio 停止。

| 运行方式 | 预算 |
| --- | --- |
| 自主生存（`adaptive`，Studio 默认） | 初始窗口为 24 个动作、30 分钟。观测到新的阶段物资、探明新区域等进展后，分别从当前动作数与时间延长窗口。重复走回已探索的区域或重复获得同样数量的物资不会延长窗口。 |
| 阶段验收（`acceptance`，HTTP 省略参数时的默认值） | S2 的上限为 48 个动作、30 分钟，其他标准阶段为 120 个动作、4 小时。脚本按此模式启动新阶段。 |

两种模式下，新任务的同一策略最多允许 9 次实际执行失败。可选策略耗尽后，调度器会检查是否还有其他可行策略。

续跑和重连沿用原任务已记录的预算，旧存档沿用阶段验收。Studio 展示的“已用”是该阶段的累计动作数，当前上限会随已确认进展更新。`GET /api/run/status` 的 `action_budget` 提供 `mode`、`used`、`limit` 和 `deadline_at`。

`brain.enabled` 默认为 `true`，需要 `llm` 配置可用的 API 密钥。S2–S6 在主世界白天、有连通干地且周围安全时，会根据实际库存和路线，向模型提供扩大采木搜索、换区、出发前进食或重生后补给等可行选项。模型返回本次决策 ID 与候选 ID，Core 核对当前观察后派发已有技能。默认 `brain.timeout_s` 为 4 秒，`brain.result_ttl_s` 为 60 秒。超时或无有效选择时继续本地计划。遇险由 Bridge 直接自救，玩家可以照常打断任务。将 `brain.enabled` 设为 `false` 可完全使用本地阶段策略。
