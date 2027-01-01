"""Tests for the short scans that speakers run while a tracked device has a room sensor.

They run in simulated time with Home Assistant's own scheduling; see speaker_home.py. The
expected times follow from that schedule and the rules in const.py: an update every 30
seconds at half past the second, a scan of 5 seconds with two requests, and coverage once
75 of the last 90 seconds were listened to.
"""

# The entry's storage has no public way to look inside
# ruff: noqa: SLF001
# pylint: disable=protected-access

from collections import deque
import json
import logging
from unittest.mock import Mock, patch

import pytest

from custom_components.google_home.bluetooth import (
    BluetoothScanError,
    BluetoothScanUnsupported,
    ShortScans,
)
from custom_components.google_home.bluetooth_storage import async_history
from custom_components.google_home.const import DOMAIN
from custom_components.google_home.diagnostics import async_get_config_entry_diagnostics

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
from homeassistant.helpers import entity_registry as er

from .conftest import SPEAKER_ID, kitchen_speaker

# The home fixture is imported for pytest, which finds it here by its name
# pylint: disable-next=unused-import
from .speaker_home import (
    BEDROOM,
    KITCHEN,
    NEW_ADDRESS,
    QUICK,
    ROOM,
    SHORT,
    SILENT,
    TAG,
    TRACKER,
    TRACKING,
    WALL,
    Home,
    Reply,
    confirmed,
    coordinator_of,
    fixture_home,  # noqa: F401
    leases,
    tag,
)
from .test_bluetooth import IRK, rpa, subentry
from .test_coordinators import runtime
from .test_missing_devices import found
from .test_unsupported_devices import SUPPORTED
from .virtual_time import VirtualTimeLoop

# pylint: enable=wrong-import-order

pytestmark = pytest.mark.virtual_time


def scans(*starts: float, began: float = 0.0) -> ShortScans:
    """Return short scans that listened for 5 seconds from each start."""
    return ShortScans(began, began, began, deque(starts))


def every(step: float, count: int, first: float = 0.0) -> list[float]:
    """Return evenly spaced times."""
    return [first + step * index for index in range(count)]


def cluster(first: float, count: int) -> list[float]:
    """Return the starts of scans without a pause."""
    return every(5.0, count, first)


@pytest.mark.parametrize(
    ("short", "now", "covers"),
    [
        # 15 scans are the 75 seconds needed, and 14 are 70
        (scans(*every(5.3, 15)), 90, True),
        (scans(*every(5.3, 14)), 90, False),
        # Also at times at which adding them up gives a tiny bit less
        (scans(*every(5.1, 15, 1018.88)), 1108.88, True),
        # After 80 seconds it heard for 80, but it's not 90 seconds yet
        (scans(*every(5.0, 16)), 80, False),
        (scans(*every(5.0, 17)), 89.9, False),
        (scans(*every(5.0, 18)), 90, True),
        # Whole scans only, after 15 or 20 seconds without one
        (scans(*every(5.0, 15, 15)), 90, True),
        (scans(*every(5.0, 14, 20)), 90, False),
        # No scan for 15 seconds or just over, in the middle or at the end. Only what lies
        # in the window counts, so then not the first scan's first moment.
        (scans(*cluster(0, 8), *cluster(55, 7)), 90, True),
        (scans(*cluster(0, 8), *cluster(55.1, 7)), 90.1, False),
        (scans(*every(5.0, 15)), 90, True),
        (scans(*every(5.0, 15)), 90.1, False),
        # The same in three clusters of failures, of 5 seconds each
        (
            scans(*cluster(0, 4), *cluster(25, 4), *cluster(50, 4), *cluster(75, 3)),
            90,
            True,
        ),
        (
            scans(*cluster(0, 4), *cluster(25, 4), *cluster(50, 4), *cluster(75.1, 3)),
            90.1,
            False,
        ),
    ],
)
def test_coverage_of_short_scans(short: ShortScans, now: float, covers: bool) -> None:
    """Cover with 75 seconds listened to in the last 90, and 90 since short scans began."""
    # The speaker's loop records only finished scans
    assert max(short.scans) + 5 <= now + 1e-9
    assert short.covers(now) is covers


