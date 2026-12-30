"""Experimental sharing of sightings with Bermuda, which guesses a device's room.

Each speaker appears to Bermuda as a Bluetooth scanner, linked to the speaker's
device and so to its area. Devices tracked by MAC address are shared, and those
tracked by IRK that the user chose one by one. Nothing is shared unless the option is
on and a Bermuda version that can handle such scanners is loaded.

Bermuda gets a phone's current addresses, never its IRK: it matches them with the one
that Home Assistant's Private BLE Device integration has.
"""

from collections.abc import Iterable
import hashlib
import logging
from typing import TYPE_CHECKING

from awesomeversion import AwesomeVersion
from bluetooth_data_tools import get_cipher_for_irk, resolve_private_address

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import ATTR_RESTORED, CONF_MAC, Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.loader import IntegrationNotLoaded, async_get_loaded_integration

from .const import (
    BERMUDA_MIN_VERSION,
    CONF_BLUETOOTH_BERMUDA,
    CONF_BLUETOOTH_TRACKING,
    CONF_IRK,
    CONF_SHARE_WITH_BERMUDA,
    DOMAIN,
    SUBENTRY_BLUETOOTH_DEVICE,
)
from .types import GoogleHomeConfigEntry

if TYPE_CHECKING:
    from .bermuda_scanner import SpeakerScanner

_LOGGER: logging.Logger = logging.getLogger(__package__)

BERMUDA_DOMAIN = "bermuda"
BLUETOOTH_DOMAIN = "bluetooth"
PRIVATE_BLE_DOMAIN = "private_ble_device"
# Refusals that another try can't change, so they last until reload
LASTING_REFUSALS = {"foreign_history", "failed"}


def scanner_id(device_id: str) -> str:
    """Return the made-up MAC address that identifies a speaker to Bermuda.

    It's the same after every restart, and says nothing about the speaker. The first
    byte marks it as locally administered and as one device's.
    """
    digest = hashlib.sha256(f"ha-google-home scanner {device_id}".encode()).digest()
    first = digest[0] & 0xFC | 0x02
    return ":".join(f"{byte:02X}" for byte in (first, *digest[1:6]))


def looked_up_connections(source: str) -> set[tuple[str, str]]:
    """Return the connections by which Bermuda looks for a scanner's device.

    It also tries the addresses next to the scanner's, as one device's Wi-Fi and
    Bluetooth addresses are.
    """
    prefix, last = source[:-2], int(source[-2:], 16)
    addresses = [
        f"{prefix}{last + offset:02X}"
        for offset in range(-3, 3)
        if 0 <= last + offset <= 0xFF
    ]
    return {(dr.CONNECTION_BLUETOOTH, address) for address in addresses} | {
        (dr.CONNECTION_NETWORK_MAC, address.lower()) for address in addresses
    }


def release_of(version: AwesomeVersion) -> tuple[int, ...]:
    """Return the version without its pre-release part, or zeros if it isn't one."""
    return tuple(version.section(index) for index in range(3))


class TrackedForBermuda:
    """The devices that the user tracks now, and why Bermuda can't get some of them.

    Reads the entry, not the scanner, so that a changed or removed device counts before
    the reload.
    """

    def __init__(self, hass: HomeAssistant, entry: GoogleHomeConfigEntry) -> None:
        """Check each tracked device."""
        subentries = list(entry.get_subentries_of_type(SUBENTRY_BLUETOOTH_DEVICE))
        phones = [subentry for subentry in subentries if subentry.data.get(CONF_IRK)]
        # Why a device can't be shared, or None, by subentry ID
        self.refusals = {
            phone.subentry_id: _phone_refusal(hass, phone) for phone in phones
        }
        self._phones = [
            (
                get_cipher_for_irk(bytes.fromhex(phone.data[CONF_IRK])),
                self.refusals[phone.subentry_id] is None,
            )
            for phone in phones
        ]
        self._macs: set[str] = set()
        for subentry in subentries:
            if not (mac := subentry.data.get(CONF_MAC)):
                continue
            if subentry.data.get(CONF_SHARE_WITH_BERMUDA) is False:
                self.refusals[subentry.subentry_id] = "address_of_phone"
            else:
                self.refusals[subentry.subentry_id] = None
                self._macs.add(mac)

    def is_phone(self, address: str) -> bool:
        """Return whether a tracked IRK resolves an address."""
        return any(
            resolve_private_address(cipher, address) for cipher, _ in self._phones
        )

    def allows(self, address: str) -> bool:
        """Return whether Bermuda may get an address.

        An IRK that resolves it decides, not a MAC address that the user entered. If
        several do, each must allow it.
        """
        phones = [
            allowed
            for cipher, allowed in self._phones
            if resolve_private_address(cipher, address)
        ]
        return all(phones) if phones else address in self._macs


