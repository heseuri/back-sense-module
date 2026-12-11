#!/usr/bin/env python3
"""Run rear radar, YOLO camera workers and the two-channel wrist BLE link."""

import argparse
import asyncio
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
import signal
import struct
import json
import logging
import math
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic, process_time
from urllib.parse import urlsplit

from rear_integration import Integration
from pi_alert_policy import RadarAlertPolicy, WristLevels


SIDES = ("left", "right")
DEFAULT_CAMERAS = {
    "left": "http://192.168.50.2/stream",
    "right": "http://192.168.50.3/stream",
}
DANGER_LEVEL = 3
DANGER_DISTANCE_M = 1.0
RISK_LIMITS = ((3, DANGER_DISTANCE_M, 1.0), (2, 2.0, 2.0), (1, 3.0, 3.5))
SPEED_DEADBAND_MPS = 0.20
RADAR_STALE_S = 0.8
BLE_NAME = "RearAlert-Wrist"
BLE_SERVICE = "4fafc201-1fb5-459e-8fcc-c5c9c331914b"
BLE_CHARACTERISTIC = "beb5483e-36e1-4688-b7f5-ea07361b26a8"
LOG = logging.getLogger("rear-monitor")


def camera_sources(urls):
    if not urls:
        return tuple(DEFAULT_CAMERAS.items())
    if len(urls) > len(SIDES):
        raise ValueError("use at most two cameras")
    side_by_host = {urlsplit(url).hostname: side for side, url in DEFAULT_CAMERAS.items()}
    hosts = tuple(urlsplit(url).hostname for url in urls)
    if not all(hosts):
        raise ValueError("each --camera must have a host")
    configured_sides = tuple(
        side_by_host.get(host) if hosts.count(host) == 1 else None for host in hosts
    )
    unassigned = iter(side for side in SIDES if side not in configured_sides)
    return tuple(
        (side if side is not None else next(unassigned), url)
        for side, url in zip(configured_sides, urls)
    )


@dataclass(frozen=True)
class Reading:
    side: str
    seq: int
    detected: bool
    distance: float = 0.0
    speed: float = 0.0
    valid: bool = True


def decode_radar(data, positive_approach=False):
    if not 0 < len(data) <= 1024:
        raise ValueError("unexpected datagram size")
    packet = json.loads(data.decode("utf-8"))
    if not isinstance(packet, dict):
        raise ValueError("expected a JSON object")
    side, seq, detected = packet["module"], packet["seq"], packet["detected"]
    if side not in SIDES or type(seq) is not int or not 0 <= seq <= 0xFFFFFFFF:
        raise ValueError("invalid module or seq")
    valid = packet.get("valid", True)
    if type(detected) is not bool or type(valid) is not bool:
        raise ValueError("invalid detected or valid flag")
    if not detected or not valid:
        return Reading(side, seq, False, valid=valid)
    distance = packet["distance_m"] if "distance_m" in packet else packet["distance"]
    speed = packet["speed_mps"] if "speed_mps" in packet else packet["speed"]
    if type(distance) not in (int, float) or type(speed) not in (int, float):
        raise ValueError("distance and speed must be numeric")
    if not math.isfinite(distance) or not 0.2 <= distance <= 25 or not math.isfinite(speed):
        raise ValueError("invalid distance or speed")
    return Reading(side, seq, True, distance, -speed if positive_approach else speed)


def risk_level(distance, radial_speed):
    """Return level and TTC, using the Pi-normalized negative approach sign."""
    approach = -radial_speed
    if approach < SPEED_DEADBAND_MPS:
        return 0, None
    ttc = distance / approach
    for level, distance_limit, ttc_limit in RISK_LIMITS:
        if distance <= distance_limit or ttc <= ttc_limit:
            return level, ttc
    return 0, ttc


