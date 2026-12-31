"""Test the rule that guesses the room of a Bluetooth device."""

from collections.abc import Callable

import pytest

from custom_components.google_home.bluetooth_room import (
    Place,
    RoomReadings,
    choose_place,
)

KITCHEN: Place = ("area", "kitchen")
BEDROOM: Place = ("area", "bedroom")
HALL: Place = ("area", "hall")
# Speakers by name: two in the kitchen, such as a stereo pair, and two without an area
PLACES: dict[str, Place] = {
    "kitchen": KITCHEN,
    "kitchen 2": KITCHEN,
    "bedroom": BEDROOM,
    "hall": HALL,
    "loose": ("speaker", "loose"),
    "loose 2": ("speaker", "loose 2"),
}
LOOSE = PLACES["loose"]


def choose(readings: dict[str, list[int]], held: Place | None = None) -> Place | None:
    """Return the place chosen, which must not depend on the order of the speakers."""
    chosen = choose_place(readings, PLACES, held)
    assert choose_place(dict(reversed(readings.items())), PLACES, held) == chosen
    return chosen


@pytest.mark.parametrize(
    ("readings", "held", "chosen"),
    [
        # One reading doesn't choose a place, two do
        ({}, None, None),
        ({"kitchen": [-50]}, None, None),
        ({"kitchen": [-50, -52]}, None, KITCHEN),
        ({"kitchen": [-50, -52], "bedroom": [-40]}, None, KITCHEN),
        # One keeps it, none clears it, also if another place is there to take
        ({"kitchen": [-75]}, KITCHEN, KITCHEN),
        ({"kitchen": [-60], "bedroom": [-56, -56]}, KITCHEN, KITCHEN),
        ({"kitchen": []}, KITCHEN, None),
        ({"kitchen": [], "bedroom": [-79, -79]}, KITCHEN, BEDROOM),
        # The strongest one, however small its lead, if none is held
        ({"kitchen": [-60, -60], "bedroom": [-59, -59]}, None, BEDROOM),
        ({"kitchen": [], "bedroom": [-60, -60], "hall": [-59, -59]}, KITCHEN, HALL),
        # Against a held one, 5 dB: the medians here lead by 4, 4.5 and 5
        ({"kitchen": [-60, -60], "bedroom": [-56, -56]}, KITCHEN, KITCHEN),
        ({"kitchen": [-60, -60], "bedroom": [-55, -56]}, KITCHEN, KITCHEN),
        ({"kitchen": [-60, -60], "bedroom": [-55, -55]}, KITCHEN, BEDROOM),
        # A held one that is the strongest stays
        ({"kitchen": [-50, -50], "bedroom": [-60, -60]}, KITCHEN, KITCHEN),
        # One outlier switches nothing, on either side
        ({"kitchen": [-60, -60], "bedroom": [-62, -61, -30]}, KITCHEN, KITCHEN),
        ({"kitchen": [-60, -61, -80], "bedroom": [-62, -62]}, KITCHEN, KITCHEN),
        # An exact tie for the strongest chooses none, and takes over from none
        ({"kitchen": [-60, -60], "bedroom": [-60, -60]}, None, None),
        (
            {"kitchen": [-60, -60], "bedroom": [-61, -59], "hall": [-70, -70]},
            None,
            None,
        ),
        (
            {"kitchen": [-60, -60], "bedroom": [-70, -70], "hall": [-70, -70]},
            None,
            KITCHEN,
        ),
        (
            {"kitchen": [-50, -50], "bedroom": [-50, -50], "hall": [-75, -75]},
            HALL,
            HALL,
        ),
        (
            {"kitchen": [-50, -50], "bedroom": [-49, -49], "hall": [-75, -75]},
            HALL,
            BEDROOM,
        ),
        ({"kitchen": [-50, -50], "bedroom": [-50, -50], "hall": []}, HALL, None),
    ],
)
def test_choose_place(
    readings: dict[str, list[int]], held: Place | None, chosen: Place | None
) -> None:
    """Take the clearly strongest place that enough readings speak for."""
    assert choose(readings, held) == chosen


@pytest.mark.parametrize(
    ("readings", "held", "chosen"),
    [
        # An area is as strong as its strongest speaker
        (
            {"kitchen": [-70, -70], "kitchen 2": [-50, -50], "bedroom": [-60, -60]},
            None,
            KITCHEN,
        ),
        # One speaker's readings don't help another one of the same area to qualify
        (
            {"kitchen": [-40], "kitchen 2": [-75, -75], "bedroom": [-60, -60]},
            BEDROOM,
            BEDROOM,
        ),
        ({"kitchen": [-40], "kitchen 2": [-41]}, None, None),
        # In the held area, one reading is enough for each of them
        (
            {"kitchen": [-40], "kitchen 2": [-75, -75], "bedroom": [-60, -60]},
            KITCHEN,
            KITCHEN,
        ),
    ],
)
def test_speakers_of_one_area(
    readings: dict[str, list[int]], held: Place | None, chosen: Place | None
) -> None:
    """Judge each speaker by its own readings, and an area by its strongest speaker."""
    assert choose(readings, held) == chosen