def _phone_refusal(hass: HomeAssistant, subentry: ConfigSubentry) -> str | None:
    """Return why Bermuda can't get a phone tracked by IRK, or None."""
    if subentry.data.get(CONF_SHARE_WITH_BERMUDA) is not True:
        return "switch_off"
    irk: str = subentry.data[CONF_IRK]
    private_ble = hass.config_entries.async_entry_for_domain_unique_id(
        PRIVATE_BLE_DOMAIN, irk
    )
    if private_ble is None or private_ble.disabled_by is not None:
        return "not_in_private_ble_device"
    # Bermuda can miss a phone added there after it started. Its Area sensor shows that
    # it found this one: else all trackers would pay for scans that it can't use.
    # The registry says at once that the user disabled the sensor, the state may not.
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(Platform.SENSOR, BERMUDA_DOMAIN, irk)
    area = registry.async_get(entity_id) if entity_id is not None else None
    state = hass.states.get(entity_id) if entity_id is not None else None
    if (
        area is None
        or area.disabled_by is not None
        or state is None
        or state.attributes.get(ATTR_RESTORED)
    ):
        return "not_in_bermuda"
    return None


@callback
def async_mark_addresses_of_phones(
    hass: HomeAssistant, entry: GoogleHomeConfigEntry
) -> None:
    """Mark each tracked MAC address that a tracked IRK resolves as never shared.

    The mark stays once the user stops tracking the phone by IRK, as that mustn't start
    sharing its address. Marking calls the entry's update listener.
    """
    tracked = TrackedForBermuda(hass, entry)
    for subentry in list(entry.get_subentries_of_type(SUBENTRY_BLUETOOTH_DEVICE)):
        mac = subentry.data.get(CONF_MAC)
        if (
            mac
            and subentry.data.get(CONF_SHARE_WITH_BERMUDA) is not False
            and tracked.is_phone(mac)
        ):
            hass.config_entries.async_update_subentry(
                entry, subentry, data={**subentry.data, CONF_SHARE_WITH_BERMUDA: False}
            )


@callback
def async_remove_connections(hass: HomeAssistant, entry: GoogleHomeConfigEntry) -> None:
    """Remove the scanner IDs that sharing added to the speakers' devices."""
    try:
        registry = dr.async_get(hass)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
            ours = {
                (dr.CONNECTION_BLUETOOTH, scanner_id(identifier))
                for domain, identifier in device.identifiers
                if domain == DOMAIN
            }
            if device.connections & ours:
                registry.async_update_device(
                    device.id, new_connections=device.connections - ours
                )
    # Setup must go on, and the next one tries again
    except Exception:  # pylint: disable=broad-exception-caught
        _LOGGER.exception("Could not remove the speakers' links to Bermuda")


