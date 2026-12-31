"""Tests for sharing phones tracked by IRK with Bermuda, one by one.

They run in simulated time with invented keys; see speaker_home.py. Private BLE Device is
Home Assistant's own. Bermuda is only an entry, whose Area sensor the tests make: the real
one adds it, with the IRK as its unique ID, once it has found the phone.
"""

import json
import logging
from unittest.mock import patch

from bluetooth_data_tools import get_cipher_for_irk, resolve_private_address
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.google_home.bluetooth import BluetoothScanUnsupported
from custom_components.google_home.diagnostics import async_get_config_entry_diagnostics

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

# The home fixture is imported for pytest, which finds it here by its name
# pylint: disable-next=unused-import
from .speaker_home import (
    BEDROOM,
    KITCHEN,
    QUICK,
    SHARING,
    TAG,
    Home,
    fixture_home,  # noqa: F401
)
from .test_bluetooth import IRK, rpa, subentry

# pylint: enable=wrong-import-order

pytestmark = [
    pytest.mark.virtual_time,
    pytest.mark.usefixtures("two_speakers"),
]

ADDRESS = rpa(IRK)
NEXT_ADDRESS = rpa(IRK, b"\x63\x01\x02")
OTHER_IRK = bytes(range(16, 32))
OTHER_ADDRESS = rpa(OTHER_IRK)
NEIGHBOUR = rpa(bytes(range(32, 48)))
PHONE = {"irk": IRK.hex(), "share_with_bermuda": True}
SPEAKERS = (KITCHEN, BEDROOM)
# Two keys that resolve one address, found by trying: it has only 24 bits of their hash
TWO_IRKS = ((2188).to_bytes(16), (5577).to_bytes(16))
SHARED_ADDRESS = "52:34:56:DD:D8:06"


async def add_private_ble(home: Home, irk: bytes = IRK) -> MockConfigEntry:
    """Add a phone to Home Assistant's Private BLE Device, as its form does."""
    entry = MockConfigEntry(
        domain="private_ble_device", data={"irk": irk.hex()}, unique_id=irk.hex()
    )
    entry.add_to_hass(home.hass)
    assert await home.hass.config_entries.async_setup(entry.entry_id)
    await home.hass.async_block_till_done()
    return entry


def add_area_sensor(home: Home, bermuda: MockConfigEntry, irk: bytes = IRK) -> str:
    """Add the sensor of a phone that Bermuda found, but whose room it doesn't know."""
    sensor = er.async_get(home.hass).async_get_or_create(
        "sensor", "bermuda", irk.hex(), config_entry=bermuda
    )
    home.hass.states.async_set(sensor.entity_id, "unknown")
    return sensor.entity_id


def track(home: Home, **tracked: dict[str, object]) -> None:
    """Track devices, by subentry ID."""
    for subentry_id, data in tracked.items():
        home.hass.config_entries.async_add_subentry(
            home.entry, subentry(data, subentry_id, subentry_id)
        )


async def share(home: Home, **tracked: dict[str, object]) -> MockConfigEntry:
    """Share the devices up to 33 seconds, when each speaker shows its first short scan.

    Its next one is under way then, from 32.59 to 34.65 seconds.
    """
    track(home, **tracked)
    bermuda = await home.add_bermuda()
    await add_private_ble(home)
    add_area_sensor(home, bermuda)
    await home.start()
    await home.until(33)
    return bermuda


def shown(home: Home, speaker: str = KITCHEN) -> set[str]:
    """Return the addresses that Bermuda sees from a speaker."""
    scanner = home.shown(speaker)
    if scanner is None:
        return set()
    return set(scanner.discovered_devices_and_advertisement_data)


def hear(home: Home, *addresses: str, until: int = 300) -> None:
    """Let the kitchen speaker hear addresses all the time."""
    for address in addresses:
        home.radio.hear(KITCHEN, [at / 2 for at in range(until * 2)], -50, address)


