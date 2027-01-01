"""Test the room sensor in a simulated home, see speaker_home.py.

The expected times follow from its schedule. Short scans start at 30.53 and then every 5.06
seconds, as long as the speaker answers quickly. Each is read 5.06 seconds after its start.
The rooms are chosen at 5.5, 10.5 and so on, and the trackers update at 30.5, 60.5 and so on.
"""

import json
import logging
from unittest.mock import Mock

import pytest

from custom_components.google_home.bluetooth import BluetoothScanError
from custom_components.google_home.const import DOMAIN
from custom_components.google_home.diagnostics import async_get_config_entry_diagnostics

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
from homeassistant.const import EntityCategory
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)

from .conftest import kitchen_speaker

# The home fixture is imported for pytest, which finds it here by its name
# pylint: disable-next=unused-import
from .speaker_home import (
    BEDROOM,
    KITCHEN,
    QUICK,
    REFUSED,
    ROOM,
    SHORT,
    SILENT,
    TAG,
    TRACKER,
    TRACKING,
    Home,
    Reply,
    coordinator_of,
    fixture_home,  # noqa: F401
    reply,
    start_coverage_over,
    tag,
)
from .test_bluetooth import IRK, rpa, subentry
from .test_coordinators import runtime
from .test_missing_devices import found

# pylint: enable=wrong-import-order

pytestmark = [pytest.mark.virtual_time, pytest.mark.usefixtures("two_speakers")]


def move(home: Home, speaker: str, area: str | None) -> None:
    """Put a speaker in an area, or in none."""
    devices = dr.async_get(home.hass)
    device = devices.async_get_device_by_identifier(
        (DOMAIN, speaker), home.entry.entry_id
    )
    assert device is not None
    area_id = None
    if area is not None:
        area_id = ar.async_get(home.hass).async_get_or_create(area).id
    devices.async_update_device(device.id, area_id=area_id)


async def start(home: Home, *, steady: str | None = None) -> None:
    """Start a home with a speaker in the kitchen and one in the bedroom.

    What they hear varies a little, unless one is steady.
    """
    home.radio.varying = {KITCHEN, BEDROOM} - {steady}
    await home.start()
    move(home, KITCHEN, "Kitchen")
    move(home, BEDROOM, "Bedroom")


def room(home: Home) -> str:
    """Return the state of the tag's room sensor."""
    state = home.hass.states.get(ROOM)
    assert state is not None
    return state.state


async def test_room_follows_the_device(home: Home) -> None:
    """Show the first room after two scans, and the next one once the old one is silent."""
    home.radio.hear(KITCHEN, range(100))
    home.radio.hear(BEDROOM, range(100, 200))
    await start(home)
    await home.until(200)
    # The first two scans are read at 35.59 and 40.65. The last one in the kitchen that
    # hears it starts at 96.31.
    assert home.rooms == [(0.5, "unknown"), (45.5, "Kitchen"), (160.5, "Bedroom")]
    assert [state for _, state in home.changes] == ["unknown", "home"]


async def test_two_devices(home: Home) -> None:
    """Show each device its own room, and keep one's room when the other leaves."""
    home.hass.config_entries.async_add_subentry(home.entry, tag())
    home.hass.config_entries.async_add_subentry(
        home.entry, subentry({"irk": IRK.hex(), "room_sensor": True}, "phone", "Phone")
    )
    # The tag is in the kitchen, and falls silent just before the phone's tracker leaves home
    home.radio.hear(KITCHEN, range(268), -50)
    home.radio.hear(BEDROOM, range(268), -70)
    # The phone is in the bedroom, and leaves at 200
    home.radio.hear(BEDROOM, range(200), -45, rpa(IRK))
    home.radio.hear(KITCHEN, range(200), -75, rpa(IRK))
    await start(home)

    def phone(domain: str, name: str) -> str:
        state = home.hass.states.get(f"{domain}.{name}")
        assert state is not None
        return state.state

    await home.until(190)
    assert phone("sensor", "phone_room") == "Bedroom"
    await home.until(270)
    assert phone("device_tracker", "phone") == "home"
    await home.until(271)
    assert phone("device_tracker", "phone") == "not_home"
    assert phone("sensor", "phone_room") == "unknown"
    # The last scans that hear the tag start at 263.29, so they count until 323.29
    await home.until(326)
    assert home.rooms == [(0.5, "unknown"), (45.5, "Kitchen"), (325.5, "unknown")]