async def test_scan_covers_only_once_read(home: Home) -> None:
    """Count a scan as listening when its results arrive, not while they're awaited."""
    await home.start()
    # The short scans begin at 30.53. Five refused requests, 3 seconds apart, put off the
    # first one to 45.53. Each of the next takes 5.06 seconds, so the integration asks for
    # the results of the 15th, which it needs for 75 seconds, at 121.4.
    await home.until(30.52)
    refused = [BluetoothScanError("refused") for _ in range(5)]
    home.radio.script[KITCHEN] = [*refused, *[QUICK] * 29, 1.5]
    await home.until(122.8)
    assert home.radio.sent(KITCHEN)[-1] == (121.4, None)
    assert home.status(KITCHEN)["listened_in_presence_window"] == 70
    assert home.covers(KITCHEN) is False
    await home.until(123)
    assert home.status(KITCHEN)["listened_in_presence_window"] == 75
    assert home.covers(KITCHEN) is True


async def test_first_away_waits_for_full_window(home: Home) -> None:
    """Confirm away only once 90 seconds of short scans have passed.

    The speaker answers its first normal scan at 30.53, so its short scans began 89.97
    seconds before the update at 120.5.
    """
    await home.start()
    await home.until(150.4)
    assert home.state == "unknown"
    await home.until(151)
    assert [change for change in home.changes if change[1] == "not_home"] == [
        (150.5, "not_home")
    ]


async def test_requests_of_short_scans(home: Home) -> None:
    """Read each scan 5 seconds after the speaker started it, and start the next at once."""
    await home.start()
    await home.until(42)
    assert home.radio.sent(KITCHEN) == [
        (0.5, 30),
        (30.5, None),
        # 0.03 seconds for each answer
        (30.53, SHORT),
        (35.56, None),
        (35.59, SHORT),
        (40.62, None),
        (40.65, SHORT),
    ]
    status = home.status(KITCHEN)
    assert status["running"] is True
    assert status["not_running_because"] is None
    assert status["listened_in_presence_window"] == 10.0


async def test_same_requests_without_a_room_sensor(home: Home) -> None:
    """Send only the normal requests while no device has a room sensor.

    What the unreleased link with Bermuda saved changes nothing.
    """
    home.hass.config_entries.async_add_subentry(
        home.entry, subentry({"mac": TAG, "share_with_bermuda": True}, "tag", "Tag")
    )
    await home.start({**TRACKING, "bluetooth_bermuda": True})
    await home.until(95)
    assert home.radio.sent(KITCHEN) == [
        (0.5, 30),
        *(
            (at, what)
            for t in (30.5, 60.5, 90.5)
            for at, what in ((t, None), (t + 0.03, 30))
        ),
    ]
    assert "short_scans" not in home.scanner.diagnostics()[KITCHEN]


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
    assert home.status(KITCHEN)["running"] is True
    if not slow_from:
        # It never finished a short scan, so it isn't asked for one again
        reason = home.status(BEDROOM)["not_running_because"]
        assert reason == "short_scans_not_answered"
        assert {what for _, what in home.radio.sent(BEDROOM, 400)} == {None, 30}
        assert home.covers(BEDROOM) is True


@pytest.mark.usefixtures("two_speakers")
async def test_unplugged_speaker_runs_short_scans_again(home: Home) -> None:
    """Return a silent speaker to normal scans after 90 seconds, until it's back.

    Meanwhile the other speaker keeps its short scans: one unplugged speaker, which
    blocks away for up to 5 minutes, isn't a reason to stop them.
    """
    await home.start()
    await home.until(200)
    home.radio.offline.add(BEDROOM)
    # The updates run at 210.5, 240.5, 270.5 and 300.5, and the last scan ended before 200
    await home.until(300)
    assert home.status(BEDROOM)["running"] is True
    await home.until(310)
    assert home.status(BEDROOM)["running"] is False
    await home.until(380)
    assert home.state == "not_home"
    home.radio.offline.clear()
    await home.until(480)
    assert home.status(BEDROOM)["running"] is True
    assert home.status(KITCHEN)["running"] is True


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize("offline", [{BEDROOM}, {BEDROOM, KITCHEN}])
# After 250 seconds a speaker still counts when it's back, so away stays blocked until it
# has covered again: for more than 6 minutes, but for most of them it didn't answer
@pytest.mark.parametrize("seconds", [60, 250, 800])
async def test_outage_does_not_end_short_scans(
    home: Home, offline: set[str], seconds: int
) -> None:
    """Go on after an outage of any length, as it isn't short scans that fail."""
    await home.start()
    await home.until(200)
    home.radio.offline |= offline
    await home.until(200 + seconds)
    home.radio.offline.clear()
    await home.until(200 + seconds + 200)
    assert home.status(KITCHEN)["running"] is True
    assert home.status(BEDROOM)["running"] is True