class BermudaSharing:
    """The scanners of one loaded entry that Bermuda reads."""

    def __init__(self, hass: HomeAssistant, entry: GoogleHomeConfigEntry) -> None:
        """Share nothing until a speaker starts."""
        self._hass = hass
        self._entry = entry
        # The scanner of each speaker that shares, and how to unregister it, by device ID
        self._scanners: dict[str, tuple[SpeakerScanner, CALLBACK_TYPE]] = {}
        # Why a speaker couldn't start sharing, by device ID
        self.refusals: dict[str, str] = {}
        self._warned = False

    @callback
    def blocked_by(self) -> str | None:
        """Return the condition that keeps all speakers from sharing, or None."""
        options = self._entry.options
        if not (
            options.get(CONF_BLUETOOTH_BERMUDA) and options.get(CONF_BLUETOOTH_TRACKING)
        ):
            return "option_off"
        if self._entry.pref_disable_polling:
            return "polling_off"
        if BLUETOOTH_DOMAIN not in self._hass.config.components:
            return "bluetooth_not_loaded"
        if not self._hass.config_entries.async_loaded_entries(BERMUDA_DOMAIN):
            return "bermuda_not_loaded"
        if not self._bermuda_supported():
            return "bermuda_version"
        return None if None in self.device_refusals().values() else "nothing_to_share"

    @callback
    def device_refusals(self) -> dict[str, str | None]:
        """Return why each tracked device can't be shared, or None, by subentry ID."""
        return TrackedForBermuda(self._hass, self._entry).refusals

    def _bermuda_supported(self) -> bool:
        """Return whether the Bermuda version that Home Assistant loaded is new enough."""
        version: AwesomeVersion | None = None
        try:
            version = async_get_loaded_integration(self._hass, BERMUDA_DOMAIN).version
            minimum = release_of(AwesomeVersion(BERMUDA_MIN_VERSION))
            if version is not None and release_of(version) >= minimum:
                return True
        except IntegrationNotLoaded:
            pass
        if not self._warned:
            self._warned = True
            _LOGGER.warning(
                "Not sharing sightings with Bermuda: they need Bermuda %s or "
                "later, but its version is %s",
                BERMUDA_MIN_VERSION,
                version,
            )
        return False

    @callback
    def start(self, device_id: str) -> bool:
        """Show a speaker to Bermuda as a scanner. Return False if it can't be.

        An error only keeps this speaker from sharing: trackers must keep working.
        """
        if self.refusals.get(device_id) in LASTING_REFUSALS:
            return False
        try:
            refusal = self._start(device_id)
        except Exception:  # pylint: disable=broad-exception-caught
            _LOGGER.exception("Could not show a speaker to Bermuda")
            refusal = "failed"
        if refusal is None:
            self.refusals.pop(device_id, None)
            return True
        _LOGGER.debug("Not sharing a speaker with Bermuda: %s", refusal)
        self.refusals[device_id] = refusal
        return False

    def _start(self, device_id: str) -> str | None:
        """Start sharing. Otherwise undo every step, and return why not or raise."""
        # Here, as nothing of these may load while sharing is off
        # pylint: disable=import-outside-toplevel
        from homeassistant.components import bluetooth  # noqa: PLC0415

        from .bermuda_scanner import SpeakerScanner  # noqa: PLC0415

        # pylint: enable=import-outside-toplevel
        registry = dr.async_get(self._hass)
        device = registry.async_get_device_by_identifier(
            (DOMAIN, device_id), self._entry.entry_id
        )
        if device is None:
            return "no_device"
        source = scanner_id(device_id)
        # Bermuda would mix up the speaker with the other scanner or device
        if bluetooth.async_scanner_by_source(self._hass, source) is not None or any(
            other.id != device.id
            for other in registry.async_get_devices(
                connections=looked_up_connections(source)
            )
        ):
            return "id_in_use"
        scanner = SpeakerScanner(source)
        # If this raises, the scanner may stay registered with no way to undo that. It's
        # empty then, and its ID is in use until Home Assistant restarts.
        unregister = bluetooth.async_register_scanner(self._hass, scanner)
        if scanner.foreign_history is not None:
            unregister()
            return "foreign_history"
        try:
            registry.async_update_device(
                device.id,
                new_connections=device.connections
                | {(dr.CONNECTION_BLUETOOTH, source)},
            )
        except Exception:
            unregister()
            raise
        self._scanners[device_id] = (scanner, unregister)
        return None

    @callback
    def publish(
        self, device_id: str, start: float, heard: Iterable[tuple[str, int]]
    ) -> None:
        """Replace what a speaker shows with the shared devices of a finished scan.

        The conditions are checked again here, as an option or Bermuda may have
        changed since the last update.
        """
        if (shared := self._scanners.get(device_id)) is None:
            return
        rows: dict[str, int] = {}
        if self.blocked_by() is None:
            tracked = TrackedForBermuda(self._hass, self._entry)
            for address, rssi in heard:
                # Bluetooth reports 127 for an unknown signal strength
                if -127 < rssi < 0 and tracked.allows(address):
                    rows[address] = max(rssi, rows.get(address, rssi))
        shared[0].show(rows, start)

    @callback
    def recheck(self) -> None:
        """Hide now what may no longer be shown, after the entry changed."""
        blocked = self.blocked_by() is not None
        tracked = TrackedForBermuda(self._hass, self._entry)
        for scanner, _ in self._scanners.values():
            scanner.keep(lambda address: not blocked and tracked.allows(address))

    @callback
    def stop(self, device_id: str) -> None:
        """Stop showing a speaker to Bermuda, if it was."""
        if (shared := self._scanners.pop(device_id, None)) is None:
            return
        scanner, unregister = shared
        # First, as Bermuda keeps a reference to it
        scanner.show({}, 0.0)
        try:
            unregister()
        # Unloading and opting out must go on, and an empty scanner does no harm
        except Exception:  # pylint: disable=broad-exception-caught
            _LOGGER.exception("Could not remove a speaker's scanner")

    @callback
    def stop_all(self) -> None:
        """Stop showing every speaker."""
        for device_id in list(self._scanners):
            self.stop(device_id)

    def is_sharing(self, device_id: str) -> bool:
        """Return whether Bermuda sees the speaker."""
        return device_id in self._scanners