class RadarMonitor(asyncio.DatagramProtocol):
    def __init__(self, *, positive_approach=False, log_all=False):
        self.positive_approach = positive_approach
        self.log_all = log_all
        self.policy = RadarAlertPolicy(
            danger_level=DANGER_LEVEL, danger_distance_m=DANGER_DISTANCE_M
        )
        self.wrist = WristLevels(pulse_s=0.6, low_s=0.05, stale_s=RADAR_STALE_S)
        self.last_packet = {}
        self.previous_level = {}
        self.distances = {side: deque(maxlen=5) for side in SIDES}
        self.latest = {}
        self.ble_connected = False
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, address):
        if data.startswith(b"PING:"):
            seq = data[5:]
            if 0 < len(seq) <= 10 and seq.isdigit():
                self.transport.sendto(b"PONG:" + seq, address)
            return
        try:
            reading = decode_radar(data, self.positive_approach)
        except (ValueError, KeyError, OverflowError) as exc:
            LOG.debug("Ignored invalid radar data from %s: %s", address, exc)
            return
        self.observe(reading, monotonic())

    def observe(self, reading, now, *, track_id=None, same_travel_direction=None):
        side = reading.side
        previous = self.last_packet.get(side)
        history = self.distances[side]
        if previous is not None:
            prev_seq, last_at = previous
            if now >= last_at + RADAR_STALE_S:
                history.clear()
            elif not 0 < ((reading.seq - prev_seq) & 0xFFFFFFFF) < 0x80000000:
                return None
        self.last_packet[side] = reading.seq, now

        level, ttc = 0, None
        effective_radial = reading.speed
        if reading.detected:
            if history and abs(history[-1][1] - reading.distance) > 1:
                history.clear()
            history.append((now, reading.distance))
            while now - history[0][0] > 1.2:
                history.popleft()
            first_at, first_distance = history[0]
            # Require continued closing before using distance change as speed.
            elapsed = now - first_at
            if len(history) >= 3 and elapsed >= .3:
                drop = first_distance - reading.distance
                trend = drop / elapsed
                if .20 <= trend <= 20 and history[-2][1] > reading.distance:
                    effective_radial = min(effective_radial, -trend)
            smooth_distance = sum(distance for _, distance in history) / len(history)
            # A moving average must never delay a new close-range alert.
            raw_level, ttc = risk_level(reading.distance, effective_radial)
            smooth_level, _ = risk_level(smooth_distance, effective_radial)
            level = max(raw_level, smooth_level)
        else:
            history.clear()
        decision = self.policy.observe(
            module=side, now=now, detected=reading.detected, base_level=level,
            distance_m=reading.distance if reading.detected else None,
            radial_mps=effective_radial if reading.detected else None,
            track_id=track_id, same_travel_direction=same_travel_direction,
        )
        self.wrist.update(side, decision, now)
        self.latest[side] = (reading, ttc, decision.live_level)
        if (self.log_all or decision.danger_event or
                self.previous_level.get(side) != decision.live_level):
            LOG.info("%s seq=%d detected=%s distance=%.2fm radial=%+.2fm/s "
                     "ttc=%s live=%d danger_event=%s", side, reading.seq,
                     reading.detected, reading.distance, reading.speed,
                     f"{ttc:.2f}s" if ttc is not None else "-",
                     decision.live_level, decision.danger_event)
        self.previous_level[side] = decision.live_level
        return decision

    def output(self, now):
        for side in SIDES:
            previous = self.last_packet.get(side)
            if (previous is not None and now >= previous[1] + RADAR_STALE_S
                    and self.previous_level.get(side) is not None):
                LOG.warning("%s radar stale", side)
                self.previous_level[side] = None
        return bytes(self.wrist.level(side, now) for side in SIDES)

    def camera_status(self, now):
        status = {"ble_connected": self.ble_connected}
        for side in SIDES:
            packet = self.last_packet.get(side)
            if packet is None or now >= packet[1] + RADAR_STALE_S:
                status[side] = {"state": "OFFLINE"}
                continue
            reading, ttc, level = self.latest[side]
            status[side] = {
                "state": "ONLINE" if reading.valid else "NO DATA",
                "distance": reading.distance if reading.detected else None,
                "speed": reading.speed if reading.detected else None,
                "ttc": ttc,
                "level": level,
            }
        return status


