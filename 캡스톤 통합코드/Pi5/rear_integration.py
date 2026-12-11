"""동일 방향 센서 연결, 위험 상태 및 손목 이벤트 프로토콜."""
from collections import deque
from dataclasses import asdict, dataclass
import math
import struct

SIDES = ("left", "right")
# 번호는 손목 펌웨어의 아이콘 인덱스와 같다.
OBJECTS = ("unknown", "person", "car", "bicycle", "motorcycle", "wheelchair",
           "bus", "truck", "scooter")
ALIASES = {"pedestrian": "person", "powered wheelchair": "wheelchair",
           "electric wheelchair": "wheelchair", "motorized wheelchair": "wheelchair",
           "electric scooter": "scooter", "e scooter": "scooter",
           "kick scooter": "scooter", "motorbike": "motorcycle"}


def object_kind(name):
    name = " ".join(name.lower().replace("_", " ").replace("-", " ").split())
    name = ALIASES.get(name, name)
    return name if name in OBJECTS else "unknown"


def iou(left, right):
    x1, y1 = max(left[0], right[0]), max(left[1], right[1])
    x2, y2 = min(left[2], right[2]), min(left[3], right[3])
    overlap = max(0, x2 - x1) * max(0, y2 - y1)
    left_area = (left[2] - left[0]) * (left[3] - left[1])
    right_area = (right[2] - right[0]) * (right[3] - right[1])
    return overlap / max(1, left_area + right_area - overlap)


class Tracker:
    """카메라별 짧은 누락을 허용하는 클래스·IoU 기반 추적."""
    def __init__(self):
        self.tracks = {}
        self.last_id = 0

    def update(self, detections, now):
        self.tracks = {key: item for key, item in self.tracks.items()
                       if now - item["last"] <= 1}
        available = set(self.tracks)
        results = []
        for detection in sorted(detections, key=lambda item: -item["conf"]):
            scores = [(iou(self.tracks[key]["box"], detection["box"]), key)
                      for key in available
                      if self.tracks[key]["kind"] == detection["kind"]]
            score, key = max(scores, default=(0, None))
            if score < .25:
                self.last_id += 1
                key = self.last_id
            else:
                available.remove(key)
            previous = self.tracks.get(key, {})
            item = dict(detection, track_id=key, first=previous.get("first", now),
                        hits=previous.get("hits", 0) + 1, last=now)
            self.tracks[key] = item
            results.append(item)
        return results


@dataclass
class Risk:
    received: float
    level: int = 0
    state: str = "SAFE"
    reason: str = "SAFE"
    distance: float | None = None
    filtered: float | None = None
    approach: float | None = None
    ttc: float | None = None
    track_id: int = 0
    kind: str = "unknown"
    confidence: float | None = None
    valid: bool = True
    evidence_count: int = 0
    samples_hz: float | None = None


