"""Test how diagnostics count the speakers' short scans, in a simulated home.

The home is set up at 0.5 seconds. From then on, each speaker is checked every 5 seconds.
A normal scan runs until 30.5, so the checks from 5.5 to 30.5 find one, and the later ones
short scans. They cover the presence window from the check at 125.5 on.
"""

from datetime import datetime
from unittest.mock import Mock

import pytest

from custom_components.google_home.bluetooth import BluetoothScanError
from custom_components.google_home.const import DOMAIN, FETCH_DEVICES_INTERVAL

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
from homeassistant.helpers import device_registry as dr

from .conftest import bedroom_speaker, kitchen_speaker

# The home fixture is imported for pytest, which finds it here by its name
# pylint: disable-next=unused-import
from .speaker_home import (
    BEDROOM,
    KITCHEN,
    QUICK,
    REFUSED,
    SHORT,
    SILENT,
    TRACKING,
    WALL,
    Home,
    coordinator_of,
    fixture_home,  # noqa: F401
    reply,
)
from .test_coordinators import runtime
from .test_missing_devices import found
from .virtual_time import VirtualTimeLoop

# pylint: enable=wrong-import-order

pytestmark = pytest.mark.virtual_time


def checks(home: Home, speaker: str) -> tuple[object, ...]:
    """Return a speaker's checks: short scans, enough listening, normal scans and none."""
    status = home.status(speaker)
    kinds = status["checks"]
    assert isinstance(kinds, dict)
    return (
        kinds["short_scans"],
        status["checks_with_enough_listening"],
        kinds["normal_scans"],
        kinds["not_scanning"],
    )


async def test_healthy_speaker(home: Home) -> None:
    """Count a check every 5 seconds, and each request for a short scan."""
    await home.start()
    await home.until(300.6)
    # 60 checks by 300.5, of which 6 find the normal scan. 36 of the others are from 125.5 on.
    assert checks(home, KITCHEN) == (54, 36, 6, 0)
    status = home.status(KITCHEN)
    # A scan every 5.06 seconds from 30.53 on: 54 starts, and all but the last one read
    assert status["requests"] == 107
    assert status["failed_requests"] == {}
    since = datetime.fromisoformat(str(status["counting_since"]))
    assert since.timestamp() == WALL + 0.5


async def test_failed_requests(home: Home) -> None:
    """Count each failure once, by its reason, and the requests that a retry sends."""
    await home.start()
    await home.until(130)
    home.radio.script[KITCHEN] = [
        QUICK,
        # Two starts, a read, the next one's read, and then a start that ends them
        BluetoothScanError("busy", "503"),
        BluetoothScanError("busy", "503"),
        QUICK,
        SILENT,
        QUICK,
        BluetoothScanError("no list", "invalid_reply"),
        REFUSED,
    ]
    home.radio.delays[KITCHEN, SHORT] = REFUSED
    await home.until(150)
    status = home.status(KITCHEN)
    assert status["running"] is False
    assert status["failed_requests"] == {
        "503": 2,
        "no_answer": 1,
        "invalid_reply": 1,
        "404": 1,
    }
    # All that the speaker got after the first normal scan, before it started the next one
    sent = [what for _, what in home.radio.sent(KITCHEN, 30.52)]
    assert status["requests"] == sent.index(30)
    # The first retry comes once normal scans cover 90 seconds again, and is refused too
    await home.until(300)
    retried = home.status(KITCHEN)
    assert retried["requests"] == sent.index(30) + 1
    assert retried["failed_requests"] == {**status["failed_requests"], "404": 2}


async def test_speaker_on_normal_scans(home: Home) -> None:
    """Count normal scans as such, also while they fail or a retry runs."""
    home.radio.delays[KITCHEN, SHORT] = REFUSED
    await home.start()
    # A little quicker, so that the update at 150.5 surely comes 90 seconds after this scan
    # and tries a short one, which the check at 155.5 finds
    await reply(home, 60.5, 0.02)
    await reply(home, 150.5, QUICK, QUICK, SILENT)
    await home.until(200)
    assert (150.53, SHORT) in home.radio.sent(KITCHEN)
    assert (155.56, None) in home.radio.sent(KITCHEN)
    home.radio.offline.add(KITCHEN)
    await home.until(400.6)
    assert checks(home, KITCHEN) == (0, 0, 80, 0)


async def test_check_while_the_normal_scan_after_a_404_starts(home: Home) -> None:
    """Count it as a normal scan, though the speaker listened enough until just now."""
    await home.start()
    await home.until(136)
    # 27 checks: 6, then 21, of which the last 3 are from 125.5 on
    assert checks(home, KITCHEN) == (21, 3, 6, 0)
    # After one more result, it refuses the scan at 136.79. It doesn't answer the request for
    # a normal one, which ends at 140.79.
    home.radio.script[KITCHEN] = [QUICK, REFUSED]
    home.radio.delays[KITCHEN, 30] = SILENT
    await home.until(140.6)
    status = home.status(KITCHEN)
    assert status["running"] is False
    # The 17 scans from 50.77 to 131.73, and the end of the one before, from 50.6 to 50.74
    assert status["listened_in_presence_window"] == 85.1
    assert checks(home, KITCHEN) == (21, 3, 7, 0)


