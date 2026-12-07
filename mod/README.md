# Voxkin Audio（Fabric 客户端 Mod）

接收 Voxkin Core 通过 WebSocket 推送的 PCM 分块，交给 Minecraft 的音频引擎播放：使用 `SoundEngine` 的流式 `Source`，绑定机器人实体的位置，因此声音会随距离衰减，并跟随游戏内语音音量。

## 构建

需要 JDK 21，Gradle 8.12.1（仓库自带 wrapper）。

```powershell
cd mod
$env:JAVA_HOME="<JDK 21 路径>"
.\gradlew.bat build
```

产物在 `build/libs/voxkin-audio-0.1.0.jar`，放入 `mods/` 目录（需要 Fabric Loader 与 Fabric API 0.107.0+1.21.1）。

`build` 会运行 `pcmRegression`，验证缓冲上限、读入回执及读入与 flush 竞争。

## 运行

1. 启动 Voxkin Core，并把 `audio.output` 设为 `websocket`。
2. 启动 Minecraft 1.21.1（Fabric）。
3. Mod 默认连接 `ws://127.0.0.1:8765/ws/audio`，可用 JVM 参数覆盖：

```
-Dvoxkin.audio.url=ws://127.0.0.1:8765/ws/audio
-Dvoxkin.audio.bot=Voxkin
```

`voxkin.audio.bot` 是桥接机器人的游戏名，用于定位声源。

## 实现要点

- 客户端 tick 读取机器人位置与语音音量。Minecraft 的 `Channel` 将创建、更新和停止声源排到声音线程，并补充 OpenAL 缓冲区。
- `PcmStream` 对 PCM 分块数和未读字节数设上限。声音线程每次读最多 100 ms 的 PCM，暂时没有数据时填入短静音。
- 收到 `flush` 即替换 PCM 流并丢弃旧队列，客户端 tick 请求停止旧声源。声音设备重载、换世界和连接断开也会丢弃旧队列。
- 断线后每 3 秒重连一次。

## 协议

- Core 先发 `welcome`。每个 `pcm` 文本帧带 `turn_id`、`seq`、`generation`、音频格式和字节数。紧跟的二进制帧是 little-endian 有符号 16 位单声道 PCM。
- 客户端收齐并校验帧长度后发 `pcm_received`，声音引擎读入该帧的第一个采样后发 `pcm_consumed`。两个回执都带原帧的 `turn_id`、`seq` 和 `generation`。
- Core 送出一次后记录发送时刻。远端收齐和声音引擎读入的时刻以各自回执为准。扬声器的物理输出没有测量。
- `flush` 切换 `generation`，服务端丢弃旧代回执。客户端满缓冲时可以报告收齐，消费回执只对应实际读入的帧。

## 已知限制

- 真实 Minecraft 客户端内的播放、设备切换和空间声仍待实机验证。
- 声源位置按实体坐标每 tick 更新，没有做遮挡与低通滤波。
- 只支持 32 kHz、单声道、16 位 PCM。
