import unittest

from pi_alert_policy import AlertDecision, RadarAlertPolicy, WristLevels


class RadarPolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = RadarAlertPolicy(danger_level=3, danger_distance_m=2.0)

    def observe(self, now, **changes):
        sample = dict(
            module="left", now=now, detected=True, base_level=1,
            track_id="car-01", distance_m=3.0, radial_mps=-0.1,
            same_travel_direction=True,
        )
        return self.policy.observe(**(sample | changes))

    def test_confirmed_nonclosing_requires_two_samples_of_same_track(self):
        self.assertEqual(self.observe(0.0).live_level, 1)
        self.assertEqual(self.observe(0.1, track_id="car-02").live_level, 1)
        self.assertEqual(self.observe(0.2).live_level, 0)

    def test_exceptions_preserve_existing_risk(self):
        for changes in (
            {"same_travel_direction": None},
            {"same_travel_direction": False},
            {"track_id": None},
            {"distance_m": 2.9},
            {"distance_m": 2.0},
            {"radial_mps": -3.0},
            {"radial_mps": float("nan")},
            {"distance_m": None},
            {"base_level": 3},
        ):
            with self.subTest(changes=changes):
                self.setUp()
                self.observe(0.0)
                self.assertEqual(
                    self.observe(0.1, **changes).live_level,
                    changes.get("base_level", 1),
                )

    def test_no_detection_breaks_consecutive_distance_evidence(self):
        self.observe(0.0)
        self.assertEqual(self.observe(0.1, detected=False).live_level, 0)
        self.assertEqual(self.observe(0.2).live_level, 1)

    def test_danger_persists_in_live_level_for_tracked_object(self):
        for index in range(72):
            decision = self.observe(index / 10, base_level=3)
            self.assertEqual(decision.live_level, 3)
            self.assertEqual(decision.danger_event, index == 0)

    def test_warning_does_not_rearm_but_safe_does(self):
        self.assertTrue(self.observe(0.0, base_level=3).danger_event)
        warning = self.observe(0.1, same_travel_direction=None)
        self.assertEqual(warning, AlertDecision(1, False, True))
        self.assertFalse(self.observe(0.2, base_level=3).danger_event)
        self.observe(0.3, base_level=0)
        self.assertTrue(self.observe(0.4, base_level=3).danger_event)

    def test_expiry_rearms_and_other_modules_and_tracks_are_independent(self):
        self.assertTrue(self.observe(0.0, base_level=3).danger_event)
        self.assertTrue(self.observe(0.1, base_level=3, module="right").danger_event)
        self.assertTrue(self.observe(0.2, base_level=3, track_id="car-02").danger_event)
        self.assertTrue(self.observe(1.5, base_level=3).danger_event)

    def test_short_no_detection_gap_does_not_rearm_track(self):
        self.assertTrue(self.observe(0.0, base_level=3).danger_event)
        self.observe(0.1, detected=False)
        self.assertFalse(self.observe(0.2, base_level=3).danger_event)

    def test_untracked_warning_does_not_start_timer_and_danger_uses_cooldown(self):
        def untracked(now, level, **changes):
            return self.observe(now, track_id=None, base_level=level, **changes)

        self.assertFalse(untracked(0.0, 1).danger_event)
        self.assertTrue(untracked(0.2, 3).danger_event)
        self.assertFalse(untracked(5.19, 3).danger_event)
        self.assertTrue(untracked(5.2, 3).danger_event)
        self.assertTrue(untracked(5.2, 3, module="right").danger_event)


class WristLevelsTests(unittest.TestCase):
    def setUp(self):
        self.wrist = WristLevels(pulse_s=0.6, low_s=0.05, stale_s=0.8)

    def test_danger_pulse_ends_even_while_risk_stays_high(self):
        self.wrist.update("left", AlertDecision(3, True), 0.0)
        self.assertEqual(self.wrist.level("left", 0.0), 3)
        self.wrist.update("left", AlertDecision(3, False, True), 0.5)
        self.assertEqual(self.wrist.level("left", 0.59), 3)
        self.assertEqual(self.wrist.level("left", 0.6), 0)

    def test_base_warning_and_transition_to_higher_level(self):
        self.wrist.update("left", AlertDecision(1, False), 0.0)
        self.assertEqual(self.wrist.level("left", 0.0), 1)
        self.wrist.update("left", AlertDecision(3, True), 0.1)
        self.assertEqual(self.wrist.level("left", 0.1), 3)

    def test_same_level_event_creates_new_edge_without_affecting_other_side(self):
        self.wrist.update("left", AlertDecision(3, True), 0.0)
        self.wrist.update("right", AlertDecision(3, True), 0.0)
        self.assertEqual(self.wrist.level("left", 0.0), 3)
        self.assertEqual(self.wrist.level("right", 0.0), 3)
        self.wrist.update("left", AlertDecision(3, True), 0.1)
        self.assertEqual(self.wrist.level("left", 0.1), 0)
        self.assertEqual(self.wrist.level("right", 0.1), 3)
        self.assertEqual(self.wrist.level("left", 0.14), 0)
        self.assertEqual(self.wrist.level("left", 0.16), 3)

    def test_stale_and_no_detection_cancel_output(self):
        self.wrist.update("left", AlertDecision(1, False), 0.0)
        self.wrist.update("right", AlertDecision(3, True), 0.0)
        self.assertEqual(self.wrist.level("left", 0.0), 1)
        self.assertEqual(self.wrist.level("right", 0.0), 3)
        self.wrist.update("right", AlertDecision(0, False), 0.1)
        self.assertEqual(self.wrist.level("right", 0.1), 0)
        self.assertEqual(self.wrist.level("left", 0.8), 0)

    def test_unpublished_pulse_drops_after_stale(self):
        self.wrist.update("left", AlertDecision(3, True), 0.0)
        self.assertEqual(self.wrist.level("left", 0.8), 0)
        self.wrist.update("left", AlertDecision(3, False, True), 1.0)
        self.assertEqual(self.wrist.level("left", 1.0), 0)


if __name__ == "__main__":
    unittest.main()
