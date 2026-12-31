"""Tests for sharing tag sightings with Bermuda.

They use Home Assistant's own Bluetooth integration, its storage and the device registry,
in simulated time; see speaker_home.py. Bermuda itself isn't a test dependency.
"""

# The entry's storage and Bluetooth's manager have no public way to look inside
# ruff: noqa: SLF001
# pylint: disable=protected-access

import asyncio
import json
import logging
import subprocess
import sys
from unittest.mock import Mock, patch

from bleak.backends.scanner import AdvertisementData
from bluetooth_data_tools import monotonic_time_coarse
from habluetooth import BaseHaRemoteScanner, BaseHaScanner
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.google_home.bermuda import scanner_id
from custom_components.google_home.bluetooth import BluetoothScanUnsupported
from custom_components.google_home.bluetooth_storage import async_history
from custom_components.google_home.const import DOMAIN

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth.storage import BluetoothStorage
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import area_registry as ar, device_registry as dr

# The home fixture is imported for pytest, which finds it here by its name
# pylint: disable-next=unused-import
from .speaker_home import (
    BEDROOM,
    KITCHEN,
    SHARING,
    TAG,
    Home,
    fixture_home,  # noqa: F401
)
from .test_bluetooth import IRK, rpa, subentry
from .test_coordinators import runtime

# pylint: enable=wrong-import-order

pytestmark = pytest.mark.virtual_time

# A scanner of another integration, and what it hears
PROXY = "11:22:33:44:55:66"
SERVICE = "0000abcd-0000-1000-8000-00805f9b34fb"


class Proxy(BaseHaRemoteScanner):
    """A Bluetooth proxy, which gives what it hears to Home Assistant's Bluetooth."""

    def hear(
        self, address: str, rssi: int, data: bytes, at: float | None = None
    ) -> None:
        """Hear an address with a name and data, now unless given a time."""
        self._async_on_advertisement(
            address,
            rssi,
            "Proxy's name",
            [],
            {SERVICE: data},
            {},
            None,
            {},
            asyncio.get_running_loop().time() if at is None else at,
        )


def device_of(home: Home, speaker: str = KITCHEN) -> dr.DeviceEntry:
    """Return the speaker's device."""
    device = dr.async_get(home.hass).async_get_device_by_identifier(
        (DOMAIN, speaker), home.entry.entry_id
    )
    assert device is not None
    return device


def link(speaker: str = KITCHEN) -> tuple[str, str]:
    """Return the connection by which Bermuda finds a speaker's device."""
    return "bluetooth", scanner_id(speaker)


async def share(home: Home) -> None:
    """Set up the home with Bermuda, up to when the speakers' first short scans finished."""
    await home.add_bermuda()
    await home.start()
    await home.until(33)


def test_scanner_id() -> None:
    """Give each speaker its own MAC address that no manufacturer assigned."""
    ids = {scanner_id(f"device {index}") for index in range(100)}
    assert len(ids) == 100
    for value in ids:
        # Bit 1 of the first byte marks a local address, and bit 0 would mark a group
        assert int(value[:2], 16) & 0b11 == 0b10
        assert value == dr.format_mac(value).upper()


def test_nothing_of_bluetooth_loads_while_off() -> None:
    """Import nothing of Home Assistant's Bluetooth integration with the integration."""
    code = """
import sys
import custom_components.google_home, custom_components.google_home.config_flow
import custom_components.google_home.device_tracker
loaded = {"habluetooth", "bleak", "homeassistant.components.bluetooth"} & set(sys.modules)
sys.exit(f"Loaded: {loaded}" if loaded else 0)
"""
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert (result.returncode, result.stderr) == (0, "")


