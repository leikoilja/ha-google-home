"""Guess the room of a Bluetooth device by how strongly each speaker hears it.

Only the rule, without Home Assistant or timers. Times are monotonic, in seconds.
"""

from collections import deque
from collections.abc import Mapping, Sequence
from statistics import median
from typing import Literal

from .const import (
    BLUETOOTH_ROOM_LEAD,
    BLUETOOTH_ROOM_WINDOW,
    BLUETOOTH_RSSI_MIN_SCANS,
    BLUETOOTH_SHORT_SCAN,
)

# An area by its ID, or a speaker without an area by its device ID
type Place = tuple[Literal["area", "speaker"], str]


class RoomReadings:
    """How strongly one speaker heard one device in its latest scans."""

    def __init__(self) -> None:
        """Start without a reading."""
        # Start and strength in dBm. No more scans fit into the window.
        self._readings: deque[tuple[float, int]] = deque(
            maxlen=BLUETOOTH_ROOM_WINDOW // BLUETOOTH_SHORT_SCAN
        )
        self._last: int | None = None

    def add(self, start: float, rssi: int | None) -> None:
        """Add what a finished scan heard, or None.

        A speaker can report an old value again and again, so a repeated one counts once.
        """
        if rssi is not None and rssi != self._last:
            self._readings.append((start, rssi))
        self._last = rssi

    def recent(self, now: float) -> list[int]:
        """Return the readings from scans that started within the window."""
        return [
            rssi
            for start, rssi in self._readings
            if start > now - BLUETOOTH_ROOM_WINDOW
        ]

    def clear(self) -> None:
        """Drop the readings, but not what the last scan heard, which may repeat."""
        self._readings.clear()


def choose_place(
    readings: Mapping[str, Sequence[int]],
    places: Mapping[str, Place],
    held: Place | None,
) -> Place | None:
    """Return where a device probably is, from each speaker's recent readings.

    A place is as strong as its strongest speaker, by the median of its readings. The
    place held now needs fewer readings, and another one takes over only if it's clearly
    stronger. Two equally strong ones change nothing.
    """
    levels: dict[Place, float] = {}
    for speaker, values in readings.items():
        place = places[speaker]
        if len(values) >= (1 if place == held else BLUETOOTH_RSSI_MIN_SCANS):
            level = median(values)
            levels[place] = max(level, levels.get(place, level))
    if held not in levels:
        held = None
    needed = levels.pop(held) + BLUETOOTH_ROOM_LEAD if held is not None else None
    strongest = max(levels.values(), default=None)
    if strongest is None or (needed is not None and strongest < needed):
        return held
    winners = [place for place, level in levels.items() if level == strongest]
    return winners[0] if len(winners) == 1 else held
