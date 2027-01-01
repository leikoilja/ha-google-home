"""A Home Assistant in simulated time, with speakers that scan for a tag.

Home Assistant's scheduling, Bluetooth integration, storage and registries are the real
ones. The speakers' replies are invented.
"""

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from pytest_homeassistant.common import MockConfigEntry, MockModule, mock_integration

from custom_components.google_home.bluetooth import (
    BluetoothScanError,
    BluetoothScanner,
    BluetoothScanUnsupported,
)
from custom_components.google_home.bluetooth_coordinator import BluetoothCoordinator
from custom_components.google_home.models import GoogleHomeDevice
from custom_components.google_home.types import BluetoothJsonDict

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.setup import async_setup_component

from .conftest import SPEAKER_ID
from .test_bluetooth import BLUETOOTH, heard, subentry
from .test_coordinators import runtime
from .test_unsupported_devices import SPEAKER

# pylint: enable=wrong-import-order

TAG = "AA:BB:CC:DD:EE:01"
TRACKER = "device_tracker.tag"
ROOM = "sensor.tag_room"
TRACKING = {"bluetooth_tracking": True}
KITCHEN = "kitchen"
BEDROOM = "bedroom"
# Where a test may move the kitchen, which then answers there too
NEW_ADDRESS = "10.0.0.99"
# The length of a short scan, in seconds
SHORT = 5
# How long the speakers take to answer, unless a test says otherwise
QUICK = 0.03
WALL = 1_800_000_000.0
# What a speaker does with a request: the seconds until it answers, an error it answers
# with at once, or both
type Reply = float | Exception | tuple[float, Exception]
REFUSED = (QUICK, BluetoothScanUnsupported("404"))
SILENT = 10.0
# What makes a speaker's coverage start over
CHANGES = ["ip_address", "auth_token", "clock"]


def tag(delay: int = 0, *, room: bool = True) -> ConfigSubentry:
    """Return the tag with an additional departure delay, and with a room sensor or not."""
    return subentry(
        {"mac": TAG, "additional_departure_delay": delay, "room_sensor": room},
        "tag",
        "Tag",
    )


@dataclass
class Request:
    """A scan request that a speaker got: the start of a scan, or a read of its results."""

    speaker: str
    # Seconds that the scan is to run; None for a read
    duration: int | None
    sent: float
    done: float | None = None


@dataclass
class Radio:
    """Speakers that hear tags while they scan, and answer after a delay."""

    requests: list[Request] = field(default_factory=list)
    # What a speaker does by device ID, or by that and the scan's length
    delays: dict[str | tuple[str, int | None], Reply] = field(default_factory=dict)
    # What a speaker does with its next requests, before the above
    script: dict[str, list[Reply]] = field(default_factory=dict)
    # Speakers that never answer
    offline: set[str] = field(default_factory=set)
    # Speakers that hear everything 1 dB weaker in every other scan that's read, as a real
    # signal varies
    varying: set[str] = field(default_factory=set)
    # When each speaker hears what: time, address and signal strength
    signals: dict[str, list[tuple[float, str, int]]] = field(default_factory=dict)
    # Pairs of requests to one speaker that overlapped, which must never happen
    overlaps: list[tuple[Request, Request]] = field(default_factory=list)
    _open: dict[str, Request] = field(default_factory=dict)
    _scans: dict[str, tuple[float, int]] = field(default_factory=dict)
    _reads: Counter[str] = field(default_factory=Counter)

    def hear(
        self, speaker: str, times: Iterable[float], rssi: int = -60, address: str = TAG
    ) -> None:
        """Let a speaker hear an address at these times, if it scans then."""
        self.signals.setdefault(speaker, []).extend((t, address, rssi) for t in times)

    def sent(self, speaker: str, since: float = 0.0) -> list[tuple[float, int | None]]:
        """Return when a speaker got each request, and the scan's length or None."""
        return [
            (round(request.sent, 2), request.duration)
            for request in self.requests
            if request.speaker == speaker and request.sent >= since
        ]

    async def _answer(self, speaker: str, timeout: float, duration: int | None) -> None:
        now = asyncio.get_running_loop().time
        request = Request(speaker, duration, now())
        self.requests.append(request)
        if (other := self._open.get(speaker)) is not None:
            self.overlaps.append((other, request))
        self._open[speaker] = request
        script = self.script.get(speaker)
        delay = self.delays.get((speaker, duration), self.delays.get(speaker, QUICK))
        answer = script.pop(0) if script else delay
        try:
            if isinstance(answer, Exception):
                await asyncio.sleep(0)
                raise answer
            wait, error = answer if isinstance(answer, tuple) else (answer, None)
            if speaker in self.offline or wait >= timeout:
                await asyncio.sleep(timeout)
                raise BluetoothScanError("timeout")
            await asyncio.sleep(wait)
            if error is not None:
                raise error
        finally:
            request.done = now()
            if self._open.get(speaker) is request:
                del self._open[speaker]

    async def start(
        self,
        _session: object,
        device: GoogleHomeDevice,
        *,
        duration: int = 30,
        timeout: float = 4,
    ) -> None:
        """Start a scan once the speaker answers, which clears its results."""
        await self._answer(device.device_id, timeout, duration)
        begin = asyncio.get_running_loop().time()
        self._scans[device.device_id] = (begin, duration)

    async def read(
        self, _session: object, device: GoogleHomeDevice, *, timeout: float = 4
    ) -> list[BluetoothJsonDict]:
        """Return what the speaker heard in its last scan."""
        asked = asyncio.get_running_loop().time()
        await self._answer(device.device_id, timeout, None)
        begin, duration = self._scans[device.device_id]
        self._reads[device.device_id] += 1
        weaker = (
            self._reads[device.device_id] % 2 if device.device_id in self.varying else 0
        )
        return [
            heard(address, rssi - weaker)
            for at, address, rssi in self.signals.get(device.device_id, [])
            if begin <= at < min(asked, begin + duration)
        ]


