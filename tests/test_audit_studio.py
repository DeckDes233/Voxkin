from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer

from voxkin.agent.actions import ActionDispatcher
from voxkin.config import VoxkinConfig
from voxkin.events import EventHub
from voxkin.server import StudioServer


def runtime_stub(**components):
    return SimpleNamespace(**{
        "dispatcher": ActionDispatcher(),
        "hub": EventHub(),
        "config": VoxkinConfig(),
        "run_manager": None,
        "pipeline": SimpleNamespace(respond=AsyncMock()),
        **components,
    })


def studio_client(runtime, tmp_path):
    return TestClient(TestServer(StudioServer(runtime, tmp_path / "config.yaml").build()))


def frame(revision=1, **fields):
    return {
        "session_id": "current", "revision": revision, "dimension": "overworld",
        "position": {"x": 5, "y": 64, "z": 5},
        "ready": True, "alive": True, "health": 20, **fields,
    }


async def flush_bridge(bridge):
    await bridge.send_json({"type": "hello", "bridge": "test"})
    assert (await bridge.receive_json(timeout=3))["type"] == "welcome"


async def test_bridge_status_reports_world_readiness(tmp_path):
    runtime = runtime_stub()
    async with studio_client(runtime, tmp_path) as client, client.ws_connect("/ws/bridge") as bridge:
        assert (await bridge.receive_json(timeout=3))["type"] == "welcome"
        await bridge.send_json({"type": "state", "data": frame(ready=False)})
        await flush_bridge(bridge)
        packet = await (await client.get("/api/bridge/state")).json()
        assert packet["connected"] is True and packet["state"]["position"] == frame()["position"]
        assert packet["ready"] is False


async def test_resume_bad_task_payload_does_not_resume_other_task(tmp_path):
    manager = SimpleNamespace(resume=AsyncMock(return_value={"running": True}))
    runtime = runtime_stub(run_manager=manager)
    runtime.dispatcher.attach(AsyncMock())
    runtime.dispatcher.update_state(frame())
    async with studio_client(runtime, tmp_path) as client:
        bad_json = await client.post("/api/run/resume", data='{"task_id":')
        fractional_id = await client.post("/api/run/resume", json={"task_id": 17.9})
        assert (bad_json.status, fractional_id.status) == (400, 400)
        manager.resume.assert_not_awaited()


async def test_stt_rejects_unreadable_recording(tmp_path):
    runtime = runtime_stub(stt=SimpleNamespace(transcribe=AsyncMock()))
    form = FormData()
    form.add_field("file", b"broken recording", filename="recording.wav", content_type="audio/wav")
    async with studio_client(runtime, tmp_path) as client:
        response = await client.post("/api/stt", data=form)
        assert response.status == 400
        runtime.stt.transcribe.assert_not_called()


async def test_rejected_bridge_session_does_not_retire_current_session(tmp_path):
    runtime = runtime_stub()
    async with studio_client(runtime, tmp_path) as client, client.ws_connect("/ws/bridge") as bridge:
        assert (await bridge.receive_json(timeout=3))["type"] == "welcome"
        await bridge.send_json({"type": "state", "data": frame()})
        await bridge.send_json({"type": "state", "data": frame("invalid", session_id="incomplete")})
        await bridge.send_json({"type": "state", "data": frame(2)})
        await flush_bridge(bridge)
        assert runtime.dispatcher.state_snapshot()["revision"] == 2


async def test_bridge_cleanup_releases_sender_if_arbiter_fails(tmp_path):
    cancel = AsyncMock(side_effect=[RuntimeError("测试清理失败"), None])
    runtime = runtime_stub(arbiter=SimpleNamespace(cancel_all=cancel))
    async with studio_client(runtime, tmp_path) as client:
        queue = runtime.hub.subscribe()
        async with client.ws_connect("/ws/bridge") as bridge:
            assert (await bridge.receive_json(timeout=3))["type"] == "welcome"
        assert await asyncio.wait_for(queue.get(), timeout=2) == {"type": "bridge_disconnected"}
        async with client.ws_connect("/ws/bridge?name=replacement") as bridge:
            assert (await bridge.receive_json(timeout=3))["name"] == "replacement"


