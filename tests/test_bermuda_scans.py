"""Tests for the short scans that speakers run while they share with Bermuda.

They run in simulated time with Home Assistant's own scheduling; see bermuda_home.py. The
expected times follow from that schedule and the rules in const.py: an update every 30
seconds at half past the second, a scan of 2 seconds with two requests, and coverage once
75 of the last 90 seconds were listened to.
"""

from collections import deque
from itertools import pairwise
import json
from unittest.mock import Mock, patch

import pytest

from custom_components.google_home.bluetooth import (
    BluetoothScanError,
    BluetoothScanUnsupported,
    ShortScans,
)
from custom_components.google_home.bluetooth_coordinator import BluetoothCoordinator
from custom_components.google_home.const import DOMAIN

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
from homeassistant.helpers import entity_registry as er

# The home fixture is imported for pytest, which finds it here by its name
# pylint: disable-next=unused-import
from .bermuda_home import (
    BEDROOM,
    KITCHEN,
    NEW_ADDRESS,
    QUICK,
    SHARING,
    TRACKER,
    WALL,
    Home,
    Reply,
    fixture_home,  # noqa: F401
    tag,
)
from .conftest import SPEAKER_ID, kitchen_speaker
from .test_coordinators import runtime
from .test_missing_devices import found
from .test_unsupported_devices import SUPPORTED
from .virtual_time import VirtualTimeLoop

# pylint: enable=wrong-import-order

pytestmark = pytest.mark.virtual_time


def scans(*starts: float, began: float = 0.0) -> ShortScans:
    """Return short scans that listened for 2 seconds from each start."""
    return ShortScans(began, began, began, deque(starts))


def every(step: float, count: int, first: float = 0.0) -> list[float]:
    """Return evenly spaced times."""
    return [first + step * index for index in range(count)]


def cluster(first: float, count: int) -> list[float]:
    """Return the starts of scans without a pause."""
    return every(2.0, count, first)


@pytest.mark.parametrize(
    ("short", "now", "covers"),
    [
        # 38 scans are 76 seconds and 37 are 74, of the 75 needed
        (scans(*every(2.3, 38)), 90, True),
        (scans(*every(2.3, 37)), 90, False),
        # After 80 seconds it heard for 76, but it's not 90 seconds yet
        (scans(*every(2.0, 38)), 80, False),
        (scans(*every(2.0, 44)), 89.9, False),
        (scans(*every(2.0, 45)), 90, True),
        # Whole scans only, after 14 or 16 seconds without one
        (scans(*every(2.0, 38, 14)), 90, True),
        (scans(*every(2.0, 37, 16)), 90, False),
        # No scan for 15 seconds or just over, in the middle or at the end. Only what lies
        # in the window counts, so not the first scan's first second.
        (scans(*cluster(0, 19), *cluster(53, 19)), 91, True),
        (scans(*cluster(0, 19), *cluster(53.1, 19)), 91.1, False),
        (scans(*every(2.0, 38)), 91, True),
        (scans(*every(2.0, 38)), 91.1, False),
        # The same in three clusters of failures, of 5 seconds each
        (
            scans(*cluster(0, 10), *cluster(25, 10), *cluster(50, 10), *cluster(75, 8)),
            91,
            True,
        ),
        (
            scans(
                *cluster(0, 10), *cluster(25, 10), *cluster(50, 10), *cluster(75.1, 8)
            ),
            91.1,
            False,
        ),
    ],
)
def test_coverage_of_short_scans(short: ShortScans, now: float, covers: bool) -> None:
    """Cover with 75 seconds listened to in the last 90, and 90 since short scans began."""
    # The speaker's loop records only finished scans
    assert max(short.scans) + 2 <= now + 1e-9
    assert short.covers(now) is covers


