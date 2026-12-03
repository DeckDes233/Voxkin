import argparse
import asyncio
import json
import sqlite3
import tempfile
import time
from copy import deepcopy
from contextlib import closing
from pathlib import Path

from voxkin.agent.cognitive_recovery import record_fortress_routes
from voxkin.agent.decision_brain import DecisionBrain
from voxkin.agent.goal_supervisor import GoalSupervisor
from voxkin.agent.goals import GOALS
from voxkin.agent.runner import StepSpec
from voxkin.agent.tasks import TaskStore
from voxkin.config import load_config
from voxkin.llm.openai_compat import OpenAICompatLLM


async def measure(args):
    cfg = load_config(args.config, with_local=False)
    cfg.brain.timeout_s = args.timeout
    cfg.brain.fast_json = not args.legacy
    cfg.brain.enabled = True
    cfg.brain.interrupts_enabled = True
    cfg.brain.max_calls_per_task = 1
    cfg.llm.include_stream_usage = True
    cfg.validate()
    uri = args.task_db.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        row = db.execute("select payload from goal_states where json_extract(payload,'$.stage')='S5' order by task_id desc limit 1").fetchone()
    source = json.loads(row[0]) if row else {}
    observed = next((a["result_data"]["observation"] for a in reversed(source.get("action_history", []))
                     if a.get("tool") == "collect_blaze_rods" and a.get("receipt_confirmed")
                     and (a.get("result_data") or {}).get("observation")), None)
    if not observed or tuple(int(observed["position"][a]) for a in "xyz") != (270, 57, 249):
        raise ValueError("此对照需要 _13 站在 (270,57,249) 的 S5 烈焰棒阻塞回执")
    # 这一步重放存档里相邻掩体的实测几何；整次基准不连接 Minecraft。
    foot = {"x": 270, "y": 56, "z": 250}
    state = {**observed, "nether_footing": foot, "position": {"x": 270.5, "y": 56, "z": 250.5},
             "revision": observed["revision"] + 1}
    survey = {"origin": foot, "spawner": {"x": 276, "y": 59, "z": 264},
              "targets": [{"position": {**foot, "x": x}, "fortress_floor": True} for x in (278, 276)]}
    adapter = OpenAICompatLLM(cfg.llm)
    brain = DecisionBrain(adapter, cfg.brain)
    with tempfile.TemporaryDirectory() as directory:
        db_path = Path(directory) / "probe.db"
        store = TaskStore(db_path)
        store.initialize()
        supervisor = GoalSupervisor(GOALS["S5"], store, None, lambda: deepcopy(state), decision_brain=brain)
        try:
            task_id = store.create_task("S5 offline provider validation", "S5").id
            supervisor.task_id = task_id
            supervisor.state = supervisor._new_state()
            # 保留旧回执的故障计数和路线，离线请求遵守新测试任务的截止时间。
            supervisor.state["autonomy"] = {**deepcopy(source["autonomy"]), "hard_deadline_at": supervisor.state["deadline_at"]}
            if not args.diagnostic:
                record_fortress_routes(supervisor.state, {"tool": "raid_fortress", "receipt_confirmed": True,
                                       "status": "succeeded", "action_id": "offline-saved-map-replay",
                                       "session_id": state["session_id"], "revision": observed["revision"]},
                                       {"fortress_recovery": survey, "observation": state})
            supervisor.request_cognitive_interrupt("REPEATED_FAILURE")
            start = time.perf_counter()
            await supervisor._select_strategy(StepSpec("Collect rods", "collect_blaze_rods", {"count": 2}, {}),
                                              "s5:collect_blaze_rods:stock:2:area:8:7", None, deepcopy(state))
            elapsed = time.perf_counter() - start
            brain_state = brain.describe()
            await brain.close()
            kind = "cognitive_diagnosis_selected" if args.diagnostic else "cognitive_recovery_selected"
            events = store.events(task_id)
            decision = next((event["payload"] for event in events if event["kind"] == kind), {})
            skip = next((event["payload"]["reason"] for event in events if event["kind"] == "cognitive_call_skipped"), None)
            with closing(sqlite3.connect(db_path)) as ledger:
                ledger.row_factory = sqlite3.Row
                calls = [dict(row) for row in ledger.execute("select * from cognitive_calls where task_id=?", (task_id,))]
            return {"environment": "offline_saved_game_replay", "mode": "diagnosis" if args.diagnostic else "recovery",
                    "model": cfg.llm.model, "timeout_s": args.timeout, "fast_json": cfg.brain.fast_json,
                    "elapsed_s": round(elapsed, 3), "candidates": decision.get("candidates"),
                    "choice": decision.get("candidate"), "source": decision.get("source"), "calls": calls,
                    "usage": store.cognitive_usage(task_id), "brain": brain_state, "skip_reason": skip, "game_dispatches": 0}
        finally:
            await brain.close()
            await adapter.close()
            await asyncio.sleep(.25)
            store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="从 _13 存档重放 S5 的策略选择，向指定服务发一次请求。")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--task-db", type=Path, required=True)
    parser.add_argument("--timeout", type=float, default=4)
    parser.add_argument("--legacy", action="store_true")
    parser.add_argument("--diagnostic", action="store_true", help="只重放脚位，保留路线未知，测空候选诊断。")
    print(json.dumps(asyncio.run(measure(parser.parse_args())), ensure_ascii=False, indent=2))