async def test_studio_ws_keeps_working_after_incomplete_say_command(tmp_path):
    runtime = runtime_stub()

    async def respond(text, *args, **kwargs):
        await runtime.hub.publish({"type": "confirmed", "text": text})

    runtime.pipeline.respond = respond
    async with studio_client(runtime, tmp_path) as client, client.ws_connect("/ws") as socket:
        await socket.send_json({"type": "say"})
        await socket.send_json({"type": "say", "text": "你好"})
        assert await socket.receive_json(timeout=3) == {"type": "confirmed", "text": "你好"}


@pytest.fixture
async def page_and_runtime(tmp_path, monkeypatch):
    api = pytest.importorskip("playwright.async_api")
    monkeypatch.chdir(tmp_path)
    runtime = runtime_stub(
        status=lambda studio=True: {"llm": {}, "tts": {}, "audio": {}, "stt": {}},
        metrics=SimpleNamespace(aggregate=dict, recent=lambda limit: []),
        mic_status=lambda: {"state": "stopped"},
        services_status=AsyncMock(return_value={}),
    )
    async with studio_client(runtime, tmp_path) as client, api.async_playwright() as playwright:
        channel = os.getenv("VOXKIN_STUDIO_BROWSER_CHANNEL")
        if not channel and not os.path.isfile(playwright.chromium.executable_path):
            pytest.skip("需要已安装的 Playwright Chromium")
        browser = await playwright.chromium.launch(channel=channel, headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1280, "height": 900})
            await page.add_init_script("""window.WebSocket = class extends WebSocket {
              constructor(...args) {
                super(...args);
                window.studioSocket = this;
              }
            };""")
            await page.goto(str(client.make_url("/")), wait_until="load")
            await page.wait_for_function("window.studioSocket?.readyState === WebSocket.OPEN")
            yield page, runtime, api.expect
        finally:
            await browser.close()


async def test_say_rejected_preserves_the_draft(page_and_runtime):
    page, _, expect = page_and_runtime
    await page.route("**/api/say", lambda route: route.fulfill(status=503, body="对话暂不可用"))
    await page.locator("#sayText").fill("待发送的指令")
    async with page.expect_response("**/api/say"):
        await page.locator("#sayBtn").click()
    await expect(page.locator("#sayText")).to_have_value("待发送的指令", timeout=1000)
    await expect(page.locator("#events")).to_contain_text("对话暂不可用", timeout=1000)


async def test_say_enter_during_ime_only_commits_candidate(page_and_runtime):
    page, _, _ = page_and_runtime
    await page.evaluate("""() => {
      const originalFetch = window.fetch;
      window.sentTexts = [];
      window.fetch = (url, options) => {
        if (url === '/api/say') {
          window.sentTexts.push(JSON.parse(options.body).text);
          return Promise.resolve(new Response('{"accepted":true}'));
        }
        return originalFetch(url, options);
      };
    }""")
    await page.locator("#sayText").fill("发音候选")
    await page.locator("#sayText").dispatch_event("keydown", {"key": "Enter", "isComposing": True})
    assert await page.evaluate("window.sentTexts") == []
    await page.locator("#sayText").press("Enter")
    assert await page.evaluate("window.sentTexts") == ["发音候选"]


async def install_preview_stub(page):
    await page.evaluate("""() => {
      const originalFetch = window.fetch;
      window.previews = [];
      window.revoked = [];
      window.fetch = (url, options) => {
        if (url !== '/api/tts') return originalFetch(url, options);
        return new Promise(resolve => {
          const label = JSON.parse(options.body).text;
          window.previews.push(() => resolve({
            ok: true, headers: new Headers(), blob: async () => ({label}),
          }));
        });
      };
      URL.createObjectURL = ({label}) => 'blob:test/' + label;
      URL.revokeObjectURL = url => window.revoked.push(url);
      HTMLMediaElement.prototype.play = async () => {};
    }""")