async def test_scan_covers_only_once_read(home: Home) -> None:
    """Count a scan as listening when its results arrive, not while they're awaited."""
    await home.add_bermuda()
    await home.start()
    # The short scans begin at 30.53. Eight refused requests, 2 seconds apart, put off the
    # first one to 46.53. Each of the next takes 2.06 seconds, so the speaker asks for the
    # results of the 38th, which it needs for 75 seconds, at 124.78.
    await home.until(30.52)
    refused = [BluetoothScanError("refused") for _ in range(8)]
    home.radio.script[KITCHEN] = [*refused, *[QUICK] * 75, 1.5]
    await home.until(126.2)
    assert home.radio.sent(KITCHEN)[-1] == (124.78, None)
    assert home.status(KITCHEN)["listened_in_presence_window"] == 74
    assert home.covers(KITCHEN) is False
    await home.until(126.3)
    assert home.status(KITCHEN)["listened_in_presence_window"] == 76
    assert home.covers(KITCHEN) is True


async def test_first_away_waits_for_full_window(home: Home) -> None:
    """Confirm away only once 90 seconds of short scans have passed.

    The speaker answers its first normal scan at 30.53, so its short scans began 89.97
    seconds before the update at 120.5.
    """
    await home.add_bermuda()
    await home.start()
    await home.until(150.4)
    assert home.state == "unknown"
    await home.until(151)
    assert [change for change in home.changes if change[1] == "not_home"] == [
        (150.5, "not_home")
    ]


async def test_requests_of_short_scans(home: Home) -> None:
    """Read each scan 2 seconds after the speaker started it, and start the next at once."""
    await home.add_bermuda()
    await home.start()
    await home.until(35)
    assert home.radio.sent(KITCHEN) == [
        (0.5, 30),
        (30.5, None),
        # 0.03 seconds for each answer
        (30.53, 2),
        (32.56, None),
        (32.59, 2),
        (34.62, None),
        (34.65, 2),
    ]
    assert home.status(KITCHEN) == {
        "sharing": True,
        "not_sharing_because": None,
        "short_scans": True,
        "listened_in_presence_window": 4.0,
    }


async def test_same_requests_while_not_sharing(home: Home) -> None:
    """Send only the normal requests with the option off, though Bermuda is there."""
    await home.add_bermuda()
    await home.start({**SHARING, "bluetooth_bermuda": False})
    await home.until(95)
    assert home.radio.sent(KITCHEN) == [
        (0.5, 30),
        *(
            (at, what)
            for t in (30.5, 60.5, 90.5)
            for at, what in ((t, None), (t + 0.03, 30))
        ),
    ]
    assert home.shown(KITCHEN) is None
    assert "bermuda" not in home.scanner.diagnostics()[KITCHEN]


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize(
    ("slow_from", "slow"),
    # All its answers, or only those to reads
    [(0.0, BEDROOM), (0.0, (BEDROOM, None)), (400.0, BEDROOM)],
)
async def test_slow_speaker_is_never_left_out(
    home: Home, slow_from: float, slow: str | tuple[str, None]
) -> None:
    """Keep home while only a speaker that's too slow for short scans hears the tag.

    It answers after 3 seconds: in time for a normal scan's request, not a short one's.
    """
    await home.add_bermuda()
    home.radio.hear(BEDROOM, every(5, 300))
    if not slow_from:
        home.radio.delays[slow] = 3
    await home.start()
    if slow_from:
        await home.until(slow_from)
        home.radio.delays[slow] = 3
    await home.until(1500)

    assert [state for _, state in home.changes if state != "unknown"] == ["home"]
    assert home.state == "home"
    assert home.status(KITCHEN)["short_scans"] is True
    if not slow_from:
        # It never finished a short scan, so it isn't asked for one again
        reason = home.status(BEDROOM)["not_sharing_because"]
        assert reason == "short_scans_not_answered"
        assert {what for _, what in home.radio.sent(BEDROOM, 400)} == {None, 30}
        assert home.covers(BEDROOM) is True


