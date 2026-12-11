"""SFR-007/009 for the Pi radar path. No camera, network or BLE dependencies."""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class AlertDecision:
    live_level: int
    danger_event: bool
    quiet_after_danger: bool = False


@dataclass
class _Track:
    last_seen: float
    previous_distance: float | None
    alerted: bool = False


class RadarAlertPolicy:
    """Call once per fresh, validated radar sample, on one thread or event loop."""

    def __init__(
        self,
        *,
        danger_level: int,
        danger_distance_m: float,
        speed_deadband_mps: float = 0.2,
        track_timeout_s: float = 1.5,
        cooldown_s: float = 5.0,
    ) -> None:
        self.danger_level = danger_level
        self.danger_distance_m = danger_distance_m
        self.speed_deadband_mps = speed_deadband_mps
        self.track_timeout_s = track_timeout_s
        self.cooldown_s = cooldown_s
        self._tracks: dict[tuple[str, str], _Track] = {}
        self._last_untracked_alert: dict[tuple[str, str | None], float] = {}

    def observe(
        self,
        *,
        module: str,
        now: float,
        detected: bool,
        base_level: int = 0,
        distance_m: float | None = None,
        radial_mps: float | None = None,
        track_id: str | None = None,
        same_travel_direction: bool | None = None,
        matched_object_type: str | None = None,
    ) -> AlertDecision:
        """Use Pi monotonic time and a radial speed that is negative on approach."""
        expired = [
            key for key, track in self._tracks.items()
            if now - track.last_seen >= self.track_timeout_s
        ]
        for key in expired:
            del self._tracks[key]

        if not detected:
            for (side, _), track in self._tracks.items():
                if side == module:
                    track.previous_distance = None
            return AlertDecision(0, False)

        track = None
        if track_id:
            key = (module, track_id)
            track = self._tracks.get(key)
            if track is None:
                track = self._tracks[key] = _Track(now, None)

        live_level = base_level
        if track is not None:
            previous = track.previous_distance
            if (
                0 < base_level < self.danger_level
                and same_travel_direction is True
                and distance_m is not None
                and radial_mps is not None
                and previous is not None
                and isfinite(distance_m)
                and isfinite(radial_mps)
                and isfinite(previous)
                and distance_m > self.danger_distance_m
                and 0 < previous <= distance_m
                and radial_mps >= -self.speed_deadband_mps
            ):
                live_level = 0
            track.last_seen = now
            track.previous_distance = distance_m

            if live_level == 0:
                track.alerted = False
            if live_level >= self.danger_level and not track.alerted:
                track.alerted = True
                return AlertDecision(live_level, True)
            return AlertDecision(live_level, False, track.alerted)

        if live_level < self.danger_level:
            return AlertDecision(live_level, False)

        # The UDP sender reports a sensor and a measurement, but no target ID.
        # Use a class only when it has been associated with this radar target.
        fallback_key = (module, matched_object_type)
        last_alert = self._last_untracked_alert.get(fallback_key)
        if last_alert is not None and now < last_alert + self.cooldown_s:
            return AlertDecision(live_level, False, True)
        self._last_untracked_alert[fallback_key] = now
        return AlertDecision(live_level, True)


@dataclass
class _WristState:
    decision: AlertDecision
    last_seen: float
    pending_level: int = 0
    pulse_level: int = 0
    pulse_until: float = 0.0
    low_until: float = 0.0
    last_output: int = 0


class WristLevels:
    """Map alert events to level commands for a level-driven wrist receiver.

    Call level() from the existing BLE send loop, then encode the returned level
    using the existing UUID, payload and write options. The loop needs to send
    level 0 and tick even when no radar packet arrives. One target per module.
    """

    def __init__(self, *, pulse_s: float, low_s: float, stale_s: float) -> None:
        self.pulse_s = pulse_s
        self.low_s = low_s
        self.stale_s = stale_s
        self._modules: dict[str, _WristState] = {}

    def update(self, module: str, decision: AlertDecision, now: float) -> None:
        state = self._modules.get(module)
        if state is None:
            state = self._modules[module] = _WristState(decision, now)
        state.decision = decision
        state.last_seen = now
        if decision.live_level == 0:
            state.pending_level = 0
            state.pulse_level = 0
        elif decision.danger_event:
            state.pending_level = decision.live_level

    def level(self, module: str, now: float) -> int:
        state = self._modules.get(module)
        if state is None:
            return 0
        if now >= state.last_seen + self.stale_s:
            state.pending_level = 0
            state.pulse_level = 0
            output = 0
        elif state.pending_level and state.last_output == state.pending_level:
            # A new episode needs a new edge even if its level is identical.
            state.pulse_level = 0
            state.low_until = now + self.low_s
            output = 0
        elif now < state.low_until:
            output = 0
        elif state.pending_level:
            state.pulse_level = state.pending_level
            state.pending_level = 0
            state.pulse_until = now + self.pulse_s
            output = state.pulse_level
        elif state.pulse_level and now < state.pulse_until:
            output = state.pulse_level
        elif state.decision.quiet_after_danger or state.decision.danger_event:
            output = 0
        else:
            output = state.decision.live_level
        state.last_output = output
        return output
