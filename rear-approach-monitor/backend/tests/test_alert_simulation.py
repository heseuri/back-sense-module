import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from app.connection_manager import Manager
from app.models import AppSettings, DetectionEvent, Module, Movement, ObjectType, RiskLevel


class AlertSimulationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.manager = Manager()
        self.clock = datetime(2026, 12, 3, tzinfo=timezone.utc)
        self.settings = AppSettings()
        self.broadcast = AsyncMock()
        self.manager.broadcast = self.broadcast
        context = ExitStack()
        self.addCleanup(context.close)
        context.enter_context(patch("app.connection_manager.now_kst", side_effect=lambda: self.clock))
        context.enter_context(patch("app.connection_manager.db.get_settings", return_value=self.settings))
        self.insert = context.enter_context(patch("app.connection_manager.db.insert_detection"))

    async def step(self):
        await self.manager._step(0.5)
        self.clock += timedelta(seconds=0.5)

    def sent(self, message_type):
        return [call.args[1] for call in self.broadcast.await_args_list if call.args[0] == message_type]

    def event(self, distance, *, track_id="car-01", speed=-1.0, same_direction=None):
        return DetectionEvent(
            timestamp=self.clock,
            module=Module.LEFT,
            detected=True,
            object_type=ObjectType.CAR,
            distance=distance,
            speed=speed,
            movement=Movement.APPROACHING,
            track_id=track_id,
            same_travel_direction=same_direction,
        )

    async def test_same_direction_suppresses_noisy_approach_after_two_samples(self):
        self.manager.simulator.trigger_scenario("same_direction")
        await self.step()
        await self.step()
        self.assertEqual(
            [row["highest_risk"] for row in self.sent("live_state")],
            [RiskLevel.WARNING, RiskLevel.SAFE],
        )
        self.assertEqual(self.sent("alert"), [])

    async def test_an_object_closing_in_same_direction_can_still_alert(self):
        frames = [
            [self.event(3.0, speed=-0.1, same_direction=True)],
            [self.event(2.95, speed=-0.1, same_direction=True)],
            [self.event(1.8, speed=-2.3, same_direction=True)],
        ]
        with patch.object(self.manager.simulator, "tick", side_effect=frames):
            for _ in frames:
                await self.step()
        self.assertEqual(
            [row["highest_risk"] for row in self.sent("live_state")],
            [RiskLevel.WARNING, RiskLevel.WARNING, RiskLevel.DANGER],
        )
        self.assertEqual(len(self.sent("alert")), 1)

    async def test_persistent_danger_keeps_live_status_and_sends_one_alert(self):
        self.manager.simulator.trigger_scenario("persistent_danger")
        for _ in range(14):
            await self.step()
        statuses = [row["highest_risk"] for row in self.sent("live_state")]
        self.assertEqual(statuses, [RiskLevel.DANGER] * 13 + [RiskLevel.SAFE])
        self.assertEqual(len(self.sent("alert")), 1)

    async def test_warning_does_not_rearm_but_safe_does(self):
        frames = [[self.event(d)] for d in [1.8, 3.0, 1.7, 6.0, 1.8]]
        with patch.object(self.manager.simulator, "tick", side_effect=frames):
            for _ in frames:
                await self.step()
        self.assertEqual([row["distance"] for row in self.sent("alert")], [1.8, 1.8])

    async def test_expired_track_can_alert_again_with_same_id(self):
        with patch.object(
            self.manager.simulator, "tick", side_effect=[[self.event(1.8)], [self.event(1.7)]]
        ):
            await self.step()
            self.clock += timedelta(seconds=1.5)
            await self.step()
        self.assertEqual(len(self.sent("alert")), 2)
        self.insert.assert_called_once()
