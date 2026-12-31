"""Tests for asking a speaker again after it answered a normal scan with 404.

They use the fake speakers and clock of test_bluetooth.py, so each update is instant and
runs exactly when a test says. The tests that need Home Assistant's own timing are in
test_normal_scan_retries.py, and those of the retries of short scans in
test_short_scan_retries.py.
"""

# The late replies are told apart by the count that they must not change
# ruff: noqa: SLF001

from unittest.mock import patch

import pytest

from custom_components.google_home.bluetooth import (
    BluetoothScanner,
    BluetoothScanUnsupported,
    TrackerState,
)
from custom_components.google_home.bluetooth_storage import BluetoothHistory

# pylint: disable=protected-access
from . import test_bluetooth_storage
from .test_bluetooth import (
    BLUETOOTH,
    HOME,
    IRK,
    NOT_HOME,
    UNAVAILABLE,
    UNKNOWN,
    Speakers,
    faked,
    heard,
    make_scanner,
    rpa,
    states,
    update,
)
from .test_bluetooth_storage import owned_scans, scanner_for

fixture_evidence = test_bluetooth_storage.fixture_evidence

PHONE_HEARD = [heard(rpa(IRK))]


def requests(
    scanner: BluetoothScanner,
    speakers: Speakers,
    times: range,
    speaker: str = "kitchen",
) -> list[int]:
    """Run updates at these times and return those of a speaker's requests."""
    sent: list[int] = []
    for now in times:
        speakers.asked.clear()
        update(scanner, speakers, now)
        sent += [now] * speakers.asked.count(speaker)
    return sent


def participating(
    scanner: BluetoothScanner, speakers: Speakers, now: float, speaker: str = "kitchen"
) -> object:
    """Return whether a speaker counts for away."""
    with faked(speakers, lambda: now):
        return scanner.diagnostics()[speaker]["participating"]


def test_starts_refused() -> None:
    """Ask a speaker that always answers 404 four more times, and never show away.

    The pauses are 30, 90, 180 and 300 seconds.
    """
    speakers = Speakers("Kitchen")
    speakers.unsupported.add("kitchen")
    scanner = make_scanner(speakers)

    for now in range(0, 3600, 30):
        speakers.asked.clear()
        assert update(scanner, speakers, now) == UNKNOWN
        assert bool(speakers.asked) is (now in {0, 30, 120, 300, 600})
        assert len(speakers.asked) <= 1


def test_reads_refused() -> None:
    """Give up as well on a speaker that starts scans but answers 404 to every read.

    Each pause counts from the 404 to the read, and a start comes first after it.
    """
    speakers = Speakers("Kitchen")
    speakers.unsupported_read.add("kitchen")
    scanner = make_scanner(speakers)

    sent = requests(scanner, speakers, range(0, 3600, 30))

    assert sent == [0, 30, 60, 90, 180, 210, 390, 420, 720, 750]
    assert not participating(scanner, speakers, 3600)


def refused_after_hearing(speakers: Speakers) -> BluetoothScanner:
    """Let the kitchen hear the phone until the scan that starts at 30, then refuse at 90."""
    speakers.results["kitchen"] = PHONE_HEARD
    scanner = make_scanner(speakers)
    assert states(scanner, speakers, range(0, 90, 30)) == [UNKNOWN, HOME, HOME]
    speakers.unsupported.add("kitchen")
    return scanner


def test_refusing_speaker_does_not_delay_away() -> None:
    """Drop a speaker at its first 404, so that another one confirms away on time."""
    speakers = Speakers("Kitchen", "Bedroom")
    scanner = refused_after_hearing(speakers)

    assert update(scanner, speakers, 90) == HOME
    assert not participating(scanner, speakers, 90)
    assert states(scanner, speakers, range(120, 900, 30)) == [NOT_HOME] * 26


def test_recovered_speaker_hears_the_phone() -> None:
    """Use a speaker again that recovers, starting with a new scan and without a reload."""
    speakers = Speakers("Kitchen", "Bedroom")
    scanner = refused_after_hearing(speakers)
    # It refuses again at 120, so the next retry is at 210
    assert states(scanner, speakers, range(90, 210, 30))[-1] == NOT_HOME
    speakers.unsupported.clear()
    speakers.starts.clear()
    speakers.reads.clear()

    assert update(scanner, speakers, 210) == NOT_HOME
    assert ("kitchen" in speakers.starts, "kitchen" in speakers.reads) == (True, False)
    assert update(scanner, speakers, 240) == HOME


def test_only_speaker_refuses() -> None:
    """Keep home for 5 minutes from its confirmation at 60, then show unavailable."""
    speakers = Speakers("Kitchen")
    scanner = refused_after_hearing(speakers)

    assert states(scanner, speakers, range(90, 360, 30)) == [HOME] * 9
    assert states(scanner, speakers, range(360, 1200, 30)) == [UNAVAILABLE] * 28


