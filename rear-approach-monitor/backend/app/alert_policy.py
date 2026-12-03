"""Alert decisions shared by the backend and the hardware-free tests."""

from __future__ import annotations

from math import isfinite


def is_same_direction_nonclosing(
    *,
    same_travel_direction: bool | None,
    distance: float | None,
    previous_distance: float | None,
    relative_speed: float | None,
    danger_distance: float,
    speed_deadband: float,
) -> bool:
    """SFR-007: Ignore a possible approach only with confirmed nonclosing motion."""
    if same_travel_direction is not True:
        return False
    if distance is None or previous_distance is None or relative_speed is None:
        return False
    if not all(isfinite(value) for value in (distance, previous_distance, relative_speed)):
        return False
    return (
        distance > danger_distance
        and 0.0 < previous_distance <= distance
        and relative_speed >= -speed_deadband
    )


class DangerAlerts:
    """SFR-009: Send one alert for each tracked object during a danger episode."""

    def __init__(self) -> None:
        self._active: set[tuple[str, str]] = set()
        self._last_untracked: dict[tuple[str, str], float] = {}

    def should_send(
        self,
        *,
        module: str,
        track_id: str | None,
        object_type: str,
        now: float,
        cooldown: float,
    ) -> bool:
        if track_id:
            key = (module, track_id)
            if key in self._active:
                return False
            self._active.add(key)
            return True

        # Module and class cannot identify one specific object indefinitely.
        key = (module, object_type)
        last = self._last_untracked.get(key)
        if last is not None and now - last < cooldown:
            return False
        self._last_untracked[key] = now
        return True

    def end_episode(self, key: tuple[str, str]) -> None:
        self._active.discard(key)

    def reset(self) -> None:
        self._active.clear()
        self._last_untracked.clear()
