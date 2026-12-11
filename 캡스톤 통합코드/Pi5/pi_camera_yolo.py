#!/usr/bin/env python3
"""ESP32 MJPEG -> latest frame -> YOLO on Raspberry Pi CPU."""
import argparse
import json

from rear_integration import Tracker, iou, object_kind
from collections import Counter, deque
import json
from pathlib import Path
import struct
import threading
import time
import urllib.request
from urllib.error import URLError
import cv2
import numpy as np
from ultralytics import YOLO
from safe_nms import install_safe_nms


def draw_radar_status(frame, status_path, side):
    if status_path is None:
        return frame
    try:
        status = json.loads(status_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        status = {}
    radar = status.get(side, {"state": "OFFLINE"})
    level = radar.get("level")
    names = ("SAFE", "CAUTION", "WARNING", "DANGER")
    colors = ((65, 180, 65), (40, 210, 235), (30, 136, 255), (45, 55, 245))

    def measurement(key, unit):
        value = radar.get(key)
        return "-" if value is None else f"{value:.2f} {unit}"

    on = status.get("ble_connected", False)
    rows = (
        (f"{side.upper()} | Radar {radar['state']} | BLE {'ON' if on else 'OFF'}",
         (240, 240, 240)),
        (f"Distance {measurement('distance', 'm')} | Speed {measurement('speed', 'm/s')}"
         f" | TTC {measurement('ttc', 's')}", (240, 240, 240)),
        (f"LEVEL {level}  {names[level]}" if level is not None else radar["state"],
         colors[level] if level is not None else (210, 210, 210)),
    )
    panel = np.zeros((82, frame.shape[1], 3), dtype=np.uint8)
    for index, (message, color) in enumerate(rows):
        cv2.putText(panel, message, (10, 19 + 24 * index),
                    cv2.FONT_HERSHEY_SIMPLEX, .55, color, 1, cv2.LINE_AA)
    return np.vstack((frame, panel))


def jpeg_frames(response):
    buffer = bytearray()
    while True:
        chunk = response.read1(4096)
        if not chunk:
            raise ConnectionError("Stream closed")
        buffer.extend(chunk)
        while True:
            start = buffer.find(b"\xff\xd8")
            if start < 0:
                buffer[:] = buffer[-1:]
                break
            if start:
                del buffer[:start]
            end = buffer.find(b"\xff\xd9", 2)
            if end < 0:
                break
            jpeg = bytes(buffer[:end + 2])
            del buffer[:end + 2]
            yield jpeg
        if len(buffer) > 2 * 1024 * 1024:
            raise ValueError("Incomplete JPEG exceeds 2 MiB")


class Camera:
    def __init__(self, url):
        self.url = url
        self.stop = threading.Event()
        self.condition = threading.Condition()
        self.frame = None
        self.sequence = 0
        self.received_at = 0.0
        self.thread = threading.Thread(target=self.receive, daemon=True)
        self.thread.start()

    def clear(self):
        with self.condition:
            self.frame = None
            self.condition.notify_all()

    def receive(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        while not self.stop.is_set():
            try:
                print(f"[CAMERA] Connecting {self.url}", flush=True)
                with opener.open(self.url, timeout=5) as response:
                    if "multipart/x-mixed-replace" not in response.headers.get(
                            "Content-Type", "").lower():
                        raise ValueError("Expected MJPEG at /stream")
                    print(f"[CAMERA] Connected {self.url}", flush=True)
                    for jpeg in jpeg_frames(response):
                        if self.stop.is_set():
                            return
                        frame = cv2.imdecode(np.frombuffer(jpeg, np.uint8),
                                             cv2.IMREAD_COLOR)
                        if frame is None:
                            continue
                        with self.condition:
                            # Replace old frames; do not queue frames behind inference.
                            self.frame = frame
                            self.sequence += 1
                            self.received_at = time.monotonic()
                            self.condition.notify_all()
            except (URLError, OSError, ValueError) as exc:
                self.clear()
                print(f"[CAMERA] {exc}; retry in 2s", flush=True)
                self.stop.wait(2)

    def latest(self, previous):
        with self.condition:
            self.condition.wait_for(
                lambda: self.stop.is_set() or
                (self.frame is not None and self.sequence != previous), timeout=1)
            if self.frame is None or self.sequence == previous:
                return None
            if time.monotonic() - self.received_at > 3:
                return None
            return self.sequence, self.frame.copy(), self.received_at

    def close(self):
        self.stop.set()
        with self.condition:
            self.condition.notify_all()
        self.thread.join(timeout=6)


def merge_detections(base, custom):
    """커스텀 탐지와 겹친 자전거·오토바이 박스만 중복 제거한다."""
    return [item for item in base if item["kind"] not in {"bicycle", "motorcycle"}
            or not any(iou(item["box"], hit["box"]) >= .5 for hit in custom)] + custom


def draw_detections(frame, tracks):
    annotated = frame.copy()
    for item in tracks:
        x1, y1, x2, y2 = map(int, item["box"])
        color = (255, 155, 30) if item["kind"] in {"scooter", "wheelchair"} else (35, 220, 80)
        cv2.rectangle(annotated, (x1, y1), (x2, y2), color, 2)
        tag = f' #{item["track_id"]}' if "track_id" in item else ""
        text = f'{item["kind"]}{tag} {item["conf"]:.2f}'
        cv2.putText(annotated, text, (x1, max(15, y1 - 5)),
                    cv2.FONT_HERSHEY_SIMPLEX, .5, color, 1)
    return annotated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tracks", type=Path)
    parser.add_argument("--url", default="http://192.168.50.2/stream")
    parser.add_argument("--model", default="yolo11n.pt")
    parser.add_argument("--custom-model", type=Path)
    parser.add_argument("--custom-conf", type=float, default=.55)
    parser.add_argument("--custom-imgsz", type=int, default=640)
    parser.add_argument("--imgsz", type=int, default=320)
    parser.add_argument("--conf", type=float, default=0.35)
    parser.add_argument("--classes", type=int, nargs="+", default=None)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--radar-status", type=Path)
    parser.add_argument("--dashboard-frame", type=Path)
    parser.add_argument("--side", choices=("left", "right"), default="left")
    parser.add_argument("--image", help="Test a local image without ESP32")
    parser.add_argument("--output", default="result.jpg",
                        help="Annotated output for --image")
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    if not 0 < args.conf <= 1 or args.imgsz <= 0 or args.threads <= 0:
        parser.error("conf must be in (0,1]; imgsz and threads must be positive")
    if not Path(args.model).exists():
        parser.error("Model missing. Run setup_yolo.sh with internet first, "
                     "or specify --model /path/to/model")
    if not 0 < args.custom_conf <= 1 or args.custom_imgsz < 1:
        parser.error("invalid custom confidence or image size")
    if args.custom_model and not args.custom_model.is_file():
        parser.error("The custom weights file does not exist")
    import torch
    torch.set_num_threads(args.threads)
    cv2.setNumThreads(1)
    install_safe_nms()
    print("[YOLO] Safe NMS enabled", flush=True)
    model = YOLO(args.model, task="detect")
    if model.task != "detect":
        parser.error("Use an object detection model")

    allowed = {index: object_kind(name) for index, name in model.names.items()}
    classes = [index for index, kind in allowed.items() if kind != "unknown"
               and (args.classes is None or index in args.classes)]
    print(f"[YOLO] Supported classes: {sorted({allowed[index] for index in classes})}",
          flush=True)
    if not classes:
        parser.error("The model has no configured safety classes")
    custom = YOLO(str(args.custom_model), task="detect") if args.custom_model else None
    custom_names = ({index: object_kind(name) for index, name in custom.names.items()}
                    if custom else {})
    custom_classes = [index for index, kind in custom_names.items()
                      if kind in {"scooter", "wheelchair"}]
    if custom and (custom.task != "detect" or not custom_classes):
        parser.error("Custom weights must detect scooter or wheelchair classes")
    if custom:
        print(f"[YOLO] Custom classes: {sorted({custom_names[i] for i in custom_classes})}",
              flush=True)
    tracker = Tracker()

    def detections(detector, frame, size, confidence, selected, names):
        boxes = detector.predict(source=frame, imgsz=size, conf=confidence,
                                 classes=selected, device="cpu", verbose=False)[0].boxes
        return [{"kind": names[int(label)], "conf": conf, "box": box}
                for label, conf, box in zip(boxes.cls.tolist(), boxes.conf.tolist(),
                                            boxes.xyxy.tolist())]

    def infer(frame):
        base = detections(model, frame, args.imgsz, args.conf, classes, allowed)
        if custom is None:
            return base
        added = detections(custom, frame, args.custom_imgsz, args.custom_conf,
                           custom_classes, custom_names)
        return merge_detections(base, added)

    if args.image:
        frame = cv2.imread(args.image)
        if frame is None:
            parser.error("Cannot read --image file")
        result = infer(frame)
        if not cv2.imwrite(args.output, draw_detections(frame, result)):
            raise OSError(f"Cannot write {args.output}")
        counts = dict(Counter(item["kind"] for item in result))
        print(f"[DETECT] {counts}; saved {args.output}")
        return

    camera = None
    title = f"Pi YOLO {args.side.upper()} - Q or Esc to exit"
    sequence = 0
    last_log = 0.0
    next_dashboard_frame = 0.0
    dashboard_failure_logged = False
    frame_rates = deque(maxlen=20)
    inference_times = deque(maxlen=100)
    try:
        if not args.headless:
            cv2.namedWindow(title, cv2.WINDOW_NORMAL)
        camera = Camera(args.url)
        while True:
            packet = camera.latest(sequence)
            if packet is None:
                # Erase old detections if the stream stalls.
                if not args.headless:
                    blank = np.zeros((480, 640, 3), np.uint8)
                    cv2.putText(blank, "Waiting for ESP32 stream...", (20, 240),
                                cv2.FONT_HERSHEY_SIMPLEX, .65, (255, 255, 255), 2)
                    cv2.imshow(title, draw_radar_status(blank, args.radar_status, args.side))
            else:
                sequence, frame, captured_at = packet
                started = time.monotonic()
                result = infer(frame)
                elapsed = time.monotonic() - started
                frame_rates.append((captured_at, sequence))
                inference_times.append(elapsed * 1000)
                rate_window = captured_at - frame_rates[0][0]
                camera_fps = (sequence - frame_rates[0][1]) / rate_window if rate_window else None
                inference_fps = (len(frame_rates) - 1) / rate_window if rate_window else None
                ordered = sorted(inference_times)
                tracks = tracker.update(result, captured_at)
                if args.tracks:
                    try:
                        staging_tracks = args.tracks.with_suffix(".tracks.tmp")
                        staging_tracks.write_text(json.dumps(
                            {"captured": captured_at, "tracks": tracks,
                             "inference_ms": elapsed * 1000, "sequence": sequence,
                             "camera_fps": camera_fps, "inference_fps": inference_fps,
                             "inference_summary_ms": {"mean": sum(ordered) / len(ordered),
                                 "p95": ordered[(95 * len(ordered) + 99) // 100 - 1],
                                 "max": ordered[-1]}}
                        ), encoding="utf-8")
                        staging_tracks.replace(args.tracks)
                    except OSError as exc:
                        if time.monotonic() - last_log >= 1:
                            print(f"[CAMERA] Track publishing failed: {exc}", flush=True)
                detected = dict(Counter(item["kind"] for item in result))
                if time.monotonic() - last_log >= 1:
                    print(f"[DETECT {args.url}] {detected}  inference_ms={elapsed*1000:.0f}",
                          flush=True)
                    last_log = time.monotonic()
                send_dashboard = (args.dashboard_frame is not None
                                  and started >= next_dashboard_frame)
                if not args.headless or send_dashboard:
                    annotated = draw_detections(frame, tracks)
                    cv2.putText(annotated, f"YOLO {elapsed*1000:.0f} ms", (10, 25),
                                cv2.FONT_HERSHEY_SIMPLEX, .6, (0, 255, 255), 2)
                if send_dashboard:
                    next_dashboard_frame = started + .25
                    try:
                        ok, jpeg = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 80])
                        if ok:
                            staging = args.dashboard_frame.with_suffix(".tmp")
                            staging.write_bytes(struct.pack("!d", captured_at) + jpeg.tobytes())
                            staging.replace(args.dashboard_frame)
                            dashboard_failure_logged = False
                    except (OSError, cv2.error) as exc:
                        if not dashboard_failure_logged:
                            print(f"[CAMERA] Dashboard frame write failed: {exc}", flush=True)
                            dashboard_failure_logged = True
                if not args.headless:
                    cv2.imshow(title, draw_radar_status(annotated, args.radar_status, args.side))
            if not args.headless:
                if cv2.waitKey(1) & 0xFF in (ord("q"), 27):
                    break
                if cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) < 1:
                    break
    except KeyboardInterrupt:
        print("Stopped.")
    finally:
        if camera is not None:
            camera.close()
        if not args.headless:
            cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
