from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from voxkin.agent.tasks import TaskStore
from voxkin.config import BrainConfig, VoxkinConfig
from voxkin.runtime import Runtime
from voxkin.server import StudioServer


@pytest.fixture
async def studio(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    config = VoxkinConfig()
    config.llm.api_key_env = "VOXKIN_STUDIO_TEST_KEY_UNUSED"
    monkeypatch.delenv(config.llm.api_key_env, raising=False)
    config.audio.output = "wav_dir"
    config.memory.enabled = False
    config.interaction.player_idle_enabled = True
    runtime = await Runtime.create(config)

    # 用独立临时帐本验证投影。这里的回执和观察仅用于自动化测试。
    store = TaskStore(Path("data/tasks.db"))
    first = store.create_task("木头与工作台", "S0")
    store.complete_goal(first.id, {
        "status": "done", "goal_id": "stage:s0", "last_observation": {
            "dimension": "overworld", "position": {"x": 4, "y": 64, "z": 5},
            "inventory": {"wooden_pickaxe": 1, "crafting_table": 1}, "revision": 12,
        },
    })
    current = store.create_task("铁器", "S3")
    store.save_goal_state(current.id, {
        "status": "blocked", "goal_id": "stage:s3", "title": "铁器",
        "autonomy": {"phase": "STAGNATING", "reason": "NAV_LIVELOCK"}, "cognitive_signal": "NAV_LIVELOCK",
    }, task_status="blocked")
    assert store.admit_cognitive_call(current.id, "older-test-call", "L2", "PATH_UNREACHABLE",
                                     "older-incident", BrainConfig()) == "admitted"
    store.finish_cognitive_call("older-test-call", "selected", {"prompt_tokens": 30, "completion_tokens": 6})
    store.log_event(current.id, "cognitive_call_skipped", {
        "layer": "L3", "fault": "NAV_LIVELOCK", "reason": "unsafe_context", "event_key": "new-incident",
        "unused_private_details": "用于确认投影不会发送额外字段",
    })
    store.log_event(current.id, "goal_action_progress", {
        "action_id": "mine-test", "phase": "search_stalled", "progress": 0.3,
        "data": {"target": {"x": 4, "y": 64, "z": 5}},
    })
    store.close()

    app = StudioServer(runtime, tmp_path / "example.yaml").build()
    try:
        async with TestClient(TestServer(app)) as client:
            yield runtime, client, current.id
    finally:
        await runtime.close()


async def test_dashboard_is_read_only_and_uses_the_persisted_stage_contract(studio):
    _, client, task_id = studio
    api = await client.get("/api/run/status?view=dashboard")
    assert api.headers["Cache-Control"] == "no-store"
    data = await api.json()
    assert data["task_id"] == task_id
    rows = data["dashboard"]["stages"]
    assert [row["id"] for row in rows] == ["S0", "S1", "S2", "S3", "S4", "S5", "S6"]
    assert rows[0]["task"]["status"] == "done"
    assert rows[0]["evidence"]["observation"]["revision"] == 12
    assert rows[1]["task"] is None and "evidence" not in rows[1]
    assert rows[2]["acceptance"] == {"type": "s2_prepared", "min_food": 8}
    assert rows[3]["task"]["status"] == "blocked"
    assert rows[4]["acceptance"]["items"] == {"diamond_pickaxe": 1}
    cognition = data["dashboard"]["cognitive"]
    assert cognition["calls"][0]["elapsed_ms"] is None
    assert cognition["calls"][0]["input_tokens"] == 30 and cognition["calls"][0]["output_tokens"] == 6
    assert cognition["events"][-1]["payload"] == {
        "event_key": "new-incident", "fault": "NAV_LIVELOCK", "layer": "L3", "reason": "unsafe_context",
    }

    assert data["dashboard"]["events"][-1]["payload"] == {
        "action_id": "mine-test", "phase": "search_stalled", "progress": 0.3,
        "data": {"target": {"x": 4, "y": 64, "z": 5}},
    }

    legacy = await (await client.get("/api/run/status?view=studio")).json()
    assert "dashboard" not in legacy and legacy["task_id"] == task_id
    offline = await (await client.get("/api/bridge/state")).json()
    assert offline == {"connected": False, "ready": False, "age_s": None, "state": {}}


def sample(session: str, revision: int, *, dimension: str = "overworld", offset: int = 0) -> dict:
    position = {"x": 4 + offset, "y": 64, "z": 10}
    target = {"x": 16, "y": 64, "z": 10}
    return {
        "session_id": session, "revision": revision, "ready": True, "alive": True,
        "executor": {"active_action_id": None, "safety_active": False, "epoch": 0},
        "position": position, "dimension": dimension, "health": 18, "food": 14, "is_day": True,
        "held": "stone_pickaxe", "inventory": {"raw_iron": 3 + offset}, "inventory_free_slots": 18,
        "navigation": {
            "sampled_at_ms": int(time.time() * 1000), "mode": "path", "position": position, "target": target,
            "yaw_rad": 0.0, "pitch_rad": 0.1, "travel_yaw_rad": -1.57, "path_status": "success",
            "path": [position, target], "recent_positions": [{"x": 2, "y": 64, "z": 10}, position],
            "revisits": 1, "replans": 2, "failures": 0, "distance_walked": 2.0 + offset,
            "distance_to_target": 12.0 - offset, "livelock": False,
        },
    }


async def test_studio_dashboard_in_browser(studio):
    channel = os.getenv("VOXKIN_STUDIO_BROWSER_CHANNEL")
    if not channel:
        pytest.skip("设 VOXKIN_STUDIO_BROWSER_CHANNEL=msedge 或 chromium 运行 Edge/Chromium 浏览器检查")
    playwright_api = pytest.importorskip("playwright.async_api")
    runtime, client, task_id = studio
    async with playwright_api.async_playwright() as playwright:
        browser = await playwright.chromium.launch(channel=channel, headless=True)
        try:
            page = await browser.new_page(viewport={"width": 1380, "height": 900})
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            await page.add_init_script("""window.__studioSockets = [];
                window.WebSocket = class extends WebSocket {
                  constructor(...args) { super(...args); window.__studioSockets.push(this); }
                };""")
            await page.goto(str(client.make_url("/")), wait_until="domcontentloaded")
            expect = playwright_api.expect
            await expect(page.locator("#stageList button")).to_have_count(7)
            await expect(page.locator("#bridgeConnection")).to_have_text("× 已离线")
            await expect(page.get_by_text("对话状态：空闲", exact=True)).to_be_visible()
            await page.locator("#stageList button[data-stage=S4]").click()
            await expect(page.locator("#stageRequirements")).to_have_text("验收条件 · 持有 1 × 钻石镐")
            await page.locator("#stageList button[data-stage=S0]").click()
            await expect(page.locator("#stageEvidenceSummary")).to_contain_text("观察 #12")
            await expect(page.locator("#cognitionModel")).to_contain_text("最新观察未确认处境安全")

            async with client.ws_connect("/ws/bridge?name=studio-test") as bridge:
                await bridge.send_json({"type": "state", "data": sample("test1", 30)})
                await expect(page.locator("#bridgeConnection")).to_have_text("● 在线")
                await expect(page.locator("#navTarget")).to_have_text("16.0 / 64.0 / 10.0")
                await expect(page.locator("#navFacing")).to_have_text("0° / 5.7°")
                await expect(page.locator("#navNodes")).to_have_text("2 / 2")
                await expect(page.locator("#bridgeTime")).to_have_text("白天")
                next_frame = sample("test1", 31, offset=2)
                next_nav = next_frame.pop("navigation")
                next_nav["mode"] = "manual"
                await bridge.send_json({"type": "navigation", "session_id": "other-session",
                                        "dimension": "overworld", "data": next_nav})
                await bridge.send_json({"type": "navigation", "session_id": "test1",
                                        "dimension": "overworld", "data": next_nav})
                await expect(page.locator("#navDistance")).to_contain_text("10 格（-2）")
                await expect(page.locator("#navMode")).to_have_text("● 直接移动")
                await expect(page.locator("#bridgePosition")).to_have_text("6.0 / 64.0 / 10.0")
                canonical = runtime.dispatcher.state_snapshot()
                assert canonical["position"]["x"] == 4 and canonical["revision"] == 30
                projected = await (await client.get("/api/bridge/state")).json()
                assert projected["state"]["navigation"]["position"]["x"] == 6
                await bridge.send_json({"type": "state", "data": next_frame})
                await expect(page.get_by_role("row", name="粗铁 5 +2")).to_be_visible()

                reflex_frame = sample("test1", 32, offset=2)
                reflex_frame.update(ready=False, health=11, executor={
                    "active_action_id": "reflex-low_oxygen-test", "safety_active": True,
                    "safety_handoff_pending": True, "epoch": 1,
                })
                await bridge.send_json({"type": "state", "data": reflex_frame})
                await expect(page.locator("#bridgeConnection")).to_have_text("↻ 在线 · 安全恢复")
                await expect(page.locator("#bridgeRevision")).to_have_text("观察 #32")
                await expect(page.locator("#bridgePosition")).to_have_text("6.0 / 64.0 / 10.0")
                await expect(page.locator("#bridgeVitals")).to_have_text("11 / 14")
                await expect(page.locator("#activityState")).to_have_text("↻ 安全恢复")
                waiting_frame = {**sample("test1", 33, offset=2), "ready": False}
                await bridge.send_json({"type": "state", "data": waiting_frame})
                await expect(page.locator("#bridgeConnection")).to_have_text("◷ 在线 · 等待动作就绪")
                await bridge.send_json({"type": "state", "data": sample("test1", 34, offset=2)})
                await expect(page.locator("#bridgeConnection")).to_have_text("● 在线")

                await page.evaluate("window.__studioSockets[0].close()")
                await expect(page.locator("#bridgeConnection")).to_contain_text("轮询刷新")
                await page.wait_for_function("window.__studioSockets.length >= 2")
                await expect(page.locator("#bridgeConnection")).to_have_text("● 在线")

                await page.evaluate("""window.savedStudioFetch = window.fetch.bind(window);
                    window.fetch = (url, init) => {
                      const path = new URL(url, location.href).pathname;
                      if (['/api/status', '/api/bridge/state'].includes(path)) {
                        return Promise.reject(new TypeError('Failed to fetch'));
                      }
                      return window.savedStudioFetch(url, init);
                    };""")
                await page.evaluate("window.__studioSockets.at(-1).close()")
                await expect(page.locator("#bridgeConnection")).to_contain_text("Studio 断线")
                await expect(page.locator("#pills")).to_have_attribute("data-stale", "true")
                await page.evaluate("window.fetch = window.savedStudioFetch")
                await expect(page.locator("#pills")).not_to_have_attribute("data-stale", "true")
                await expect(page.locator("#bridgeConnection")).to_have_text("● 在线")

                await page.locator("#feedFilter").select_option("action")
                await expect(page.locator("#feedList")).to_contain_text("已记录动作进度")
                await page.locator("#feedFilter").select_option("cognitive")
                await page.locator("#feedSearch").fill("unsafe_context")
                await expect(page.locator("#feedList details")).to_have_count(1)
                await page.locator("#feedList summary").click()
                await expect(page.locator("#feedList pre")).to_contain_text("NAV_LIVELOCK")
                stage_ledger = TaskStore(Path("data/tasks.db"))
                try:
                    stage_ledger.log_event(task_id, "cognitive_call_skipped", {
                        "layer": "L2", "fault": "PATH_UNREACHABLE", "reason": "single_candidate",
                        "event_key": "older-incident",
                    })
                finally:
                    stage_ledger.close()
                await expect(page.locator("#cognitionModel")).to_contain_text("selected · 未再次调用")

                # 模型答复已作废，同名本地观察另行验收。后续记录还会把作废事件挤出最近列表。
                stage_ledger = TaskStore(Path("data/tasks.db"))
                model_request = "model-observe-test"
                incident = "observation-changed-incident"
                try:
                    assert stage_ledger.admit_cognitive_call(task_id, model_request, "L2", "STALE_ADMISSION",
                                                            incident, BrainConfig(max_calls_per_task=8)) == "admitted"
                    stage_ledger.finish_cognitive_call(model_request, "completed", {"prompt_tokens": 100, "completion_tokens": 7})
                    columns = {row["name"] for row in stage_ledger._connection.execute("pragma table_info(cognitive_calls)")}
                    if "candidate_id" not in columns:
                        stage_ledger._connection.execute("alter table cognitive_calls add column candidate_id text")
                    stage_ledger._connection.execute("update cognitive_calls set candidate_id=? where request_id=?",
                                                     ("observe_here", model_request))
                    stage_ledger.log_event(task_id, "cognitive_recovery_invalidated", {
                        "event_key": incident, "request_id": model_request, "reason": "observation_changed",
                    })
                    for _ in range(16):
                        stage_ledger.log_event(task_id, "cognitive_call_skipped", {
                            "event_key": incident, "reason": "observation_pending",
                        })
                    stage_ledger.log_event(task_id, "cognitive_diagnosis_selected", {
                        "event_key": incident, "request_id": None, "candidate": "observe_here", "source": "local",
                    })
                    await expect(page.locator("#cognitionOutcome")).to_contain_text("observe_here · 本地选择 · 等待可核对结果")
                    stage_ledger.log_event(task_id, "cognitive_diagnosis_observed", {
                        "event_key": incident, "request_id": None, "candidate": "observe_here",
                        "action_id": "local-observe-test", "status": "succeeded", "verified": True,
                    })
                finally:
                    stage_ledger.close()
                await expect(page.locator("#cognitionSuggestion")).to_have_text("observe_here · 观察变化，方案作废，未派发")
                await expect(page.locator("#cognitionOutcome")).to_contain_text("observe_here · 本地选择 · 诊断观察已确认")
                dashboard = (await (await client.get("/api/run/status?view=dashboard")).json())["dashboard"]["cognitive"]
                assert all(row["kind"] != "cognitive_recovery_invalidated" for row in dashboard["events"])
                assert dashboard["latest_request_events"][0]["payload"]["request_id"] == model_request

                # suspend_goal 的 action_id 是先前失败动作。确认挂起要匹配本次决策和检查点。
                suspend_request = "model-suspend-test"
                suspend_event = "validated-suspension-test"
                suspend_decision = {"event_key": suspend_event, "request_id": suspend_request,
                                    "source": "llm", "candidate": "suspend_goal", "action_id": "prior-failure-test"}
                stage_ledger = TaskStore(Path("data/tasks.db"))
                try:
                    assert stage_ledger.admit_cognitive_call(task_id, suspend_request, "L2", "STAGNATION",
                                                            suspend_event, BrainConfig(max_calls_per_task=8)) == "admitted"
                    stage_ledger.finish_cognitive_call(suspend_request, "completed", {"prompt_tokens": 70, "completion_tokens": 5})
                    stage_ledger._connection.execute("update cognitive_calls set candidate_id=? where request_id=?",
                                                      ("suspend_goal", suspend_request))
                    stage_ledger.log_event(task_id, "cognitive_diagnosis_selected", suspend_decision)
                    snapshot = stage_ledger.load_goal_state(task_id)
                    snapshot["autonomy"]["phase"] = "SUSPENDED"
                    snapshot["block_reason"] = "budget_recovery_exhausted"
                    snapshot["cognitive_checkpoint"] = {
                        "diagnosis_attempt": {**suspend_decision, "request_id": "unrelated-older-test"},
                    }
                    stage_ledger.save_goal_state(task_id, snapshot)
                    await expect(page.locator("#cognitionOutcome")).to_have_text("suspend_goal · 采纳模型建议 · 等待可核对结果")
                    snapshot["cognitive_checkpoint"]["diagnosis_attempt"] = suspend_decision
                    stage_ledger.save_goal_state(task_id, snapshot)
                finally:
                    stage_ledger.close()
                await expect(page.locator("#cognitionSuggestion")).to_have_text("suspend_goal · Runtime 已采纳，原目标已挂起")
                await expect(page.locator("#cognitionOutcome")).to_have_text("suspend_goal · 采纳模型建议 · 已挂起，未派发动作")
                await expect(page.locator("#cognitionResourceRow")).to_be_hidden()
                dashboard = (await (await client.get("/api/run/status?view=dashboard")).json())["dashboard"]["cognitive"]
                assert dashboard["diagnosis_attempt"] == {
                    "event_key": suspend_event, "request_id": suspend_request, "candidate": "suspend_goal", "source": "llm",
                }

                # 后续本地选中同名策略，也不能占用模型请求自己的回执位置。
                route_request = "model-route-test"
                route_event = "verified-route-incident"
                route_action = "verified-model-goto"
                stage_ledger = TaskStore(Path("data/tasks.db"))
                try:
                    assert stage_ledger.admit_cognitive_call(task_id, route_request, "L2", "NAV_LIVELOCK",
                                                            route_event, BrainConfig(max_calls_per_task=8)) == "admitted"
                    stage_ledger.finish_cognitive_call(route_request, "completed", {"prompt_tokens": 110, "completion_tokens": 8})
                    stage_ledger._connection.execute("update cognitive_calls set candidate_id=? where request_id=?",
                                                      ("survey_corridor", route_request))
                    trace = {"request_id": route_request, "event_key": route_event}
                    stage_ledger.log_event(task_id, "cognitive_recovery_selected", {
                        **trace, "source": "llm", "candidate": "survey_corridor", "action_id": "older-path-failure",
                    })
                    stage_ledger.log_event(task_id, "goal_action_started", {
                        **trace, "action_id": route_action, "tool": "goto", "arguments": {"x": 276, "y": 57, "z": 247},
                    })
                    stage_ledger.log_event(task_id, "cognitive_resume_original", {
                        **trace, "action_id": route_action, "verified": True,
                    })
                    stage_ledger.log_event(task_id, "goal_action_finished", {
                        **trace, "action_id": route_action, "tool": "goto", "status": "succeeded",
                    })
                    resource = {
                        **trace, "scope": "original_resource", "resource": "blaze_rod", "original_action_id": "collect-after-route",
                        "original_status": "partial", "stock_before": 0, "stock_after": 0, "terminal_revision": 64,
                    }
                    stage_ledger.record_experience(task_id, route_action, "failure", 2, "route", "survey_corridor",
                                                   resource, 60, terminal=True)
                    stage_ledger.record_experience(task_id, "unrelated-goto", "success", 2, "route", "survey_corridor",
                                                   {**resource, "stock_after": 4}, 60, terminal=True)
                    stage_ledger.log_event(task_id, "cognitive_call_skipped", {
                        "request_id": None, "event_key": "local-followup", "reason": "single_candidate",
                    })
                    stage_ledger.log_event(task_id, "cognitive_recovery_selected", {
                        "request_id": None, "event_key": "local-followup", "source": "local", "candidate": "survey_corridor",
                    })
                finally:
                    stage_ledger.close()
                await expect(page.locator("#cognitionModel")).to_contain_text("completed · 后续事件未调用")
                await expect(page.locator("#cognitionSuggestion")).to_have_text(
                    "survey_corridor · goto 目标 (276, 57, 247) 已核验，随后续跑原目标")
                await expect(page.locator("#cognitionOriginalResource")).to_have_text("烈焰棒 0 → 0 · 未取得资源进展")
                await expect(page.locator("#cognitionOutcome")).to_have_text("survey_corridor · 本地选择 · 等待可核对结果")
                record = await (await client.get("/api/run/status?view=dashboard")).json()
                assert {"action_id": route_action, "outcome": "failure", "evidence": resource} in (
                    record["dashboard"]["cognitive"]["original_resource_outcomes"]
                )
                assert record["goal"]["status"] == "blocked"
                await expect(page.locator("#stageList button[data-stage=S3]")).to_contain_text("Ⅱ 已挂起")

                await page.locator("#feedFilter").select_option("")
                await page.locator("#feedSearch").fill("")
                for index in range(165):
                    await runtime.hub.publish({"type": "reflex_event", "event": "damage", "detail": f"browser sample {index}"})
                await expect(page.locator("#feedList details")).to_have_count(140)

                await runtime.hub.publish({"type": "action_started", "tool": "come_to_player", "request_id": "takeover-test"})
                await expect(page.locator("#takeoverFeedback")).to_contain_text("正在请求")
                await bridge.send_json({"type": "action_result", "action_id": "takeover-evidence",
                                        "skill_id": "come_to_player", "status": "blocked", "ok": False,
                                        "detail": "动作基于过期的 Bridge state revision，动作未启动",
                                        "data": {"admission": {"started": False, "retryable": True,
                                                                "reason": "stale_observation"}}})
                await expect(page.locator("#takeoverFeedback")).to_contain_text("游戏位置刷新后可重发")
                await runtime.hub.publish({"type": "action_failed", "tool": "come_to_player",
                                           "request_id": "takeover-test", "error": "Bridge rejected"})
                await expect(page.locator("#takeoverFeedback")).to_contain_text("前往玩家未启动")

                await page.locator("#runSurvival").click()
                await expect(page.locator("#runFeedback")).to_contain_text("Core 接收")
                await page.locator("#runStop").click()
                await expect(page.locator("#runFeedback")).to_contain_text("检查点保留")

            await expect(page.locator("#bridgeConnection")).to_have_text("× 已离线")
            await expect(page.locator("#navTarget")).to_have_text("—")
            async with client.ws_connect("/ws/bridge?name=studio-test") as bridge:
                await bridge.send_json({"type": "state", "data": sample("test2", 2, dimension="the_nether")})
                await expect(page.locator("#bridgeDimension")).to_have_text("下界")
                await expect(page.locator("#bridgeTime")).to_be_hidden()
                await expect(page.locator("#bridgeRevision")).to_have_text("观察 #2")
                await expect(page.locator("#navDistance")).not_to_contain_text("（-2）")

            await page.set_viewport_size({"width": 390, "height": 844})
            assert await page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
            assert not errors
        finally:
            await browser.close()
