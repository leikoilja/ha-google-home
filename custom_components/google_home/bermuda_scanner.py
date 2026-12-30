"""The scanner that shows Bermuda what one speaker heard.

Only imported once a speaker starts sharing, as it needs the libraries of Home
Assistant's Bluetooth integration.
"""

# bleak's AdvertisementData has a field of Any
# mypy: disable-error-code="explicit-any"

from collections.abc import Callable, Iterable, Mapping
from typing import override

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from habluetooth import BaseHaRemoteScanner
from habluetooth.storage import DiscoveredDeviceAdvertisementData

from .bluetooth import bluetooth_now
from .const import BERMUDA_RECORD_AGE

type Rows = dict[str, tuple[BLEDevice, AdvertisementData]]


class SpeakerScanner(BaseHaRemoteScanner):
    """Shows only the latest finished scan, and only while it's fresh.

    Bermuda reads the rows and their timestamps from here. They never go to Home
    Assistant's Bluetooth manager: without a name or data, one could replace what a
    real Bluetooth proxy heard from the same tag.
    """

    def __init__(self, source: str) -> None:
        """Create an empty scanner. Its source is also its adapter, so both are unique."""
        super().__init__(source, source, None, False)
        self._rows: Rows = {}
        self._scan_start = 0.0
        # History that Home Assistant saved for this source, from another scanner
        self.foreign_history: DiscoveredDeviceAdvertisementData | None = None

    def show(self, heard: Mapping[str, int], start: float) -> None:
        """Replace the rows with the signal strength by address of a scan's start."""
        self._rows = {
            address: (
                BLEDevice(address, None, {}),
                AdvertisementData(None, {}, {}, [], None, rssi, ()),
            )
            for address, rssi in heard.items()
        }
        self._scan_start = start

    def keep(self, allows: Callable[[str], bool]) -> None:
        """Remove the rows of addresses that aren't allowed any more."""
        self._rows = {
            address: row for address, row in self._rows.items() if allows(address)
        }

    def _fresh_rows(self) -> Rows:
        if bluetooth_now() - self._scan_start > BERMUDA_RECORD_AGE:
            return {}
        return self._rows

    @property
    @override
    def discovered_devices(self) -> list[BLEDevice]:
        """Return the devices of the latest scan."""
        return [device for device, _ in self._fresh_rows().values()]

    @property
    @override
    def discovered_devices_and_advertisement_data(self) -> Rows:
        """Return the rows of the latest scan."""
        return self._fresh_rows()

    @property
    @override
    def discovered_device_timestamps(self) -> dict[str, float]:
        """Return the scan's start for each row: when it was heard isn't known."""
        return dict.fromkeys(self._fresh_rows(), self._scan_start)

    @property
    @override
    def discovered_addresses(self) -> Iterable[str]:
        """Return none, so this scanner can't keep another one's device available."""
        return ()

    @override
    def get_discovered_device_advertisement_data(
        self, address: str
    ) -> tuple[BLEDevice, AdvertisementData] | None:
        """Return the row of an address."""
        return self._fresh_rows().get(address)

    @override
    def time_since_last_detection(self) -> float:
        """Return the age of the latest scan."""
        return bluetooth_now() - self._scan_start

    @override
    def restore_discovered_devices(
        self, history: DiscoveredDeviceAdvertisementData
    ) -> None:
        """Keep saved rows aside: this scanner saves none, so they aren't its own."""
        if history.discovered_device_timestamps:
            self.foreign_history = history

    @override
    def serialize_discovered_devices(self) -> DiscoveredDeviceAdvertisementData:
        """Give Home Assistant no rows to save, or another scanner's back unchanged."""
        return self.foreign_history or DiscoveredDeviceAdvertisementData(
            False, BERMUDA_RECORD_AGE, {}, {}, {}
        )