@dataclass
class Home:
    """The running Home Assistant and what a test looks at."""

    hass: HomeAssistant
    entry: MockConfigEntry
    radio: Radio
    # When the tag's tracker changed its state, and to what
    changes: list[tuple[float, str]] = field(default_factory=list)
    # The same of its room sensor
    rooms: list[tuple[float, str]] = field(default_factory=list)

    async def start(
        self, options: dict[str, object] | None = None, *, room: bool = True
    ) -> None:
        """Set up the entry, so that its first update runs at 0.5 seconds.

        If a test added no device to track, it has the tag, with a room sensor or not.
        """
        self.hass.config_entries.async_update_entry(
            self.entry, options=TRACKING if options is None else options
        )
        if not self.entry.subentries:
            self.hass.config_entries.async_add_subentry(self.entry, tag(room=room))
        await self.until(0.5)
        await self.set_up()

    async def set_up(self) -> None:
        """Set up the entry now."""
        assert await self.hass.config_entries.async_setup(self.entry.entry_id)
        await self.hass.async_block_till_done()

    async def until(self, time: float) -> None:
        """Let everything run until this time."""
        await asyncio.sleep(time - self.hass.loop.time())

    @property
    def scanner(self) -> BluetoothScanner:
        """Return the integration's scanner."""
        scanner = runtime(self.entry).bluetooth_scanner
        assert scanner is not None
        return scanner

    @property
    def state(self) -> str:
        """Return the state of the tag's tracker."""
        state = self.hass.states.get(TRACKER)
        assert state is not None
        return state.state

    def status(self, speaker: str) -> dict[str, object]:
        """Return what the diagnostics say about a speaker's short scans."""
        status = self.scanner.diagnostics()[speaker]["short_scans"]
        assert isinstance(status, dict)
        return status

    def covers(self, speaker: str) -> object:
        """Return whether a speaker covers the presence window now."""
        return self.scanner.diagnostics()[speaker]["covers_presence_window"]


@pytest.fixture(name="home")
async def fixture_home(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    google: object,  # pylint: disable=unused-argument
    replies: dict[str, object],
) -> AsyncIterator[Home]:
    """Run a home with Home Assistant's Bluetooth, for tests marked virtual_time."""
    replies[NEW_ADDRESS] = replies[SPEAKER]
    loop = hass.loop
    radio = Radio()
    home = Home(hass, config_entry, radio)

    @callback
    def changed(event: Event[EventStateChangedData]) -> None:
        old, new = event.data["old_state"], event.data["new_state"]
        changes = {TRACKER: home.changes, ROOM: home.rooms}.get(event.data["entity_id"])
        if changes is None or new is None:
            return
        # Not when only an attribute changed
        if old is None or old.state != new.state:
            changes.append((round(loop.time(), 2), new.state))

    hass.bus.async_listen(EVENT_STATE_CHANGED, changed)
    mock_integration(hass, MockModule("usb"))
    with (
        patch("bluetooth_adapters.systems.linux.LinuxAdapters.adapters", {}),
        patch(
            "homeassistant.helpers.event.time_tracker_timestamp",
            lambda: WALL + loop.time(),
        ),
        patch(
            "homeassistant.helpers.event.time_tracker_utcnow",
            lambda: datetime.fromtimestamp(WALL + loop.time(), UTC),
        ),
        # The most that Home Assistant adds to the time of the next update
        patch("homeassistant.helpers.update_coordinator.randint", lambda *_: 500_000),
        patch(f"{BLUETOOTH}.async_start_bluetooth_scan", radio.start),
        patch(f"{BLUETOOTH}.async_get_bluetooth_scan_results", radio.read),
        patch(f"{BLUETOOTH}.monotonic", loop.time),
        patch(
            "custom_components.google_home.bluetooth_storage.utc_timestamp",
            lambda: WALL + loop.time(),
        ),
    ):
        assert await async_setup_component(hass, "bluetooth", {})
        assert loop.time() < 0.5
        yield home
        if config_entry.state.recoverable:
            await hass.config_entries.async_unload(config_entry.entry_id)
        await hass.async_block_till_done()
    assert not radio.overlaps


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


async def reply(
    home: Home, update: float, *replies: Reply, speaker: str = KITCHEN
) -> None:
    """Set what a speaker does with its requests from an update on, the first a read."""
    await home.until(update - 0.1)
    home.radio.script[speaker] = [*replies]


async def update_now(home: Home, *, more: bool) -> None:
    """Run an update now, and tell whether more follow every 30 seconds."""
    coordinator = coordinator_of(home)
    coordinator.update_interval = timedelta(seconds=30) if more else None
    await coordinator.async_refresh()


def start_coverage_over(home: Home, change: str) -> None:
    """Give the kitchen a new address or token, or let the clock jump."""
    if change == "clock":
        coordinator_of(home).history.generation += 1
        home.scanner.reset_clock()
    else:
        speaker = runtime(home.entry).account.data[SPEAKER_ID]
        setattr(speaker, change, NEW_ADDRESS if change == "ip_address" else "new token")