async def ever_shown(home: Home, until: float) -> set[str]:
    """Return every address that Bermuda sees from now until this time."""
    seen: set[str] = set()
    while home.hass.loop.time() < until:
        seen |= shown(home)
        await home.until(home.hass.loop.time() + 0.25)
    return seen


def lengths(home: Home, speaker: str, since: float) -> set[int]:
    """Return the lengths of the scans that a speaker was asked for."""
    return {length for _, length in home.radio.sent(speaker, since) if length}


def set_data(home: Home, subentry_id: str, **changes: object) -> None:
    """Change what is saved for a tracked device, as its form does."""
    tracked = home.entry.subentries[subentry_id]
    home.hass.config_entries.async_update_subentry(
        home.entry, tracked, data={**tracked.data, **changes}
    )


def refusal(home: Home, subentry_id: str = "phone") -> str | None:
    """Return why a device can't be shared now, as the diagnostics say."""
    return home.scanner.not_shared_because()[subentry_id]


async def test_shares_each_current_address(home: Home) -> None:
    """Share every address that the phone has now, and nobody else's."""
    hear(home, ADDRESS, until=100)
    # Both at once for a while, as a phone can send with two
    home.radio.hear(KITCHEN, range(60, 200), -70, NEXT_ADDRESS)
    hear(home, OTHER_ADDRESS, NEIGHBOUR)
    await share(home, phone=PHONE, other={"irk": OTHER_IRK.hex()})
    assert await ever_shown(home, 58) == {ADDRESS}
    await home.until(70)
    assert shown(home) == {ADDRESS, NEXT_ADDRESS}
    await home.until(110)
    assert await ever_shown(home, 195) == {NEXT_ADDRESS}
    assert refusal(home, "other") == "switch_off"
    # The kitchen's signal strength, and no name
    scanner = home.shown(KITCHEN)
    assert scanner is not None
    (row,) = scanner.discovered_devices_and_advertisement_data.values()
    assert row[1].rssi == -70
    assert row[0].name is None


async def test_one_phone_changes_the_scans_of_all_speakers(home: Home) -> None:
    """Run short scans everywhere for one phone, and still tell when it leaves."""
    hear(home, ADDRESS, until=100)
    await share(home, phone=PHONE)

    def tracker() -> str:
        state = home.hass.states.get("device_tracker.phone")
        assert state is not None
        return state.state

    await home.until(100)
    assert tracker() == "home"
    for speaker in SPEAKERS:
        assert lengths(home, speaker, 31) == {2}
    # The next decision after 90 seconds in which nobody heard it
    await home.until(220)
    assert tracker() == "not_home"


async def test_phone_after_a_speaker_refused_short_scans(home: Home) -> None:
    """Share only the chosen phone again once a speaker stops answering with 404.

    The times of the retries are tested in test_short_scan_retries.py.
    """
    hear(home, ADDRESS, OTHER_ADDRESS)
    home.radio.delays[KITCHEN, 2] = (QUICK, BluetoothScanUnsupported("404"))
    await share(home, phone=PHONE, other={"irk": OTHER_IRK.hex()})
    assert await ever_shown(home, 100) == set()
    assert home.status(KITCHEN)["not_sharing_because"] == "short_scans_not_supported"
    assert refusal(home) is None
    # The other speaker goes on, and normal scans still find the phone
    assert home.status(BEDROOM)["sharing"] is True
    assert lengths(home, KITCHEN, 31) == {30}

    del home.radio.delays[KITCHEN, 2]
    assert await ever_shown(home, 250) == {ADDRESS}
    assert home.status(KITCHEN)["sharing"] is True
    state = home.hass.states.get("device_tracker.phone")
    assert state is not None
    assert state.state == "home"


