import argparse
import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web
from playwright.async_api import async_playwright
from voxkin.behavior import BehaviorFrame
from voxkin.config import VoxkinConfig
from voxkin.events import percentile
from voxkin.llm.base import LLMDelta
from voxkin.pipeline import ConversationPipeline
from voxkin.runtime import Runtime
from voxkin.server import StudioServer

class ScriptedLLM:
    async def stream_chat(self, messages, tools=None):
        await asyncio.sleep(0.33)
        yield LLMDelta('text', '[B05]这是固定的界面表现测试。')
        await asyncio.sleep(0.12)

    async def close(self):
        pass

    def describe(self):
        return {'base_url': 'local fixture', 'model': 'scripted', 'api_key_configured': True}


def stats(values):
    values = list(values)
    return {'count': len(values), 'p50_ms': percentile(values, 0.5), 'p95_ms': percentile(values, 0.95),
            'range_ms': [round(min(values), 1), round(max(values), 1)]}


async def check_delayed_frames(page, runtime):
    # 用原来的 Studio WebSocket 注入乱序帧，并读取浏览器最终画出的表情。
    runtime.config.interaction.studio_local_ack = False
    registered = asyncio.Event()
    release = asyncio.Event()

    async def delay_registry(route):
        response = await route.fetch()
        registered.set()
        await release.wait()
        await route.fulfill(response=response)

    await page.route('**/api/persona/registry', delay_registry)
    await page.reload(wait_until='domcontentloaded')
    await asyncio.wait_for(registered.wait(), timeout=5)
    await page.wait_for_function('ackProbe.connected')
    stage = page.locator('#personaStage')
    request = 'shared-lifecycle-request'

    async def publish(turn, event, **fields):
        await runtime.hub.publish({'type': event, 'turn_id': turn, 'request_id': request, **fields})

    async def behavior(turn, code):
        await publish(turn, 'persona_behavior', seq=1, elapsed_ms=0,
                      behavior=BehaviorFrame(turn, 1, code, 5, True, '').to_dict())
        await page.wait_for_function('id => ackProbe.lastBehavior === id', arg=turn)

    try:
        await publish('registry-loading', 'turn_started', text='加载角色表')
        await behavior('registry-loading', 'B03')
        assert not await stage.is_visible()
    finally:
        release.set()
    await page.locator('#personaStage[data-behavior="B03"]').wait_for()

    terminals = ('turn_finished', 'turn_failed', 'turn_cancelled', 'turn_interrupted')
    for terminal in terminals:
        await publish(terminal, 'turn_started', text='测试结束时刻')
        await publish(terminal, terminal, summary={'request_id': request, 'meta': {'turn_id': terminal}})
        await behavior(terminal, 'B05')
        assert await stage.get_attribute('data-behavior') is None, terminal
    await publish('visible-turn', 'turn_started', text='真实可见的新回合')
    await behavior('visible-turn', 'B02')
    assert await stage.get_attribute('data-behavior') == 'B02'
    await publish('visible-turn', 'turn_finished', summary={'request_id': request, 'meta': {'turn_id': 'visible-turn'}})
    await publish('visible-turn', 'persona_audio_started', seq=1, elapsed_ms=20)
    await page.wait_for_function("ackProbe.lastAudio === 'visible-turn'")
    assert await stage.locator('.persona-audio').inner_text() == ''
    return {'registry_pending': 'B03', 'late_behavior_rejected': list(terminals), 'new_turn': 'B02', 'late_audio_rejected': True}