@pytest.mark.usefixtures("two_speakers")
async def test_all_return_when_away_stays_blocked(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """Return every speaker to normal scans after 6 minutes in which none could confirm away.

    With 0.6 seconds for each answer, a speaker listens for 5 of every 6.2 seconds, so for
    at most 73.2 of 90: too little to cover, though it finishes every scan.
    """
    home.radio.delays = {KITCHEN: 0.6, BEDROOM: 0.6}
    await home.start()
    # The first update ended at 1.1, when no speaker had answered a scan yet, so nothing
    # blocked away. The next ones run at 31.5 and then every 30 seconds from 62.5 on, so the
    # first one 6 minutes after that runs at 362.5.
    await home.until(362)
    assert home.status(KITCHEN)["running"] is True
    await home.until(370)
    for speaker in (KITCHEN, BEDROOM):
        assert home.status(speaker)["not_running_because"] == "away_not_confirmed"
    # Normal scans cover from their second read on
    await home.until(560)
    assert home.state == "not_home"
    await home.until(1500)
    assert {what for _, what in home.radio.sent(KITCHEN, 370)} == {None, 30}
    assert caplog.text.count("return to normal scans") == 1


@pytest.mark.usefixtures("two_speakers")
async def test_speaker_that_keeps_dropping_out_ends_short_scans(home: Home) -> None:
    """Return all speakers in the end when one starts again and again, but never for long.

    The time in which it's silent only adds nothing to the 6 minutes. If they started over
    each time, the speakers would return only after 10 minutes.
    """
    await home.start()
    quick_until, returned = 0, 0
    for now in range(1, 800):
        await home.until(now)
        if not home.status(BEDROOM)["running"]:
            quick_until = now + 6
        home.radio.delays[BEDROOM] = QUICK if now < quick_until else 3
        if home.status(KITCHEN)["not_running_because"] == "away_not_confirmed":
            returned = returned or now
    assert 6 * 60 < returned < 10 * 60
    assert home.state == "not_home"


async def test_speakers_that_drop_out_in_turn_end_short_scans(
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
    await home.start()
    # The first fails from 300 seconds on, the next from 330, and so on
    quick_until = {name: 300 + 30 * index for index, name in enumerate(names)}
    for now in range(1, 901):
        await home.until(now)
        for name in names:
            if now >= quick_until[name] and not home.status(name)["running"]:
                quick_until[name] = now + 6
            home.radio.delays[name, SHORT] = QUICK if now < quick_until[name] else 3
    # The speakers last covered at the update at 300.5, so 10 minutes end with this one
    assert "return to normal scans" not in caplog.text
    assert home.state == "unavailable"
    await home.until(901)
    assert "is away for 10 minutes, so they return to normal scans" in caplog.text
    # Each ends its open scan and starts a normal one within a few seconds. It has covered
    # 90 seconds from there at the update at 1020.5.
    await home.until(910)
    for name in names:
        assert home.status(name)["not_running_because"] == "away_not_confirmed"
    await home.until(1021)
    assert home.state == "not_home"
    await home.until(1500)
    assert home.state == "not_home"
    assert caplog.text.count("return to normal scans") == 1


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize(("hit", "state"), [(True, "home"), (False, "not_home")])
@pytest.mark.parametrize("decision", ["departure", "expiry"])
async def test_sighting_counts_before_the_next_update(
    home: Home, decision: str, hit: bool, state: str
) -> None:
    """Decide with what a short scan just heard when no update has used it yet.

    The kitchen hears the tag until 195 seconds, which counts from the first scan that
    finished after the update at 180.5. That one started at 177.27.
    """
    home.radio.hear(KITCHEN, every(5, 40))
    # Away is due 90 + 60 seconds after 177.27, before the update at 330.5
    due = 327.27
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
    home.radio.hear(KITCHEN, every(1, 200, 32), rssi=-81)
    await home.start()
    await home.until(200)
    assert home.state == "not_home"


@pytest.mark.parametrize("before", [[], [QUICK]], ids=["start", "read"])
async def test_missing_endpoint_in_short_scan(home: Home, before: list[Reply]) -> None:
    """Stop at once after a 404, and try again after normal scans that cover."""
    await home.start()
    # The short scan that starts at 35.59 is read at 40.62, and the next starts at 40.65
    await home.until(40.63 if not before else 35.58)
    home.radio.script[KITCHEN] = [*before, BluetoothScanUnsupported("404")]
    # The normal scan's request is still under way then
    home.radio.delays[KITCHEN, 30] = 3.5
    await home.until(43)
    assert home.status(KITCHEN)["not_running_because"] == "short_scans_not_supported"
    assert home.radio.sent(KITCHEN)[-1][1] == 30
    del home.radio.delays[KITCHEN, 30]
    # It needs 90 seconds of normal scans first
    await home.until(120)
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is False
    assert home.status(KITCHEN)["running"] is False
    await home.until(200)
    assert home.status(KITCHEN)["running"] is True


async def test_error_in_short_scans(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """Log an unexpected error once, and go on with normal scans until reload."""
    await home.start()
    await home.until(40)
    home.radio.script[KITCHEN] = [RuntimeError("unexpected")]
    await home.until(400)
    assert caplog.text.count("Short Bluetooth scans of Kitchen speaker failed") == 1
    assert home.status(KITCHEN)["not_running_because"] == "failed"
    assert {what for _, what in home.radio.sent(KITCHEN, 60)} == {None, 30}
    assert home.state == "not_home"


@pytest.mark.parametrize("field", ["ip_address", "auth_token"])
async def test_late_reply_after_new_address_or_token(home: Home, field: str) -> None:
    """Drop the reply to a request at the old address or token, and start over."""
    home.radio.hear(KITCHEN, [41.5])
    await home.start()
    # The scan that hears the tag starts at 40.65 and is read at 45.68
    await home.until(45)
    home.radio.script[KITCHEN] = [1.5]
    before = leases(home)
    await home.until(46)
    speaker = runtime(home.entry).account.data[SPEAKER_ID]
    setattr(speaker, field, NEW_ADDRESS if field == "ip_address" else "new token")
    await home.until(60)
    assert leases(home) == before
    assert home.scanner.tracked[0].last_sighted is None
    # The next update starts a normal scan, and the one after short scans
    await home.until(92)
    assert home.radio.sent(KITCHEN, 46)[:3] == [
        (60.5, 30),
        (90.5, None),
        (90.53, SHORT),
    ]


async def test_clock_jump_ends_short_scans(home: Home) -> None:
    """Start over after a clock jump: no scan from before it counts."""
    await home.start()
    await home.until(100)
    with patch(
        "custom_components.google_home.bluetooth_storage.utc_timestamp",
        lambda: WALL + 3600 + home.hass.loop.time(),
    ):
        await home.until(121)
        assert home.status(KITCHEN)["running"] is False
        assert home.radio.sent(KITCHEN)[-1] == (120.5, 30)
        # A request of the loop was under way then. It may still replace this scan.
        await home.until(152)
        assert home.status(KITCHEN)["running"] is True


async def test_short_scans_end_without_updates(home: Home) -> None:
    """Stop scanning 45 seconds after the last update, such as with its entities disabled."""
    await home.start()
    await home.until(91)
    # Either one alone keeps the updates going
    for entity_id in (TRACKER, ROOM):
        er.async_get(home.hass).async_update_entity(
            entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
    await home.until(200)
    assert 90.5 + 40 < home.radio.sent(KITCHEN)[-1][0] <= 90.5 + 45


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize("seconds", [60, 100])
async def test_late_update_ends_short_scans(home: Home, seconds: int) -> None:
    """Start over when nothing ran for a while, and the overdue update runs first.

    Its loop would otherwise go on with a scan from before, whose results count no more.
    """
    home.radio.hear(KITCHEN, every(1, 119))
    await home.start()
    # An update is due at 120.5, and each speaker's 18th short scan ends at 121.58
    await home.until(120)
    assert home.radio.sent(KITCHEN)[-1] == (116.55, SHORT)
    before = leases(home)
    loop = home.hass.loop
    assert isinstance(loop, VirtualTimeLoop)
    loop.stall(seconds)
    late = 120.0 + seconds
    await home.until(late + 20)
    for speaker in (KITCHEN, BEDROOM):
        assert home.radio.sent(speaker, 119.2) == [(late, 30)]
    assert leases(home) == before
    # The next update reads that scan
    await home.until(late + 35)
    assert home.status(KITCHEN)["running"] is True
    assert home.status(BEDROOM)["running"] is True
    await home.until(late + 200)
    assert home.status(KITCHEN)["running"] is True
    assert home.state == "not_home"


async def test_short_scan_read_too_late(home: Home) -> None:
    """Drop a short scan read over 45 seconds after its start, like a normal one."""
    await home.start()
    # An update lets the loop go on at 120.5, during a scan that started at 116.55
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
    """Ask a speaker that refuses to start a scan again after 3 seconds."""
    await home.start()
    await home.until(130)
    assert home.covers(KITCHEN) is True
    # Its open scan is read at 131.7 first
    refused = [BluetoothScanError("refused") for _ in range(8)]
    home.radio.script[KITCHEN] = [QUICK, *refused]
    await home.until(157)
    starts = [at for at, what in home.radio.sent(KITCHEN, 130) if what == SHORT]
    assert starts == pytest.approx([131.73 + 3 * index for index in range(9)])
    # Failures only leave listening time out, but 24 of 90 seconds are too much
    assert home.covers(KITCHEN) is False
    # They have left the window
    await home.until(250)
    assert home.covers(KITCHEN) is True
    assert {what for _, what in home.radio.sent(KITCHEN, 31)} == {None, SHORT}


@pytest.mark.parametrize(
    ("answer", "again"), [(BluetoothScanError("refused"), 131.7), (SILENT, 133.7)]
)
async def test_failed_read_adds_no_pause(
    home: Home, answer: Reply, again: float
) -> None:
    """Start the next scan right after a read that failed, which came long after its start."""
    await home.start()
    await home.until(130)
    home.radio.script[KITCHEN] = [answer]
    await home.until(134)
    assert home.radio.sent(KITCHEN, 130) == [(131.7, None), (again, SHORT)]


async def test_answers_are_saved_before_any_decision(
    home: Home, hass_storage: dict[str, object]
) -> None:
    """Save when a speaker last answered at each update, for a restart after a crash."""
    await home.start()
    # Updates at 60.5, 90.5 and 120.5, and the first decision only at 150.5
    await home.until(140)
    assert home.state == "unknown"
    saved = json.dumps(hass_storage[f"{DOMAIN}.bluetooth.{home.entry.entry_id}"])
    (source,) = json.loads(saved)["data"]["sources"].values()
    assert source["last"] > WALL + 115


async def test_failing_update_leaves_short_scans(home: Home, google: Mock) -> None:
    """Keep a speaker's short scans when another speaker's request fails the update."""
    home.hass.config_entries.async_update_entry(home.entry, options=TRACKING)
    google.return_value = [kitchen_speaker(), found("office", None, name="Office")]
    await home.start()
    await home.until(40)
    office = runtime(home.entry).account.data["office"]
    office.ip_address, office.auth_token = "10.0.0.9", "token"
    home.radio.script["office"] = [RuntimeError("unexpected")]
    before = len(home.radio.sent(KITCHEN))
    await home.until(70)
    assert coordinator_of(home).last_exception is not None
    assert home.status(KITCHEN)["running"] is True
    assert len(home.radio.sent(KITCHEN)) > before + 10


async def test_many_speakers_hand_over_together(
    home: Home, google: Mock, replies: dict[str, object]
) -> None:
    """Let five slow speakers return at once without waiting or losing the scan they start.

    Each answers after 1.9 seconds, so each short scan takes 8.8 seconds. That's too little
    listening, so all return after 6 minutes in which none could confirm away.
    """
    names = [f"room{index}" for index in range(5)]
    google.return_value = [
        found(name, f"10.0.1.{index}", name=name) for index, name in enumerate(names, 1)
    ]
    for index in range(1, 6):
        replies[f"10.0.1.{index}"] = dict(SUPPORTED)
    await home.start()
    # Late enough that the update at 270.5 still confirms away
    await home.until(258)
    home.radio.delays = dict.fromkeys(names, 1.9)
    await home.until(620)
    assert confirmed(home) == 270.5
    assert {home.status(name)["running"] for name in names} == {True}
    # The update 6 minutes later has nothing to wait for
    await home.until(630.6)
    assert coordinator_of(home).data["tag"].state == "unavailable"
    await home.until(670)
    for name in names:
        started, read, again = home.radio.sent(name, 631)[-3:]
        assert (started[1], read[1], again[1]) == (30, None, 30)
        # At most the open scan of 8.8 seconds came first
        assert started[0] < 640
        assert read[0] == 660.5
        # An accepted read renews the lease
        assert leases(home)[name] == round(660.5 + 1.9 + 300, 2)


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize(
    ("answer", "accepted"),
    # Read 45.12 seconds after its start, not read at all, and read after 44.92 seconds
    [(3.2, False), (4.5, False), (3.0, True)],
)
async def test_handed_over_scan_read_late(
    home: Home, answer: float, accepted: bool
) -> None:
    """Use a handed-over scan only if it's read within 45 seconds, like any normal scan.

    The loop hands over after a 404. A manual refresh comes just before the speaker answers
    the loop's last request, so it skips this speaker. The bedroom delays it, so the next
    update comes late too.
    """
    await home.start()
    await home.until(40)
    # Leaves the bedroom with normal scans, so that it's the one to delay the refresh
    home.radio.script[BEDROOM] = [BluetoothScanUnsupported("404")]
    await home.until(120.6)
    home.radio.script[KITCHEN] = [BluetoothScanUnsupported("404")]
    home.radio.delays[KITCHEN, 30] = 3.95
    await home.until(123)
    start, duration = home.radio.sent(KITCHEN)[-1]
    assert (duration, 120.5 < start < 122.6) == (30, True)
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
    assert leases(home)[KITCHEN] > update + 30 + 300


@pytest.mark.parametrize("answered", [True, False])
async def test_unanswered_short_start_may_replace_the_next_scan(
    home: Home, answered: bool
) -> None:
    """Don't count a scan as coverage that an earlier, unanswered request may have replaced.

    What it heard counts all the same. The loop hands over after a 404 to a read, or to the
    start after one that got no answer.
    """
    await home.start()
    await home.until(120.6)
    # Its open scan is read first, at 121.58
    refused = BluetoothScanUnsupported("404")
    home.radio.script[KITCHEN] = [QUICK, QUICK if answered else SILENT, refused]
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


@pytest.mark.usefixtures("two_speakers")
async def test_one_device_changes_the_scans_of_all_speakers(home: Home) -> None:
    """Run short scans everywhere for one phone, and still tell when another one leaves."""
    home.hass.config_entries.async_add_subentry(
        home.entry, subentry({"irk": IRK.hex(), "room_sensor": True}, "phone", "Phone")
    )
    home.hass.config_entries.async_add_subentry(home.entry, tag(room=False))
    home.radio.hear(KITCHEN, every(1, 100))
    await home.start()
    await home.until(100)
    assert home.state == "home"
    for speaker in (KITCHEN, BEDROOM):
        assert {what for _, what in home.radio.sent(speaker, 31)} == {None, SHORT}
    # The next decision after 90 seconds in which nobody heard it
    await home.until(220)
    assert home.state == "not_home"


async def test_no_short_scans_with_polling_off(home: Home) -> None:
    """Scan only at setup and when the user refreshes, and say why there's no more."""
    home.hass.config_entries.async_update_entry(home.entry, pref_disable_polling=True)
    await home.start()
    for now in (100, 130, 160):
        await home.until(now)
        await coordinator_of(home).async_refresh()
    await home.until(300)
    assert home.radio.sent(KITCHEN) == [
        (0.5, 30),
        # The scan from setup is too old, but it's read and discarded
        *((100, None), (100.03, 30), (130, None), (130.03, 30)),
        *((160, None), (160.03, 30)),
    ]
    assert home.status(KITCHEN)["not_running_because"] == "polling_off"
    checks = home.status(KITCHEN)["checks"]
    assert checks == {"short_scans": 0, "normal_scans": 0, "not_scanning": 0}


async def saves_per_10_minutes(home: Home) -> int:
    """Return how often the integration saves its Bluetooth state from 200 to 800 seconds."""
    await home.until(200)
    store = async_history(home.hass, home.entry)._store
    with patch.object(store, "async_save", wraps=store.async_save) as save:
        await home.until(800)
    return save.call_count


async def test_saves_no_more_than_with_normal_scans(
    home: Home, hass_storage: dict[str, object]
) -> None:
    """Save once per update, yet keep the last answer's time over a clean shutdown."""
    home.radio.hear(KITCHEN, range(0, 1000, 5))
    await home.start()
    # An update every 30 seconds
    assert 19 <= await saves_per_10_minutes(home) <= 21
    await home.until(807)
    last = max(
        request.done
        for request in home.radio.requests
        if request.duration is None and request.done is not None
    )
    assert 804 < last < 807
    await async_history(home.hass, home.entry)._async_stop(None)
    saved = json.dumps(hass_storage[f"{DOMAIN}.bluetooth.{home.entry.entry_id}"])
    (source,) = json.loads(saved)["data"]["sources"].values()
    assert source["last"] == pytest.approx(WALL + last, abs=0.01)
    assert TAG not in saved.upper()


async def test_no_key_or_address_in_logs_or_diagnostics(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """Keep keys and addresses to the scanner, also when things fail or devices change."""
    caplog.set_level(logging.DEBUG)
    address = rpa(IRK)
    for key, field, value in (("phone", "irk", IRK.hex()), ("tag", "mac", TAG)):
        home.hass.config_entries.async_add_subentry(
            home.entry, subentry({field: value, "room_sensor": True}, key, key)
        )
    home.radio.hear(KITCHEN, range(200))
    home.radio.hear(KITCHEN, range(200), address=address)
    await home.start()
    await home.until(100)
    home.radio.script[KITCHEN] = [BluetoothScanUnsupported("404")]
    await home.until(130)
    diagnostics = await async_get_config_entry_diagnostics(home.hass, home.entry)
    home.hass.config_entries.async_remove_subentry(home.entry, "phone")
    await home.until(200)
    ours = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components.google_home")
    )
    assert "starts short Bluetooth scans" in ours
    assert "Bluetooth device removed from tracking" in ours
    for text in (json.dumps(diagnostics), ours):
        for private in (IRK.hex(), address, TAG):
            assert private.lower() not in text.lower()


@pytest.mark.usefixtures("two_speakers")
async def test_excluded_speaker_does_not_scan(home: Home) -> None:
    """Send an excluded speaker nothing, while the other one runs short scans."""
    await home.start({**TRACKING, "bluetooth_excluded_speakers": [KITCHEN]})
    await home.until(33)
    assert home.radio.sent(KITCHEN) == []
    assert home.status(KITCHEN)["running"] is False
    assert home.status(BEDROOM)["running"] is True


async def test_removed_speaker_stops_at_once(home: Home) -> None:
    """Send a speaker nothing more once Google no longer lists it."""
    await home.start()
    await home.until(33)
    client = runtime(home.entry).client
    with patch.object(client, "bluetooth_source_ids", set()):
        home.scanner.evaluate()
        assert home.status(KITCHEN)["running"] is False
        since = home.hass.loop.time()
        await home.until(60)
        assert home.radio.sent(KITCHEN, since) == []