@pytest.mark.parametrize(
    ("readings", "held", "chosen"),
    [
        ({"loose": [-50]}, None, None),
        ({"loose": [-50, -50], "kitchen": [-60, -60]}, None, LOOSE),
        # An area must then beat it, as any other place
        ({"loose": [-60, -60], "kitchen": [-56, -56]}, LOOSE, LOOSE),
        ({"loose": [-60, -60], "kitchen": [-55, -55]}, LOOSE, KITCHEN),
        # Two of them aren't one place
        ({"loose": [-50], "loose 2": [-51]}, None, None),
        ({"loose": [-60, -60], "loose 2": [-50]}, LOOSE, LOOSE),
        ({"loose": [-50, -50], "loose 2": [-50, -50]}, None, None),
    ],
)
def test_speakers_without_area(
    readings: dict[str, list[int]], held: Place | None, chosen: Place | None
) -> None:
    """Treat each speaker without an area as a place of its own."""
    assert choose(readings, held) == chosen


def test_speaker_named_like_an_area() -> None:
    """Don't take a speaker without an area for the area with the same ID."""
    places: dict[str, Place] = {"kitchen": ("speaker", "kitchen")}
    assert choose_place({"kitchen": [-50]}, places, KITCHEN) is None


@pytest.mark.parametrize(
    ("heard", "counted"),
    [
        ([-60, -61, -60], [-60, -61, -60]),
        # An old value that the speaker reports again
        ([-60, -60, -60], [-60]),
        ([-60, -61, -61, -61, -60], [-60, -61, -60]),
        # Once a scan didn't hear the device, the same value is a new one
        ([-60, None, -60], [-60, -60]),
        ([None, None], []),
    ],
)
def test_repeated_value_counts_once(
    heard: list[int | None], counted: list[int]
) -> None:
    """Add no reading for a value that the scan before showed too."""
    readings = RoomReadings()
    for index, rssi in enumerate(heard):
        readings.add(5.0 * index, rssi)
    assert readings.recent(5.0 * len(heard)) == counted


def test_readings_age_out() -> None:
    """Forget each reading 60 seconds after its scan started, however many there are."""
    readings = RoomReadings()
    for index in range(20):
        readings.add(5.0 * index, -60 - index)
    # The scans that started after 39.9, and after 40
    assert readings.recent(99.9) == [-60 - index for index in range(8, 20)]
    assert readings.recent(100) == [-60 - index for index in range(9, 20)]
    assert readings.recent(154.9) == [-79]
    assert readings.recent(155) == []


def test_cleared_readings() -> None:
    """Don't count an old value again that the speaker still reports after a clear."""
    readings = RoomReadings()
    readings.add(0, -60)
    readings.clear()
    assert readings.recent(1) == []
    readings.add(5, -60)
    assert readings.recent(6) == []
    readings.add(10, -61)
    assert readings.recent(11) == [-61]


def run(
    kitchen: Callable[[int], int | None], bedroom: Callable[[int], int | None]
) -> list[tuple[float, Place | None]]:
    """Return when the place changes in 5 minutes, and to what.

    Both speakers scan back to back for 5 seconds from 0 on, and hear at each scan's start
    what the functions return. The place is chosen as each scan ends.
    """
    speakers = {"kitchen": RoomReadings(), "bedroom": RoomReadings()}
    held: Place | None = None
    changes: list[tuple[float, Place | None]] = []
    for start in range(0, 300, 5):
        speakers["kitchen"].add(start, kitchen(start))
        speakers["bedroom"].add(start, bedroom(start))
        now = start + 5
        place = choose({name: row.recent(now) for name, row in speakers.items()}, held)
        if place != held:
            held = place
            changes.append((now, place))
    return changes


def silent(_start: int) -> None:
    """Hear nothing."""


def test_one_reading_and_its_repeats_choose_no_place() -> None:
    """Don't take a value that the speaker reports for a minute for several readings."""
    assert not run(lambda start: -50 if start < 60 else None, silent)


def test_move_away_from_a_speaker_that_repeats() -> None:
    """Show the new room 60 seconds after the last new reading in the old one."""
    changes = run(
        # -50 and -52 in turn until 35, and after the device left at 40, -52 for good
        lambda start: -50 if start < 40 and start % 10 == 0 else -52,
        lambda start: None if start < 40 else -70 - start % 10 // 5,
    )
    # Two readings by 10. The last new one is from the scan that started at 35.
    assert changes == [(10, KITCHEN), (95, BEDROOM)]


def test_known_weakness_of_a_steady_signal() -> None:
    """Show the wrong room if the near speaker always reports the same strength.

    That's the price for skipping values that a speaker repeats. The guide warns about it.
    """
    changes = run(
        lambda start: -46 if start == 0 else -45, lambda start: -70 - start % 10 // 5
    )
    # The kitchen's last new reading is from the scan that started at 5
    assert changes == [(10, KITCHEN), (65, BEDROOM)]
