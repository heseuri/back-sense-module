import unittest

from app.alert_policy import DangerAlerts, is_same_direction_nonclosing


class SameDirectionTests(unittest.TestCase):
    def is_nonclosing(self, **changes):
        sample = {
            "same_travel_direction": True,
            "distance": 3.0,
            "previous_distance": 3.0,
            "relative_speed": -0.1,
            "danger_distance": 2.0,
            "speed_deadband": 0.2,
        }
        return is_same_direction_nonclosing(**(sample | changes))

    def test_same_direction_with_constant_or_increasing_distance(self):
        self.assertTrue(self.is_nonclosing())
        self.assertTrue(self.is_nonclosing(distance=3.1, relative_speed=0.1))

    def test_closing_gap_is_never_suppressed(self):
        self.assertFalse(self.is_nonclosing(distance=2.9))
        self.assertFalse(self.is_nonclosing(relative_speed=-1.0))

    def test_missing_or_unconfirmed_observations_keep_existing_risk_check(self):
        for data in (
            {"same_travel_direction": False},
            {"same_travel_direction": None},
            {"previous_distance": None},
            {"previous_distance": 0.0},
            {"distance": None},
            {"relative_speed": None},
            {"relative_speed": float("nan")},
        ):
            with self.subTest(data=data):
                self.assertFalse(self.is_nonclosing(**data))

    def test_danger_distance_is_never_suppressed(self):
        self.assertFalse(self.is_nonclosing(distance=2.0, previous_distance=2.0))


class DangerAlertTests(unittest.TestCase):
    def setUp(self):
        self.alerts = DangerAlerts()

    def should_send(self, now, *, track_id="car-01", module="left", cooldown=5.0):
        return self.alerts.should_send(
            module=module,
            track_id=track_id,
            object_type="car",
            now=now,
            cooldown=cooldown,
        )

    def test_persistent_danger_alerts_once_even_after_cooldown(self):
        self.assertTrue(self.should_send(0.0))
        for now in (0.5, 4.9, 5.0, 6.0, 20.0):
            with self.subTest(now=now):
                self.assertFalse(self.should_send(now))

    def test_ending_an_episode_rearms_same_object(self):
        self.assertTrue(self.should_send(1.0))
        self.alerts.end_episode(("left", "car-01"))
        self.assertTrue(self.should_send(1.5))

    def test_new_object_or_other_sensor_alerts_independently(self):
        self.assertTrue(self.should_send(1.0))
        self.assertTrue(self.should_send(1.0, track_id="car-02"))
        self.assertTrue(self.should_send(1.0, module="right"))

    def test_untracked_object_keeps_existing_time_cooldown(self):
        self.assertTrue(self.should_send(0.0, track_id=None))
        self.assertFalse(self.should_send(4.9, track_id=None))
        self.assertTrue(self.should_send(5.0, track_id=None))
        self.assertTrue(self.should_send(5.0, track_id=None, cooldown=0.0))

    def test_mode_reset_clears_the_episode_and_fallback(self):
        self.assertTrue(self.should_send(1.0))
        self.assertTrue(self.should_send(1.0, track_id=None))
        self.alerts.reset()
        self.assertTrue(self.should_send(1.5))
        self.assertTrue(self.should_send(1.5, track_id=None))