async def test_registry_entry(home: Home) -> None:
    """Add the sensor next to the tracker, among the diagnostic ones."""
    await start(home)
    entities = er.async_get(home.hass)
    entity, tracker = entities.async_get(ROOM), entities.async_get(TRACKER)
    assert entity is not None
    assert tracker is not None
    assert entity.device_id == tracker.device_id
    assert entity.config_subentry_id == tracker.config_subentry_id == "tag"
    assert entity.entity_category is EntityCategory.DIAGNOSTIC
    state = home.hass.states.get(ROOM)
    assert state is not None
    assert dict(state.attributes) == {"friendly_name": "Tag Room"}


@pytest.mark.parametrize(
    ("heard", "expected"), [([52, 57], "Kitchen"), ([57], "unknown")]
)
@pytest.mark.parametrize("source", ["device list", "expiry"])
async def test_callback_before_the_end_of_an_update(
    home: Home, source: str, heard: list[int], expected: str
) -> None:
    """Keep each reading, and count it once, when something else decides in between."""
    # On normal scans, the bedroom's slow answer holds up the update at 60.5
    home.radio.delays[BEDROOM, SHORT] = REFUSED
    # In the scans that are read at 55.83 and 60.89
    home.radio.hear(KITCHEN, heard)
    await start(home)
    await reply(home, 60.5, 3.0, speaker=BEDROOM)
    await home.until(62)
    coordinator = coordinator_of(home)
    if source == "device list":
        coordinator.graph_changed()
    else:
        coordinator._expire()  # noqa: SLF001 # pylint: disable=protected-access
    assert home.state == "unknown"
    await home.until(64)
    assert home.state == "home"
    await home.until(66)
    assert room(home) == expected
    # The next readings age out at 110.77, and the only one never chose a room
    await home.until(105)
    assert room(home) == expected


@pytest.mark.parametrize(
    ("answer", "expected"),
    [(QUICK, "Kitchen"), (BluetoothScanError("failed"), "unknown")],
)
async def test_same_value_after_a_scan_without_it(
    home: Home, answer: Reply, expected: str
) -> None:
    """Count a value again only if a scan that worked didn't hear the device since."""
    home.radio.hear(KITCHEN, [37, 47])
    await start(home, steady=KITCHEN)
    # The scan in between, which is read at 45.68
    await home.until(44)
    home.radio.script[KITCHEN] = [answer]
    await home.until(80)
    assert home.state == "home"
    assert room(home) == expected


async def test_old_room_does_not_come_back(home: Home) -> None:
    """Don't let readings from minutes ago make up for a new one, also not with a late reply."""
    home.radio.hear(KITCHEN, [42, 47, 303])
    home.radio.hear(BEDROOM, [303], -70)
    await start(home)
    await home.until(66)
    assert room(home) == "Kitchen"
    await home.until(300)
    assert (home.state, room(home)) == ("not_home", "unknown")
    home.radio.script[KITCHEN] = [1.5]
    home.rooms.clear()
    await home.until(385)
    assert (home.changes[-1], home.state) == ((330.5, "home"), "home")
    assert not home.rooms


async def test_first_readings_of_an_arrival_count(home: Home) -> None:
    """Keep what the speakers heard before the update that shows the device at home."""
    # In the scans that are read at 202.57 and 207.63
    home.radio.hear(KITCHEN, range(200, 400))
    await start(home)
    await home.until(209)
    assert home.state == "not_home"
    coordinator_of(home).graph_changed()
    await home.until(216)
    assert home.changes[-1] == (210.5, "home")
    assert room(home) == "Kitchen"


