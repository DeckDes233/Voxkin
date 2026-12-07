from __future__ import annotations

from typing import Any

from aiohttp import web

from voxkin.agent.exploration_intent import ExploreConflict
from voxkin.agent.run_manager import RunManager


class ExploreRoutes:
    def __init__(self, manager: RunManager | None) -> None:
        self._manager = manager

    def register(self, router: web.UrlDispatcher) -> None:
        router.add_post("/api/goals/explore", self.create)
        router.add_get("/api/goals/{goal_id}", self.get)
        router.add_post("/api/goals/{goal_id}/{operation:pause|resume|cancel|direction}", self.update)

    async def create(self, request: web.Request) -> web.Response:
        return await self._execute(request, "create")

    async def get(self, request: web.Request) -> web.Response:
        return await self._execute(request, "get")

    async def update(self, request: web.Request) -> web.Response:
        return await self._execute(request, request.match_info["operation"])

    async def _execute(self, request: web.Request, operation: str) -> web.Response:
        manager = self._manager
        if manager is None:
            return _error(503, "unavailable", "没有可用的任务执行器")
        try:
            if operation == "create":
                result = await manager.create_explore(await _json_object(request))
            else:
                goal_id = int(request.match_info["goal_id"])
                if not 0 < goal_id <= 2**63 - 1:
                    raise ValueError("goal_id 必须是有效的正整数")
                if operation == "get":
                    result = manager.get_explore(goal_id)
                elif operation == "direction":
                    payload = await _json_object(request)
                    if set(payload) != {"direction"} or not isinstance(payload["direction"], dict):
                        raise ValueError("请求体必须包含 direction 对象")
                    result = await manager.change_explore_direction(goal_id, payload["direction"])
                else:
                    change = {"pause": manager.pause_explore, "resume": manager.resume_explore,
                              "cancel": manager.cancel_explore}[operation]
                    result = await change(goal_id)
        except ValueError as error:
            return _error(400, "invalid_request", str(error))
        except KeyError:
            return _error(404, "goal_not_found", "找不到探索目标")
        except ExploreConflict as error:
            return _error(409, "goal_conflict", str(error))
        return web.json_response(result)


async def _json_object(request: web.Request) -> dict[str, Any]:
    value = await request.json()
    if not isinstance(value, dict):
        raise ValueError("请求体必须是 JSON 对象")
    return value


def _error(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": code, "detail": message}, status=status)