class Integration:
    def __init__(self, settings):
        self.config = settings
        self.history = {side: deque(maxlen=160) for side in SIDES}
        self.risks = {}
        self.last_alert = {}
        self.last_event = float("-inf")
        self.event_id = 0
        self.message_id = 0
        self.events = deque(maxlen=512)
        self.last_state = {}
        self.missing_since = {}
        self.last_rise = {}
        self.pending_jump = {}

    def observe(self, reading, now, vision=None):
        side = reading.side
        config = self.config
        history = self.history[side]
        previous = self.risks.get(side)
        if previous and now - previous.received >= config["stale_s"]:
            history.clear()
            self.last_alert.pop(side, None)
            self.pending_jump.pop(side, None)
        if not reading.detected:
            start = self.missing_since.setdefault(side, now)
            if now - start >= config["stale_s"]:
                history.clear()
                self.last_alert.pop(side, None)
                self.pending_jump.pop(side, None)
            risk = Risk(now, state="LOST", reason="STALE_DATA" if not reading.valid else "SAFE",
                        valid=reading.valid)
            self.risks[side] = risk
            return risk
        self.missing_since.pop(side, None)
        # 급격한 점프는 두 연속 샘플이 새 거리를 뒷받침할 때만 채택한다.
        if history and abs(history[-1][1] - reading.distance) > max(
                0.55, 22 * (now - history[-1][0])):
            pending = self.pending_jump.get(side)
            self.pending_jump[side] = (now, reading.distance)
            if (pending is None or now - pending[0] > config["stale_s"]
                    or abs(pending[1] - reading.distance) > .55):
                return previous
            history.clear()
        self.pending_jump.pop(side, None)
        if abs(reading.speed) > 35:
            return previous
        history.append((now, reading.distance))
        while now - history[0][0] > config["window_s"]:
            history.popleft()
        elapsed = now - history[0][0]
        distances = [item[1] for item in history]
        recent = distances[-5:]
        filtered = sum(recent) / len(recent)
        approach = -reading.speed
        trend = (distances[0] - distances[-1]) / elapsed if elapsed >= .30 else None
        if trend is not None and approach < config["min_approach"] <= trend <= 20:
            approach = trend
        elif trend is not None and trend < -config["min_approach"] < approach:
            approach = trend

        # C4001은 각도를 제공하지 않는다. 여러 후보가 있으면 UNKNOWN을 유지한다.
        candidates = vision.get("tracks", []) if vision and (
            abs(now - vision["captured"]) <= config["fusion_s"]) else []
        track = candidates[0] if len(candidates) == 1 and candidates[0]["hits"] >= 2 else {}
        kind = track.get("kind", "unknown")
        threshold = config["object_thresholds"].get(kind, {})
        minimum = threshold.get("min_approach", config["min_approach"])
        distance_limits = threshold.get("distance", config["risk_distance"])
        ttc_limits = threshold.get("ttc", config["risk_ttc"])
        ttc = filtered / approach if approach >= minimum else None
        level, state, reason = 0, "SAFE", "SAFE"
        stable = (elapsed >= config["window_s"] * .8
                  and max(distances) - min(distances) <= config["stable_range"]
                  and abs(approach) < minimum)
        if approach <= -minimum:
            state = reason = "RECEDING"
        elif stable:
            state, reason = "STABLE", "STABLE_DISTANCE"
        elif ttc is not None:
            state = "APPROACHING"
            if len(history) >= 2:
                for index in range(2, -1, -1):
                    if reading.distance <= distance_limits[index] or ttc <= ttc_limits[index]:
                        level = index + 1
                        break
            else:
                reason = "LOW_CONFIDENCE"
        if (state == "STABLE" or abs(approach) < minimum) and (
                reading.distance <= distance_limits[-1] and previous and previous.level):
            level = previous.level
            state, reason = "STABLE", "STABLE_DISTANCE"
        if state == "STABLE" and previous and previous.state == "STABLE" and previous.level:
            level = previous.level if reading.distance <= distance_limits[-1] else 0
        if previous and level > previous.level:
            self.last_rise[side] = now
        if (previous and ttc is not None and level < previous.level
                and now - self.last_rise.get(side, now) < config["hold_s"]):
            level = previous.level
        if level and state != "STABLE":
            state = ("SAFE", "CAUTION", "WARNING", "DANGER")[level]
        if not level and state in {"SAFE", "RECEDING", "STABLE"}:
            self.last_alert.pop(side, None)
        risk = Risk(now, level, state, reason, reading.distance, filtered, approach,
                    ttc, track.get("track_id", 0), kind, track.get("conf"), True,
                    len(history), (len(history) - 1) / elapsed if elapsed > 0 else None)
        self.risks[side] = risk
        return risk

    def current(self, side, now):
        risk = self.risks.get(side)
        if risk and 0 <= now - risk.received < self.config["stale_s"]:
            return risk
        return Risk(now, state="LOST", reason="STALE_DATA", valid=False)

    def eligible(self, side, risk):
        if not risk.level or risk.state == "STABLE":
            return False
        old = self.last_alert.get(side)
        if old is None:
            return True
        cfg = self.config
        return (risk.level > old.level
                or old.distance - risk.distance >= cfg["realert_distance"]
                or risk.approach - old.approach >= cfg["realert_speed"]
                or (old.ttc is not None and risk.ttc is not None
                    and old.ttc - risk.ttc >= cfg["realert_ttc"]))

    def payload(self, now, *, allow_events=True):
        risks = [self.current(side, now) for side in SIDES]
        can_fire = now >= self.last_event + self.config["cooldown_s"]
        eligible = [self.eligible(side, risk) for side, risk in zip(SIDES, risks)]
        event = bool(allow_events and can_fire and any(eligible))
        pulses = [0, 0]
        if event:
            self.last_event = now
            self.event_id = self.event_id % 65535 + 1
        for index, (side, risk) in enumerate(zip(SIDES, risks)):
            reason = risk.reason
            if event and eligible[index]:
                pulses[index] = risk.level
                self.last_alert[side] = risk
                reason = "ALERT"
            elif risk.level and risk.state != "STABLE":
                reason = ("BLE_OFFLINE" if not allow_events else "COOLDOWN"
                          if eligible[index] and not can_fire else "SAME_OBJECT")
            state = (risk.level, reason, risk.kind)
            if (risk.level or self.last_state.get(side, (0,))[0]) and (
                    state != self.last_state.get(side) or pulses[index]):
                self.events.append(dict(asdict(risk), side=side, reason=reason,
                                        event_id=self.event_id if pulses[index] else None,
                                        decision_at=now))
            self.last_state[side] = state
        focus = min(risks, key=lambda risk: (-risk.level, risk.ttc or math.inf))
        self.message_id = (self.message_id + 1) % 65536
        flags = int(event) | (int(not can_fire or event) << 1)
        return struct.pack("<BHHBBBBBBHH", 0xA1, self.message_id, self.event_id,
                           risks[0].level, risks[1].level, *pulses,
                           OBJECTS.index(focus.kind), flags, focus.track_id & 65535, 1200)