async def test_no_room_before_the_tracker_shows_home(home: Home) -> None:
    """Wait for the tracker, though two scans already heard the device."""
    # In the scans that are read at 217.75 and 222.81
    home.radio.hear(KITCHEN, range(212, 400))
    await start(home)
    await home.until(239)
    assert (home.state, room(home)) == ("not_home", "unknown")
    await home.until(246)
    assert (home.state, room(home)) == ("home", "Kitchen")


async def test_room_ends_before_the_device_leaves(home: Home) -> None:
    """Show no room for a silent device while its tracker still waits to show it away."""
    home.hass.config_entries.async_add_subentry(home.entry, tag(60))
    home.radio.hear(KITCHEN, range(100))
    await start(home)
    await home.until(300)
    # The last scan that heard it starts at 96.31. For the tracker, what the scans heard
    # since the last update counts from the first of them, which started at 86.19. So it's
    # away 90 + 60 seconds after that.
    assert home.rooms == [(0.5, "unknown"), (45.5, "Kitchen"), (160.5, "unknown")]
    assert home.changes[-1] == (236.19, "not_home")


async def test_room_while_the_tracker_is_unavailable(home: Home) -> None:
    """Show unknown, not unavailable, when the speakers stop answering."""
    home.radio.hear(KITCHEN, range(600))
    await start(home)
    await home.until(100)
    assert room(home) == "Kitchen"
    home.radio.offline |= {KITCHEN, BEDROOM}
    await home.until(500)
    assert (home.state, room(home)) == ("unavailable", "unknown")


async def test_room_after_a_failed_update(home: Home, google: Mock) -> None:
    """Show unavailable only while the updates fail, then the same room again."""
    google.return_value = [kitchen_speaker(), found("office", None, name="Office")]
    home.radio.hear(KITCHEN, range(200))
    home.radio.varying = {KITCHEN}
    await home.start()
    move(home, KITCHEN, "Kitchen")
    await home.until(59)
    office = runtime(home.entry).account.data["office"]
    office.ip_address, office.auth_token = "10.0.0.9", "token"
    home.radio.script["office"] = [RuntimeError("unexpected")]
    await home.until(89)
    assert (home.state, room(home)) == ("unavailable", "unavailable")
    await home.until(92)
    assert (home.state, room(home)) == ("home", "Kitchen")


async def test_new_readings_after_unavailable(home: Home, google: Mock) -> None:
    """Forget the readings with the room when the tracker stops showing home.

    Another speaker makes every update fail, but the kitchen's short scans go on.
    """
    google.return_value = [kitchen_speaker(), found("office", None, name="Office")]
    home.radio.hear(KITCHEN, range(400))
    home.radio.varying = {KITCHEN}
    await home.start()
    move(home, KITCHEN, "Kitchen")
    await home.until(40)
    office = runtime(home.entry).account.data["office"]
    office.ip_address, office.auth_token = "10.0.0.9", "token"
    home.radio.delays["office"] = RuntimeError("unexpected")
    # The tracker was last confirmed at 30.53, so it stops showing home at 330.53
    await home.until(331)
    home.radio.delays["office"] = QUICK
    await coordinator_of(home).async_refresh()
    assert home.state == "home"
    await home.until(336)
    assert room(home) == "unknown"
    await home.until(346)
    assert room(home) == "Kitchen"


async def test_room_after_a_clock_jump(home: Home) -> None:
    """Forget the room together with everything else that depends on the time."""
    home.radio.hear(KITCHEN, range(200))
    await start(home)
    await home.until(100)
    assert room(home) == "Kitchen"
    start_coverage_over(home, "clock")
    coordinator_of(home).graph_changed()
    assert (home.state, room(home)) == ("unknown", "unknown")


async def test_room_after_a_reload(home: Home) -> None:
    """Restore the tracker, but not the room."""
    home.radio.hear(KITCHEN, range(300))
    await start(home)
    await home.until(100)
    home.rooms.clear()
    assert await home.hass.config_entries.async_reload(home.entry.entry_id)
    assert (home.state, room(home)) == ("home", "unknown")
    await home.until(200)
    # The first update reads a normal scan at 130.5, so the first two short ones are read at
    # 135.59 and 140.65. The rooms are chosen every 5 seconds from 105 on.
    assert home.rooms[-2:] == [(100, "unknown"), (145, "Kitchen")]


