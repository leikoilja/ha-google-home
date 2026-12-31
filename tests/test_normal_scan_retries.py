"""Tests for the retries of normal scans that need Home Assistant's own timing.

They run in simulated time; see speaker_home.py. The updates run every 30 seconds at half
past the second. The other tests of these retries are in test_bluetooth_retries.py.
"""

from datetime import timedelta

import pytest

from custom_components.google_home.bluetooth import BluetoothScanError

# The home fixture is imported for pytest, which finds it here by its name
# pylint: disable-next=unused-import
from .speaker_home import (
    BEDROOM,
    CHANGES,
    KITCHEN,
    QUICK,
    REFUSED,
    SHARING,
    Home,
    Reply,
    coordinator_of,
    fixture_home,  # noqa: F401
    reply,
    start_coverage_over,
    update_now,
)

pytestmark = pytest.mark.virtual_time


@pytest.mark.parametrize(
    ("answers", "after", "again"),
    [
        # The start after the read at 180.5 is refused at 180.56
        ([(180.5, [QUICK, REFUSED])], 180.6, 300.5),
        # Refused at 181.03, once the 90 seconds are over, so the next updates come a second
        # later
        ([(180.5, [QUICK, (0.5, REFUSED[1])])], 181.1, 271.5),
        # The results come at 181.5, but the scan covers no more than until 180.53. The start
        # after them is refused at 181.53.
        ([(180.5, [1.0, REFUSED])], 181.6, 301.5),
        # The read at 210.5 is refused, or it fails and the one at 240.5 is refused
        ([(210.5, [REFUSED])], 210.6, 330.5),
        ([(210.5, [BluetoothScanError("refused")]), (240.5, [REFUSED])], 240.6, 360.5),
        # The read at 210.5 completes the window, and the start after it is refused at 210.56.
        # So the pause is 30 seconds.
        ([(210.5, [QUICK, REFUSED])], 210.6, 270.5),
    ],
    ids=[
        "start at once",
        "start",
        "late results",
        "read",
        "read after an error",
        "fourth scan",
    ],
)
async def test_normal_window_needs_finished_scans(
    home: Home, answers: list[tuple[float, list[Reply]]], after: float, again: float
) -> None:
    """Forget an earlier 404 only once the normal scans that were read fill the window.

    An error at 90.6 lets coverage start over then, so the window lasts until 180.6. The
    read at 180.5 falls just short of that. The first 404 still counts then, so the pause is
    90 seconds.
    """
    home.radio.script[KITCHEN] = [REFUSED]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    await reply(home, 90.5, (0.1, BluetoothScanError("refused")))
    for at, replies in answers:
        await reply(home, at, *replies)
    await home.until(after)
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is True
    await home.until(400)
    assert home.radio.sent(KITCHEN, after)[0] == (again, 30)


@pytest.mark.parametrize("change", CHANGES)
async def test_normal_window_full_before_coverage_starts_over(
    home: Home, change: str
) -> None:
    """Forget an earlier 404 once a read fills the window, though coverage then is lost."""
    home.radio.script[KITCHEN] = [REFUSED]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    # As above, the read at 210.5 fills the window
    await reply(home, 90.5, (0.45, BluetoothScanError("refused")))
    await home.until(215)
    start_coverage_over(home, change)
    home.radio.script[KITCHEN] = [REFUSED]
    # Refused at 240.53, with a pause of 30 seconds. The second one would be 90.
    await home.until(400)
    assert home.radio.sent(KITCHEN, 215)[:2] == [(240.5, 30), (300.5, 30)]


@pytest.mark.usefixtures("two_speakers")
async def test_decisions_keep_limit(home: Home) -> None:
    """Stop after four retries that each worked for two scans, whatever else decides.

    A decision between two updates also counts a scan that wasn't read yet. The updates are
    34 seconds apart, as the bedroom doesn't answer, so a decision can come in between.
    """
    # Two scans work, and the results of the third are refused
    home.radio.script[KITCHEN] = [QUICK, QUICK, QUICK, QUICK, QUICK, REFUSED] * 20
    await home.start({**SHARING, "bluetooth_bermuda": False})
    await home.until(31)
    home.radio.offline.add(BEDROOM)
    covered = 0
    for now in range(32, 2400):
        await home.until(now)
        covered += home.covers(KITCHEN) is True
        coordinator_of(home).graph_changed()
    assert covered
    # Three scans in each of five attempts
    assert len([at for at, what in home.radio.sent(KITCHEN) if what == 30]) == 15
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is True