class IntegratedMonitor(RadarMonitor):
    def __init__(self, args, vision_dir):
        super().__init__(positive_approach=args.positive_approach)
        self.integration = Integration(args.settings)
        self.vision_dir = vision_dir
        self.vision = {}
        self.packet_counts = {side: [0, 0] for side in SIDES}
        self.simulation = args.mode == "simulation"
        self.last_cpu_at = monotonic()
        self.last_cpu = process_time()
        self.timing = {"risk_ms": deque(maxlen=1000), "ble_write_ms": deque(maxlen=1000)}

    def observe(self, reading, now):
        side = reading.side
        previous = self.last_packet.get(side)
        count = self.packet_counts[side]
        if previous and now - previous[1] < self.integration.config["stale_s"]:
            delta = (reading.seq - previous[0]) & 0xFFFFFFFF
            if not 0 < delta < 0x80000000:
                return
            count[1] += delta - 1
        count[0] += 1
        self.last_packet[side] = reading.seq, now
        started = monotonic()
        risk = self.integration.observe(reading, now, self.vision.get(side))
        self.timing["risk_ms"].append((monotonic() - started) * 1000)
        return risk

    def output(self, now):
        return self.integration.payload(
            now, allow_events=self.ble_connected or self.simulation
        )

    def camera_status(self, now):
        config = self.integration.config
        status = {"ble_connected": self.ble_connected,
                  "cooldown": max(0, config["cooldown_s"]
                                  - (now - self.integration.last_event)),
                  "event_id": self.integration.event_id, "timing": {}}
        for name, samples in self.timing.items():
            if samples:
                ordered = sorted(samples)
                status["timing"][name] = dict(n=len(ordered), mean=sum(ordered) / len(ordered),
                    p95=ordered[math.ceil(len(ordered) * .95) - 1], max=ordered[-1])
        try:
            import resource
            usage = resource.getrusage(resource.RUSAGE_SELF)
            cpu = usage.ru_utime + usage.ru_stime
            status["pi_process"] = {"peak_rss_kib": usage.ru_maxrss,
                                    "cpu_percent": 100 * (cpu - self.last_cpu)
                                    / max(.001, now - self.last_cpu_at)}
            self.last_cpu, self.last_cpu_at = cpu, now
        except OSError:
            pass
        current = {side: self.integration.current(side, now) for side in SIDES}
        focus = min(current.values(), key=lambda risk: (-risk.level, risk.ttc or math.inf))
        status["wrist_display"] = {"kind": focus.kind, "level": focus.level}
        for side, risk in current.items():
            data = asdict(risk)
            data.update(state="OFFLINE" if risk.reason == "STALE_DATA"
                        and now == risk.received else "ONLINE" if risk.valid else "NO DATA",
                        motion=risk.state, speed=risk.approach,
                        battery=None, packets=self.packet_counts[side],
                        suppression=(self.integration.last_state.get(side, (0, risk.reason))[1]
                                     if risk.level else risk.reason))
            vision = self.vision.get(side)
            if vision and 0 <= now - vision["captured"] <= config["fusion_s"]:
                data["vision"] = vision
            status[side] = data
        return status


async def refresh_vision(monitor):
    def read():
        found = {}
        for side in SIDES:
            try:
                found[side] = json.loads(
                    (monitor.vision_dir / f"{side}.tracks").read_text(encoding="utf-8")
                )
            except (ValueError, OSError):
                continue
        return found

    while True:
        monitor.vision.update(await asyncio.to_thread(read))
        await asyncio.sleep(.08)


async def flush_events(monitor, path):
    config = monitor.integration.config
    handler = RotatingFileHandler(path, maxBytes=config["event_log_bytes"],
                                  backupCount=config["event_log_backups"],
                                  encoding="utf-8", delay=True)

    def save(batch):
        for event in batch:
            record = logging.LogRecord("rear-events", logging.INFO, "", 0,
                                       json.dumps(event), (), None)
            handler.emit(record)

    try:
        while True:
            events = monitor.integration.events
            if events:
                batch = list(events)
                events.clear()
                for event in batch:
                    event.update(mode="SIMULATION" if monitor.simulation else "LIVE",
                                 utc=datetime.now(timezone.utc).isoformat(),
                                 ble_connected=monitor.ble_connected)
                await asyncio.to_thread(save, batch)
            await asyncio.sleep(.2)
    finally:
        # 정상 종료 직전의 마지막 전이도 저장한다.
        for event in monitor.integration.events:
            event.update(mode="SIMULATION" if monitor.simulation else "LIVE",
                         utc=datetime.now(timezone.utc).isoformat(),
                         ble_connected=monitor.ble_connected)
        save(list(monitor.integration.events))
        handler.close()


async def publish_integrated(monitor, write):
    last_status = None
    sent_at = 0.0
    while True:
        now = monotonic()
        payload = monitor.output(now)
        status = (payload[5:7], payload[9], payload[10] & 2, payload[11:13])
        if payload[10] & 1 or last_status != status or now - sent_at >= .25:
            started = monotonic()
            await write(payload)
            duration = (monotonic() - started) * 1000
            if monitor.ble_connected:
                monitor.timing["ble_write_ms"].append(duration)
            if payload[10] & 1:
                event_id = struct.unpack_from("<H", payload, 3)[0]
                monitor.integration.events.append(
                    {"event_id": event_id, "type": "ble_write_return" if monitor.ble_connected
                     else "simulated_send", "write_ms": duration})
            last_status, sent_at = status, now
        await asyncio.sleep(.025)


