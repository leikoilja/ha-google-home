"""Experimental sharing of tag sightings with Bermuda, which guesses a tag's room.

Each speaker appears to Bermuda as a Bluetooth scanner, linked to the speaker's
device and so to its area. Only devices tracked by MAC address are shared, and only
while the option is on and a Bermuda version that can handle such scanners is loaded.
"""

from collections.abc import Iterable
import hashlib
import logging
from typing import TYPE_CHECKING

from awesomeversion import AwesomeVersion
from bluetooth_data_tools import get_cipher_for_irk, resolve_private_address

from homeassistant.const import CONF_MAC
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.loader import IntegrationNotLoaded, async_get_loaded_integration

from .const import (
    BERMUDA_MIN_VERSION,
    CONF_BLUETOOTH_BERMUDA,
    CONF_BLUETOOTH_TRACKING,
    CONF_IRK,
    DOMAIN,
    SUBENTRY_BLUETOOTH_DEVICE,
)
from .types import GoogleHomeConfigEntry

if TYPE_CHECKING:
    from .bermuda_scanner import SpeakerScanner

_LOGGER: logging.Logger = logging.getLogger(__package__)

BERMUDA_DOMAIN = "bermuda"
BLUETOOTH_DOMAIN = "bluetooth"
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


def shared_addresses(entry: GoogleHomeConfigEntry) -> set[str]:
    """Return the MAC addresses that the user tracks now, except those of tracked IRKs.

    Reads the entry, not the scanner, so that a removed device isn't shared until the
    reload.
    """
    tracked = [
        subentry.data
        for subentry in entry.get_subentries_of_type(SUBENTRY_BLUETOOTH_DEVICE)
    ]
    ciphers = [
        get_cipher_for_irk(bytes.fromhex(data[CONF_IRK]))
        for data in tracked
        if data.get(CONF_IRK)
    ]
    return {
        data[CONF_MAC]
        for data in tracked
        if data.get(CONF_MAC)
        and not any(
            resolve_private_address(cipher, data[CONF_MAC]) for cipher in ciphers
        )
    }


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
        if not shared_addresses(self._entry):
            return "no_mac_address"
        if BLUETOOTH_DOMAIN not in self._hass.config.components:
            return "bluetooth_not_loaded"
        if not self._hass.config_entries.async_loaded_entries(BERMUDA_DOMAIN):
            return "bermuda_not_loaded"
        return None if self._bermuda_supported() else "bermuda_version"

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
                "Not sharing tag sightings with Bermuda: they need Bermuda %s or "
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
        """Replace what a speaker shows with the shared tags of a finished scan.

        The conditions are checked again here, as an option or Bermuda may have
        changed since the last update.
        """
        if (shared := self._scanners.get(device_id)) is None:
            return
        rows: dict[str, int] = {}
        if self.blocked_by() is None:
            addresses = shared_addresses(self._entry)
            for address, rssi in heard:
                # Bluetooth reports 127 for an unknown signal strength
                if address in addresses and -127 < rssi < 0:
                    rows[address] = max(rssi, rows.get(address, rssi))
        shared[0].show(rows, start)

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