async def test_check_while_all_speakers_return_to_normal_scans(home: Home) -> None:
    """Count a speaker as on normal scans once its last short one is over."""
    # Too slow to listen for 75 of 90 seconds, so the update at 362.5 ends short scans
    home.radio.delays[KITCHEN] = 0.6
    await home.start()
    await home.until(366)
    # 73 checks: 6, then 67
    assert checks(home, KITCHEN) == (67, 0, 6, 0)
    # The scan that was open is read until 366.9, and the normal one gets no answer until 370.9
    home.radio.delays[KITCHEN, 30] = SILENT
    await home.until(370.6)
    assert home.status(KITCHEN)["not_running_because"] == "away_not_confirmed"
    assert checks(home, KITCHEN) == (67, 0, 7, 0)


@pytest.mark.usefixtures("two_speakers")
async def test_speaker_that_google_drops(home: Home, google: Mock, clock: Mock) -> None:
    """Keep counting a speaker that is gone, or it would look healthy for good."""
    await home.start()
    await home.until(1800.6)
    # 360 checks: 6, then 354, of which 336 from 125.5 on
    assert checks(home, KITCHEN) == (354, 336, 6, 0)
    assert home.scanner.diagnostics()[KITCHEN]["listed"] is True
    google.return_value = [bedroom_speaker()]
    clock.return_value = FETCH_DEVICES_INTERVAL
    await runtime(home.entry).account.async_refresh()
    await home.until(3600.6)
    assert checks(home, KITCHEN) == (354, 336, 6, 360)
    diagnostics = home.scanner.diagnostics()[KITCHEN]
    assert diagnostics["listed"] is False
    assert diagnostics["participating"] is False
    assert home.status(KITCHEN)["not_running_because"] == "not_scanning"
    assert checks(home, BEDROOM) == (714, 696, 6, 0)


async def test_speakers_that_never_scan(home: Home, google: Mock) -> None:
    """Count a listed speaker that never answers or has no address, but no excluded one."""
    google.return_value = [
        kitchen_speaker(),
        bedroom_speaker(),
        found("office", None, name="Office"),
    ]
    home.radio.offline.add(KITCHEN)
    await home.start({**TRACKING, "bluetooth_excluded_speakers": [BEDROOM]})
    await home.until(100.6)
    assert checks(home, KITCHEN) == (0, 0, 20, 0)
    assert home.status(KITCHEN)["requests"] == 0
    assert checks(home, "office") == (0, 0, 0, 20)
    assert checks(home, BEDROOM) == (0, 0, 0, 0)


async def test_disabled_speaker(home: Home) -> None:
    """Keep counting a speaker that the user disables after it was seen."""
    await home.start()
    await home.until(200.6)
    assert checks(home, KITCHEN) == (34, 16, 6, 0)
    devices = dr.async_get(home.hass)
    device = devices.async_get_device_by_identifier(
        (DOMAIN, KITCHEN), home.entry.entry_id
    )
    assert device is not None
    devices.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.USER)
    await home.until(300.6)
    short, enough, normal, none = checks(home, KITCHEN)
    assert (short, enough) == (34, 16)
    # 20 more checks. The update at 210.5 takes the speaker out.
    assert (normal, none) in {(7, 19), (8, 18)}


async def test_only_the_timer_counts(home: Home) -> None:
    """Add no check for a refresh or a callback, and none for time that was missed."""
    await home.start()
    await home.until(202)
    before = checks(home, KITCHEN)
    coordinator = coordinator_of(home)
    for _ in range(3):
        coordinator.graph_changed()
        await coordinator.async_refresh()
    await home.until(205)
    assert checks(home, KITCHEN) == before
    # Home Assistant hangs for an hour. The check that was due then runs late, and the next
    # one comes 5 seconds later.
    loop = home.hass.loop
    assert isinstance(loop, VirtualTimeLoop)
    loop.stall(3600)
    await home.until(3809)
    counted = sum(home.status(KITCHEN)["checks"].values())  # type: ignore[attr-defined]
    assert counted == 40 + 1


async def test_reload_starts_over(home: Home) -> None:
    """Start at zero after a reload, with the time that tells the runs apart."""
    await home.start()
    await home.until(200)
    assert await home.hass.config_entries.async_reload(home.entry.entry_id)
    status = home.status(KITCHEN)
    assert checks(home, KITCHEN) == (0, 0, 0, 0)
    assert (status["requests"], status["failed_requests"]) == (0, {})
    since = datetime.fromisoformat(str(status["counting_since"]))
    assert since.timestamp() == WALL + 200