@pytest.mark.parametrize(
    ("event", "earliest", "latest"),
    [
        ("disabled", 100, 110.5),
        ("no longer listed", 100, 105.5),
        # It comes at 136.76, and the speaker is then asked for a normal scan for 4 seconds
        ("404", 136.76, 140.5),
        # The last scan before it starts at 91.25
        ("silent", 151.25, 155.5),
    ],
)
async def test_speaker_drops_out(
    home: Home, event: str, earliest: float, latest: float
) -> None:
    """Leave out a speaker at once when its short scans end, else as its readings age."""
    home.radio.hear(KITCHEN, range(200), -50)
    home.radio.hear(BEDROOM, range(200), -70)
    await start(home)
    await home.until(100)
    assert room(home) == "Kitchen"
    if event == "disabled":
        devices = dr.async_get(home.hass)
        device = devices.async_get_device_by_identifier(
            (DOMAIN, KITCHEN), home.entry.entry_id
        )
        assert device is not None
        devices.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.USER)
    elif event == "no longer listed":
        runtime(home.entry).client.bluetooth_source_ids = {BEDROOM}
        coordinator_of(home).graph_changed()
    elif event == "404":
        await home.until(133)
        home.radio.script[KITCHEN] = [REFUSED]
        home.radio.delays[KITCHEN, 30] = SILENT
    else:
        home.radio.offline.add(KITCHEN)
    await home.until(latest + 0.1)
    changed, now = home.rooms[-1]
    assert now == "Bedroom"
    assert earliest < changed <= latest


async def test_no_room_after_all_return_to_normal_scans(home: Home) -> None:
    """Show no room until the next reload once short scans can't tell who is away."""
    home.radio.hear(KITCHEN, range(900))
    # Too slow to listen for 75 of 90 seconds
    home.radio.delays = {KITCHEN: 0.6, BEDROOM: 0.6}
    await start(home)
    await home.until(362)
    assert room(home) == "Kitchen"
    home.rooms.clear()
    await home.until(900)
    assert home.state == "home"
    # They return at the update at 362.5, once their open scans end
    ((changed, now),) = home.rooms
    assert now == "unknown"
    assert 362.5 < changed <= 375.5


async def test_changed_areas(home: Home) -> None:
    """Follow changes to a speaker's area within 5 seconds."""
    home.radio.hear(KITCHEN, range(200), -50)
    home.radio.hear(BEDROOM, range(200), -70)
    await start(home)
    await home.until(101)
    home.rooms.clear()
    move(home, KITCHEN, "Office")
    await home.until(111)
    areas = ar.async_get(home.hass)
    office = areas.async_get_area_by_name("Office")
    assert office is not None
    areas.async_update(office.id, name="Study")
    await home.until(121)
    # The nearest speaker has no area, so the bedroom would be wrong
    move(home, KITCHEN, None)
    await home.until(131)
    move(home, KITCHEN, "Kitchen")
    await home.until(141)
    assert home.rooms == [
        (105.5, "Office"),
        (115.5, "Study"),
        (125.5, "unknown"),
        (135.5, "Kitchen"),
    ]


@pytest.mark.parametrize("invalid", [127, 0])
@pytest.mark.parametrize(("valid", "expected"), [(None, "Bedroom"), (-50, "Kitchen")])
async def test_invalid_strength(
    home: Home, invalid: int, valid: int | None, expected: str
) -> None:
    """Leave out a value that no signal has, but not another address's valid one.

    The tracker still takes the device as heard.
    """
    home.hass.config_entries.async_add_subentry(
        home.entry, subentry({"irk": IRK.hex(), "room_sensor": True}, "tag", "Tag")
    )
    home.radio.hear(KITCHEN, range(100), invalid, rpa(IRK))
    if valid is not None:
        # Two different values, in the scans from 35.59 and 40.65 on
        other = rpa(IRK, b"\x53\x34\x56")
        home.radio.hear(KITCHEN, [37], valid, other)
        home.radio.hear(KITCHEN, [42], valid - 1, other)
    home.radio.hear(BEDROOM, range(40, 100), -70, rpa(IRK))
    await start(home, steady=KITCHEN)
    # Only the kitchen heard it so far
    await home.until(31)
    assert home.state == "home"
    await home.until(66)
    assert room(home) == expected


