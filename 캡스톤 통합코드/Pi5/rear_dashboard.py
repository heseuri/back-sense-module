#!/usr/bin/env python3
"""Display the running rear-detection service on the desktop or over SSH."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import struct
import sys
from time import monotonic
from urllib.parse import urlsplit

from rear_integration import OBJECTS

import cv2
import numpy as np


TITLE = "Rear detection"
DEFAULT_DIR = Path("/run/rear-detection")
PANE_WIDTH, VIDEO_HEIGHT = 550, 310
WHITE = (242, 238, 233)
MUTED = (165, 155, 143)
GREEN = (127, 222, 82)
RISK_NAMES = ("SAFE", "CAUTION", "WARNING", "DANGER")
RISK_COLORS = (GREEN, (70, 220, 247), (76, 157, 255), (94, 103, 255))
ICONS = (
    (0x3c, 0x66, 0x06, 0x0c, 0x18, 0x18, 0x00, 0x18),
    (0x18, 0x18, 0x3c, 0x5a, 0x18, 0x24, 0x24, 0x66),
    (0x00, 0x3c, 0x42, 0xff, 0xdb, 0xff, 0x66, 0x00),
    (0x00, 0x10, 0x0c, 0x38, 0x54, 0xaa, 0xaa, 0x44),
    (0x00, 0x04, 0x06, 0x3c, 0x5a, 0xa5, 0xa5, 0x42),
    (0x18, 0x18, 0x10, 0x1c, 0x52, 0x92, 0x94, 0x68),
    (0x7e, 0x42, 0x5a, 0x5a, 0x42, 0x7e, 0x66, 0x00),
    (0x00, 0xf0, 0x9c, 0x92, 0xff, 0xff, 0x6c, 0x00),
    (0x0c, 0x08, 0x08, 0x08, 0x08, 0x7e, 0x42, 0x00),
)
WEB_PAGE = b"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Rear detection</title>
<style>
body { margin: 0; min-height: 100vh; display: grid; place-items: center; background: #13161a; }
img { display: block; width: min(1148px, 100vw); height: auto; }
</style>
</head>
<body>
<img src="/dashboard.jpg" alt="Live rear cameras and risk dashboard">
<script>
const frame = document.querySelector('img');
let timer;
function refresh() {
  if (!document.hidden) frame.src = '/dashboard.jpg?t=' + Date.now();
}
function schedule() {
  clearTimeout(timer);
  if (!document.hidden) timer = setTimeout(refresh, 250);
}
frame.addEventListener('load', schedule);
frame.addEventListener('error', schedule);
document.addEventListener('visibilitychange', () => {
  clearTimeout(timer);
  if (!document.hidden) refresh();
});
if (frame.complete) schedule();
</script>
</body>
</html>
"""


def read_status(folder, now):
    try:
        status = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        if 0 <= now - status["updated_at"] <= 2:
            return status
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def read_frame(folder, side, now):
    try:
        path = folder / f"{side}.frame"
        with path.open("rb") as stream:
            item = stream.read(2 * 1024 * 1024)
        captured_at, = struct.unpack_from("!d", item)
        if 0 <= now - captured_at <= 3:
            return cv2.imdecode(np.frombuffer(item[8:], dtype=np.uint8), cv2.IMREAD_COLOR)
    except (OSError, struct.error, cv2.error):
        pass
    return None


def label(canvas, message, x, y, color=WHITE, size=.58):
    cv2.putText(canvas, message, (x, y), cv2.FONT_HERSHEY_SIMPLEX,
                size, color, 1, cv2.LINE_AA)


def draw_panel(panel, side, frame, status):
    radar = status.get(side, {})
    online = radar.get("state") == "ONLINE"
    level = radar.get("level") if online else None
    level_color = RISK_COLORS[level] if level in range(4) else MUTED
    level_text = f"{level}  {RISK_NAMES[level]}" if level in range(4) else "NO DATA"
    label(panel, f"{side.upper()} REAR", 16, 30, size=.76)
    label(panel, f"RADAR  {radar.get('state', 'OFFLINE')}", 370, 30,
          GREEN if online else MUTED, .55)

    video = panel[47:47 + VIDEO_HEIGHT, :]
    video[:] = (23, 20, 18)
    endpoint = status.get("cameras", {}).get(side)
    if frame is None:
        message = "WAITING FOR CAMERA" if endpoint else "NO CAMERA FEED"
        label(video, message, 160, 155, MUTED, .69)
        if endpoint:
            label(video, endpoint, 130, 187, MUTED, .48)
    else:
        height, width = frame.shape[:2]
        scale = min(PANE_WIDTH / width, VIDEO_HEIGHT / height)
        fitted = cv2.resize(frame, (int(width * scale), int(height * scale)))
        top = (VIDEO_HEIGHT - fitted.shape[0]) // 2
        left = (PANE_WIDTH - fitted.shape[1]) // 2
        video[top:top + fitted.shape[0], left:left + fitted.shape[1]] = fitted

    cv2.rectangle(panel, (16, 373), (533, 414), (56, 47, 40), -1)
    label(panel, "RISK", 30, 400, MUTED, .53)
    label(panel, level_text, 110, 400, level_color, .75)
    if radar.get("motion"):
        title = f'{radar.get("kind", "unknown").upper()}  {radar["motion"]}'
        reason = radar.get("suppression", radar.get("reason", ""))
        label(panel, title, 246, 390, MUTED, .44)
        vision = radar.get("vision", {})
        if vision:
            fps = vision.get("camera_fps")
            rate = f"  {fps:.1f} FPS" if fps is not None else ""
            label(video, f'{vision["inference_ms"]:.0f} ms  '
                         f'{len(vision["tracks"])} tracks{rate}', 12, 299, WHITE, .48)
        hz = radar.get("samples_hz")
        rate = f"  {hz:.1f} Hz" if online and hz is not None else ""
        label(panel, f"{reason}{rate}", 246, 407, MUTED, .42)
    metrics = (("DISTANCE", "distance", "m"), ("APPROACH SPEED", "speed", "m/s"),
               ("TTC", "ttc", "s"))
    for index, (name, key, unit) in enumerate(metrics):
        x = 30 + index * 173
        value = radar.get(key) if online else None
        label(panel, name, x, 445, MUTED, .49)
        label(panel, "-" if value is None else f"{value:.2f} {unit}", x, 472, size=.65)


