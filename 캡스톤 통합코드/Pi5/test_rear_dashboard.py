import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest

import cv2
import numpy as np

from rear_dashboard import read_frame, read_status, render


class DashboardTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def test_waiting_screen_and_expired_status(self):
        expected = render(self.folder, 10)
        (self.folder / "status.json").write_text(json.dumps({"updated_at": 7}))
        self.assertEqual(read_status(self.folder, 10), {})
        np.testing.assert_array_equal(render(self.folder, 10), expected)

    def test_fresh_jpeg_is_visible_and_old_jpeg_expires(self):
        image = np.full((60, 80, 3), (12, 140, 55), np.uint8)
        ok, jpeg = cv2.imencode(".jpg", image)
        self.assertTrue(ok)
        (self.folder / "left.frame").write_bytes(struct.pack("!d", 9.0) + jpeg.tobytes())
        self.assertEqual(read_frame(self.folder, "left", 10).shape, image.shape)
        self.assertIsNone(read_frame(self.folder, "left", 12.1))
        self.assertIsNone(read_frame(self.folder, "right", 10))

    def test_online_risk_changes_the_dashboard_without_a_camera(self):
        empty = render(self.folder, 10)
        status = {
            "updated_at": 9.9, "wrist_enabled": True, "ble_connected": True,
            "cameras": {"left": "http://192.168.50.2/stream"},
            "left": {"state": "ONLINE", "level": 3, "distance": .9, "speed": -1, "ttc": .9},
            "right": {"state": "OFFLINE"},
        }
        (self.folder / "status.json").write_text(json.dumps(status))
        screen = render(self.folder, 10)
        self.assertEqual(screen.shape, (586, 1148, 3))
        self.assertGreater(np.count_nonzero(screen[432:477, :550] != empty[432:477, :550]), 100)


if __name__ == "__main__":
    unittest.main()