async def publish_levels(monitor, write, *, clock=monotonic, sleep=asyncio.sleep):
    last_sent = None
    sent_at = 0.0
    while True:
        now = clock()
        payload = monitor.output(now)
        if payload != last_sent or now - sent_at >= 0.25:
            await write(payload)
            if payload != last_sent:
                LOG.info("wrist left=%d right=%d", *payload)
            last_sent, sent_at = payload, now
        await sleep(0.025)


async def wrist_loop(args, monitor):
    publish = publish_levels if args.legacy else publish_integrated
    if args.no_ble:
        async def discard(_payload):
            return None
        await publish(monitor, discard)
        return

    from bleak import BleakClient, BleakScanner

    def matches(device, advertisement):
        if args.ble_address:
            return device.address.lower() == args.ble_address.lower()
        return (args.settings['ble_service'] in advertisement.service_uuids or
                BLE_NAME in (device.name, advertisement.local_name))

    while True:
        try:
            device = await BleakScanner.find_device_by_filter(matches, timeout=5)
            if device is None:
                LOG.warning("Wrist not found. Retrying.")
            else:
                async with BleakClient(device, timeout=8) as client:
                    monitor.ble_connected = True
                    LOG.info("Wrist connected")

                    async def write(payload):
                        await asyncio.wait_for(client.write_gatt_char(
                            args.ble_characteristic, payload,
                            response=not args.ble_no_response,
                        ), timeout=1)

                    await publish(monitor, write)
        except Exception as exc:
            LOG.warning("Wrist BLE retry: %s", exc)
        finally:
            monitor.ble_connected = False
        await asyncio.sleep(args.settings['ble_retry_s'])


async def write_camera_status(monitor, path, args):
    staging = path.with_suffix(".tmp")
    failure_logged = False
    while True:
        now = monotonic()
        status = monitor.camera_status(now)
        status.update(
            updated_at=now, wrist_enabled=not args.no_ble,
            cameras={} if args.radar_only else dict(args.cameras), mode=args.mode.upper(),
        )
        try:
            staging.write_text(json.dumps(status), encoding="utf-8")
            staging.replace(path)
            failure_logged = False
        except OSError as exc:
            if not failure_logged:
                LOG.warning("Dashboard status write failed: %s", exc)
                failure_logged = True
        await asyncio.sleep(.15)


async def camera_worker(args, url, side, status_path):
    script = Path(__file__).with_name("pi_camera_yolo.py")
    command = [sys.executable, "-X", "faulthandler", str(script),
               "--url", url, "--model", str(args.model), "--threads", str(args.threads),
               "--conf", str(args.conf), "--side", side,
               "--imgsz", str(args.settings['imgsz'])]
    if not args.legacy:
        command += ["--tracks", str(status_path.parent / f"{side}.tracks")]
    if args.custom_model:
        command += ["--custom-model", str(args.custom_model),
                    "--custom-conf", str(args.settings["custom_conf"]),
                    "--custom-imgsz", str(args.settings["custom_imgsz"])]
    if args.classes:
        command += ["--classes", *map(str, args.classes)]
    if not args.preview:
        command.append("--headless")
    else:
        command += ["--radar-status", str(status_path)]
    if args.dashboard_dir:
        command += ["--dashboard-frame", str(args.dashboard_dir / f"{side}.frame")]
    while True:
        child = await asyncio.create_subprocess_exec(*command)
        try:
            code = await child.wait()
        finally:
            if child.returncode is None:
                child.terminate()
                try:
                    await asyncio.wait_for(child.wait(), timeout=8)
                except asyncio.TimeoutError:
                    child.kill()
                    await child.wait()
        if code == 0:
            return
        LOG.error("Camera/YOLO exited (%s) for %s. Radar and BLE are still running.",
                  code, url)
        await asyncio.sleep(5)


