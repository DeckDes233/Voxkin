# Voxkin

Voxkin is a real-time voice companion and autonomous play prototype for Minecraft Java 1.21.1. Python Core handles conversation, speech and tasks, a Mineflayer bridge executes game actions, and an optional Fabric mod plays speech in the client.

[中文](README.md) · [Documentation](docs/README.md) · [Current status](docs/STATUS.md)

## Start Studio

Core uses Python 3.10 and the Minecraft bridge uses Node.js 22 or newer. Running a Minecraft server or building the client mod requires Java 21. Run these PowerShell commands from the repository root.

```powershell
py -3.10 -m venv .venv
$env:NO_PROXY = "*"
.\.venv\Scripts\python.exe -m pip install -e ".[dev,audio]"
if (!(Test-Path config\voxkin.yaml)) {
    Copy-Item config\voxkin.example.yaml config\voxkin.yaml
}
$env:DEEPSEEK_API_KEY = "<your API key>"
```

The example uses DeepSeek and GPT-SoVITS. Follow the setup guide to start TTS or try text chat with silent output. Store credentials and private overrides in the Git-ignored `config/local.yaml`. Microphone input also requires `.[stt,audio]` and a Whisper model. [Setup guide (Chinese)](docs/GETTING_STARTED_CN.md) · [Configuration](config/README.md)

```powershell
.\.venv\Scripts\python.exe -m voxkin doctor
.\.venv\Scripts\python.exe -m voxkin serve
```

Open [Voxkin Studio](http://127.0.0.1:8765).

## Connect Minecraft

Keep Core running, follow the setup guide to prepare a test server, and start the bridge in another terminal. Use `VOXKIN_INDEPENDENT=0` for player interaction or `1` for autonomous completion. Keep offline-mode servers and unauthenticated Studio on the local machine or an isolated, trusted LAN. [Minecraft setup (Chinese)](docs/ENTER_MINECRAFT_CN.md) · [Run and resume scripts](scripts/README.md) · [Optional client audio mod](mod/README.md)

The player edition starts autonomous survival after 600 seconds of inactivity and advances as soon as each stage passes. Voxkin asks before handing control to a player, then resumes from the checkpoint after 300 seconds of inactivity. [Player settings](config/README.md)

## Live test status

- **G1 autonomous completion.** Paper 1.21.1 runs have passed S0–S4 from an empty inventory. S5 reached a Nether fortress. Collecting blaze rods and ender pearls and returning remain to be verified. A standalone S6 run defeated the Ender Dragon and returned to the Overworld from an End battle save. A continuous S0–S6 pass from an empty inventory is still open. [Stage results](docs/evidence/COGNITIVE_RUNTIME_TESTS.md) · [Standalone S6 evidence](docs/evidence/NATURAL_S0_S6_20261202.md#独立-s6-验收通过)
- **G2 player interaction.** Live tests verified inventory queries during mining and Nether scouting while the game actions continued. Changing, interrupting and canceling player goals are part of a separate acceptance track. [G1 and G2 acceptance criteria](docs/MILESTONE.md) · [Benchmarks](docs/BENCHMARK_RESULTS.md)

[Architecture](docs/ARCHITECTURE.md) · [Skills](docs/SKILLS.md) · [Development and testing](CONTRIBUTING.md) · [License](LICENSE)