@pytest.mark.parametrize(
    "case",
    [
        "switch_missing",
        "switch_off",
        "not_in_private_ble",
        "private_ble_disabled",
        "no_area_sensor",
        "area_sensor_disabled",
        "area_sensor_without_state",
        "area_sensor_only_restored",
    ],
)
async def test_each_condition_is_needed(home: Home, case: str) -> None:
    """Keep all speakers on normal scans while a phone doesn't meet each condition."""
    hear(home, ADDRESS)
    phone: dict[str, object] = {"irk": IRK.hex()}
    if case != "switch_missing":
        phone["share_with_bermuda"] = case != "switch_off"
    track(home, phone=phone)
    bermuda = await home.add_bermuda()
    if case != "not_in_private_ble":
        private_ble = await add_private_ble(home)
        if case == "private_ble_disabled":
            await home.hass.config_entries.async_set_disabled_by(
                private_ble.entry_id, ConfigEntryDisabler.USER
            )
    if case != "no_area_sensor":
        area = add_area_sensor(home, bermuda)
        if case == "area_sensor_disabled":
            # Its state stays here, as no real sensor removes it
            er.async_get(home.hass).async_update_entity(
                area, disabled_by=er.RegistryEntryDisabler.USER
            )
        elif case == "area_sensor_without_state":
            home.hass.states.async_remove(area)
        elif case == "area_sensor_only_restored":
            home.hass.states.async_set(area, "unavailable", {"restored": True})
    await home.start()
    assert not await ever_shown(home, 130)
    for speaker in SPEAKERS:
        assert lengths(home, speaker, 0) == {30}
        assert home.status(speaker)["not_sharing_because"] == "nothing_to_share"
    assert refusal(home) == (
        "switch_off"
        if case.startswith("switch")
        else "not_in_private_ble_device"
        if "private_ble" in case
        else "not_in_bermuda"
    )


async def test_phone_that_bermuda_finds_later(home: Home) -> None:
    """Start sharing without a reload once the user finished the setup elsewhere."""
    hear(home, ADDRESS)
    track(home, phone=PHONE)
    bermuda = await home.add_bermuda()
    await home.start()
    await home.until(70)
    assert refusal(home) == "not_in_private_ble_device"
    await add_private_ble(home)
    assert refusal(home) == "not_in_bermuda"
    await home.until(100)
    assert lengths(home, KITCHEN, 0) == {30}
    add_area_sensor(home, bermuda)
    assert refusal(home) is None
    await home.until(130)
    assert shown(home) == {ADDRESS}


async def test_phone_chosen_from_private_ble_is_not_shared(home: Home) -> None:
    """Leave the switch off for a phone copied from Private BLE Device."""
    hear(home, ADDRESS, TAG)
    await share(home, tag={"mac": TAG})
    (private_ble,) = home.hass.config_entries.async_entries("private_ble_device")
    flow = home.hass.config_entries.subentries
    form = await flow.async_init(
        (home.entry.entry_id, "bluetooth_device"), context={"source": "user"}
    )
    await flow.async_configure(
        form["flow_id"],
        {"name": "Phone", "private_ble_device": private_ble.entry_id},
    )
    phone = next(
        subentry_id
        for subentry_id, tracked in home.entry.subentries.items()
        if tracked.data.get("irk") == IRK.hex()
    )
    assert await ever_shown(home, 100) == {TAG}
    assert refusal(home, phone) == "switch_off"


async def test_switch_applies_at_once_and_keeps_the_tracker(home: Home) -> None:
    """Turn sharing of one phone off and on without a reload or a change of its state."""
    hear(home, ADDRESS, TAG)
    await share(home, phone=PHONE, tag={"mac": TAG})
    assert shown(home) == {ADDRESS, TAG}
    scanner = home.scanner
    await home.until(100.7)
    changes: list[str] = []
    async_track_state_change_event(
        home.hass,
        "device_tracker.phone",
        lambda event: changes.append(getattr(event.data["new_state"], "state", "")),
    )
    assert home.radio.sent(KITCHEN)[-1][1] == 2
    set_data(home, "phone", share_with_bermuda=False)
    # Without waiting for anything
    assert shown(home) == {TAG}
    # Also not from the scan that was under way
    assert await ever_shown(home, 160) == {TAG}
    set_data(home, "phone", share_with_bermuda=True)
    await home.until(166)
    assert shown(home) == {ADDRESS, TAG}
    assert home.scanner is scanner
    state = home.hass.states.get("device_tracker.phone")
    assert state is not None and state.state == "home"
    # Its attributes may change
    assert set(changes) <= {"home"}