async def run(args):
    loop = asyncio.get_running_loop()
    with TemporaryDirectory(prefix="rear-monitor-") as temporary:
        status_path = (args.dashboard_dir or Path(temporary)) / "status.json"
        monitor = (RadarMonitor(positive_approach=args.positive_approach, log_all=args.log_all)
                   if args.legacy else IntegratedMonitor(args, status_path.parent))
        transport, _ = await loop.create_datagram_endpoint(
            lambda: monitor, local_addr=(args.bind, args.port),
        )
        LOG.info("Listening for radar on %s:%d (%s)", args.bind, args.port, args.mode.upper())
        stop = asyncio.Event()
        loop.add_signal_handler(signal.SIGTERM, stop.set)
        try:
            async with asyncio.TaskGroup() as group:
                tasks = [group.create_task(wrist_loop(args, monitor))]
                if not args.legacy:
                    tasks.append(group.create_task(refresh_vision(monitor)))
                    if args.event_log:
                        tasks.append(group.create_task(flush_events(monitor, args.event_log)))
                if args.preview or args.dashboard_dir:
                    tasks.append(group.create_task(write_camera_status(monitor, status_path, args)))
                if not args.radar_only:
                    for side, url in args.cameras:
                        tasks.append(group.create_task(camera_worker(args, url, side, status_path)))
                await stop.wait()
                for task in tasks:
                    task.cancel()
        finally:
            loop.remove_signal_handler(signal.SIGTERM)
            transport.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--settings", type=Path, default=Path(__file__).with_name("settings.json"))
    parser.add_argument("--mode", choices=("production", "test", "simulation"), default="production")
    parser.add_argument("--legacy", action="store_true", help="Use previous two-byte wrist firmware")
    parser.add_argument("--bind", default="0.0.0.0")
    parser.add_argument("--port", type=int)
    parser.add_argument("--camera", action="append",
                        help="Override camera URL(s); defaults to left .2 and right .3")
    parser.add_argument("--model", type=Path)
    parser.add_argument("--base-only", action="store_true",
                        help="Run only the base detector")
    parser.add_argument("--classes", type=int, nargs="+")
    parser.add_argument("--conf", type=float)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--dashboard-dir", type=Path, default=os.getenv("REAR_DASHBOARD_DIR"),
                        help="Directory for the local dashboard's video and status files")
    parser.add_argument("--radar-only", action="store_true")
    parser.add_argument("--no-ble", action="store_true")
    parser.add_argument("--ble-address")
    parser.add_argument("--ble-characteristic", default=None)
    parser.add_argument("--ble-no-response", action="store_true")
    parser.add_argument("--positive-approach", action="store_true")
    parser.add_argument("--log-all", action="store_true")
    args = parser.parse_args()
    args.settings_path = args.settings.resolve()
    base = Path(__file__).resolve().parent
    try:
        defaults = json.loads((base / "settings.json").read_text())
        args.settings = defaults | json.loads(args.settings.read_text())
    except (OSError, ValueError, TypeError) as exc:
        parser.error(f"settings: {exc}")
    args.port = args.port if args.port is not None else args.settings["port"]
    args.conf = args.conf if args.conf is not None else args.settings["conf"]
    args.positive_approach = args.positive_approach or args.settings["positive_approach"]
    args.ble_characteristic = args.ble_characteristic or args.settings["ble_characteristic"]
    if args.mode == "simulation" and args.legacy:
        parser.error("simulation requires the integrated protocol")
    if args.mode == "test":
        args.log_all = True
    if args.mode == "simulation":
        args.no_ble = args.radar_only = True
        args.bind = "127.0.0.1"
    configured_log = args.settings["event_log"]
    args.event_log = base / configured_log if configured_log else None
    if args.mode == "simulation" and args.event_log:
        args.event_log = args.event_log.with_suffix(".simulation.jsonl")
    if args.model is None:
        configured_model = args.settings["model"]
        candidates = (Path.cwd() / "best.pt", base / "best.pt", base / "yolo26n.pt")
        args.model = (base / configured_model if configured_model else
                      next((path for path in candidates if path.is_file()), base / "yolo11n.pt"))
    custom_path = args.settings.get("custom_model")
    args.custom_model = base / custom_path if custom_path and not args.base_only else None
    if args.custom_model and not args.radar_only and not args.custom_model.is_file():
        parser.error(f"custom weights missing: {args.custom_model}; use --base-only if intended")
    if not args.radar_only and not args.model.is_file():
        parser.error("provide the existing YOLO model via --model or use --radar-only")
    if args.threads < 1 or not 1 <= args.port <= 65535:
        parser.error("invalid threads or UDP port")
    if not 0 < args.conf <= 1:
        parser.error("use a confidence between 0 and 1")
    try:
        args.cameras = (camera_sources(args.camera) if args.camera else
                        tuple(args.settings["cameras"].items()))
    except ValueError as exc:
        parser.error(str(exc))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.dashboard_dir:
        try:
            args.dashboard_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError as exc:
            LOG.warning("Dashboard unavailable: %s", exc)
            args.dashboard_dir = None
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        LOG.info("Stopped")


if __name__ == "__main__":
    main()
