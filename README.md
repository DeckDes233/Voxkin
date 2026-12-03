# 沃心 Voxkin

Voxkin 是 Minecraft Java 1.21.1 的实时语音伙伴和自主行动原型。Python Core 处理对话、语音和任务，Mineflayer 桥接执行游戏动作，可选的 Fabric Mod 在客户端播放语音。

[English](README.en.md) · [文档导航](docs/README.md) · [当前状态](docs/STATUS.md)

## 启动 Studio

Core 使用 Python 3.10，Minecraft 桥接使用 Node.js 22 或更新版本。运行 Minecraft 服务端或构建客户端 Mod 需要 Java 21。从仓库根目录运行以下 PowerShell 命令。

```powershell
py -3.10 -m venv .venv
$env:NO_PROXY = "*"
.\.venv\Scripts\python.exe -m pip install -e ".[dev,audio]"
if (!(Test-Path config\voxkin.yaml)) {
    Copy-Item config\voxkin.example.yaml config\voxkin.yaml
}
$env:DEEPSEEK_API_KEY = "<你的 API 密钥>"
```

示例使用 DeepSeek 和 GPT-SoVITS。按入门指南启动 TTS，或使用静音配置先体验文字对话。密钥和私有覆盖可放在 Git 忽略的 `config/local.yaml`。麦克风另需 `.[stt,audio]` 和 Whisper 模型。 [入门指南](docs/GETTING_STARTED_CN.md) · [配置说明](config/README.md)

```powershell
.\.venv\Scripts\python.exe -m voxkin doctor
.\.venv\Scripts\python.exe -m voxkin serve
```

打开 [Voxkin Studio](http://127.0.0.1:8765)。

## 连接 Minecraft

保持 Core 运行，按接入指南准备测试服务器并在另一个终端启动 Bridge。玩家互动使用 `VOXKIN_INDEPENDENT=0`，自主通关使用 `1`。离线模式服务器和无认证的 Studio 仅用于本机或可信隔离局域网。 [Minecraft 接入](docs/ENTER_MINECRAFT_CN.md) · [运行与续跑脚本](scripts/README.md) · [可选客户端音频 Mod](mod/README.md)

玩家版首次空闲 600 秒开始自主通关，每关验收后立即继续。角色收到接手请求时会先确认，得到玩家同意后才暂停。之后空闲 300 秒从检查点续跑。 [玩家版设置](config/README.md)

## 实测状态

- **G1 自主通关**。Paper 1.21.1 已从空背包连续通过 S0–S4。S5 实测已进入下界并到达要塞，烈焰棒、末影珍珠与返程仍待验收。独立 S6 从末地战斗存档击败末影龙并返回主世界。从空背包连续通过 S0–S6 仍待验证。 [逐阶段实测](docs/evidence/COGNITIVE_RUNTIME_TESTS.md) · [独立 S6 回执](docs/evidence/NATURAL_S0_S6_20261202.md#独立-s6-验收通过)
- **G2 玩家互动**。已实测在采矿和下界侦察途中查询背包，游戏动作继续执行。修改、打断和取消玩家目标属于独立验收线。 [G1 与 G2 验收条件](docs/MILESTONE.md) · [实测基准](docs/BENCHMARK_RESULTS.md)

[架构](docs/ARCHITECTURE.md) · [技能总表](docs/SKILLS.md) · [开发和测试](CONTRIBUTING.md) · [许可证](LICENSE)