@pytest.mark.parametrize(
    ("change", "left"),
    [
        ("tracking_off", set()),
        ("option_off", set()),
        ("polling_off", set()),
        ("phone_deleted", {TAG}),
    ],
)
async def test_change_of_the_entry_hides_at_once(
    home: Home, change: str, left: set[str]
) -> None:
    """Hide what may no longer be shown in the same call, without help of the reload."""
    hear(home, ADDRESS, TAG)
    await share(home, phone=PHONE, tag={"mac": TAG})
    assert shown(home) == {ADDRESS, TAG}
    entries = home.hass.config_entries
    # Bermuda keeps a reference to it
    scanner = home.shown(KITCHEN)
    assert scanner is not None
    with patch.object(entries, "async_schedule_reload"):
        if change == "phone_deleted":
            entries.async_remove_subentry(home.entry, "phone")
        elif change == "polling_off":
            entries.async_update_entry(home.entry, pref_disable_polling=True)
        else:
            option = {
                "tracking_off": "bluetooth_tracking",
                "option_off": "bluetooth_bermuda",
            }[change]
            entries.async_update_entry(home.entry, options={**SHARING, option: False})
        assert set(scanner.discovered_devices_and_advertisement_data) == left
        # Also nothing more from the scan that was under way
        assert await ever_shown(home, 45) <= left


@pytest.mark.parametrize(
    "change", ["private_ble_disabled", "private_ble_removed", "bermuda_unloaded"]
)
async def test_change_elsewhere_ends_sharing(home: Home, change: str) -> None:
    """Hide the phone within 4 seconds, and return both speakers to normal scans."""
    hear(home, ADDRESS)
    bermuda = await share(home, phone=PHONE)
    assert shown(home) == {ADDRESS}
    entries = home.hass.config_entries
    (private_ble,) = entries.async_entries("private_ble_device")
    if change == "private_ble_disabled":
        await entries.async_set_disabled_by(
            private_ble.entry_id, ConfigEntryDisabler.USER
        )
    elif change == "private_ble_removed":
        await entries.async_remove(private_ble.entry_id)
    else:
        assert await entries.async_unload(bermuda.entry_id)
    await home.until(37)
    assert not await ever_shown(home, 70)
    since = home.hass.loop.time()
    await home.until(200)
    for speaker in SPEAKERS:
        assert lengths(home, speaker, since) == {30}
    if change == "private_ble_disabled":
        await entries.async_set_disabled_by(private_ble.entry_id, None)
        await home.until(235)
        assert shown(home) == {ADDRESS}


@pytest.mark.parametrize("silent", [False, True])
async def test_disabled_area_sensor_hides_the_phone(home: Home, silent: bool) -> None:
    """Leave the phone out of the scan under way, though the sensor's state lingers."""
    hear(home, ADDRESS, TAG)
    await share(home, phone=PHONE, tag={"mac": TAG})
    registry = er.async_get(home.hass)
    area = registry.async_get_entity_id("sensor", "bermuda", IRK.hex())
    assert area is not None
    registry.async_update_entity(area, disabled_by=er.RegistryEntryDisabler.USER)
    assert home.hass.states.get(area) is not None
    if silent:
        home.radio.offline.add(KITCHEN)
    await home.until(35)
    # Without an answer, the scan before it stays, for 4 seconds from its start at 30.53
    assert shown(home) == (set() if silent else {TAG})
    assert await ever_shown(home, 60) == (set() if silent else {TAG})