@pytest.mark.usefixtures("two_speakers")
async def test_unplugged_speaker_shares_again(home: Home) -> None:
    """Return a silent speaker to normal scans after 90 seconds, and share when it's back.

    Meanwhile the other speaker keeps its short scans: one unplugged speaker, which
    blocks away for up to 5 minutes, isn't a reason to stop them.
    """
    await home.add_bermuda()
    await home.start()
    await home.until(200)
    home.radio.offline.add(BEDROOM)
    # The updates run at 210.5, 240.5, 270.5 and 300.5, and the last scan ended before 200
    await home.until(300)
    assert home.status(BEDROOM)["short_scans"] is True
    await home.until(310)
    assert home.status(BEDROOM)["short_scans"] is False
    assert home.shown(BEDROOM) is None
    await home.until(380)
    assert home.state == "not_home"
    home.radio.offline.clear()
    await home.until(480)
    assert home.status(BEDROOM)["sharing"] is True
    assert home.status(KITCHEN)["sharing"] is True


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize("offline", [{BEDROOM}, {BEDROOM, KITCHEN}])
# After 250 seconds a speaker still counts when it's back, so away stays blocked until it
# has covered again: for more than 6 minutes, but for most of them it didn't answer
@pytest.mark.parametrize("seconds", [60, 250, 800])
async def test_outage_does_not_end_sharing(
    home: Home, offline: set[str], seconds: int
) -> None:
    """Share again after an outage of any length, as it isn't short scans that fail."""
    await home.add_bermuda()
    await home.start()
    await home.until(200)
    home.radio.offline |= offline
    await home.until(200 + seconds)
    home.radio.offline.clear()
    await home.until(200 + seconds + 200)
    assert home.status(KITCHEN)["sharing"] is True
    assert home.status(BEDROOM)["sharing"] is True