@pytest.mark.parametrize(
    ("refused", "again"),
    [
        # After one good scan, the second pause of 90 seconds follows the first
        (90, 180),
        # The scans since 30 are one update short of the window
        (120, 210),
        # They covered it at 120, so this is a first refusal again
        (150, 180),
    ],
)
def test_count_starts_over_after_full_window(refused: int, again: int) -> None:
    """Forget earlier 404s only once the speaker covered the whole window since."""
    speakers = Speakers("Kitchen")
    speakers.unsupported.add("kitchen")
    scanner = make_scanner(speakers)
    update(scanner, speakers, 0)
    speakers.unsupported.clear()
    # It starts a scan at 30, and answers from then on
    states(scanner, speakers, range(30, refused, 30))
    speakers.unsupported.add("kitchen")

    assert requests(scanner, speakers, range(refused, again + 1, 30)) == [
        refused,
        again,
    ]


def test_other_errors_are_not_counted() -> None:
    """Ask at every update while a speaker doesn't answer, and count only its 404s."""
    speakers = Speakers("Kitchen")
    speakers.unsupported.add("kitchen")
    scanner = make_scanner(speakers)
    assert requests(scanner, speakers, range(0, 30, 30)) == [0]
    speakers.unsupported.clear()
    speakers.failing.add("kitchen")
    assert requests(scanner, speakers, range(30, 120, 30)) == [30, 60, 90]
    speakers.failing.clear()
    speakers.unsupported.add("kitchen")

    # The second pause of 90 seconds, then the third of 180
    assert requests(scanner, speakers, range(120, 420, 30)) == [120, 210, 390]


@pytest.mark.parametrize("change", ["disabled", "removed"])
def test_not_asked_while_left_out_otherwise(change: str) -> None:
    """Don't retry a speaker while it's disabled or Google no longer lists it."""
    speakers = Speakers("Kitchen")
    speakers.unsupported.add("kitchen")
    scanner = make_scanner(speakers)
    update(scanner, speakers, 0)

    if change == "disabled":
        with patch(f"{BLUETOOTH}.async_device_disabled", return_value=True):
            assert requests(scanner, speakers, range(30, 300, 30)) == []
    else:
        scanner._account.client.bluetooth_source_ids = set()
        assert requests(scanner, speakers, range(30, 300, 30)) == []
        scanner._account.client.bluetooth_source_ids = {"kitchen"}

    # Back, it goes on with the second pause of 90 seconds
    assert requests(scanner, speakers, range(300, 420, 30)) == [300, 390]


@pytest.mark.parametrize(
    ("last_heard", "expected"),
    [
        # Away is due at 210, when the kitchen has only started a scan
        (120, {210: NOT_HOME, 240: NOT_HOME}),
        # Away is due at 240, when the kitchen counts again, so it must cover from 210
        (150, {210: HOME, 240: HOME, 270: HOME, 300: NOT_HOME}),
    ],
)
def test_returning_speaker_must_cover(
    last_heard: int, expected: dict[int, TrackerState]
) -> None:
    """Wait for a speaker's full window once it returned results, not once it's asked.

    The bedroom hears the phone up to its scan that starts at last_heard. The kitchen
    refuses at 90 and 120, and hears nothing when it's back at 210.
    """
    speakers = Speakers("Kitchen", "Bedroom")
    scanner = make_scanner(speakers)
    speakers.results["bedroom"] = PHONE_HEARD
    states(scanner, speakers, range(0, 90, 30))
    speakers.unsupported.add("kitchen")
    states(scanner, speakers, range(90, 150, 30))
    speakers.unsupported.clear()
    states(scanner, speakers, range(150, last_heard + 31, 30))
    speakers.results.clear()
    states(scanner, speakers, range(last_heard + 60, 210, 30))

    assert {now: update(scanner, speakers, now) for now in expected} == expected


@pytest.mark.parametrize("change", ["unload", "clock reset"])
async def test_late_404_to_a_retry(
    evidence: tuple[BluetoothHistory, list[float]], change: str
) -> None:
    """Don't count a 404 that comes after the entry unloaded or the clock was reset."""
    history, now = evidence
    speakers = Speakers("A")
    speakers.unsupported.add("a")
    scanner = scanner_for(history, speakers)

    async def late(_session: object, _device: object) -> None:
        if change == "unload":
            scanner.retire()
        else:
            history.generation += 1
            scanner.reset_clock()
        raise BluetoothScanUnsupported("404")

    with owned_scans(speakers):
        await scanner.async_update()
        now[0] = 30
        with patch(
            f"{BLUETOOTH}.async_start_bluetooth_scan", side_effect=late
        ) as start:
            await scanner.async_update()
        start.assert_called_once()
        assert scanner._refused["a"].used == 0
        # No pause began, so the next update asks the speaker, but none after an unload
        speakers.asked.clear()
        now[0] = 60
        await scanner.async_update()
    assert speakers.asked == ([] if change == "unload" else ["a"])
