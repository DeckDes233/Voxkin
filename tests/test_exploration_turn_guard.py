import asyncio

from voxkin.config import VoxkinConfig
from voxkin.runtime import Runtime


async def test_direct_spoken_explore_cannot_start_after_interruption(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = VoxkinConfig()
    config.llm.provider = "scripted"
    config.tts.engine = "silent"
    config.audio.output = "wav_dir"
    config.memory.enabled = False
    runtime = await Runtime.create(config)
    manager = runtime.run_manager
    entered = asyncio.Event()
    create = manager.create_explore

    async def observed_create(*args, **kwargs):
        entered.set()
        return await create(*args, **kwargs)

    monkeypatch.setattr(manager, "create_explore", observed_create)
    try:
        async with manager._explore_control:
            task = asyncio.create_task(runtime.pipeline.respond("一直向北探索", request_id="old-turn"))
            await asyncio.wait_for(entered.wait(), 2)
            await runtime.pipeline.interrupt(request_id="old-turn")
        await asyncio.wait_for(task, 2)
        assert manager.current_explore_id() is None
        assert manager.current_task_id is None
    finally:
        await runtime.close()