async def test_sensor_only_with_the_switch(home: Home) -> None:
    """Add the sensor for the devices with the switch on, and remove it when it goes off."""
    entries = home.hass.config_entries
    entries.async_add_subentry(home.entry, tag())
    entries.async_add_subentry(
        home.entry, subentry({"irk": IRK.hex()}, "phone", "Phone")
    )
    await start(home)
    entities = er.async_get(home.hass)

    def sensors() -> list[str]:
        return [
            entity.entity_id
            for entity in er.async_entries_for_config_entry(
                entities, home.entry.entry_id
            )
            if entity.domain == "sensor" and entity.config_subentry_id is not None
        ]

    assert sensors() == [ROOM]
    assert await entries.async_reload(home.entry.entry_id)
    assert sensors() == [ROOM]


@pytest.mark.parametrize("tracking", [True, False])
async def test_switch_off_removes_the_sensor(
    home: Home, tracking: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """Remove the sensor with one reload, also if tracking was turned off before."""
    caplog.set_level(logging.DEBUG)
    await start(home)
    await home.until(40)
    if not tracking:
        home.hass.config_entries.async_update_entry(
            home.entry, options={**TRACKING, "bluetooth_tracking": False}
        )
        await home.until(50)
    entities = er.async_get(home.hass)
    assert entities.async_get(ROOM) is not None
    caplog.clear()
    home.hass.config_entries.async_update_subentry(
        home.entry,
        home.entry.subentries["tag"],
        data={"mac": TAG, "additional_departure_delay": 0, "room_sensor": False},
    )
    await home.until(60)
    assert [
        message for message in caplog.messages if message.endswith("reloading...")
    ] == ["Room sensor turned on or off, reloading..."]
    assert entities.async_get(ROOM) is None
    assert entities.async_get(TRACKER) is not None


async def test_no_room_in_diagnostics(home: Home) -> None:
    """Show how the speakers scan, but not where the device is."""
    home.radio.hear(KITCHEN, range(100))
    await start(home)
    move(home, KITCHEN, "Pantry")
    await home.until(60)
    assert room(home) == "Pantry"
    diagnostics = await async_get_config_entry_diagnostics(home.hass, home.entry)
    assert "Pantry" not in json.dumps(diagnostics)


async def test_leftovers_of_the_bermuda_link(home: Home) -> None:
    """Load an entry that shared a tag with Bermuda, a link that was never released."""
    data = {"mac": TAG, "additional_departure_delay": 0, "share_with_bermuda": True}
    home.hass.config_entries.async_add_subentry(
        home.entry, subentry(data, "tag", "Tag")
    )
    connections = {
        (dr.CONNECTION_BLUETOOTH, "02:00:00:00:00:01"),
        (dr.CONNECTION_NETWORK_MAC, "02:00:00:00:00:02"),
    }
    devices = dr.async_get(home.hass)
    device = devices.async_get_or_create(
        config_entry_id=home.entry.entry_id,
        identifiers={(DOMAIN, KITCHEN)},
        connections=connections,
    )
    home.radio.hear(KITCHEN, range(100))
    await home.start({**TRACKING, "bluetooth_bermuda": True})
    await home.until(100)
    assert home.state == "home"
    # Normal scans, and no room sensor
    assert {what for _, what in home.radio.sent(KITCHEN)} == {None, 30}
    assert home.hass.states.get(ROOM) is None
    kept = devices.async_get_device_by_identifier(
        (DOMAIN, KITCHEN), home.entry.entry_id
    )
    assert kept is not None
    assert kept.id == device.id
    assert kept.connections == connections
    diagnostics = await async_get_config_entry_diagnostics(home.hass, home.entry)
    # The saved option is shown as it is
    assert json.dumps(diagnostics).count("bermuda") == 1
    assert "short_scans" not in home.scanner.diagnostics()[KITCHEN]