@pytest.mark.parametrize(
    ("version", "supported"),
    [
        ("0.8.7", False),
        ("0.8.7-beta0", False),
        # A copy of the source code
        ("0.0.0", False),
        ("main", False),
        (None, False),
        ("0.9.0-pre1", True),
        # Bermuda names most pre-releases like this, which sorts before pre1
        ("0.9.0-beta1", True),
        ("0.9.1-beta0", True),
        ("0.9.0", True),
        ("0.10.0", True),
    ],
)
async def test_bermuda_version(
    home: Home, version: str | None, supported: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """Share only with a Bermuda that keeps other scanners' sensors, and say why not once."""
    proxy = Proxy(PROXY, "proxy", None, False)
    bluetooth.async_register_scanner(home.hass, proxy)
    await home.add_bermuda(version)
    await home.start()
    await home.until(130)

    shown = home.shown(KITCHEN)
    assert (shown is not None) is supported
    assert len(bluetooth.async_current_scanners(home.hass)) == (2 if supported else 1)
    assert caplog.text.count("they need Bermuda 0.9.0-pre1 or later") == (not supported)
    assert (link() in device_of(home).connections) is supported
    lengths = {what for _, what in home.radio.sent(KITCHEN, 60)}
    assert lengths == ({None, 2} if supported else {None, 30})
    if not supported:
        assert home.status(KITCHEN)["not_sharing_because"] == "bermuda_version"


async def test_bermuda_sees_each_scan(home: Home) -> None:
    """Show Bermuda the tag as each scan heard it, at the time when that scan began."""
    # The first two scans of 2 seconds are asked for at 30.53 and 32.59. A weak signal is
    # shown too, though it doesn't make the tag home.
    home.radio.hear(KITCHEN, [31], rssi=-60)
    home.radio.hear(KITCHEN, [33], rssi=-90)
    home.radio.hear(KITCHEN, [31], rssi=-50, address="11:11:11:11:11:11")
    await share(home)
    shown = home.shown(KITCHEN)
    assert shown is not None
    assert shown.connectable is False

    def rows() -> list[tuple[str, int, float]]:
        data = shown.discovered_devices_and_advertisement_data
        times = shown.discovered_device_timestamps
        assert set(times) == set(data)
        for device, advertisement in data.values():
            # Nothing but the signal strength
            assert advertisement == AdvertisementData(
                None, {}, {}, [], None, advertisement.rssi, ()
            )
            assert device.name is None
        return [
            (address, advertisement.rssi, round(times[address], 2))
            for address, (_, advertisement) in data.items()
        ]

    assert rows() == [(TAG, -60, 30.53)]
    await home.until(34.7)
    assert rows() == [(TAG, -90, 32.59)]
    # The next scan hears nothing
    await home.until(36.8)
    assert rows() == []


async def test_record_disappears_after_4_seconds(home: Home) -> None:
    """Hide a scan 4 seconds after its start, however Home Assistant looks for it."""
    await share(home)
    shown = home.shown(KITCHEN)
    assert shown is not None
    home.radio.offline.add(KITCHEN)
    await home.until(40)

    def found_by_address() -> list[BaseHaScanner]:
        assert not bluetooth.async_scanner_devices_by_address(
            home.hass, TAG, connectable=True
        )
        return [
            item.scanner
            for item in bluetooth.async_scanner_devices_by_address(
                home.hass, TAG, connectable=False
            )
        ]

    shown.show({TAG: -60}, 40)
    await home.until(43.9)
    assert list(shown.discovered_device_timestamps) == [TAG]
    assert [device.address for device in shown.discovered_devices] == [TAG]
    assert found_by_address() == [shown]
    assert shown.time_since_last_detection() == pytest.approx(3.9)
    await home.until(44.1)
    assert not shown.discovered_device_timestamps
    assert not shown.discovered_devices
    assert not shown.discovered_devices_and_advertisement_data
    assert found_by_address() == []


async def test_proxy_keeps_its_own_data(home: Home) -> None:
    """Never replace what a real proxy hears from the same tag, though it's weaker."""
    home.radio.hear(KITCHEN, range(30, 60), rssi=-40)
    proxy = Proxy(PROXY, "proxy", None, False)
    bluetooth.async_register_scanner(home.hass, proxy)
    await share(home)
    proxy.hear(TAG, -90, b"\x01")
    await home.until(40)
    proxy.hear(TAG, -91, b"\x02")

    shown = home.shown(KITCHEN)
    assert shown is not None and TAG in shown.discovered_device_timestamps
    # It must not count as hearing the tag for Home Assistant either
    assert not list(shown.discovered_addresses)
    (info,) = bluetooth.async_discovered_service_info(home.hass, False)
    assert (info.source, info.rssi, info.name) == (PROXY, -91, "Proxy's name")
    assert info.service_data == {SERVICE: b"\x02"}


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize(
    "names",
    [
        ("Kitchen", "Bedroom"),
        # Two alike, and one that habluetooth would take for a local adapter's name
        ("Kitchen", "Kitchen"),
        ("hci-room", "hci0"),
    ],
)
async def test_each_speaker_is_its_own_scanner(
    home: Home, google: Mock, names: tuple[str, str]
) -> None:
    """Link each speaker's scanner to its own device, whatever the speakers are called."""
    for device, name in zip(google.return_value, names, strict=True):
        device.device_name = name
    await share(home)
    registry = dr.async_get(home.hass)
    areas = {
        speaker: ar.async_get(home.hass).async_create(speaker).id
        for speaker in (KITCHEN, BEDROOM)
    }
    for speaker, area_id in areas.items():
        registry.async_update_device(device_of(home, speaker).id, area_id=area_id)
    for speaker, other in ((KITCHEN, BEDROOM), (BEDROOM, KITCHEN)):
        shown, other_shown = home.shown(speaker), home.shown(other)
        assert shown is not None and other_shown is not None
        assert shown is not other_shown
        # Two with one adapter name would take each other's place there
        adapters = bluetooth.api._get_manager(home.hass)._adapter_sources
        assert adapters[shown.adapter] == scanner_id(speaker)
        assert device_of(home, speaker).connections == {link(speaker)}
        # The way Bermuda gets from a scanner to a room
        (device,) = registry.async_get_devices(connections={link(speaker)})
        assert device.area_id == areas[speaker]
    # Home Assistant adds a Bluetooth entry for a scanner that says what it belongs to
    assert not home.hass.config_entries.flow.async_progress()
    assert not home.hass.config_entries.async_entries("bluetooth")

    first = home.shown(KITCHEN)
    assert await home.hass.config_entries.async_unload(home.entry.entry_id)
    assert not bluetooth.async_current_scanners(home.hass)
    await home.set_up()
    await home.until(100)
    # The link stays over a reload, and the scanner is new
    assert home.shown(KITCHEN) not in {None, first}
    assert device_of(home).connections == {link()}


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize("kind", ["bluetooth", "mac"])
@pytest.mark.parametrize(
    ("offset", "taken"),
    [(-4, False), *((offset, True) for offset in range(-3, 3)), (3, False)],
)
async def test_id_of_another_device(
    home: Home, offset: int, kind: str, taken: bool
) -> None:
    """Don't share a speaker whose ID Bermuda would take for another device's.

    Bermuda looks for a scanner's device at its address and at those up to 3 below and 2
    above.
    """
    ours = scanner_id(KITCHEN)
    near = f"{ours[:-2]}{int(ours[-2:], 16) + offset:02X}"
    other = MockConfigEntry(domain="other")
    other.add_to_hass(home.hass)
    dr.async_get(home.hass).async_get_or_create(
        config_entry_id=other.entry_id, connections={(kind, near)}
    )
    await share(home)
    assert home.status(KITCHEN)["sharing"] is not taken
    assert (link() in device_of(home).connections) is not taken
    assert home.status(BEDROOM)["sharing"] is True
    if taken:
        assert home.status(KITCHEN)["not_sharing_because"] == "id_in_use"


@pytest.mark.usefixtures("two_speakers")
async def test_id_of_another_scanner(home: Home) -> None:
    """Don't share a speaker whose ID another scanner uses, and leave that one alone."""
    other = Proxy(scanner_id(KITCHEN), "other", None, False)
    bluetooth.async_register_scanner(home.hass, other)
    await share(home)
    assert home.status(KITCHEN)["not_sharing_because"] == "id_in_use"
    found_scanner = bluetooth.async_scanner_by_source(home.hass, scanner_id(KITCHEN))
    assert found_scanner is other
    assert home.status(BEDROOM)["sharing"] is True


async def test_failed_link_is_undone(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """Unregister the scanner if the device can't be linked, and track with normal scans."""
    home.radio.hear(KITCHEN, range(200))
    registry = dr.async_get(home.hass)
    update = registry.async_update_device

    def fail(device_id: str, **changes: object) -> dr.DeviceEntry | None:
        if "new_connections" in changes:
            raise RuntimeError("unexpected")
        return update(device_id, **changes)  # type: ignore[arg-type]

    with patch.object(registry, "async_update_device", fail):
        await share(home)
        await home.until(130)
    assert not bluetooth.async_current_scanners(home.hass)
    assert not device_of(home).connections
    assert home.status(KITCHEN)["not_sharing_because"] == "failed"
    assert {what for _, what in home.radio.sent(KITCHEN)} == {None, 30}
    assert home.state == "home"
    # Not again at every update
    assert caplog.text.count("Could not show a speaker to Bermuda") == 1


async def test_failed_registration_leaves_an_empty_scanner(home: Home) -> None:
    """Keep tracking if registering fails midway, which can't be undone."""
    home.radio.hear(KITCHEN, range(200))
    register = bluetooth.async_register_scanner

    def fail(hass: HomeAssistant, scanner: BaseHaScanner) -> None:
        register(hass, scanner)
        raise RuntimeError("unexpected")

    with patch.object(bluetooth, "async_register_scanner", fail):
        await share(home)
        await home.until(130)
    shown = home.shown(KITCHEN)
    assert shown is not None and not shown.discovered_devices
    assert home.state == "home"
    assert {what for _, what in home.radio.sent(KITCHEN)} == {None, 30}
    # After a reload, its ID is still in use
    assert await home.hass.config_entries.async_reload(home.entry.entry_id)
    await home.until(200)
    assert home.status(KITCHEN)["not_sharing_because"] == "id_in_use"
    assert not device_of(home).connections


@pytest.mark.usefixtures("hass_storage")
async def test_other_scanners_saved_history(home: Home) -> None:
    """Leave alone what Home Assistant saved for another scanner with the same ID."""
    source = scanner_id(KITCHEN)
    manager = bluetooth.api._get_manager(home.hass)
    other = Proxy(source, "other", None, False)
    unregister = bluetooth.async_register_scanner(home.hass, other)
    # Loading drops what is older than a few minutes by the computer's own clock
    heard = monotonic_time_coarse()
    other.hear("22:22:22:22:22:22", -70, b"\x07", heard)
    other.hear("23:23:23:23:23:23", -71, b"\x08", heard - 60)
    unregister()
    await share(home)

    assert home.status(KITCHEN)["not_sharing_because"] == "foreign_history"
    assert home.shown(KITCHEN) is None
    assert not device_of(home).connections
    # Not tried again
    await home.until(130)
    assert home.radio.sent(KITCHEN)[-1][1] == 30

    # A restart: Bluetooth saves at shutdown, then loads
    manager._async_save_scanner_histories()
    await asyncio.sleep(6)
    storage = BluetoothStorage(home.hass)
    await storage.async_setup()
    history = storage.async_get_advertisement_history(source)
    assert history is not None
    assert {
        address: (
            device.name,
            advertisement.local_name,
            advertisement.rssi,
            advertisement.service_data,
        )
        for address, (
            device,
            advertisement,
        ) in history.discovered_device_advertisement_datas.items()
    } == {
        "22:22:22:22:22:22": ("Proxy's name", "Proxy's name", -70, {SERVICE: b"\x07"}),
        "23:23:23:23:23:23": ("Proxy's name", "Proxy's name", -71, {SERVICE: b"\x08"}),
    }
    # Saving converts the times to the wall clock and back
    assert history.discovered_device_timestamps == pytest.approx(
        {"22:22:22:22:22:22": heard, "23:23:23:23:23:23": heard - 60}, abs=1
    )


async def test_bluetooth_saves_no_rows(home: Home) -> None:
    """Let Home Assistant save the scanner's ID, but no address that it heard."""
    home.radio.hear(KITCHEN, range(30, 60))
    await share(home)
    shown = home.shown(KITCHEN)
    assert shown is not None and shown.discovered_devices
    manager = bluetooth.api._get_manager(home.hass)

    def saved_rows() -> object:
        history = manager.storage.async_get_advertisement_history(scanner_id(KITCHEN))
        assert history is not None
        return history.discovered_device_advertisement_datas

    # At shutdown
    manager._async_save_scanner_histories()
    assert saved_rows() == {}
    # When the scanner is unregistered
    assert await home.hass.config_entries.async_unload(home.entry.entry_id)
    assert saved_rows() == {}
    # Bermuda may still hold on to it
    assert not shown.discovered_devices


async def test_shares_only_devices_with_a_fixed_address(home: Home) -> None:
    """Share what the user tracks by MAC address, except an address of a tracked phone."""
    phone_address = rpa(IRK)
    strange = {"33:33:33:33:33:33": -127, "44:44:44:44:44:44": 0}
    strange |= {"55:55:55:55:55:55": 20}
    limits = {"66:66:66:66:66:66": -126, "77:77:77:77:77:77": -1}
    tracked = {"irk": {"irk": IRK.hex()}, "same": {"mac": phone_address}} | {
        address: {"mac": address} for address in strange | limits
    }
    for subentry_id, data in tracked.items():
        home.hass.config_entries.async_add_subentry(
            home.entry, subentry(data, subentry_id, subentry_id)
        )
    for address, rssi in (strange | limits | {phone_address: -50}).items():
        home.radio.hear(KITCHEN, [31], rssi, address)
    # A neighbour's device
    home.radio.hear(KITCHEN, [31], -50, "88:88:88:88:88:88")
    await share(home)
    shown = home.shown(KITCHEN)
    assert shown is not None
    assert {
        address: advertisement.rssi
        for address, (
            _,
            advertisement,
        ) in shown.discovered_devices_and_advertisement_data.items()
    } == limits


async def test_phones_alone_are_not_shared(home: Home) -> None:
    """Keep normal scans if the user turned on sharing for no phone."""
    home.hass.config_entries.async_add_subentry(
        home.entry, subentry({"irk": IRK.hex()}, "tag", "Tag")
    )
    await share(home)
    assert home.status(KITCHEN)["not_sharing_because"] == "nothing_to_share"
    assert home.radio.sent(KITCHEN)[-1][1] == 30


@pytest.mark.parametrize("reason", ["polling_off", "bluetooth_not_loaded"])
async def test_unmet_condition_ends_sharing(home: Home, reason: str) -> None:
    """Show nothing more, and return to normal scans, once a condition isn't met."""
    home.radio.hear(KITCHEN, range(30, 200))
    await share(home)
    shown = home.shown(KITCHEN)
    assert shown is not None and shown.discovered_devices
    if reason == "polling_off":
        home.hass.config_entries.async_update_entry(
            home.entry, pref_disable_polling=True
        )
    else:
        home.hass.config.components.remove("bluetooth")
    await home.until(36)
    assert not shown.discovered_devices
    await home.until(110)
    assert home.shown(KITCHEN) is None
    assert home.status(KITCHEN)["not_sharing_because"] == reason


async def test_removed_device_is_not_shared_until_the_reload(home: Home) -> None:
    """Stop sharing a device as soon as the user stops tracking it."""
    home.radio.hear(KITCHEN, range(30, 60))
    await share(home)
    shown = home.shown(KITCHEN)
    assert shown is not None and shown.discovered_devices
    with patch.object(home.hass.config_entries, "async_schedule_reload"):
        home.hass.config_entries.async_remove_subentry(home.entry, "tag")
        await home.until(36)
        assert not shown.discovered_devices


async def test_failing_to_unregister_does_not_stop_unload(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """Unload, with an empty scanner left, if Home Assistant can't remove the scanner."""
    home.radio.hear(KITCHEN, range(30, 60))
    register = bluetooth.async_register_scanner

    def broken(hass: HomeAssistant, scanner: BaseHaScanner) -> CALLBACK_TYPE:
        register(hass, scanner)
        return Mock(side_effect=RuntimeError("unexpected"))

    with patch.object(bluetooth, "async_register_scanner", broken):
        await share(home)
    shown = home.shown(KITCHEN)
    assert shown is not None and shown.discovered_devices
    assert await home.hass.config_entries.async_unload(home.entry.entry_id)
    assert home.entry.state is ConfigEntryState.NOT_LOADED
    assert not shown.discovered_devices
    assert "Could not remove a speaker's scanner" in caplog.text


async def test_unload_stops_sharing_first(home: Home) -> None:
    """Hide a speaker before unloading waits for anything."""
    home.radio.hear(KITCHEN, range(30, 60))
    await share(home)
    shown = home.shown(KITCHEN)
    assert shown is not None and shown.discovered_devices
    unload = home.hass.config_entries.async_unload_platforms_or_raise

    async def check(*args: object) -> None:
        assert not shown.discovered_devices
        assert home.shown(KITCHEN) is None
        await unload(*args)  # type: ignore[arg-type]

    with patch.object(
        home.hass.config_entries, "async_unload_platforms_or_raise", check
    ):
        assert await home.hass.config_entries.async_unload(home.entry.entry_id)


def opt_out(home: Home) -> None:
    """Save the options with sharing turned off, as the options form does."""
    home.hass.config_entries.async_update_entry(
        home.entry, options={**SHARING, "bluetooth_bermuda": False}
    )


async def test_opting_out_applies_before_the_reload(home: Home) -> None:
    """Hide the speakers and remove their links at once, then reload to normal scans."""
    home.radio.hear(KITCHEN, range(30, 200))
    await share(home)
    unrelated = ("bluetooth", "99:99:99:99:99:99")
    dr.async_get(home.hass).async_update_device(
        device_of(home).id, new_connections={unrelated, link()}
    )
    shown = home.shown(KITCHEN)
    assert shown is not None and shown.discovered_devices
    with patch.object(home.hass.config_entries, "async_schedule_reload") as reload:
        opt_out(home)
        # Without waiting for anything
        assert not shown.discovered_devices
        assert home.shown(KITCHEN) is None
        assert device_of(home).connections == {unrelated}
        # The loop still runs, but it shows nothing
        await home.until(40)
        assert not shown.discovered_devices
        assert home.shown(KITCHEN) is None
    reload.assert_called_once_with(home.entry.entry_id)
    assert await home.hass.config_entries.async_reload(home.entry.entry_id)
    since = home.hass.loop.time()
    await home.until(200)
    assert {what for _, what in home.radio.sent(KITCHEN, since)} == {None, 30}


async def test_opting_out_while_signed_out(home: Home) -> None:
    """Remove the links in a setup that can't sign in."""
    await share(home)
    assert await home.hass.config_entries.async_unload(home.entry.entry_id)
    # Not loaded, so nothing but the next setup can do it
    opt_out(home)
    assert link() in device_of(home).connections
    with patch(
        "custom_components.google_home.bluetooth_storage.BluetoothHistory.async_load",
        side_effect=ConfigEntryAuthFailed,
    ):
        assert not await home.hass.config_entries.async_setup(home.entry.entry_id)
    assert home.entry.state is ConfigEntryState.SETUP_ERROR
    assert not device_of(home).connections


async def test_failed_opt_out_does_not_stop_setup(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """Set up with a link that can't be removed, and try again at the next setup."""
    await share(home)
    assert await home.hass.config_entries.async_unload(home.entry.entry_id)
    opt_out(home)
    with patch(
        "custom_components.google_home.bermuda.scanner_id",
        side_effect=RuntimeError("unexpected"),
    ):
        await home.set_up()
    assert "Could not remove the speakers' links to Bermuda" in caplog.text
    assert link() in device_of(home).connections
    assert await home.hass.config_entries.async_reload(home.entry.entry_id)
    assert not device_of(home).connections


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
    await home.add_bermuda()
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
    assert source["last"] == pytest.approx(1_800_000_000 + last, abs=0.01)
    assert TAG not in saved.upper()


async def test_no_address_in_logs_or_diagnostics(
    home: Home, caplog: pytest.LogCaptureFixture
) -> None:
    """Keep addresses to the scanner, also when things fail."""
    caplog.set_level(logging.DEBUG)
    home.radio.hear(KITCHEN, range(200))
    bermuda = await home.add_bermuda()
    await home.start()
    await home.until(100)
    home.radio.script[KITCHEN] = [BluetoothScanUnsupported("404")]
    await home.until(130)
    assert await home.hass.config_entries.async_unload(bermuda.entry_id)
    await home.until(200)
    ours = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components.google_home")
    ]
    assert any("starts short Bluetooth scans" in line for line in ours)
    diagnostics = json.dumps(home.scanner.diagnostics())
    for address in (TAG, scanner_id(KITCHEN)):
        assert address not in diagnostics.upper()
        assert not [line for line in ours if address in line.upper()]


@pytest.mark.usefixtures("two_speakers")
async def test_excluded_speaker_is_not_shared(home: Home) -> None:
    """Share only the speakers that scan."""
    await home.add_bermuda()
    await home.start({**SHARING, "bluetooth_excluded_speakers": [KITCHEN]})
    await home.until(33)
    assert home.shown(KITCHEN) is None
    assert home.radio.sent(KITCHEN) == []
    assert home.shown(BEDROOM) is not None


async def test_removed_speaker_stops_sharing(home: Home, google: Mock) -> None:
    """Stop showing a speaker once Google no longer lists it, without waiting for its loop."""
    await share(home)
    shown = home.shown(KITCHEN)
    assert shown is not None
    client = runtime(home.entry).client
    with patch.object(client, "bluetooth_source_ids", set()):
        coordinator = runtime(home.entry).bluetooth
        assert coordinator is not None
        home.scanner.evaluate()
        assert home.shown(KITCHEN) is None
        since = home.hass.loop.time()
        await home.until(60)
        assert home.radio.sent(KITCHEN, since) == []
    assert google.called
