import json
from time import monotonic
import unittest

import numpy as np

from rear_monitor_ble import RadarMonitor, Reading, camera_sources, decode_radar
from safe_nms import keep_indices


def packet(**changes):
    sample = dict(module="left", seq=10, timestamp_ms=1000, detected=True,
                  distance=1.8, speed=-2.0, movement="approaching", energy=500)
    return json.dumps(sample | changes).encode()


class CameraSourceTests(unittest.TestCase):
    def test_defaults_start_both_sensors_with_matching_sides(self):
        self.assertEqual(camera_sources(None), (
            ("left", "http://192.168.50.2/stream"),
            ("right", "http://192.168.50.3/stream"),
        ))

    def test_known_right_camera_keeps_right_side_for_one_camera(self):
        self.assertEqual(camera_sources(["http://192.168.50.3/stream"]),
                         (("right", "http://192.168.50.3/stream"),))

    def test_override_assigns_other_side_when_the_known_address_is_first(self):
        self.assertEqual(camera_sources(["http://192.168.50.3/stream", "http://sensor/stream"]),
                         (("right", "http://192.168.50.3/stream"),
                          ("left", "http://sensor/stream")))

    def test_two_camera_paths_on_a_shared_host_follow_the_supplied_order(self):
        urls = ["http://camera-proxy/left", "http://camera-proxy/right"]
        self.assertEqual(camera_sources(urls), (("left", urls[0]), ("right", urls[1])))


class RadarTests(unittest.TestCase):
    def test_udp_schema_accepts_original_packet_and_normalizes_speed(self):
        self.assertEqual(decode_radar(packet()), Reading("left", 10, True, 1.8, -2))
        self.assertEqual(decode_radar(packet(speed=2), True).speed, -2)
        self.assertEqual(decode_radar(packet(detected=False, distance=0, speed=0)),
                         Reading("left", 10, False))

    def test_invalid_packet_values_raise(self):
        for data in (packet(seq=True), packet(distance="4"), packet(speed=float("nan")),
                     packet(module="unknown"), packet(detected="false"), b"[]"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                decode_radar(data)

    def test_field_schema_from_original_pi_code(self):
        legacy = {"module": "right", "seq": 10, "detected": True, "valid": True,
                  "distance_m": 1.8, "speed_mps": -2}
        self.assertEqual(decode_radar(json.dumps(legacy).encode()),
                         Reading("right", 10, True, 1.8, -2))
        legacy["valid"] = False
        self.assertEqual(decode_radar(json.dumps(legacy).encode()),
                         Reading("right", 10, False, valid=False))

    def test_preview_reports_no_data_and_stops_showing_stale_risk(self):
        monitor = RadarMonitor()
        monitor.observe(Reading("left", 1, True, .9, -1), 0)
        self.assertEqual(monitor.camera_status(.1)["left"]["level"], 3)
        self.assertEqual(monitor.camera_status(.8)["left"], {"state": "OFFLINE"})
        monitor.observe(Reading("left", 2, False, valid=False), 1)
        self.assertEqual(monitor.camera_status(1.1)["left"]["state"], "NO DATA")

    def test_rejects_duplicate_and_reordered_sequence_and_handles_wrap_and_restart(self):
        monitor = RadarMonitor()
        self.assertIsNotNone(monitor.observe(Reading("left", 0xFFFFFFFF, False), 0))
        self.assertIsNone(monitor.observe(Reading("left", 0xFFFFFFFE, False), .01))
        self.assertIsNotNone(monitor.observe(Reading("left", 0, False), .02))
        self.assertIsNone(monitor.observe(Reading("left", 0, False), .3))
        self.assertIsNotNone(monitor.observe(Reading("left", 0, False), .9))

    def test_new_danger_not_delayed_by_previous_far_measurement(self):
        monitor = RadarMonitor()
        monitor.observe(Reading("left", 0, True, 1.7, -1), 0)
        decision = monitor.observe(Reading("left", 1, True, .9, -1), .1)
        self.assertTrue(decision.danger_event)
        self.assertEqual(monitor.output(.1), b"\x03\x00")

    def test_closing_distance_can_confirm_approach_when_reported_speed_is_zero(self):
        monitor = RadarMonitor()
        monitor.observe(Reading("left", 0, True, 1.9, 0), 0)
        monitor.observe(Reading("left", 1, True, 1.5, 0), .2)
        decision = monitor.observe(Reading("left", 2, True, 1.1, 0), .4)
        self.assertTrue(decision.danger_event)

    def test_stationary_target_does_not_delay_right_or_left_danger(self):
        monitor = RadarMonitor()
        monitor.observe(Reading("left", 0, True, .9, 0), 0)
        self.assertEqual(monitor.output(0), b"\x00\x00")
        right = monitor.observe(Reading("right", 0, True, 1.5, -2), .1)
        self.assertTrue(right.danger_event)
        self.assertEqual(monitor.output(.1), b"\x00\x03")
        left = monitor.observe(Reading("left", 1, True, 1.5, -2), .2)
        self.assertTrue(left.danger_event)
        self.assertEqual(monitor.output(.2), b"\x03\x03")
        with self.assertLogs("rear-monitor", "WARNING"):
            self.assertEqual(monitor.output(1.1), b"\x00\x00")


class WireTests(unittest.TestCase):
    def test_udp_ping_pong_and_left_right_wrist_bytes(self):
        monitor = RadarMonitor()
        replies = []

        class FakeTransport:
            def sendto(self, data, address):
                replies.append((data, address))

        address = ("127.0.0.1", 5006)
        monitor.connection_made(FakeTransport())
        monitor.datagram_received(packet(module="right"), address)
        monitor.datagram_received(b"PING:82", address)
        self.assertEqual(replies, [(b"PONG:82", address)])
        self.assertEqual(monitor.output(monotonic()), b"\x00\x03")


class SafeNmsTests(unittest.TestCase):
    def test_overlapping_boxes_are_suppressed_and_index_order_follows_score(self):
        boxes = np.array([[0, 0, 10, 10], [1, 1, 10, 10], [25, 25, 35, 35]],
                         dtype=float)
        scores = np.array([.7, .8, .9])
        self.assertEqual(keep_indices(boxes, scores, .5).tolist(), [2, 1])
        self.assertEqual(keep_indices(boxes[:0], scores[:0], .5).tolist(), [])


if __name__ == "__main__":
    unittest.main()