def render(folder, now, close_hint="Q / Esc  Close dashboard"):
    status = read_status(folder, now)
    screen = np.full((586, 1148, 3), (26, 22, 19), dtype=np.uint8)
    label(screen, "Rear detection", 16, 40, size=.95)
    if status:
        label(screen, status.get("mode", "LIVE"), 310, 37, GREEN, .52)
        if status.get("cooldown", 0) > 0:
            label(screen, f'COOLDOWN {status["cooldown"]:.1f}s', 416, 37, MUTED, .52)
        label(screen, "SERVICE ONLINE", 669, 37, GREEN, .52)
        connected = status.get("ble_connected")
        wrist = "CONNECTED" if connected else "SEARCHING" if status.get("wrist_enabled") else "OFF"
        label(screen, f"WRIST  {wrist}", 876, 37, GREEN if connected else MUTED, .55)
    else:
        label(screen, "WAITING FOR SERVICE DATA", 755, 37, MUTED, .55)
    for side, left in (("left", 16), ("right", 582)):
        panel = screen[61:554, left:left + PANE_WIDTH]
        panel[:] = (40, 34, 29)
        frame = read_frame(folder, side, now) if status else None
        draw_panel(panel, side, frame, status)
    label(screen, close_hint, 16, 574, MUTED, .46)
    focus = status.get("wrist_display", {})
    level = focus.get("level", 0)
    if level:
        icon = ICONS[OBJECTS.index(focus["kind"])]
        for row, bits in enumerate(icon):
            for col in range(8):
                if bits & (0x80 >> col):
                    x, y = 1084 + col * 4, 550 + row * 4
                    cv2.rectangle(screen, (x, y), (x + 2, y + 2),
                                  RISK_COLORS[level], -1)
        label(screen, focus["kind"].upper(), 972, 574, MUTED, .46)
    return screen


def make_web_server(folder, port):
    class DashboardHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/":
                content_type, data = "text/html; charset=utf-8", WEB_PAGE
            elif path == "/dashboard.jpg":
                screen = render(folder, monotonic(), "Close this browser tab to stop viewing")
                ok, encoded = cv2.imencode(".jpg", screen, [cv2.IMWRITE_JPEG_QUALITY, 78])
                if not ok:
                    self.send_error(500, "Dashboard image unavailable")
                    return
                content_type, data = "image/jpeg", encoded.tobytes()
            else:
                self.send_error(404)
                return
            try:
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *_args):
            pass

    # Camera and radar data are reachable through the SSH tunnel only.
    return ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)


def run_desktop(folder):
    cv2.namedWindow(TITLE, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(TITLE, 1148, 586)
    try:
        while True:
            cv2.imshow(TITLE, render(folder, monotonic()))
            if cv2.waitKey(150) & 0xFF in (ord("q"), 27):
                break
            try:
                if cv2.getWindowProperty(TITLE, cv2.WND_PROP_VISIBLE) < 1:
                    break
            except cv2.error:
                break
    except KeyboardInterrupt:
        pass
    finally:
        cv2.destroyAllWindows()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dashboard-dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--web", action="store_true", help="Serve the dashboard over an SSH tunnel")
    parser.add_argument("--port", type=int, default=8765, help="Browser mode port (default: 8765)")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    no_desktop = sys.platform.startswith("linux") and not (
        os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")
    )
    if not args.web and not no_desktop:
        run_desktop(args.dashboard_dir)
        return
    try:
        with make_web_server(args.dashboard_dir, args.port) as server:
            print(f"Open http://127.0.0.1:{args.port} via SSH port forwarding.", flush=True)
            print("Press Ctrl+C to close the viewer.", flush=True)
            server.serve_forever()
    except KeyboardInterrupt:
        pass
    except OSError as exc:
        parser.exit(1, f"Unable to start dashboard: {exc}\n")


if __name__ == "__main__":
    main()