async def request_preview(page, text):
    await page.locator("#ttsText").fill(text)
    await page.locator("#ttsBtn").click()


async def complete_preview(page, index):
    await page.evaluate("index => { window.previews[index](); }", index)
    await page.evaluate("() => new Promise(requestAnimationFrame)")


async def test_preview_late_response_cannot_replace_new_selection(page_and_runtime):
    page, _, expect = page_and_runtime
    await install_preview_stub(page)
    await request_preview(page, "first")
    await request_preview(page, "latest")
    await complete_preview(page, 1)
    await expect(page.locator("#player")).to_have_attribute("src", "blob:test/latest", timeout=1000)
    await complete_preview(page, 0)
    assert await page.locator("#player").get_attribute("src") == "blob:test/latest"


async def test_preview_releases_previous_recording_url(page_and_runtime):
    page, _, expect = page_and_runtime
    await install_preview_stub(page)
    await request_preview(page, "first")
    await complete_preview(page, 0)
    await expect(page.locator("#player")).to_have_attribute("src", "blob:test/first", timeout=1000)
    await request_preview(page, "latest")
    await complete_preview(page, 1)
    await expect(page.locator("#player")).to_have_attribute("src", "blob:test/latest", timeout=1000)
    assert await page.evaluate("window.revoked") == ["blob:test/first"]


async def publish_world(runtime, observation):
    if not runtime.dispatcher.connected:
        runtime.dispatcher.attach(AsyncMock())
    assert runtime.dispatcher.update_state(observation)
    await runtime.hub.publish({"type": "bridge_state", "data": observation})


async def test_disconnected_dashboard_clears_live_receipt(page_and_runtime):
    page, runtime, expect = page_and_runtime
    await publish_world(runtime, frame())
    await expect(page.locator("#bridgeRevision")).to_have_text("观察 #1", timeout=1000)
    await runtime.hub.publish({
        "type": "bridge_action_result", "action_id": "example", "tool": "craft", "status": "succeeded",
    })
    await expect(page.locator("#activityResult")).to_contain_text("succeeded", timeout=1000)
    runtime.dispatcher.detach()
    await runtime.hub.publish({"type": "bridge_disconnected"})
    await expect(page.locator("#bridgeConnection")).to_contain_text("已离线", timeout=1000)
    await expect(page.locator("#activityResult")).to_have_text("—", timeout=1000)


async def test_missing_inventory_does_not_report_items_lost(page_and_runtime):
    page, runtime, expect = page_and_runtime
    await publish_world(runtime, frame(inventory={"raw_iron": 3}))
    await expect(page.locator("#inventoryRows")).to_contain_text("粗铁", timeout=1000)
    await publish_world(runtime, frame(2))
    await expect(page.locator("#bridgeRevision")).to_have_text("观察 #2", timeout=1000)
    await expect(page.locator("#inventoryRows")).to_contain_text("等待有效的背包观察", timeout=1000)


async def test_route_tooltip_refreshes_under_stationary_pointer(page_and_runtime):
    page, runtime, expect = page_and_runtime
    await publish_world(runtime, frame())
    await expect(page.locator("#navEmpty")).to_be_hidden(timeout=1000)
    canvas = page.locator("#navMap")
    await canvas.scroll_into_view_if_needed()
    area = await canvas.bounding_box()
    await page.mouse.move(area["x"] + area["width"] / 2, area["y"] + area["height"] / 2)
    probe = page.locator("#navProbe")
    await expect(probe).to_contain_text("5.0 / 64.0 / 5.0", timeout=1000)
    position = {"x": 5.1, "y": 64, "z": 5}
    await publish_world(runtime, frame(2, position=position, navigation={
        "sampled_at_ms": 1, "position": position, "recent_positions": [],
    }))
    await expect(probe).to_contain_text("5.1 / 64.0 / 5.0", timeout=1000)