async def test_extra_updates_keep_limit(home: Home) -> None:
    """Stop after four retries that each worked for three scans of only 29 seconds."""
    # After the first refusal, the results of every fourth scan are refused
    home.radio.script[KITCHEN] = [REFUSED, *([QUICK] * 7 + [REFUSED]) * 20]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    coordinator_of(home).update_interval = timedelta(seconds=29)
    await home.until(3000)
    # One scan refused at once, and four in each of four retries
    assert len([at for at, what in home.radio.sent(KITCHEN) if what == 30]) == 17
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is True


async def test_partial_recoveries_keep_limit(home: Home) -> None:
    """Stop after four retries that each worked for just under 90 seconds.

    In each, a late error lets coverage start over 0.45 seconds after an update. Three scans
    follow, and the next start is refused right after the last of them was read.
    """
    late = (0.45, BluetoothScanError("refused"))
    attempt: list[Reply] = [QUICK, late, *[QUICK] * 6, REFUSED]
    home.radio.script[KITCHEN] = [REFUSED, *attempt * 30]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    await home.until(3600)
    # One scan refused at once, and five starts in each of four retries
    starts = [at for at, what in home.radio.sent(KITCHEN) if what == 30]
    assert (len(starts), starts[-1]) == (21, 1200.53)
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is True


async def test_normal_window_full_before_failed_read(home: Home) -> None:
    """Forget an earlier 404 once a read fills the window, though the next one fails."""
    home.radio.script[KITCHEN] = [REFUSED]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    # As above, the read at 210.5 fills the window
    await reply(home, 90.5, (0.45, BluetoothScanError("refused")))
    await reply(home, 240.5, BluetoothScanError("refused"), REFUSED)
    await home.until(400)
    # Refused at 240.53, with a pause of 30 seconds. The second one would be 90.
    assert home.radio.sent(KITCHEN, 240)[:3] == [
        (240.5, None),
        (240.5, 30),
        (300.5, 30),
    ]


async def test_normal_window_full_before_results_expire(home: Home) -> None:
    """Forget an earlier 404 once a read fills the window, though its results expire."""
    home.radio.script[KITCHEN] = [REFUSED]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    # As above, the read at 210.5 fills the window
    await reply(home, 90.5, (0.45, BluetoothScanError("refused")))
    # That update is the last one for five minutes, and its results count until 510.53
    await home.until(210)
    coordinator_of(home).update_interval = None
    await home.until(515)
    home.radio.script[KITCHEN] = [REFUSED]
    await update_now(home, more=True)
    await home.until(700)
    # Refused at 515.03, with a pause of 30 seconds. The second one would be 90.
    assert home.radio.sent(KITCHEN, 211)[:2] == [(515, None), (545.5, 30)]


async def test_no_retries_by_themselves_with_polling_off(home: Home) -> None:
    """Ask a speaker that refused at setup again only when the user refreshes."""
    home.hass.config_entries.async_update_entry(home.entry, pref_disable_polling=True)
    home.radio.delays[KITCHEN] = REFUSED
    await home.add_bermuda()
    await home.start()
    home.radio.delays.clear()
    # The pause of 30 seconds isn't over yet
    await home.until(20)
    await coordinator_of(home).async_refresh()
    await home.until(3600)
    assert home.radio.sent(KITCHEN) == [(0.5, 30)]
    for now in range(3600, 3750, 30):
        await home.until(now)
        await coordinator_of(home).async_refresh()
    assert home.radio.sent(KITCHEN, 1)[:2] == [(3600, 30), (3630, None)]
    assert {what for _, what in home.radio.sent(KITCHEN)} == {None, 30}
    assert home.status(KITCHEN)["not_sharing_because"] == "polling_off"
