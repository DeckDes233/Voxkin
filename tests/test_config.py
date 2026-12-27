from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import yaml
from aiohttp.test_utils import TestClient, TestServer

from voxkin.config import InteractionConfig, VoxkinConfig, load_config, save_config


def write_yaml(path: Path, payload: dict) -> Path:
    path.write_text(yaml.safe_dump(payload, allow_unicode=True), encoding="utf-8")
    return path


def test_defaults_are_complete():
    config = load_config(None, with_local=False)
    assert isinstance(config, VoxkinConfig)
    assert config.server.host == "127.0.0.1"
    assert config.tts.sample_rate == 32000
    assert config.stt.sample_rate == 16000


def test_partial_override_keeps_defaults(tmp_path):
    path = write_yaml(
        tmp_path / "voxkin.yaml",
        {"llm": {"model": "deepseek-reasoner"}, "audio": {"output": "wav_dir"}},
    )
    config = load_config(path, with_local=False)
    assert config.llm.model == "deepseek-reasoner"
    assert config.llm.base_url == "https://api.deepseek.com/v1"
    assert config.audio.output == "wav_dir"


def test_invalid_engine_is_rejected(tmp_path):
    path = write_yaml(tmp_path / "voxkin.yaml", {"tts": {"engine": "unknown"}})
    with pytest.raises(ValueError):
        load_config(path, with_local=False)


def test_silent_engine_is_a_valid_explicit_configuration(tmp_path):
    path = write_yaml(tmp_path / "voxkin.yaml", {"tts": {"engine": "silent"}})
    config = load_config(path, with_local=False)
    assert config.tts.engine == "silent"


def test_minecraft_output_requires_directory(tmp_path):
    path = write_yaml(tmp_path / "voxkin.yaml", {"audio": {"output": "minecraft_file"}})
    with pytest.raises(ValueError):
        load_config(path, with_local=False)


def test_save_strips_api_key(tmp_path):
    config = load_config(None, with_local=False)
    config.llm.api_key = "secret-value"
    config.llm.headers = {"X-Fixture": "private-header"}
    target = save_config(config, tmp_path / "saved.yaml")
    assert "secret-value" not in target.read_text(encoding="utf-8")
    assert "private-header" not in target.read_text(encoding="utf-8")
    assert "api_key_env" in target.read_text(encoding="utf-8")


def test_all_interaction_flags_survive_save_and_reload(tmp_path):
    config = VoxkinConfig()
    config.interaction = InteractionConfig(**dict.fromkeys(vars(config.interaction), True))
    config.llm.reuse_connections = True
    path = save_config(config, tmp_path / "export.yaml")
    reloaded = load_config(path, with_local=False)
    assert reloaded.interaction == config.interaction
    assert reloaded.llm.reuse_connections is True


def test_failed_save_preserves_original_and_cleans_temporary_file(tmp_path, monkeypatch):
    path = write_yaml(tmp_path / "chosen.yaml", {"interaction": {"vkil_enabled": True}})
    before = path.read_bytes()
    def busy(source, target):
        raise PermissionError("busy")
    monkeypatch.setattr("voxkin.config.os.replace", busy)
    with pytest.raises(PermissionError):
        save_config(VoxkinConfig(), path)
    assert path.read_bytes() == before and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("legacy", [True, False])
async def test_studio_post_saves_selected_file_and_preserves_interaction(tmp_path, monkeypatch, legacy):
    from voxkin.server import StudioServer

    flags = dict.fromkeys(vars(InteractionConfig()), not legacy)
    primary = {"llm": {"model": "base", "headers": {"X-Fixture": "primary-only"}}}
    path = write_yaml(tmp_path / "chosen.yaml", primary if legacy else {**primary, "interaction": flags})
    local = write_yaml(tmp_path / "local.yaml", {"llm": {"api_key": "local-only"}, "audio": {"volume": 0.25}})
    monkeypatch.setattr("voxkin.config.LOCAL_CONFIG_PATH", local)
    original_local = local.read_bytes()
    server = StudioServer(SimpleNamespace(config=load_config(path)), path)
    async with TestClient(TestServer(server.build())) as client:
        response = await client.post("/api/config", json={"llm": {"model": "updated"}})
        assert response.status == 200
        assert (await response.json())["restart_required"] == ["llm.model"]
        assert vars(load_config(path).interaction) == flags
        response = await client.post("/api/config", json={"interaction": {"vkil_enabled": legacy},
                                                          "llm": {"reuse_connections": True}})
        assert response.status == 200
        assert (await response.json())["changed"] == ["interaction.vkil_enabled", "llm.reuse_connections"]
        saved = path.read_bytes()
        invalid = await client.post("/api/config", json={"interaction": {"vkil_enabled": "false"}})
        assert invalid.status == 400 and path.read_bytes() == saved
        invalid = await client.post("/api/config", json={"llm": {"reuse_connections": 0}})
        assert invalid.status == 400 and path.read_bytes() == saved
    assert local.read_bytes() == original_local
    assert b"local-only" not in saved and b"primary-only" in saved
    reloaded = load_config(path)
    assert vars(reloaded.interaction) == {**flags, "vkil_enabled": legacy}
    assert reloaded.llm.reuse_connections is True and reloaded.llm.model == "updated"
    assert reloaded.audio.volume == 0.25 and load_config(path, with_local=False).audio.volume == 1.0
    async with TestClient(TestServer(StudioServer(SimpleNamespace(config=reloaded), path).build())) as restarted:
        registry = await (await restarted.get("/api/persona/registry")).json()
        assert registry["enabled"] is legacy


def test_serve_edits_the_configuration_selected_on_the_command_line(tmp_path, monkeypatch):
    from voxkin import __main__ as cli

    path = write_yaml(tmp_path / "custom.yaml", {"interaction": {"vkil_enabled": True}})
    monkeypatch.setattr("voxkin.config.LOCAL_CONFIG_PATH", tmp_path / "local.yaml")
    runtime = SimpleNamespace(start=AsyncMock(), close=AsyncMock())
    monkeypatch.setattr("voxkin.runtime.Runtime.create", AsyncMock(return_value=runtime))
    monkeypatch.setattr(cli, "setup_logging", lambda: None)
    stopped = RuntimeError("stop after checking the configured server")
    def check_path(server):
        assert server.config_path == path
        raise stopped
    monkeypatch.setattr(cli.StudioServer, "build", check_path)
    with pytest.raises(RuntimeError) as exc:
        cli.main(["--config", str(path), "serve"])
    assert exc.value is stopped
    runtime.close.assert_awaited_once()