@pytest.mark.usefixtures("two_speakers")
async def test_all_return_when_away_stays_blocked(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """Return every speaker to normal scans after 6 minutes in which none could confirm away.

    With 0.3 seconds for each answer, a speaker listens for 2 of every 2.6 seconds, so
    69 of 90: too little to cover, though it finishes every scan.
    """
    await home.add_bermuda()
    home.radio.delays = {KITCHEN: 0.3, BEDROOM: 0.3}
    await home.start()
    # The first update ended at 0.8, when no speaker had answered a scan yet, so nothing
    # blocked away. The first update 6 minutes after that runs at 390.5.
    await home.until(390)
    assert home.status(KITCHEN)["short_scans"] is True
    await home.until(396)
    for speaker in (KITCHEN, BEDROOM):
        assert home.status(speaker)["not_sharing_because"] == "away_not_confirmed"
        assert home.shown(speaker) is None
    # Normal scans cover from their second read on
    await home.until(560)
    assert home.state == "not_home"
    await home.until(1500)
    assert {what for _, what in home.radio.sent(KITCHEN, 396)} == {None, 30}
    assert caplog.text.count("return to normal scans") == 1


@pytest.mark.usefixtures("two_speakers")
async def test_speaker_that_keeps_dropping_out_ends_sharing(home: Home) -> None:
    """Return all speakers in the end when one shares again and again, but never for long.

    The time in which it's silent only adds nothing to the 6 minutes. If they started over
    each time, the speakers would return only after 10 minutes.
    """
    await home.add_bermuda()
    await home.start()
    quick_until, returned = 0, 0
    for now in range(1, 800):
        await home.until(now)
        if not home.status(BEDROOM)["short_scans"]:
            quick_until = now + 6
        home.radio.delays[BEDROOM] = QUICK if now < quick_until else 3
        if home.status(KITCHEN)["not_sharing_because"] == "away_not_confirmed":
            returned = returned or now
    assert 6 * 60 < returned < 10 * 60
    assert home.state == "not_home"


async def test_speakers_that_drop_out_in_turn_end_sharing(
    home: Home,
    google: Mock,
    replies: dict[str, object],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Return all speakers after 10 minutes if there's always another one that's silent.

    They answer every normal scan at once, so with those the tag would show away. Each
    also answers short scans for a few seconds after it starts them, and then no more.
    """
    names = [f"room{index}" for index in range(10)]
    google.return_value = [
        found(name, f"10.0.1.{index}", name=name) for index, name in enumerate(names, 1)
    ]
    for index in range(1, 11):
        replies[f"10.0.1.{index}"] = dict(SUPPORTED)
    home.radio.hear(names[0], every(1, 285))
    await home.add_bermuda()
    await home.start()
    # The first fails from 300 seconds on, the next from 330, and so on
    quick_until = {name: 300 + 30 * index for index, name in enumerate(names)}
    for now in range(1, 901):
        await home.until(now)
        for name in names:
            if now >= quick_until[name] and not home.status(name)["short_scans"]:
                quick_until[name] = now + 6
            home.radio.delays[name, 2] = QUICK if now < quick_until[name] else 3
    # The speakers last covered at the update at 300.5, so 10 minutes end with this one
    assert "return to normal scans" not in caplog.text
    assert home.state == "unavailable"
    await home.until(901)
    assert "is away for 10 minutes, so they return to normal scans" in caplog.text
    # Each ends its open scan and starts a normal one within a few seconds. It has covered
    # 90 seconds from there at the update at 1020.5.
    await home.until(910)
    for name in names:
        assert home.status(name)["not_sharing_because"] == "away_not_confirmed"
    await home.until(1021)
    assert home.state == "not_home"
    await home.until(1500)
    assert home.state == "not_home"
    assert caplog.text.count("return to normal scans") == 1


def coordinator_of(home: Home) -> BluetoothCoordinator:
    """Return the Bluetooth coordinator."""
    coordinator = runtime(home.entry).bluetooth
    assert isinstance(coordinator, BluetoothCoordinator)
    return coordinator


def leases(home: Home) -> dict[str | None, float]:
    """Return until when each speaker counts, by device ID, to 2 decimals."""
    history = coordinator_of(home).history
    return {row.source_id: round(row.deadline, 2) for row in history.sources.values()}


def confirmed(home: Home) -> float:
    """Return when the tag's state was last confirmed."""
    return round(coordinator_of(home).history.trackers["tag"].confirmed, 2)


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize(("hit", "state"), [(True, "home"), (False, "not_home")])
@pytest.mark.parametrize("decision", ["departure", "expiry"])
async def test_sighting_counts_before_the_next_update(
    home: Home, decision: str, hit: bool, state: str
) -> None:
    """Decide with what a short scan just heard when no update has used it yet.

    The kitchen hears the tag until 195 seconds, which counts from the first scan that
    finished after the update at 180.5. That one started at 178.85.
    """
    await home.add_bermuda()
    home.radio.hear(KITCHEN, every(5, 40))
    # Away is due 90 + 60 seconds after 178.85, before the update at 330.5
    due = 328.85
    if decision == "departure":
        home.hass.config_entries.async_add_subentry(home.entry, tag(delay=60))
    await home.start()
    if decision == "expiry":
        # Both speakers covered at 150.5. The bedroom now blocks away until 5 minutes
        # after its last answer.
        await home.until(160)
        home.radio.offline.add(BEDROOM)
        await home.until(170)
        due = leases(home)[BEDROOM]
        assert 457 < due < 461
    if hit:
        home.radio.hear(KITCHEN, [due - 4.5])
    await home.until(due - 0.1)
    assert home.state == "home"
    await home.until(due + 0.1)
    assert home.state == state


async def test_lease_counts_from_the_last_short_scan(home: Home) -> None:
    """Let a speaker count for 5 minutes from its own last answer, not from an update."""
    await home.add_bermuda()
    await home.start()
    await home.until(153)
    home.radio.offline.add(KITCHEN)
    last = max(
        request.done
        for request in home.radio.requests
        if request.duration is None and request.done is not None
    )
    assert 151 < last < 153
    await home.until(last + 299.9)
    assert set(leases(home)) == {KITCHEN}
    await home.until(last + 300.1)
    assert leases(home) == {}


async def test_update_uses_short_scans_once(home: Home) -> None:
    """Confirm home at an update that read no normal scan, and only with new scans."""
    await home.add_bermuda()
    home.radio.hear(KITCHEN, every(1, 72))
    await home.start()
    await home.until(61)
    assert (home.state, confirmed(home)) == ("home", 60.5)
    await home.until(72)
    # A decision in between neither confirms home nor uses up what was heard
    coordinator_of(home).graph_changed()
    home.radio.offline.add(KITCHEN)
    assert confirmed(home) == 60.5
    await home.until(91)
    assert confirmed(home) == 90.5
    # No scan has finished since, though the tag was heard less than 90 seconds ago
    await home.until(121)
    assert (home.state, confirmed(home)) == ("home", 90.5)


async def test_one_signal_reading_per_update(home: Home) -> None:
    """Give the speakers attribute the strongest reading between updates, as one of a scan."""
    await home.add_bermuda()
    # Two scans between updates: the median of -50, -50, ... isn't pulled to -70
    home.radio.hear(KITCHEN, every(30, 30, 35), rssi=-70)
    home.radio.hear(KITCHEN, every(30, 12, 45), rssi=-50)
    await home.start()
    await home.until(400)

    def shown() -> object:
        state = home.hass.states.get(TRACKER)
        assert state is not None
        return state.attributes["speakers"]

    assert shown() == {"Kitchen speaker": -50}
    # The last strong reading was at 375, and the attribute shows windows of 5 minutes
    await home.until(800)
    assert shown() == {"Kitchen speaker": -70}


async def test_weak_sighting_is_not_home(home: Home) -> None:
    """Ignore sightings below -80 dBm for home, as with normal scans."""
    await home.add_bermuda()
    home.radio.hear(KITCHEN, every(1, 200, 32), rssi=-81)
    await home.start()
    await home.until(200)
    assert home.state == "not_home"


async def test_speaker_enters_only_if_bermuda_is_still_there(home: Home) -> None:
    """Keep normal scans if Bermuda unloads while a speaker answers its normal scan."""
    bermuda = await home.add_bermuda()
    await home.start()
    home.radio.script[KITCHEN] = [1.0]
    await home.until(31)
    assert await home.hass.config_entries.async_unload(bermuda.entry_id)
    await home.until(60)
    assert home.radio.sent(KITCHEN) == [(0.5, 30), (30.5, None), (31.5, 30)]
    assert home.status(KITCHEN)["not_sharing_because"] == "bermuda_not_loaded"


async def test_unload_of_bermuda_hands_over(home: Home) -> None:
    """Return to normal scans at the next update once Bermuda is gone, and share again later."""
    bermuda = await home.add_bermuda()
    home.radio.hear(KITCHEN, every(1, 400))
    await home.start()
    await home.until(100)
    shown = home.shown(KITCHEN)
    assert shown is not None and shown.discovered_devices
    assert await home.hass.config_entries.async_unload(bermuda.entry_id)
    await home.until(104)
    # Nothing new is shown, though the short scans go on until the update at 120.5
    assert not shown.discovered_devices
    assert home.status(KITCHEN)["short_scans"] is True
    await home.until(126)
    assert home.status(KITCHEN)["short_scans"] is False
    # The loop itself starts the normal scan, so the update after can read it
    *_, handed_over = home.radio.sent(KITCHEN)
    assert handed_over[1] == 30
    assert 120.5 < handed_over[0] < 125
    assert await home.hass.config_entries.async_setup(bermuda.entry_id)
    await home.until(152)
    assert home.status(KITCHEN)["sharing"] is True


@pytest.mark.parametrize("before", [[], [QUICK]], ids=["start", "read"])
async def test_missing_endpoint_in_short_scan(home: Home, before: list[Reply]) -> None:
    """Stop sharing at once after a 404, and share again after normal scans that cover."""
    await home.add_bermuda()
    await home.start()
    # The short scan that starts at 38.77 is read at 40.8, and the next starts at 40.83
    await home.until(40.81 if not before else 38.76)
    home.radio.script[KITCHEN] = [*before, BluetoothScanUnsupported("404")]
    # The normal scan's request is still under way then
    home.radio.delays[KITCHEN, 30] = 3.5
    await home.until(43)
    assert home.shown(KITCHEN) is None
    assert home.status(KITCHEN)["not_sharing_because"] == "short_scans_not_supported"
    assert home.radio.sent(KITCHEN)[-1][1] == 30
    del home.radio.delays[KITCHEN, 30]
    # It needs 90 seconds of normal scans first
    await home.until(120)
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is False
    assert home.status(KITCHEN)["short_scans"] is False
    await home.until(200)
    assert home.status(KITCHEN)["sharing"] is True
    assert home.shown(KITCHEN) is not None


async def test_error_in_short_scans(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """Log an unexpected error once, and go on with normal scans until reload."""
    await home.add_bermuda()
    await home.start()
    await home.until(40)
    home.radio.script[KITCHEN] = [RuntimeError("unexpected")]
    await home.until(400)
    assert caplog.text.count("Short Bluetooth scans of Kitchen speaker failed") == 1
    assert home.status(KITCHEN)["not_sharing_because"] == "failed"
    assert home.shown(KITCHEN) is None
    assert {what for _, what in home.radio.sent(KITCHEN, 60)} == {None, 30}
    assert home.state == "not_home"


@pytest.mark.parametrize("field", ["ip_address", "auth_token"])
async def test_late_reply_after_new_address_or_token(home: Home, field: str) -> None:
    """Drop the reply to a request at the old address or token, and start over."""
    await home.add_bermuda()
    home.radio.hear(KITCHEN, [41.5])
    await home.start()
    # The scan that hears the tag starts at about 40.7 and is read at about 42.7
    await home.until(42)
    home.radio.script[KITCHEN] = [1.5]
    before = leases(home)
    await home.until(43)
    speaker = runtime(home.entry).account.data[SPEAKER_ID]
    setattr(speaker, field, NEW_ADDRESS if field == "ip_address" else "new token")
    await home.until(60)
    assert leases(home) == before
    assert home.scanner.tracked[0].last_sighted is None
    assert home.shown(KITCHEN) is None
    # The next update starts a normal scan, and the one after shares again
    await home.until(92)
    assert home.radio.sent(KITCHEN, 45)[:3] == [(60.5, 30), (90.5, None), (90.53, 2)]


async def test_clock_jump_ends_short_scans(home: Home) -> None:
    """Start over after a clock jump: no scan from before it counts."""
    await home.add_bermuda()
    await home.start()
    await home.until(100)
    with patch(
        "custom_components.google_home.bluetooth_storage.utc_timestamp",
        lambda: WALL + 3600 + home.hass.loop.time(),
    ):
        await home.until(121)
        assert home.status(KITCHEN)["short_scans"] is False
        assert home.shown(KITCHEN) is None
        assert home.radio.sent(KITCHEN)[-1] == (120.5, 30)
        # A request of the loop was under way then. It may still replace this scan.
        await home.until(152)
        assert home.status(KITCHEN)["sharing"] is True


async def test_short_scans_end_without_updates(home: Home) -> None:
    """Stop scanning 45 seconds after the last update, such as with the tracker disabled."""
    await home.add_bermuda()
    await home.start()
    await home.until(91)
    er.async_get(home.hass).async_update_entity(
        TRACKER, disabled_by=er.RegistryEntryDisabler.USER
    )
    await home.until(200)
    assert 90.5 + 40 < home.radio.sent(KITCHEN)[-1][0] <= 90.5 + 45
    assert home.shown(KITCHEN) is None


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize("seconds", [60, 100])
async def test_late_update_ends_short_scans(home: Home, seconds: int) -> None:
    """Start over when nothing ran for a while, and the overdue update runs first.

    Its loop would otherwise go on with a scan from before, whose results count no more.
    """
    await home.add_bermuda()
    home.radio.hear(KITCHEN, every(1, 119))
    await home.start()
    # An update is due at 120.5, and each speaker's 44th short scan ends at 121.14
    await home.until(120)
    assert home.radio.sent(KITCHEN)[-1] == (119.11, 2)
    before = leases(home)
    loop = home.hass.loop
    assert isinstance(loop, VirtualTimeLoop)
    loop.stall(seconds)
    late = 120.0 + seconds
    await home.until(late + 20)
    for speaker in (KITCHEN, BEDROOM):
        assert home.radio.sent(speaker, 119.2) == [(late, 30)]
        assert home.shown(speaker) is None
    assert leases(home) == before
    # The next update reads that scan
    await home.until(late + 35)
    assert home.status(KITCHEN)["sharing"] is True
    assert home.status(BEDROOM)["sharing"] is True
    await home.until(late + 200)
    assert home.status(KITCHEN)["sharing"] is True
    assert home.state == "not_home"


async def test_short_scan_read_too_late(home: Home) -> None:
    """Drop a short scan read over 45 seconds after its start, like a normal one."""
    await home.add_bermuda()
    await home.start()
    # An update lets the loop go on at 120.5, during a scan that started at 119.11
    await home.until(120.6)
    before = leases(home)
    home.radio.hear(KITCHEN, [120])
    loop = home.hass.loop
    assert isinstance(loop, VirtualTimeLoop)
    loop.stall(44.8)
    await home.until(165.45)
    assert home.radio.sent(KITCHEN, 119.2)[0] == (165.4, None)
    assert leases(home) == before
    assert home.scanner.tracked[0].last_sighted is None


async def test_refused_requests_are_spaced(home: Home) -> None:
    """Wait 2 seconds before asking a speaker again that refuses at once."""
    await home.add_bermuda()
    await home.start()
    await home.until(130)
    assert home.covers(KITCHEN) is True
    home.radio.script[KITCHEN] = [BluetoothScanError("refused") for _ in range(8)]
    await home.until(145)
    starts = [at for at, what in home.radio.sent(KITCHEN, 130) if what == 2]
    assert len(starts) >= 6
    assert min(later - earlier for earlier, later in pairwise(starts)) >= 1.99
    # Failures only leave listening time out, but 16 of 90 seconds are too much
    await home.until(150)
    assert home.covers(KITCHEN) is False
    # The first of them have left the window
    await home.until(230)
    assert home.covers(KITCHEN) is True
    assert {what for _, what in home.radio.sent(KITCHEN, 31)} == {None, 2}


async def test_time_without_bermuda_does_not_end_sharing(home: Home) -> None:
    """Share once Bermuda loads, though normal scans couldn't confirm away for long."""
    # The first start, then every other update fails to read its scan
    replies: list[Reply] = [BluetoothScanError("lost"), QUICK, QUICK, QUICK]
    home.radio.script[KITCHEN] = [QUICK, *replies * 11]
    await home.start()
    # Longer than both limits, 6 and 10 minutes
    await home.until(640)
    assert home.state == "unknown"
    await home.add_bermuda()
    await home.until(740)
    assert home.status(KITCHEN)["sharing"] is True


async def test_answers_are_saved_before_any_decision(
    home: Home, hass_storage: dict[str, object]
) -> None:
    """Save when a speaker last answered at each update, for a restart after a crash."""
    await home.add_bermuda()
    await home.start()
    # Updates at 60.5, 90.5 and 120.5, and the first decision only at 150.5
    await home.until(140)
    assert home.state == "unknown"
    saved = json.dumps(hass_storage[f"{DOMAIN}.bluetooth.{home.entry.entry_id}"])
    (source,) = json.loads(saved)["data"]["sources"].values()
    assert source["last"] > WALL + 115


async def test_failing_update_leaves_short_scans(home: Home, google: Mock) -> None:
    """Keep a speaker's short scans when another speaker's request fails the update."""
    home.hass.config_entries.async_update_entry(home.entry, options=SHARING)
    google.return_value = [kitchen_speaker(), found("office", None, name="Office")]
    await home.add_bermuda()
    await home.start()
    await home.until(40)
    office = runtime(home.entry).account.data["office"]
    office.ip_address, office.auth_token = "10.0.0.9", "token"
    home.radio.script["office"] = [RuntimeError("unexpected")]
    before = len(home.radio.sent(KITCHEN))
    await home.until(70)
    assert coordinator_of(home).last_exception is not None
    assert home.status(KITCHEN)["short_scans"] is True
    assert len(home.radio.sent(KITCHEN)) > before + 20


async def test_many_speakers_hand_over_together(
    home: Home, google: Mock, replies: dict[str, object]
) -> None:
    """Let five slow speakers return at once without waiting or losing the scan they start.

    Each answers after 1.9 seconds, so each short scan takes 5.8 seconds.
    """
    names = [f"room{index}" for index in range(5)]
    google.return_value = [
        found(name, f"10.0.1.{index}", name=name) for index, name in enumerate(names, 1)
    ]
    for index in range(1, 6):
        replies[f"10.0.1.{index}"] = dict(SUPPORTED)
    bermuda = await home.add_bermuda()
    await home.start()
    # Late enough that the update at 270.5 still confirms away
    await home.until(258)
    home.radio.delays = dict.fromkeys(names, 1.9)
    await home.until(268)
    assert await home.hass.config_entries.async_unload(bermuda.entry_id)
    # That update has nothing to wait for
    await home.until(270.6)
    assert confirmed(home) == 270.5
    await home.until(310)
    for name in names:
        started, read, again = home.radio.sent(name, 271)[-3:]
        assert (started[1], read[1], again[1]) == (30, None, 30)
        # At most the open scan of 5.8 seconds came first
        assert started[0] < 277
        assert read[0] == 300.5
        # An accepted read renews the lease
        assert leases(home)[name] == round(300.5 + 1.9 + 300, 2)


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize(
    ("answer", "accepted"),
    # Read 45.28 seconds after its start, not read at all, and read after 44.93 seconds
    [(3.95, False), (4.5, False), (3.6, True)],
)
async def test_handed_over_scan_read_late(
    home: Home, answer: float, accepted: bool
) -> None:
    """Use a handed-over scan only if it's read within 45 seconds, like any normal scan.

    A manual refresh comes just before the speaker answers the loop's last request, so it
    skips this speaker. The bedroom delays it, so the next update comes late too.
    """
    bermuda = await home.add_bermuda()
    await home.start()
    await home.until(40)
    # Leaves the bedroom with normal scans, so that it's the one to delay the refresh
    home.radio.script[BEDROOM] = [BluetoothScanUnsupported("404")]
    await home.until(119)
    assert await home.hass.config_entries.async_unload(bermuda.entry_id)
    home.radio.delays[KITCHEN, 30] = 3.95
    await home.until(123)
    start, duration = home.radio.sent(KITCHEN)[-1]
    assert (duration, 120.5 < start < 122.6) == (30, True)
    assert await home.hass.config_entries.async_setup(bermuda.entry_id)
    # Only this scan hears the tag
    home.radio.hear(KITCHEN, [start + 10])
    lease = leases(home)[KITCHEN]

    await home.until(start + 3.9)
    home.radio.delays[BEDROOM] = 3.95
    refresh = home.hass.async_create_task(coordinator_of(home).async_refresh())
    await home.until(start + 3.9 + 7.95)
    assert refresh.done()
    assert home.radio.sent(KITCHEN)[-1] == (start, 30)
    del home.radio.delays[BEDROOM]
    # The refresh ended 11.8 seconds after the start, and the next update comes at half
    # past the second, 30 seconds later
    update = int(start + 11.8) + 30.5
    home.radio.delays[KITCHEN, None] = answer
    await home.until(update + 0.1)
    assert home.radio.sent(KITCHEN)[-1] == (update, None)
    assert (45 - 1 < update + answer - start <= 45) is accepted
    del home.radio.delays[KITCHEN, 30], home.radio.delays[KITCHEN, None]
    await home.until(update + 5)

    assert home.status(KITCHEN)["sharing"] is accepted
    if accepted:
        assert leases(home)[KITCHEN] == round(update + answer + 300, 2)
        assert home.state == "home"
        return
    assert leases(home)[KITCHEN] == lease
    assert home.state == "unknown"
    assert home.covers(KITCHEN) is False
    # The same update started a normal scan, which the next one accepts
    assert home.radio.sent(KITCHEN)[-1][1] == 30
    await home.until(update + 36)
    assert home.status(KITCHEN)["sharing"] is True


@pytest.mark.parametrize("answered", [True, False])
async def test_unanswered_short_start_may_replace_the_next_scan(
    home: Home, answered: bool
) -> None:
    """Don't count a scan as coverage that an earlier, unanswered request may have replaced.

    What it heard counts all the same.
    """
    bermuda = await home.add_bermuda()
    await home.start()
    await home.until(118)
    assert await home.hass.config_entries.async_unload(bermuda.entry_id)
    if not answered:
        home.radio.delays[KITCHEN, 2] = 5
    await home.until(125)
    start = home.radio.sent(KITCHEN)[-1][0]
    home.radio.hear(KITCHEN, [140])
    await home.until(151)
    assert home.state == "home"
    # Coverage takes 90 seconds from the start of that scan, or else of the next one, at
    # 150.56
    assert 120.5 < start < 125
    await home.until(210)
    assert home.covers(KITCHEN) is False
    await home.until(239)
    assert home.covers(KITCHEN) is answered
    await home.until(242)
    assert home.covers(KITCHEN) is True
