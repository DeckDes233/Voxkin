# VKIL v1 · 角色怎么边说边做表情

模型可以输出 `[B03]没关系，我们慢慢来。`。Core 收齐第一个右方括号时就能发出安慰表情，随后把“没关系，我们慢慢来。”交给语音管线。一个回复里可以多次换表情。移动、挖矿和吃东西继续走原有的 Minecraft 技能、仲裁和动作回执。这里的“动作”指界面角色的点头、歪头等表现。[实现](../src/voxkin/behavior.py) · [Minecraft 技能表](SKILLS.md)

在主配置 `interaction` 段设 `vkil_enabled: true` 并重启 Core，即可启用解析、模型字典和 Studio 表演。默认值为 `false`，关闭时恢复原有文本回复入口。首段分句和 TTS 预连接可以分别配置。[示例](../config/voxkin.example.yaml)

同时启用 `studio_local_ack: true` 时，Studio 收到 Core 接纳回合的 `turn_started` 后从注册表绘制 B01「认真倾听」。模型的首条可绘制表演直接接手，取消或失败会清除确认。浏览器按内部 `turn_id` 隔离回合，即使客户端复用 `request_id`。这条确认使用保留序号 0，双帧回执独立标记为 `studio_local_ack_ms`。模型帧仍从序号 1 起独立统计 TTFI 和 `ttfm_ack_ms`。语音回合在识别完成后才能接纳，计时仍从估算的最后有声帧起算。[实测](BENCHMARK_RESULTS.md#studio-本地确认表情文字提交)

## 模型输出（L2）

| 写法 | 作用 |
| --- | --- |
| 普通文本 | 即刻放行，由当前音色和分句器朗读 |
| `[B03]` | 选择注册表中的一个复合行为 |
| `[B03:7]` | 韵律强度为 7，合法值为 0 至 9 的一位 ASCII 数字，默认 5 |
| `[H8,N]` | 已注册的“开心、强度 8、点头”简写 |
| `[B03@1]`、`[B04:6@2]` | 可选的输入序号，供带序号的生产者使用。日常模型直接给行为 ID 即可 |
| `[B03]慢慢来。[B05]做到了！` | 第二个头开始时提交第一段剩余文本，后续语音使用新行为 |

文本解析以 Unicode 字符为单位。协议头只用 ASCII，区分大小写。保留的头以 `[B` 或已注册简写的前缀开始，后接数字或参数标点。一般括号文字、`[S3]`、`[地图](url)` 均保留。Markdown 链接目的地、行内代码、代码围栏和旧 `<action>…</action>` 内容按字面处理。若链接标题恰好是保留的控制头，请转义左方括号。为了让右方括号一到就能发布表情，解析器不会等下个字符判断它是不是链接。代码和旧动作标签由已有的语音过滤器跳过。

## 内部帧（L1）

每个语音回合独占一个 `BehaviorParser(turn_id)`。`feed(text)` 依序返回普通字符串或不可变的 `BehaviorFrame`。`finish()` 处理尾部半包并关闭。`cancel()` 丢弃未完成的头，关闭后再来的数据没有输出。普通文字可以跨任意 chunk 分句。头与头、头与文本也可以出现在同一个 chunk。

帧的 `to_dict()` 包含协议版本、Core 生成的回合 ID 和帧序号、行为 ID、强度、有效标记与原因，以及查表解析好的情绪、表情、姿态、韵律、优先级、打断标志和过渡时间。发布时管线附上 `request_id`、`turn_id`、`seq` 和相对回合开始的 `elapsed_ms`。语音段保留所属行为，后面换了语气，已入队的文字仍按原参数读。[对话管线](../src/voxkin/pipeline.py)

| 检查 | 处理方式 |
| --- | --- |
| 语法、ID、参数 | 仅接受已注册 ID 和上述形状。越界、多参数、无效简写、尝试指定游戏技能都产生无效的中性 B00 帧，保留后续正文 |
| 冲突 | 一个头只选择一个完整行为，或一个已注册的情绪和手势组合。Studio 依据优先级、可打断性和当前回合决定是否切换姿态 |
| 序号 | 输出帧按回合从 1 递增，包含用于降级的帧。若提供输入序号，须与下一个合法头序号相同。重复、倒序或跳号时回落中性，期望的输入序号保持原值 |
| 状态 | 管线在发布和排队前核对当前活动回合。取消后清理该回合，Studio 按回合和帧序号处理显示及渲染回执 |
| 截断与限额 | 头内容默认最多 32 个字符。流结束、新头开始或中文正文抵达可结束半包。头超长时立即给一个中性帧，丢弃剩余 ASCII 头部，直到遇到右括号、换行、中文等非 ASCII 字符或新的头。每回合默认最多 32 个控制帧，超限只额外报告一次中性降级，正文继续流出 |

`reason` 用于区分 `unknown_opcode`、`invalid_parameter`、`invalid_syntax`、`conflict`、`old_sequence`、`sequence_gap`、`header_too_long`、`truncated` 与 `frame_limit`。有效帧的 `reason` 为空字符串。无效帧不会进入游戏动作派发器。

## 注册表与扩展

`GET /api/persona/registry` 返回 `enabled`、`capabilities` 和 `registry`。其中 `registry.version` 为 1。五张表均按 ID 索引。可以直接向运行中的 Core 查询当前构建的完整列表。

| 表 | 主要字段 | 使用方 |
| --- | --- | --- |
| `emotions` | `id, label, color` | Studio 的情绪标记 |
| `expressions` | `id, label, face` | Studio 的角色面部 |
| `motions` | `id, label, animation, duration_ms` | Studio 的姿态和持续时间 |
| `prosodies` | `id, speed, pitch, volume, pause_ms, style` | 语音段的目标参数。比例的中性值为 1，适配器按自身能力消费。GPT-SoVITS 已接入 `speed_factor` |
| `behaviors` | `id, name, label, emotion, expression, motion, prosody, priority, interruptible, blend_ms`，可选 `alternate_motion` | 模型字典、Core 解析与调度 |

添加行为时，先在表现表中查找或添加所需情绪、表情、姿态及韵律，再注册一个未占用的 `Bnn`，填入这些 ID。需要第二种姿态时，加一个已注册的 `alternate_motion`。同一回合重复该行为会在两种姿态间轮换，重播时结果一致。强度只在本地调整已配好的韵律参数。模型词表和 Studio 的语义字典会自动更新。新动画若需要新的绘制方式，另需实现对应的 Studio renderer。Fabric 客户端目前消费 PCM 音频，Studio 的二维表情单独验收。[注册表源](../src/voxkin/behavior.py) · [Studio 渲染器](../src/voxkin/studio/persona.js)

## 线上传输（L0）与验证

Core 通过现有 WebSocket 发送表现事件和取消事件。WebSocket 在同一连接内按顺序交付消息分片，接收端通过回合、序号和有效状态识别业务层的旧帧。音频沿用自己的 PCM 头，含回合、序号、采样率和字节数。这里没有额外的离线二进制 VKIL 文件或不可靠数据报，因此不新增整段回复 CRC，不要求模型计算校验和。线上独立呈现事件可以在后续语音、回复结束前使用。[RFC 6455 §5.4](https://www.rfc-editor.org/rfc/rfc6455#section-5.4) · [音频传输](../src/voxkin/audio/websocket.py)

可用 `python -m pytest tests/test_behavior.py tests/test_text.py tests/test_interaction_pipeline.py -q` 复跑。故障用例覆盖逐字符输入、任意分片、相邻头、链接、隐藏的工具内容、截断、超长、错号、无效 ID、参数冲突、限额和取消后迟到的数据。测试使用确定性输入验证解析和派发，实际首音、首次可见动作和编码 token 数需按引擎与模型查阅实测记录。[基准记录](BENCHMARK_RESULTS.md)

## 模型没有生成可朗读回复

当模型流结束，且当前回合没有可朗读的正文、工具调用或本地动作时，Core 发送 `turn_failed`，其中 `status` 为 `no_output`。如果供应商报告全部输出 token 均用于推理，`reason` 为 `reasoning_only`。其余情况按是否收到可显示文本报告 `empty_provider_reply` 或 `no_speakable_text`。取消回合保持原有打断语义。

Core 最多尝试播一次本地提示，给语音任务 3 秒，等待用户决定是否再试。用户输入和实际模型正文仍可写入历史，本地提示只记录在回合的 `feedback_text` 中。提示的音频使用独立的 `t5_feedback_audio` 和 `t6_feedback_playback_start` 时标，模型首音在此类回合仍为空。供给模型、语音引擎与故障注入的运行结果分别见基准记录和管线测试。[基准记录](BENCHMARK_RESULTS.md) · [管线测试](../tests/test_interaction_pipeline.py)
