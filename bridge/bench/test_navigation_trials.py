import asyncio
import math
import time
import unittest

from navigation_trials import Bridge, metrics


class OpenSocket:
    closed = False

    def __init__(self, bridge):
        self.bridge = bridge
        self.packets = []

    def __bool__(self):
        return False

    async def send_json(self, packet):
        self.packets.append(packet)
        if packet["type"] == "action":
            self.bridge.results[packet["action_id"]].set_result({"status": "test_receipt"})


class NavigationFixtureTests(unittest.IsolatedAsyncioTestCase):
    async def test_open_response_mapping_can_be_false(self):
        bridge = Bridge()
        bridge.ws = OpenSocket(bridge)
        bridge.state = {"session_id": "fixture"}
        result = await bridge.action("action", "inventory", {}, 1)
        self.assertEqual(result["status"], "test_receipt")
        self.assertEqual(bridge.ws.packets[0]["type"], "action")
        self.assertEqual(bridge.ws.packets[0]["session_id"], "fixture")

    async def test_waiting_for_expected_position_has_an_absolute_end(self):
        bridge = Bridge()
        bridge.ws = OpenSocket(bridge)
        bridge.state = {"ready": True}
        started = time.monotonic()
        with self.assertRaises(asyncio.TimeoutError):
            await bridge.ready(lambda _snapshot: False, timeout=0.1)
        self.assertLess(time.monotonic() - started, 1)
        self.assertEqual(bridge.ws.packets, [{"type": "state_request"}])

    def test_circular_metrics_reject_a_false_full_turn_at_the_angle_boundary(self):
        def frame(offset, yaw):
            return {
                "sampled_at_ms": 1000 + offset,
                "yaw_rad": math.radians(yaw),
                "horizontal_movement": True,
                "position": {"x": offset / 100, "y": 64, "z": 0},
                "livelock": False, "distance_walked": offset / 100,
                "replans": 0, "failures": 0, "revisits": 0, "goal_updates": 1,
                "path_updates": 1, "position_discontinuities": 0,
            }

        result = metrics([frame(0, -179), frame(100, 179)], [0, 64, 0], [1, 64, 0], 1000)
        self.assertAlmostEqual(result["yaw_sweep_deg"], 2)
        self.assertLess(result["yaw_circular_variance"], 0.001)
        self.assertEqual(result["movement_continuity"], 1)


if __name__ == "__main__":
    unittest.main()