async def test_only_private_ble_tracker_disabled(home: Home) -> None:
    """Go on sharing if the user only disabled the other integration's tracker."""
    hear(home, ADDRESS)
    await share(home, phone=PHONE)
    registry = er.async_get(home.hass)
    tracker = registry.async_get_entity_id(
        "device_tracker", "private_ble_device", f"{IRK.hex()}_device_tracker"
    )
    assert tracker is not None
    registry.async_update_entity(tracker, disabled_by=er.RegistryEntryDisabler.USER)
    await home.until(60)
    assert shown(home) == {ADDRESS}


@pytest.mark.parametrize("order", ["mac_first", "irk_first", "saved_before"])
async def test_deleting_an_irk_does_not_share_its_address(
    home: Home, order: str
) -> None:
    """Never share an address that the user also entered, once an IRK resolved it."""
    hear(home, ADDRESS, TAG)
    devices: dict[str, dict[str, object]] = {
        "same": {"mac": ADDRESS},
        "phone": {"irk": IRK.hex()},
    }
    if order == "saved_before":
        # Saved by an earlier version, so that only setup can mark it
        await share(home, tag={"mac": TAG}, **devices)
    else:
        await share(home, tag={"mac": TAG})
        for key in devices if order == "mac_first" else reversed(devices):
            track(home, **{key: devices[key]})
        await home.until(70)
    assert refusal(home, "same") == "address_of_phone"
    assert ADDRESS not in await ever_shown(home, 100)

    home.hass.config_entries.async_remove_subentry(home.entry, "phone")
    seen = await ever_shown(home, 170)
    assert seen == {TAG}
    assert refusal(home, "same") == "address_of_phone"
    # The mark says nothing of the key
    assert dict(home.entry.subentries["same"].data) == {
        "mac": ADDRESS,
        "share_with_bermuda": False,
    }

    # Adding it again is the way to share it
    home.hass.config_entries.async_remove_subentry(home.entry, "same")
    track(home, again={"mac": ADDRESS})
    await home.until(240)
    assert shown(home) == {ADDRESS, TAG}


async def test_adding_an_irk_hides_its_address_at_once(home: Home) -> None:
    """Hide a phone shared by MAC address once its IRK is tracked, and for good."""
    hear(home, ADDRESS, TAG)
    await share(home, tag={"mac": TAG}, same={"mac": ADDRESS})
    assert shown(home) == {ADDRESS, TAG}
    with patch.object(home.hass.config_entries, "async_schedule_reload"):
        track(home, phone={"irk": IRK.hex()})
        assert shown(home) == {TAG}
        # Before a reload, whose setup would also see both
        home.hass.config_entries.async_remove_subentry(home.entry, "phone")
    assert await home.hass.config_entries.async_reload(home.entry.entry_id)
    await home.until(70)
    assert await ever_shown(home, 100) == {TAG}


async def test_irk_deleted_while_signed_out(home: Home) -> None:
    """Never share its address after a setup that failed, as nothing listened then."""
    hear(home, ADDRESS, TAG)
    track(home, same={"mac": ADDRESS}, phone={"irk": IRK.hex()}, tag={"mac": TAG})
    with patch(
        "custom_components.google_home.bluetooth_storage.BluetoothHistory.async_load",
        side_effect=ConfigEntryAuthFailed,
    ):
        assert not await home.hass.config_entries.async_setup(home.entry.entry_id)
    home.hass.config_entries.async_remove_subentry(home.entry, "phone")
    assert await home.hass.config_entries.async_unload(home.entry.entry_id)
    await share(home)
    assert await ever_shown(home, 60) == {TAG}


