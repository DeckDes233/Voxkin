# 独立诊断工具

从仓库根目录运行，使用 `.venv` 中的 Python。

| 工具 | 用途 |
| --- | --- |
| `dev_llm_server.py` | 不访问外网的本地测试 LLM，用于可重复的流式链路测试；不能代表真实模型的理解能力和网络延迟 |
| `verify_voice.py` | 语音链路验证辅助，参数和所需引擎见脚本 |
| `bench_interaction.py` | 通过真实推理服务、TTS、声卡和无头浏览器，比较短行为头、一次工具调用、完整工具循环与原文本回复。[配置与实测](../docs/BENCHMARK_RESULTS.md#角色交互的四种输出方式2026-12-03) |
| `bench_voice.py` | `voice` 把 WAV 按实时速度送入识别、模型、TTS 和声卡，`disconnect` 在第一次声卡写入后切断真实 TTS 音频，核对下一回合的音频内容。[复跑参数与实测](../docs/BENCHMARK_RESULTS.md#普通对话的-deepseek-非思考开关) |
| `bench_studio_local_ack.py` | 用本机 Edge 测量文字发送到角色确认表情的绘制回执，使用固定模型回复和静音 TTS。[测量口径](../docs/BENCHMARK_RESULTS.md#studio-本地确认表情文字提交) |
| `bench_cognitive_fork.py` | 用关服账本中的真实 S5 观察比较模型选择，不连接游戏。需要显式提供模型配置。[对照实测](../docs/BENCHMARK_RESULTS.md#s5-两种恢复策略的真实模型对照2026-12-03) |

启动本地测试 LLM：

```powershell
.\.venv\Scripts\python.exe tools\dev_llm_server.py --port 8799
```

使用它时需显式把测试配置指向该服务，报告中注明“本地测试 LLM”。真实延迟结论统一记录到 [BENCHMARK_RESULTS](../docs/BENCHMARK_RESULTS.md)。运行与评测脚本见 [scripts](../scripts/README.md)。