async def measure(output: Path, rounds: int, edge: Path | None) -> None:
    config = VoxkinConfig()
    config.interaction.vkil_enabled = True
    config.interaction.studio_local_ack = True
    config.memory.enabled = False
    config.voice_cache.enabled = False
    config.fast_path.enabled = False
    config.brain.enabled = False
    config.llm.enable_tools = False
    config.llm.api_key = ''
    config.llm.api_key_env = ''
    config.tts.engine = 'silent'
    config.audio.output = 'wav_dir'
    config.audio.wav_dir = str(output / 'audio')
    runtime = await Runtime.create(config)
    runtime.llm = ScriptedLLM()
    runtime.pipeline = ConversationPipeline(config, runtime.llm, runtime.tts, runtime.sink, runtime.metrics, runtime.hub.publish)
    await runtime.start()
    runner = web.AppRunner(StudioServer(runtime, output / 'probe.yaml').build())
    await runner.setup()
    site = web.TCPSite(runner, '127.0.0.1', 0)
    await site.start()
    url = f'http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}'
    ws_events, errors = [], []
    started = datetime.now(timezone.utc).isoformat()
    try:
        async with async_playwright() as pw:
            browser_options = {'executable_path': edge} if edge else {'channel': 'msedge'}
            browser = await pw.chromium.launch(headless=True, **browser_options)
            page = await browser.new_page(viewport={'width': 1160, 'height': 740})
            page.on('pageerror', lambda error: errors.append(str(error)))
            def attach(ws):
                ws.on('framereceived', lambda frame: ws_events.append(json.loads(frame)) if isinstance(frame, str) else None)
            page.on('websocket', attach)
            await page.add_init_script("""window.ackProbe = {clicks: [], receipts: [], connected: false, completed: 0};
                addEventListener('click', event => { if (event.target.id === 'sayBtn') ackProbe.clicks.push(performance.now()); }, true);
                const send = WebSocket.prototype.send;
                WebSocket.prototype.send = function(str) {
                  if (typeof str === 'string') { const payload = JSON.parse(str);
                    if (payload.type === 'persona_local_ack_rendered') ackProbe.receipts.push({...payload, browser_stamp: performance.now()});
                  }
                  return send.call(this, str);
                };
                const NativeWebSocket = WebSocket;
                window.WebSocket = class extends NativeWebSocket {
                  constructor(...args) {
                    super(...args);
                    this.addEventListener('open', () => { ackProbe.connected = true; });
                    this.addEventListener('message', event => {
                      if (typeof event.data !== 'string') return;
                      const frame = JSON.parse(event.data);
                      if (frame.type === 'turn_finished') ackProbe.completed++;
                      if (frame.type === 'persona_behavior') ackProbe.lastBehavior = frame.turn_id;
                      if (frame.type === 'persona_audio_started') ackProbe.lastAudio = frame.turn_id;
                    });
                  }
                };
            """)
            await page.goto(url)
            stage = page.locator('#personaStage')
            await stage.wait_for(state='visible')
            await page.wait_for_function('ackProbe.connected')
            for sample in range(rounds):
                await page.locator('#sayText').fill('本地确认表情测试。')
                await page.locator('#sayBtn').click()
                await page.locator('#personaStage[data-behavior="B01"][data-source="local_ack"]').wait_for()
                await page.wait_for_function(f'ackProbe.receipts.length === {sample + 1}')
                if sample == 0:
                    await stage.screenshot(path=output / 'local_ack.png', animations='allow')
                await page.locator('#personaStage[data-behavior="B05"][data-source="model"]').wait_for()
                if sample == 0:
                    await stage.screenshot(path=output / 'model_handoff.png', animations='allow')
                await page.wait_for_function(f'ackProbe.completed === {sample + 1}')
            probe = await page.evaluate('ackProbe')

            task1 = asyncio.create_task(runtime.pipeline.respond('同一个请求编号，旧回合。', 'reused'))
            await page.locator('#personaStage[data-source="local_ack"]').wait_for()
            old = next(x for x in reversed(ws_events) if x.get('type') == 'turn_started' and x.get('request_id') == 'reused')
            await page.locator('#interruptBtn').click()
            await page.get_by_text('已打断', exact=True).wait_for()
            await task1
            task2 = asyncio.create_task(runtime.pipeline.respond('同一个请求编号，新回合。', 'reused'))
            await page.locator('#personaStage[data-source="local_ack"]').wait_for()
            await runtime.hub.publish({**old, 'type': 'persona_cancel', 'seq': 9})
            await runtime.hub.publish({'type': 'turn_finished', 'summary': {'request_id': 'reused', 'meta': {'turn_id': old['turn_id']}}})
            await runtime.hub.publish(old)
            await page.wait_for_timeout(60)
            assert await stage.get_attribute('data-behavior') == 'B01'
            await page.locator('#personaStage[data-source="model"]').wait_for()
            await task2
            lifecycle = await check_delayed_frames(page, runtime)
            await page.close()
            await browser.close()
        browser_times = [r['browser_stamp'] - click for r,click in zip(probe['receipts'],probe['clicks'],strict=True)]
        turn_ids = {r['turn_id'] for r in probe['receipts']}
        local = [e for e in ws_events if e.get('type') == 'persona_local_ack_rendered' and e['turn_id'] in turn_ids]
        model = [e for e in ws_events if e.get('type') == 'persona_rendered' and e['turn_id'] in turn_ids]
        assert len(local) == len(model) == rounds and not errors, (len(local), len(model), errors)
        assert all('ttfm_ack_ms' not in e for e in local)
        assert all('studio_local_ack_ms' not in e for e in model)
        assert all(e['marked_active_turn'] for e in local)
        report = {
            'started_utc': started, 'browser': 'Edge Chromium headless, real local WebSocket',
            'input': 'typed text at normal Studio page; no mic/VAD/STT timing measured',
            'fixtures': 'scripted LLM (330 ms fixed delay), SilentTTS; no external model/audio measurement',
            'browser_click_to_double_raf': stats(browser_times),
            'server_acceptance_to_local_ack': stats(e['studio_local_ack_ms'] for e in local),
            'browser_click_to_double_raf_samples_ms': browser_times, 'local_receipts': local, 'model_receipts': model,
            'checks': ['B01 renders from existing turn_started', 'B05 model priority takes over', 'interrupt resets it',
                       'reused request ID with stale finish/start/cancel rejected', 'metrics remain separate'],
            'lifecycle_faults': lifecycle, 'errors': errors,
        }
        (output / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps({k:v for k,v in report.items() if k.endswith('raf') or k.endswith('_ack')}, ensure_ascii=False))
    finally:
        await runner.cleanup()
        await runtime.close()


def main() -> None:
    parser = argparse.ArgumentParser(description='使用本机无头 Edge 测量 Studio 文字回合的本地确认表情。')
    parser.add_argument('--output', type=Path, required=True, help='新建的结果目录')
    parser.add_argument('--rounds', type=int, default=20, help='重复文字回合数（默认 20）')
    parser.add_argument('--edge', type=Path, help='Edge 可执行文件；默认使用 Playwright 的 msedge 通道')
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error('--rounds 必须大于零')
    output = args.output.resolve()
    edge = args.edge.resolve() if args.edge else None
    if edge is not None and not edge.is_file():
        parser.error(f'找不到 Edge 可执行文件：{edge}')
    try:
        output.mkdir(parents=True)
    except FileExistsError:
        parser.error(f'结果目录已存在：{output}')
    # Runtime 使用相对路径保存任务库和服务日志。基准在新目录中独立运行。
    original_directory = Path.cwd()
    os.chdir(output)
    try:
        asyncio.run(measure(output, args.rounds, edge))
    finally:
        os.chdir(original_directory)


if __name__ == '__main__':
    main()
