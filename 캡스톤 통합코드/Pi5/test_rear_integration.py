import json
from pathlib import Path
import struct
import unittest

from rear_integration import Integration, Tracker, object_kind
from rear_monitor_ble import Reading

FORMAT = "<BHHBBBBBBHH"


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.system = Integration(json.loads(Path(__file__).with_name("settings.json").read_text()))

    def sample(self, time, *, side="left", distance=2, speed=-1, vision=None, detected=True):
        return self.system.observe(Reading(side, 0, detected, distance, speed), time, vision)

    def packet(self, time, connected=True):
        return struct.unpack(FORMAT, self.system.payload(time, allow_events=connected))

    @staticmethod
    def vision(time, *kinds):
        return {"captured": time, "tracks": [
            {"kind": kind, "track_id": index, "hits": 3, "conf": .9}
            for index, kind in enumerate(kinds, 1)
        ]}

    def test_left_person_and_right_car_at_same_time(self):
        for time in (0, .1):
            self.sample(time, vision=self.vision(time, "person"))
            self.sample(time, side="right", distance=1, speed=-4,
                        vision=self.vision(time, "car"))
        packet = self.packet(.1)
        self.assertEqual(packet[3:8], (2, 3, 2, 3, 2))
        self.assertEqual(self.packet(.2)[5:7], (0, 0))

    def test_global_cooldown_reassesses_current_threat_only(self):
        self.sample(0)
        self.sample(.1)
        self.assertEqual(self.packet(.1)[5], 2)
        for tick in range(2, 43):
            time = tick / 10
            self.sample(time, distance=2)
            self.sample(time, side="right", distance=.95)
            packet = self.packet(time)
            if time < 4.1:
                self.assertEqual(packet[5:7], (0, 0))
            elif time == 4.1:
                self.assertEqual(packet[5:7], (0, 3))
        self.assertEqual(self.system.event_id, 2)

    def test_unchanged_and_track_churn_do_not_repeat(self):
        for tick in range(65):
            time = tick / 10
            vision = self.vision(time, "bicycle")
            vision["tracks"][0]["track_id"] = tick + 1
            self.sample(time, vision=vision)
            self.packet(time)
        self.assertEqual(self.system.event_id, 1)

    def test_faster_followup_after_cooldown(self):
        for tick in range(43):
            self.sample(tick / 10, speed=-1 if tick < 41 else -3)
            self.packet(tick / 10)
        self.assertEqual(self.system.event_id, 2)

    def test_receding_stationary_outlier_and_stale(self):
        for tick in range(20):
            self.sample(tick / 10, distance=3, speed=0)
        self.assertEqual(self.system.current("left", 1.9).state, "STABLE")
        self.assertEqual(self.sample(2, distance=.3, speed=-1).distance, 3)
        self.assertEqual(self.sample(2.1, distance=3, speed=1).state, "RECEDING")
        self.assertEqual(self.packet(3)[3:7], (0, 0, 0, 0))

    def test_sustained_close_distance_keeps_led_without_pulse(self):
        self.sample(0, distance=.9)
        self.sample(.1, distance=.9)
        self.assertEqual(self.packet(.1)[5], 3)
        for tick in range(2, 55):
            self.sample(tick / 10, distance=.9, speed=0)
            packet = self.packet(tick / 10)
            self.assertEqual(packet[3:7], (3, 0, 0, 0))

    def test_multiple_or_stale_camera_candidates_stay_unknown(self):
        self.sample(0)
        risk = self.sample(.1, vision=self.vision(.1, "person", "car"))
        self.assertEqual((risk.kind, risk.track_id), ("unknown", 0))
        risk = self.sample(.7, vision=self.vision(0, "person"))
        self.assertEqual(risk.kind, "unknown")
        self.assertGreater(self.packet(.7)[5], 0)

    def test_disconnect_does_not_queue_old_event(self):
        self.sample(0)
        self.sample(.1)
        self.assertEqual(self.packet(.1, connected=False)[5], 0)
        self.assertEqual(self.packet(2)[5], 0)

    def test_loss_then_reentry(self):
        self.sample(0)
        self.sample(.1)
        self.packet(.1)
        self.sample(4.2, detected=False)
        self.sample(4.3)
        self.sample(4.4)
        self.assertGreater(self.packet(4.4)[5], 0)


class TrackingTests(unittest.TestCase):
    def test_class_names_and_tracks(self):
        self.assertEqual(object_kind("electric_wheelchair"), "wheelchair")
        self.assertEqual(object_kind("cup"), "unknown")
        tracker = Tracker()
        first = tracker.update([{"kind": "person", "box": [5, 5, 35, 35], "conf": .9}], 0)[0]
        second = tracker.update([{"kind": "person", "box": [7, 7, 37, 37], "conf": .8}], .2)[0]
        self.assertEqual(first["track_id"], second["track_id"])
        self.assertEqual(second["hits"], 2)

class CombinedDetectorTests(unittest.TestCase):
    def test_custom_overlap_preserves_people_and_unrelated_bikes(self):
        from pi_camera_yolo import merge_detections
        shared = [0, 0, 20, 20]
        bike = {"kind": "bicycle", "box": shared}
        person = {"kind": "person", "box": shared}
        other_bike = {"kind": "bicycle", "box": [30, 30, 50, 50]}
        scooter = {"kind": "scooter", "box": shared}
        self.assertEqual(merge_detections([bike, person, other_bike], [scooter]),
                         [person, other_bike, scooter])