async def test_address_added_during_setup_is_marked(home: Home) -> None:
    """Never share an address that the user entered while setup was already running."""
    hear(home, ADDRESS, TAG)
    entries = home.hass.config_entries
    refresh = entries.async_forward_entry_setups

    async def add_then_forward(*args: object) -> None:
        track(home, same={"mac": ADDRESS})
        await refresh(*args)  # type: ignore[arg-type]

    with patch.object(entries, "async_forward_entry_setups", add_then_forward):
        await share(home, tag={"mac": TAG}, phone={"irk": IRK.hex()})
    entries.async_remove_subentry(home.entry, "phone")
    await home.until(70)
    assert await ever_shown(home, 100) == {TAG}


@pytest.mark.parametrize("irk", [IRK, OTHER_IRK])
async def test_adding_an_irk_reloads_once(home: Home, irk: bytes) -> None:
    """Reload once for one added phone, also if a tracked address is found to be its."""
    await share(home, same={"mac": ADDRESS})
    entries = home.hass.config_entries
    with patch.object(entries, "async_schedule_reload") as reload:
        track(home, phone={"irk": irk.hex()})
        await home.until(34)
    reload.assert_called_once_with(home.entry.entry_id)


async def test_switch_decides_over_the_mac_address(home: Home) -> None:
    """Share an address entered twice as the phone's, by the phone's switch."""
    hear(home, ADDRESS)
    await share(home, phone=PHONE, same={"mac": ADDRESS})
    assert shown(home) == {ADDRESS}
    assert refusal(home, "same") == "address_of_phone"
    set_data(home, "phone", share_with_bermuda=False)
    assert not await ever_shown(home, 60)


@pytest.mark.parametrize("both", [False, True])
async def test_two_irks_that_resolve_one_address(home: Home, both: bool) -> None:
    """Share an address only if every phone that it could be is shared."""
    first, second = TWO_IRKS
    for irk in TWO_IRKS:
        assert resolve_private_address(get_cipher_for_irk(irk), SHARED_ADDRESS)
    hear(home, SHARED_ADDRESS, TAG)
    track(
        home,
        tag={"mac": TAG},
        first={"irk": first.hex(), "share_with_bermuda": True},
        second={"irk": second.hex(), "share_with_bermuda": both},
    )
    bermuda = await home.add_bermuda()
    for irk in TWO_IRKS:
        await add_private_ble(home, irk)
        add_area_sensor(home, bermuda, irk)
    await home.start()
    assert await ever_shown(home, 60) == {TAG} | ({SHARED_ADDRESS} if both else set())


async def test_no_key_or_address_in_logs_or_diagnostics(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """Give a reason for each device, but no key or address, also when devices change."""
    caplog.set_level(logging.DEBUG)
    hear(home, ADDRESS, TAG)
    await share(
        home, phone=PHONE, same={"mac": ADDRESS}, other={"irk": OTHER_IRK.hex()}
    )
    assert shown(home) == {ADDRESS}
    diagnostics = await async_get_config_entry_diagnostics(home.hass, home.entry)
    bluetooth = diagnostics["bluetooth"]
    assert isinstance(bluetooth, dict)
    assert {
        key: tracker["not_shared_because"]
        for key, tracker in bluetooth["trackers"].items()
    } == {"phone": None, "same": "address_of_phone", "other": "switch_off"}
    set_data(home, "phone", share_with_bermuda=False)
    home.hass.config_entries.async_remove_subentry(home.entry, "phone")
    await home.until(110)
    ours = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components.google_home")
    )
    assert "Bluetooth device removed from tracking" in ours
    for text in (json.dumps(diagnostics), ours):
        for private in (IRK.hex(), OTHER_IRK.hex(), ADDRESS):
            assert private.lower() not in text.lower()


async def test_diagnostics_without_sharing(home: Home) -> None:
    """Say nothing of Bermuda while the option is off."""
    track(home, phone=PHONE)
    await home.start({"bluetooth_tracking": True})
    diagnostics = await async_get_config_entry_diagnostics(home.hass, home.entry)
    bluetooth = diagnostics["bluetooth"]
    assert isinstance(bluetooth, dict)
    assert bluetooth["trackers"] == {"phone": {"state": "unknown"}}
