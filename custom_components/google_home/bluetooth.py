"""Bluetooth presence tracking with the Bluetooth scans of Google Home devices.

Each update reads the results of the scan that every speaker started in the
previous update, then starts the next scan. A tracked device is home while a
speaker heard it recently. Away requires continuous coverage from every
required speaker, and at least one active scanner. None may have heard the
device within the presence window. A silent source expires after five minutes;
an unidentifiable saved source expires sooner, from its original reply age.
Meanwhile the tracker keeps its last state for a few minutes, so a missed scan
doesn't make it flap. A device that never returned results, such as a TV that
refuses the connection instead of answering 404, can't keep trackers from
showing away. A speaker that answers 404 is left out at once, and asked again a few
times, as it may only be starting up.

Each tracker also shows how strongly each speaker heard the device: the median
over windows of a few minutes, as single readings swing by about 20 dB even
when the device lies still. A window covers only time in one state, so it
restarts whenever the tracker's state changes.

While a tracked device has a room sensor, a speaker that answers these scans runs
short scans back to back instead, from a background loop. Each is applied when its
results arrive, and the next update decides with them. A speaker, or all of them,
returns to the normal scans when that doesn't work well enough.
"""

# Both kinds of scan share each speaker's state
# pylint: disable=too-many-lines

import asyncio
import base64
from collections import Counter, defaultdict, deque
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import timedelta
from enum import StrEnum
import ipaddress
import logging
import re
from statistics import median
from time import monotonic

from aiohttp import ClientSession
from bluetooth_data_tools import get_cipher_for_irk, resolve_private_address
from ghome_local_api import (
    GoogleHomeLocalClient,
    InvalidJsonError,
    NotFoundError,
    RequestError,
    StatusError,
    UnexpectedResponseError,
)

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import CONF_MAC
from homeassistant.helpers import area_registry as ar, device_registry as dr
from homeassistant.util import dt as dt_util

from . import bluetooth_storage
from .bluetooth_room import Place, RoomReadings, choose_place
from .bluetooth_storage import BluetoothHistory, SourceEvidence
from .const import (
    BLUETOOTH_CONFIRMATION_LEASE,
    BLUETOOTH_MATCHED_SOURCE_TIMEOUT,
    BLUETOOTH_MAX_RESULT_AGE,
    BLUETOOTH_MAX_SCAN_GAP,
    BLUETOOTH_MIN_RSSI,
    BLUETOOTH_PRESENCE_WINDOW,
    BLUETOOTH_RETRY_PAUSES,
    BLUETOOTH_RSSI_MIN_SCANS,
    BLUETOOTH_RSSI_WINDOW,
    BLUETOOTH_SCAN_INTERVAL,
    BLUETOOTH_SHORT_LISTENING,
    BLUETOOTH_SHORT_PAUSE,
    BLUETOOTH_SHORT_RETRY,
    BLUETOOTH_SHORT_RETURN,
    BLUETOOTH_SHORT_RETURN_LIMIT,
    BLUETOOTH_SHORT_SCAN,
    BLUETOOTH_SHORT_SILENCE,
    BLUETOOTH_SHORT_TIMEOUT,
    BLUETOOTH_TIMEOUT,
    CONF_ADDITIONAL_DEPARTURE_DELAY,
    CONF_IRK,
    CONF_ROOM_SENSOR,
    DEPARTURE_DELAY_VALUES,
    DOMAIN,
    SUBENTRY_BLUETOOTH_DEVICE,
)
from .coordinator import GoogleAccountCoordinator, async_device_disabled
from .models import GoogleHomeDevice
from .types import BluetoothJsonDict

_LOGGER: logging.Logger = logging.getLogger(__package__)

IRK_LENGTH = 16


class BluetoothScanError(Exception):
    """Error to indicate a device didn't start a Bluetooth scan or return its results."""

    def __init__(self, message: str, reason: str = "no_answer") -> None:
        """Create the error with a reason to count it by, for diagnostics."""
        super().__init__(message)
        self.reason = reason


class BluetoothScanUnsupported(BluetoothScanError):
    """Error to indicate a device has no Bluetooth scan endpoint."""

    def __init__(self, message: str) -> None:
        """Create the error of a 404."""
        super().__init__(message, "404")


async def async_start_bluetooth_scan(
    session: ClientSession,
    device: GoogleHomeDevice,
    *,
    duration: int = BLUETOOTH_SCAN_INTERVAL,
    timeout: int = BLUETOOTH_TIMEOUT,
) -> None:
    """Start a Bluetooth scan that clears the results of the previous one.

    The speaker scans for up to the duration, by default one update interval, then
    stops on its own, also after the integration unloads. The next Bluetooth update
    reads the results, or the loop that started a short scan.
    """
    await _async_bluetooth_request(
        session,
        device,
        lambda client, host, token: client.start_bluetooth_scan(
            host, token, duration=duration, timeout=timeout
        ),
    )


async def async_get_bluetooth_scan_results(
    session: ClientSession,
    device: GoogleHomeDevice,
    *,
    timeout: int = BLUETOOTH_TIMEOUT,
) -> list[BluetoothJsonDict]:
    """Return the Bluetooth devices the device heard since its scan started."""
    try:
        sightings = await _async_bluetooth_request(
            session,
            device,
            lambda client, host, token: client.get_bluetooth_scan_results(
                host, token, timeout=timeout
            ),
        )
    except UnexpectedResponseError:
        raise BluetoothScanError(
            f"{device.name} returned no list of results", "invalid_reply"
        ) from None
    return [
        {"mac_address": sighting.mac_address, "rssi": sighting.rssi}
        for sighting in sightings
    ]


async def _async_bluetooth_request[T](
    session: ClientSession,
    device: GoogleHomeDevice,
    request: Callable[[GoogleHomeLocalClient, str, str], Awaitable[T]],
) -> T:
    """Send a Bluetooth request with the local API library and return its reply.

    Unlike the client's requests, a failure leaves the device's availability alone
    and raises instead of logging, as Bluetooth updates run every 30 seconds. The
    device has less time to answer than the client's requests give it, so that scan
    results are read while they're fresh enough to use.
    """
    if not device.ip_address or not device.auth_token:
        raise BluetoothScanError(f"{device.name} has no IP address or auth token")
    # An address that isn't an IP raises ValueError before anything is sent
    ipaddress.ip_address(device.ip_address)
    try:
        return await request(
            GoogleHomeLocalClient(session), device.ip_address, device.auth_token
        )
    except NotFoundError:
        raise BluetoothScanUnsupported(f"{device.name} returned 404") from None
    except StatusError as err:
        raise BluetoothScanError(
            f"{device.name} returned {err.status}", str(err.status)
        ) from None
    except (InvalidJsonError, RequestError) as err:
        cause = err.__cause__
        # A reply that isn't valid JSON or UTF-8 is a ValueError. Another decoder
        # error, such as the LookupError of a charset that isn't a text encoding, is
        # raised as it comes.
        if isinstance(err, InvalidJsonError) and not isinstance(cause, ValueError):
            assert cause is not None
            raise cause from None
        raise BluetoothScanError(
            f"{device.name} didn't answer: {cause!r}",
            "invalid_reply" if isinstance(err, InvalidJsonError) else "no_answer",
        ) from cause
    # A request aiohttp won't send, such as with a control character in the token
    except ValueError as err:
        raise BluetoothScanError(f"{device.name} didn't answer: {err!r}") from err


def bluetooth_now() -> float:
    """Use the scanner clock for setup, expiry and accepted replies alike."""
    return monotonic()


class TrackerState(StrEnum):
    """State of a tracked Bluetooth device."""

    HOME = "home"
    NOT_HOME = "not_home"
    # Nothing is known yet since setup
    UNKNOWN = "unknown"
    # Was known, but the speakers can't tell any more
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class TrackerUpdate:
    """State of a tracked device after an update, and the speakers that hear it."""

    state: TrackerState
    # Median RSSI in dBm of each speaker over the latest completed window, by
    # speaker name, strongest first
    speakers: dict[str, int]
    # Name of the area that the device is probably in, while it's home. None if unknown,
    # or without a room sensor.
    room: str | None = None


def parse_irk(value: str) -> bytes | None:
    """Return the IRK in a format Home Assistant's Private BLE Device accepts.

    That is hex, or base64 as macOS Keychain shows it, which is in reverse byte
    order. Returns None for anything that isn't 16 bytes.
    """
    value = value.strip().removeprefix("irk:")
    try:
        if value.endswith("="):
            irk = base64.b64decode(value, validate=True)[::-1]
        else:
            irk = bytes.fromhex(re.sub(r"[\s:-]", "", value.removeprefix("0x")))
    except ValueError:
        return None
    return irk if len(irk) == IRK_LENGTH else None


def normalize_mac(value: str) -> str | None:
    """Return a MAC address as AA:BB:CC:DD:EE:FF, or None if it isn't one."""
    digits = re.sub(r"[\s:.-]", "", value)
    if not re.fullmatch(r"[0-9A-Fa-f]{12}", digits):
        return None
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2)).upper()


def parse_mac(value: str) -> str | None:
    """Return a MAC address written as six hex pairs, as AA:BB:CC:DD:EE:FF.

    The pairs are separated all by colons or all by hyphens. Returns None for
    anything else.
    """
    if not re.fullmatch(
        r"[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2}){4}", value
    ):
        return None
    return value.replace("-", ":").upper()


@dataclass(frozen=True)
class DepartureToken:
    """A single pending transition, not persisted absence evidence."""

    policy_generation: int
    sighted: float
    deadline: float


def configured_departure_delay(subentry: ConfigSubentry) -> int:
    """Missing or invalid legacy metadata leaves the normal timing in place."""
    value = subentry.data.get(CONF_ADDITIONAL_DEPARTURE_DELAY, 0)
    if (
        not isinstance(value, bool)
        and isinstance(value, int | float)
        and value in DEPARTURE_DELAY_VALUES
    ):
        return int(value)
    return 0


class TrackedDevice:
    """A Bluetooth device that the user tracks, identified by its IRK or MAC address."""

    def __init__(self, subentry: ConfigSubentry) -> None:
        """Create a tracked device from its subentry."""
        self.subentry_id = subentry.subentry_id
        irk: str | None = subentry.data.get(CONF_IRK)
        # The subentry flow saves the IRK as hex, in the order the cipher takes
        self._cipher = get_cipher_for_irk(bytes.fromhex(irk)) if irk else None
        self._mac: str | None = subentry.data.get(CONF_MAC)
        self.identity = (irk, self._mac)
        self.room_sensor = subentry.data.get(CONF_ROOM_SENSOR) is True
        self.departure_delay = configured_departure_delay(subentry)
        self.policy_generation = 0
        self.pending_departure: DepartureToken | None = None
        # Start of the latest scan that heard the device
        self.last_sighted: float | None = None
        # The latest home or away state, and when the speakers last confirmed it
        self.state = TrackerState.UNKNOWN
        self.confirmed_at: float | None = None
        self.confirmed_now = False
        self.last_sighted_utc: float | None = None
        self.live_sighting = False
        # The strongest RSSI each speaker heard the device at in this update,
        # by the speaker's device ID
        self.heard: dict[str, int] = {}
        # The same for the short scans that no update has used yet
        self.short_heard: dict[str, int] = {}
        # The state of the latest update, and the window of RSSI readings by
        # device ID since it started or the last window completed
        self.shown_state: TrackerState | None = None
        # Where the device probably is, and the name of that area
        self.place: Place | None = None
        self.room: str | None = None
        self.window_start = 0.0
        self.readings: dict[str, list[int]] = {}
        self.speakers: dict[str, int] = {}

    def matches(self, address: str) -> bool:
        """Return whether a normalized address is this device's."""
        if self._cipher is not None:
            # Returns False for addresses that aren't resolvable private ones
            return resolve_private_address(self._cipher, address)
        return address == self._mac


@dataclass
class Retries:
    """Retries of one kind of scan with a speaker that answered it with 404."""

    used: int = 0
    # When the pause before the next retry ends
    due: float = 0.0

    def pause(self, now: float) -> None:
        """Put off the next retry, if there's one left."""
        if self.used < len(BLUETOOTH_RETRY_PAUSES):
            self.due = now + BLUETOOTH_RETRY_PAUSES[self.used]

    def ready(self, now: float) -> bool:
        """Return whether the speaker may be asked again."""
        return self.used < len(BLUETOOTH_RETRY_PAUSES) and now >= self.due


@dataclass(eq=False)
class ShortScans:
    """One stretch of a speaker's short scans. Times are monotonic, in seconds.

    While the speaker has it, only the loop that runs these scans may send the
    speaker scan requests, so it also tells whether a reply is still wanted.
    """

    # Coverage starts over with short scans
    began: float
    # The last update that let the loop go on: without updates, nothing uses the scans
    renewed: float
    last_finished: float
    # When the speaker started to listen for each finished scan in the presence window
    scans: deque[float] = field(default_factory=deque)
    # How strongly the speaker heard each device with a room sensor, by subentry ID
    rooms: defaultdict[str, RoomReadings] = field(
        default_factory=lambda: defaultdict(RoomReadings)
    )
    # Start of the first scan that finished since the last update, whose sightings
    # share one time, as those of a normal scan do
    first_start: float | None = None
    # A retry that has no accepted scan yet. It gets only one, and the speaker's normal
    # scans still count as its coverage.
    trying: bool = False
    # The speaker answered a request with 404. What it covered before doesn't clear that.
    refused: bool = False
    # The loop ends after its open scan, and starts a normal scan for the next update
    stopping: bool = False
    # The loop is over, and only waits for the speaker to start that normal scan
    ended: bool = False
    task: asyncio.Task[None] | None = None

    def expired(self, now: float) -> bool:
        """Return whether no update let the loop go on for too long."""
        return now - self.renewed > BLUETOOTH_MAX_RESULT_AGE

    def listened(self, now: float) -> float:
        """Return how long the speaker listened within the presence window.

        A finished scan counts for its nominal length only: whether the speaker also
        listens while a request is under way isn't known.
        """
        since = now - BLUETOOTH_PRESENCE_WINDOW
        listened = sum(
            max(0.0, min(start + BLUETOOTH_SHORT_SCAN, now) - max(start, since))
            for start in self.scans
        )
        # Whole scans can add up to just the time that's needed
        return round(listened, 3)

    def covers(self, now: float) -> bool:
        """Return whether the speaker listened enough over the whole window."""
        return (
            self.began <= now - BLUETOOTH_PRESENCE_WINDOW
            and self.listened(now) >= BLUETOOTH_SHORT_LISTENING
        )

    def covered(self, now: float) -> bool:
        """Return whether the speaker covered the window since its last finished scan.

        Also if it no longer does. The first full window can end between two scans, and
        after that, only finished scans add to what it listened.
        """
        since = max(self.last_finished, self.began + BLUETOOTH_PRESENCE_WINDOW)
        return since <= now and self.listened(since) >= BLUETOOTH_SHORT_LISTENING


@dataclass
class SpeakerCounts:
    """How a speaker's short scans went since the last reload, for diagnostics."""

    # Checks, one every few seconds, by how the speaker scanned then: with short scans,
    # normal ones or not at all
    checks: Counter[str] = field(default_factory=Counter)
    # Those with short scans in which it had listened enough
    enough_listening: int = 0
    # Requests for short scans, and those that failed by reason
    requests: int = 0
    failed: Counter[str] = field(default_factory=Counter)


@dataclass
class SpeakerScan:
    """Bluetooth scan state of one speaker. Times are monotonic, in seconds."""

    name: str
    ip_address: str | None
    auth_token: str | None
    # Start of the scan that this speaker started and that wasn't read yet
    pending_start: float | None = None
    # Whether that scan counts as coverage. A request to start a short scan that got
    # no answer may still have replaced it.
    pending_counts: bool = True
    short_unanswered: bool = False
    # The short scans that this speaker runs instead, for room sensors
    short: ShortScans | None = None
    # Start of the unbroken run of read scans; None while broken
    run_start: float | None = None
    # End of what the latest read scan covered
    covered_until: float | None = None
    # When the speaker started keeping trackers from showing away
    uncovered_since: float | None = None
    warned: bool = False

    def covers(self, now: float) -> bool:
        """Return whether the speaker scanned without a break for the whole window."""
        if self.short is not None and not self.short.trying:
            return self.short.covers(now)
        return (
            self.run_start is not None
            and self.covered_until is not None
            and self.run_start <= now - BLUETOOTH_PRESENCE_WINDOW
            and self.covered_until
            >= now - BLUETOOTH_SCAN_INTERVAL - BLUETOOTH_MAX_SCAN_GAP
        )

    def covered(self, now: float) -> bool:
        """Return whether the speaker covered a whole window since its coverage started over.

        Normal scans must have been read for all of it. Depending on how fast the speaker
        answers, three in a row can fall just short. Then it takes a fourth.
        """
        if self.short is not None and not self.short.trying:
            return self.short.covered(now)
        return (
            self.run_start is not None
            and self.covered_until is not None
            and self.run_start + BLUETOOTH_PRESENCE_WINDOW <= self.covered_until
        )


class BluetoothScanner:
    """Scan with the speakers and work out whether each tracked device is home."""

    def __init__(
        self,
        session: ClientSession,
        account: GoogleAccountCoordinator,
        subentries: Iterable[ConfigSubentry],
        excluded: Iterable[str],
        history: BluetoothHistory | None = None,
    ) -> None:
        """Create a scanner for the tracked devices, using the devices Google lists."""
        # Whether a short scan was accepted since the last update
        self._short_accepted = False
        # Why a speaker keeps its normal scans until reload, by device ID, and whether
        # all do
        self._normal_only: dict[str, str] = {}
        self._all_normal = False
        # When the speakers could last tell that a device is away, or none had to, and for
        # how long they couldn't since then, though they answered
        self._confirmable_at = self._evaluated_at = monotonic()
        self._away_blocked = 0.0
        self._history = history
        self._instance = history.claim_scanner() if history else object()
        self._retired = False
        self._generation = history.generation if history else 0
        self._leases = history.sources if history else {}
        self._membership_changed = False
        self._accepted = False
        self._session = session
        self._account = account
        self.tracked = [TrackedDevice(subentry) for subentry in subentries]
        # Whether a device has a room sensor, and the speakers may run short scans for it.
        # Home Assistant reloads the entry when either changes.
        self.has_rooms = any(device.room_sensor for device in self.tracked)
        self.runs_short_scans = (
            self.has_rooms and not account.config_entry.pref_disable_polling
        )
        # By device ID, also of speakers that Google has stopped listing since
        self._counts: defaultdict[str, SpeakerCounts] = defaultdict(SpeakerCounts)
        self._counting_since = dt_util.utc_from_timestamp(
            bluetooth_storage.utc_timestamp()
        )
        self._excluded = set(excluded)
        # Speakers that scan, by device ID
        self._speakers: dict[str, SpeakerScan] = {}
        # Speakers that answered a normal or a short scan with 404 and haven't covered the
        # presence window since, by device ID
        self._refused: dict[str, Retries] = {}
        self._short_refused: dict[str, Retries] = {}
        # Diagnostic history survives a speaker becoming unsupported or disabled.
        self._answered: set[str] = set()
        if history is not None:
            now = monotonic()
            for device in self.tracked:
                row = history.trackers.get(device.subentry_id)
                if row is not None and now < row.expires:
                    device.state = TrackerState(row.state)
                    device.last_sighted = row.sighted
                    device.last_sighted_utc = row.sighted_utc
                    device.confirmed_at = row.confirmed

        self._updates = {
            device.subentry_id: TrackerUpdate(device.state, {})
            for device in self.tracked
        }

    def retire(self) -> None:
        """Close this setup before unload awaits, without changing saved evidence."""
        self._retired = True
        for device_id, speaker in self._speakers.items():
            self._end_short_scans(device_id, speaker)
        if self._history:
            self._history.retire_scanner(self._instance)

    def reset_clock(self) -> None:
        """Start fresh after a detected clock discontinuity, retaining identities."""
        assert self._history is not None
        self._generation = self._history.generation
        for device_id, speaker in self._speakers.items():
            self._end_short_scans(device_id, speaker)
            speaker.run_start = speaker.covered_until = speaker.pending_start = None
        self._short_accepted = False
        self._evaluated_at = monotonic()
        self._restart_return(self._evaluated_at)
        for device in self.tracked:
            device.short_heard = {}
            device.last_sighted = device.confirmed_at = device.last_sighted_utc = None
            device.state = TrackerState.UNKNOWN
            device.live_sighting = False
            device.pending_departure = None
            device.policy_generation += 1

    def current(self) -> bool:
        """An obsolete scanner must not apply late replies or timer decisions."""
        return not self._retired and (
            self._history is None
            or (
                self._history.owns_scanner(self._instance)
                and self._generation == self._history.generation
            )
        )

    @property
    def generation(self) -> int:
        """Expose the current scanner epoch for queued callback ownership."""
        return self._generation

    def sync_departure_delays(self) -> bool:
        """Reconcile current non-identity policy without touching evidence."""
        if self._history is None:
            return False
        changed = False
        for subentry in self._history.entry.get_subentries_of_type(
            SUBENTRY_BLUETOOTH_DEVICE
        ):
            for device in self.tracked:
                if device.subentry_id == subentry.subentry_id and device.identity == (
                    subentry.data.get(CONF_IRK),
                    subentry.data.get(CONF_MAC),
                ):
                    changed |= self.update_departure_delay(
                        device, configured_departure_delay(subentry)
                    )
        return changed

    @staticmethod
    def update_departure_delay(device: TrackedDevice, seconds: int) -> bool:
        """Change one runtime policy/token, never a history or scanner epoch."""
        if device.departure_delay == seconds:
            return False
        device.departure_delay = seconds
        device.policy_generation += 1
        if device.pending_departure is not None:
            sighted = device.pending_departure.sighted
            device.pending_departure = DepartureToken(
                device.policy_generation,
                sighted,
                sighted + BLUETOOTH_PRESENCE_WINDOW + seconds,
            )
        return True

    def _unsupported(self, device_id: str) -> bool:
        """Return whether a 404 keeps a speaker from scanning, for now or until reload."""
        retries = self._refused.get(device_id)
        return retries is not None and not retries.ready(monotonic())

    def _eligible(self, source_id: str) -> bool:
        account = self._account
        roster = getattr(account.client, "bluetooth_source_ids", None)
        return (
            self.current()
            and source_id not in self._excluded
            and not self._unsupported(source_id)
            and (not isinstance(roster, set) or source_id in roster)
            and not async_device_disabled(account.hass, account.config_entry, source_id)
        )

    def _expire_sources(self, now: float) -> bool:
        expired = False
        for key, row in list(self._leases.items()):
            if row.deadline <= now:
                del self._leases[key]
                if row.source_id in self._speakers:
                    speaker = self._speakers[row.source_id]
                    speaker.run_start = speaker.covered_until = None
                expired = True
        if expired and self._history:
            self._history.schedule_save()
        self._membership_changed |= expired
        return expired

    def evaluate(
        self,
        *,
        healthy: bool = True,
        scan: bool = False,
        departures: Mapping[str, DepartureToken] | None = None,
    ) -> dict[str, TrackerUpdate]:
        """One owner decides at actual time, processing source D before tracker E."""
        if not self.current():
            return self._updates
        self.sync_departure_delays()
        now = monotonic()
        self._expire_sources(now)
        self._update_speakers()
        required = [
            self._speakers.get(row.source_id or "") for row in self._leases.values()
        ]
        covered = (
            healthy
            and bool(required)
            and all(speaker is not None and speaker.covers(now) for speaker in required)
        )
        elapsed, self._evaluated_at = now - self._evaluated_at, now
        if covered or not required:
            self._restart_return(now)
        elif all(
            now - row.last_success < BLUETOOTH_SHORT_SILENCE
            for row in self._leases.values()
        ):
            # Otherwise it's an outage that blocks away, not the short scans
            self._away_blocked += elapsed
        self._warn_about_blocking_speakers(
            [speaker for speaker in required if speaker is not None], now
        )
        decision = healthy and ((scan and self._accepted) or self._membership_changed)
        self._membership_changed = False
        updates = {}
        for device in self.tracked:
            token = (departures or {}).get(device.subentry_id)
            delayed = (
                token is not None
                and token == device.pending_departure
                and self.current()
                and now >= token.deadline
            )
            if delayed:
                device.pending_departure = None
            state = self._state(
                device,
                now,
                covered,
                confirm=decision or (healthy and delayed),
                home_confirm=scan and self._accepted and device.live_sighting,
            )
            if device.confirmed_now and self._history:
                self._history.confirm(
                    device.subentry_id,
                    str(device.state),
                    device.last_sighted,
                    now,
                    device.last_sighted_utc,
                )
            updates[device.subentry_id] = self._tracker_update(device, state, now)
            device.heard = {}
        self._updates = updates
        return updates

    def choose_rooms(self) -> dict[str, TrackerUpdate] | None:
        """Choose the room of each device with a room sensor again.

        Return the updates with the new rooms, or None if no room changed.
        """
        now = monotonic()
        speakers = {
            device_id: speaker.short.rooms
            for device_id, speaker in self._speakers.items()
            if speaker.short is not None and not speaker.short.ended
        }
        places = {device_id: self._place(device_id) for device_id in speakers}
        areas = ar.async_get(self._account.hass)
        updates = {}
        for device in self.tracked:
            if not device.room_sensor or device.shown_state != TrackerState.HOME:
                continue
            device.place = choose_place(
                {
                    device_id: rooms[device.subentry_id].recent(now)
                    for device_id, rooms in speakers.items()
                },
                places,
                device.place,
            )
            area = None
            if device.place is not None and device.place[0] == "area":
                area = areas.async_get_area(device.place[1])
            room = area.name if area is not None else None
            if room != device.room:
                device.room = room
                updates[device.subentry_id] = replace(
                    self._updates[device.subentry_id], room=room
                )
        if not updates:
            return None
        self._updates = {**self._updates, **updates}
        return self._updates

    def _place(self, device_id: str) -> Place:
        """Return a speaker's area, or the speaker itself if it has none."""
        speaker = dr.async_get(self._account.hass).async_get_device_by_identifier(
            (DOMAIN, device_id), self._account.config_entry.entry_id
        )
        if speaker is not None and speaker.area_id is not None:
            return ("area", speaker.area_id)
        return ("speaker", device_id)

    def deadlines(self) -> list[float]:
        """Return only future deadlines; consumed expiry events cannot renew state."""
        if not self.current():
            return []
        now = monotonic()
        return [row.deadline for row in self._leases.values() if row.deadline > now] + [
            device.confirmed_at + BLUETOOTH_CONFIRMATION_LEASE
            for device in self.tracked
            if device.confirmed_at is not None
            and device.confirmed_at + BLUETOOTH_CONFIRMATION_LEASE > now
        ]

    def diagnostics(self) -> dict[str, dict[str, object]]:
        """Return only speaker scan facts, without credentials or scan contents.

        Coverage is evaluated at download time. Its endpoint is the end of the
        covered scan interval, not when results were read. Convert the monotonic
        endpoint to a wall-clock timestamp using the clocks at download time.
        """
        now = monotonic()
        wall_now = dt_util.utcnow()
        speakers: dict[str, dict[str, object]] = {}
        listed = self._account.data or {}
        for device_id in dict.fromkeys([*listed, *self._counts]):
            excluded = device_id in self._excluded or async_device_disabled(
                self._account.hass, self._account.config_entry, device_id
            )
            speaker = self._speakers.get(device_id) if not excluded else None
            covered_until = speaker.covered_until if speaker is not None else None
            lease = next(
                (row for row in self._leases.values() if row.source_id == device_id),
                None,
            )
            participating = (
                lease is not None
                and now < lease.deadline
                and not excluded
                and not self._unsupported(device_id)
            )
            speakers[device_id] = {
                "participating": participating,
                "last_success_age": round(max(0, now - lease.last_success), 1)
                if lease is not None
                else None,
                "remaining_lease": round(max(0, lease.deadline - now), 1)
                if lease is not None
                else None,
                "excluded": excluded,
                "unsupported": self._unsupported(device_id),
                "answered": device_id in self._answered,
                "covers_presence_window": speaker.covers(now) if speaker else False,
                "covered_until": (
                    dt_util.as_local(
                        wall_now + timedelta(seconds=covered_until - now)
                    ).isoformat()
                    if covered_until is not None
                    else None
                ),
            }
            if self.has_rooms:
                short = speaker.short if speaker is not None else None
                running = short is not None and not short.ended
                counts = self._counts.get(device_id, SpeakerCounts())
                speakers[device_id]["listed"] = device_id in listed
                speakers[device_id]["short_scans"] = {
                    "running": running,
                    "not_running_because": None
                    if running
                    else self._not_running_because(device_id),
                    "listened_in_presence_window": round(short.listened(now), 1)
                    if short is not None
                    else None,
                    # Tells the counts since one reload from those since the next
                    "counting_since": dt_util.as_local(
                        self._counting_since
                    ).isoformat(),
                    "checks": {
                        kind: counts.checks[kind]
                        for kind in ("short_scans", "normal_scans", "not_scanning")
                    },
                    "checks_with_enough_listening": counts.enough_listening,
                    "requests": counts.requests,
                    "failed_requests": dict(counts.failed),
                }
        return speakers

    def count_checks(self) -> None:
        """Count how each speaker scans now, for diagnostics.

        A speaker that Google lists, and that isn't excluded or disabled, counts from now
        on, also after that changes. Else one that dropped out would look healthy.
        """
        account, now = self._account, monotonic()
        for device_id in account.data or {}:
            if device_id not in self._excluded and not async_device_disabled(
                account.hass, account.config_entry, device_id
            ):
                self._counts.setdefault(device_id, SpeakerCounts())
        for device_id, counts in self._counts.items():
            if (speaker := self._speakers.get(device_id)) is None:
                counts.checks["not_scanning"] += 1
            elif speaker.short is None or speaker.short.trying or speaker.short.ended:
                counts.checks["normal_scans"] += 1
            else:
                counts.checks["short_scans"] += 1
                counts.enough_listening += speaker.short.covers(now)

    def _not_running_because(self, device_id: str) -> str:
        """Return why a speaker runs no short scans, for diagnostics."""
        if not self.runs_short_scans:
            return "polling_off"
        if device_id not in self._speakers:
            return "not_scanning"
        if self._all_normal:
            return "away_not_confirmed"
        if device_id in self._normal_only:
            return self._normal_only[device_id]
        if device_id in self._short_refused:
            return "short_scans_not_supported"
        return "no_normal_scan_yet"

    async def async_update(self) -> dict[str, TrackerUpdate]:
        """Read the scans of the previous update, start new ones, and return the updates."""
        if not self.current():
            return self._updates
        generation = self._generation
        self._expire_sources(monotonic())
        self._accepted = False
        devices = self._update_speakers()
        if self.runs_short_scans:
            self._renew_short_scans()
        for device in self.tracked:
            device.heard = {}
        tasks = [
            asyncio.create_task(
                self._async_update_speaker(device_id, speaker, devices[device_id])
            )
            for device_id, speaker in list(self._speakers.items())
            if device_id in devices
        ]
        try:
            await asyncio.gather(*tasks)
        except Exception, asyncio.CancelledError:
            # A failed coordinator cannot leave sibling requests mutating history.
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            caller = asyncio.current_task()
            if (not self.current() or generation != self._generation) and not (
                caller is not None and caller.cancelling()
            ):
                return self._updates
            raise
        if not self.current() or generation != self._generation:
            return self._updates
        if not self.runs_short_scans:
            return self.evaluate(scan=True)
        self._take_short_evidence()
        updates = self.evaluate(scan=True)
        self._return_if_away_blocked()
        return updates

    def _renew_short_scans(self) -> None:
        """Let the speakers' loops go on until the next update, or tell them to stop.

        Before an update's first request, so that no loop waits for slow speakers.
        """
        now = monotonic()
        for device_id, speaker in self._speakers.items():
            if (short := speaker.short) is None:
                continue
            if short.expired(now):
                # This update runs late, and before the loop could notice that
                self._end_short_scans(device_id, speaker)
                continue
            short.renewed, short.first_start = now, None
            silent = now - short.last_finished >= BLUETOOTH_SHORT_SILENCE
            if silent and short.last_finished == short.began:
                # It answers normal scans, which have a longer timeout, but not these
                self._normal_only[device_id] = "short_scans_not_answered"
            if silent:
                short.stopping = True

    def _take_short_evidence(self) -> None:
        """Use what short scans heard since the last update, once.

        Right before the update decides, as an expiry or a change of Google's device
        list in between decides too, but without confirming home.
        """
        if not self._short_accepted:
            return
        self._short_accepted, self._accepted = False, True
        if self._history:
            self._history.schedule_save()
        for device in self.tracked:
            for device_id, rssi in device.short_heard.items():
                device.heard[device_id] = max(rssi, device.heard.get(device_id, rssi))
            device.short_heard = {}

    def _restart_return(self, now: float) -> None:
        """Count from now how long short scans block away."""
        self._confirmable_at, self._away_blocked = now, 0.0

    def _return_if_away_blocked(self) -> None:
        """Return all speakers to normal scans if short ones block away for too long."""
        now = monotonic()
        blocked = now - self._confirmable_at
        if self._all_normal:
            self._restart_return(now)
        elif (
            self._away_blocked >= BLUETOOTH_SHORT_RETURN
            or blocked >= BLUETOOTH_SHORT_RETURN_LIMIT
        ):
            self._all_normal = True
            _LOGGER.warning(
                "The speakers could not confirm that a Bluetooth device is away for %d "
                "minutes, so they return to normal scans, and room sensors stay unknown "
                "until the integration reloads",
                blocked // 60,
            )
            for speaker in self._speakers.values():
                if speaker.short is not None:
                    speaker.short.stopping = True

    def _update_speakers(self) -> dict[str, GoogleHomeDevice]:
        """Update the speakers that scan from Google's device list.

        A speaker starts scanning once it has an address and a token. Once it
        has returned scan results, it keeps counting while Google lists it, even
        if it stops answering. It keeps the name Google lists it by, also after
        a rename. A speaker that is disabled in Home Assistant doesn't scan or
        count until it's enabled again.
        """
        account = self._account
        if self._history:
            self._history.promote_bindings()
        devices = {
            device_id: device
            for device_id, device in (account.data or {}).items()
            if not async_device_disabled(account.hass, account.config_entry, device_id)
        }
        for key, row in list(self._leases.items()):
            if row.source_id is not None and not self._eligible(row.source_id):
                del self._leases[key]
                if self._history:
                    self._history.schedule_save()
        for device_id in list(self._speakers):
            if device_id not in devices or not self._eligible(device_id):
                self._end_short_scans(device_id, self._speakers.pop(device_id))
        for device_id, device in devices.items():
            if not self._eligible(device_id):
                continue
            speaker = self._speakers.get(device_id)
            if speaker is None:
                if device.ip_address and device.auth_token:
                    self._speakers[device_id] = SpeakerScan(
                        device.name, device.ip_address, device.auth_token
                    )
                continue
            speaker.name = device.name
            if (speaker.ip_address, speaker.auth_token) != (
                device.ip_address,
                device.auth_token,
            ):
                # A scan started at the old address or with the old token is
                # unknown to this one
                self._end_short_scans(device_id, speaker)
                speaker.ip_address = device.ip_address
                speaker.auth_token = device.auth_token
                speaker.pending_start = None
                speaker.run_start = None
        return devices

    async def _async_update_speaker(
        self, device_id: str, speaker: SpeakerScan, device: GoogleHomeDevice
    ) -> None:
        """Read the speaker's pending scan, if any, then start the next one."""
        owns_request = self._request_owner(device_id, speaker, device)
        # Its loop still runs, or hands over by starting the scan for the next update
        if speaker.short is not None or not owns_request():
            return
        start, speaker.pending_start = speaker.pending_start, None
        if start is None:
            # Nothing to read: the first update, or starting the scan failed
            speaker.run_start = None
        else:
            accepted = await self._async_read_pending(
                device_id, speaker, device, start, owns_request
            )
            if accepted is None or not owns_request():
                return
            if accepted:
                if not speaker.pending_counts:
                    speaker.run_start = None
                self._forget_refusals(device_id, speaker)
                if self._start_short_scans(device_id, speaker, device):
                    return
        await self._async_start_scan(device_id, speaker, device, owns_request)

    def _forget_refusals(self, device_id: str, speaker: SpeakerScan) -> None:
        """Count 404s from the start again if the speaker covered a whole window.

        Normal scans are checked when they're read. A window of short scans can also fill up
        between two replies, so those are checked before they change or end. Only they tell
        that the speaker supports short scans.
        """
        short = speaker.short
        if (short is not None and short.refused) or not speaker.covered(monotonic()):
            return
        self._refused.pop(device_id, None)
        if short is not None and not short.trying:
            self._short_refused.pop(device_id, None)

    def _request_owner(
        self, device_id: str, speaker: SpeakerScan, device: GoogleHomeDevice
    ) -> Callable[[], bool]:
        """Return a check of whether a request sent now may still change anything."""
        epoch = self._generation
        endpoint = (speaker.ip_address, speaker.auth_token)
        short = speaker.short

        def owns_request() -> bool:
            if (
                epoch != self._generation
                or not self._eligible(device_id)
                or self._speakers.get(device_id) is not speaker
                or speaker.short is not short
            ):
                return False
            if short is not None and short.expired(monotonic()):
                return False
            current_device = (self._account.data or {}).get(device_id)
            if (
                current_device is None
                or (current_device.ip_address, current_device.auth_token) != endpoint
                or (device.ip_address, device.auth_token) != endpoint
            ):
                self._update_speakers()
                return False
            return True

        return owns_request

    async def _async_start_scan(
        self,
        device_id: str,
        speaker: SpeakerScan,
        device: GoogleHomeDevice,
        owns_request: Callable[[], bool],
    ) -> None:
        """Start a scan for the next update to read."""
        counts, speaker.short_unanswered = not speaker.short_unanswered, False
        if not counts:
            speaker.run_start = None
        start = monotonic()
        try:
            await async_start_bluetooth_scan(self._session, device)
        except BluetoothScanUnsupported:
            if owns_request():
                self._leave_out(device_id, speaker)
        except BluetoothScanError as err:
            if not owns_request():
                return
            # It may have cleared the results or not, so they're never read
            _LOGGER.debug("Failed to start Bluetooth scan: %s", err)
        else:
            if owns_request():
                speaker.pending_start, speaker.pending_counts = start, counts

    async def _async_read_pending(
        self,
        device_id: str,
        speaker: SpeakerScan,
        device: GoogleHomeDevice,
        start: float,
        owns_request: Callable[[], bool],
    ) -> bool | None:
        """Apply a completed read/error only while this request still owns it.

        Return whether this speaker's scan was accepted, not failed or too old, or
        None if the speaker isn't to be asked any more.
        """
        try:
            results = await async_get_bluetooth_scan_results(self._session, device)
        except BluetoothScanUnsupported:
            if owns_request():
                self._leave_out(device_id, speaker)
            return None
        except BluetoothScanError as err:
            if not owns_request():
                return None
            _LOGGER.debug("Failed to read Bluetooth scan: %s", err)
            speaker.run_start = None
            return False
        if not owns_request():
            return None
        return self._read_scan(device_id, speaker, start, results)

    def _read_scan(
        self,
        device_id: str,
        speaker: SpeakerScan,
        start: float,
        results: list[BluetoothJsonDict],
    ) -> bool:
        """Record the sightings of a scan that started at start, and return if it's recent."""
        read = monotonic()
        if self._too_old(speaker, start, read):
            speaker.run_start = None
            return False
        self._accepted = True
        self._apply_results(device_id, speaker, start, read, results)
        if (
            speaker.run_start is None
            or speaker.covered_until is None
            or start > speaker.covered_until + BLUETOOTH_MAX_SCAN_GAP
        ):
            speaker.run_start = start
        speaker.covered_until = min(read, start + BLUETOOTH_SCAN_INTERVAL)
        return True

    @staticmethod
    def _too_old(speaker: SpeakerScan, start: float, read: float) -> bool:
        """Return whether a scan was read too long after its start to be used."""
        if read - start <= BLUETOOTH_MAX_RESULT_AGE:
            return False
        _LOGGER.debug(
            "Discarded Bluetooth scan of %s read %.0f seconds after it started",
            speaker.name,
            read - start,
        )
        return True

    def _apply_results(
        self,
        device_id: str,
        speaker: SpeakerScan,
        start: float,
        read: float,
        results: list[BluetoothJsonDict],
        *,
        short: bool = False,
    ) -> dict[str, int]:
        """Renew the speaker's lease and record what its scan heard.

        Return the strongest valid reading of each device heard, by subentry ID.
        """
        self._expire_sources(read)
        self._answered.add(device_id)
        if self._history:
            self._history.source_reply(device_id, read, save=not short)
        else:
            wall = bluetooth_storage.utc_timestamp()
            self._leases[device_id] = SourceEvidence(
                device_id,
                device_id,
                read,
                read + BLUETOOTH_MATCHED_SOURCE_TIMEOUT,
                wall,
                wall + BLUETOOTH_MATCHED_SOURCE_TIMEOUT,
            )
        strongest: dict[str, int] = {}
        # Only counts: the results include the neighbours' devices
        _LOGGER.debug("%s heard %d Bluetooth devices", speaker.name, len(results))
        for result in results:
            if result["rssi"] < BLUETOOTH_MIN_RSSI:
                continue
            address = normalize_mac(result["mac_address"])
            if address is None:
                continue
            for device in self.tracked:
                if not device.matches(address):
                    continue
                device.pending_departure = None
                if device.last_sighted is None or device.last_sighted < start:
                    # The scan's start, as the device may have been heard then
                    device.last_sighted = start
                    device.last_sighted_utc = (
                        bluetooth_storage.utc_timestamp() + start - read
                    )
                device.live_sighting = True
                # One reading per scan, even if it heard several of the
                # device's addresses. Short scans get one per update.
                heard = device.short_heard if short else device.heard
                heard[device_id] = max(
                    result["rssi"], heard.get(device_id, result["rssi"])
                )
                # 127 stands for no value, and 0 or more isn't a real one either
                if result["rssi"] < 0:
                    strongest[device.subentry_id] = max(
                        result["rssi"],
                        strongest.get(device.subentry_id, result["rssi"]),
                    )
        return strongest

    def _start_short_scans(
        self, device_id: str, speaker: SpeakerScan, device: GoogleHomeDevice
    ) -> bool:
        """Switch a speaker to short scans, if a device has a room sensor.

        Only right after it answered a normal scan. So a speaker that's too slow for
        short scans still counts, and can't be left out of an away decision.
        """
        now = monotonic()
        if not self.runs_short_scans or not self._may_run_short_scans(
            device_id, speaker, now
        ):
            return False
        _LOGGER.debug("%s starts short Bluetooth scans", speaker.name)
        if (retries := self._short_refused.get(device_id)) is None:
            speaker.run_start = None
        else:
            retries.used += 1
        speaker.short = ShortScans(now, now, now, trying=retries is not None)
        speaker.short.task = self._account.config_entry.async_create_background_task(
            self._account.hass,
            self._async_short_scans(device_id, speaker, device, speaker.short),
            "Run short Bluetooth scans",
            # Not before it's known as the speaker's task
            eager_start=False,
        )
        return True

    def _may_run_short_scans(
        self, device_id: str, speaker: SpeakerScan, now: float
    ) -> bool:
        """Return whether a speaker may try short scans, for the first time or again.

        A retry must leave no gap in the coverage of its normal scans, even if it fails.
        """
        if self._all_normal or device_id in self._normal_only:
            return False
        if (retries := self._short_refused.get(device_id)) is None:
            return True
        return (
            retries.ready(now)
            and speaker.covers(now)
            and speaker.covered_until is not None
            and now + BLUETOOTH_SHORT_RETRY
            <= speaker.covered_until + BLUETOOTH_MAX_SCAN_GAP
        )

    def _end_short_scans(self, device_id: str, speaker: SpeakerScan) -> None:
        """Stop a speaker's short scans now, if it has them."""
        if (short := speaker.short) is None:
            return
        self._forget_refusals(device_id, speaker)
        _LOGGER.debug("%s ended its short Bluetooth scans", speaker.name)
        speaker.short = None
        if short.task is not None and short.task is not asyncio.current_task():
            short.task.cancel()

    async def _async_short_scans(
        self,
        device_id: str,
        speaker: SpeakerScan,
        device: GoogleHomeDevice,
        short: ShortScans,
    ) -> None:
        """Run short scans back to back, then start a normal one for the next update.

        It never holds up an update, which sends this speaker nothing meanwhile.
        """
        owns_request = self._request_owner(device_id, speaker, device)
        try:
            while owns_request() and not short.stopping:
                await self._async_short_scan(
                    device_id, speaker, device, short, owns_request
                )
                short.stopping |= short.trying
            short.ended = True
            if owns_request():
                if (retries := self._short_refused.get(device_id)) is not None:
                    retries.pause(monotonic())
                await self._async_start_scan(device_id, speaker, device, owns_request)
        except Exception:  # pylint: disable=broad-exception-caught
            _LOGGER.exception(
                "Short Bluetooth scans of %s failed, using its normal ones until reload",
                speaker.name,
            )
            self._normal_only[device_id] = "failed"
        finally:
            if speaker.short is short:
                self._end_short_scans(device_id, speaker)

    async def _async_short_scan(
        self,
        device_id: str,
        speaker: SpeakerScan,
        device: GoogleHomeDevice,
        short: ShortScans,
        owns_request: Callable[[], bool],
    ) -> None:
        """Run one short scan and apply it."""
        start = monotonic()
        speaker.short_unanswered = True
        counts = self._counts[device_id]
        counts.requests += 1
        try:
            await async_start_bluetooth_scan(
                self._session,
                device,
                duration=BLUETOOTH_SHORT_SCAN,
                # An answer that's too late for short scans still tells that the normal
                # scan after a retry counts
                timeout=BLUETOOTH_TIMEOUT if short.trying else BLUETOOTH_SHORT_TIMEOUT,
            )
            if not owns_request():
                return
            speaker.short_unanswered = False
            listening = monotonic()
            if short.trying and listening - start > BLUETOOTH_SHORT_TIMEOUT:
                return
            await asyncio.sleep(BLUETOOTH_SHORT_SCAN)
            if not owns_request():
                return
            counts.requests += 1
            results = await async_get_bluetooth_scan_results(
                self._session, device, timeout=BLUETOOTH_SHORT_TIMEOUT
            )
        except BluetoothScanUnsupported as err:
            counts.failed[err.reason] += 1
            if owns_request():
                self._forget_refusals(device_id, speaker)
                self._short_refused.setdefault(device_id, Retries())
                # The normal scan that follows tells whether it supports scans at all
                short.refused = True
                if short.trying:
                    # It refused to start one, so nothing can replace the normal scan
                    speaker.short_unanswered = False
                short.stopping = True
        except BluetoothScanError as err:
            counts.failed[err.reason] += 1
            _LOGGER.debug("Short Bluetooth scan failed: %s", err)
            # Not from a failed read, which would make a retry take too long
            await asyncio.sleep(max(0.0, start + BLUETOOTH_SHORT_PAUSE - monotonic()))
        else:
            if owns_request():
                self._read_short_scan(
                    device_id, speaker, short, start, listening, results
                )

    def _read_short_scan(
        self,
        device_id: str,
        speaker: SpeakerScan,
        short: ShortScans,
        start: float,
        listening: float,
        results: list[BluetoothJsonDict],
    ) -> None:
        """Record a finished short scan now."""
        read = monotonic()
        if self._too_old(speaker, start, read):
            return
        self._forget_refusals(device_id, speaker)
        if short.trying:
            short.trying, speaker.run_start = False, None
        if short.first_start is None:
            short.first_start = start
        self._short_accepted = True
        strongest = self._apply_results(
            device_id, speaker, short.first_start, read, results, short=True
        )
        for device in self.tracked:
            if device.room_sensor:
                short.rooms[device.subentry_id].add(
                    start, strongest.get(device.subentry_id)
                )
        short.last_finished = read
        since = read - BLUETOOTH_PRESENCE_WINDOW
        while short.scans and short.scans[0] + BLUETOOTH_SHORT_SCAN <= since:
            short.scans.popleft()
        short.scans.append(listening)
        speaker.covered_until = listening + BLUETOOTH_SHORT_SCAN

    def _leave_out(self, device_id: str, speaker: SpeakerScan) -> None:
        """Stop scanning with a speaker that answered 404, until its next retry if any."""
        if not self.current() or self._speakers.get(device_id) is not speaker:
            return
        # First, so that what its short scans covered can't clear the new 404
        self._end_short_scans(device_id, speaker)
        if (retries := self._refused.get(device_id)) is None:
            retries = self._refused[device_id] = Retries()
        else:
            retries.used += 1
        retries.pause(monotonic())
        if retries.used < len(BLUETOOTH_RETRY_PAUSES):
            _LOGGER.debug(
                "%s answered a Bluetooth scan with 404, asking it again at the first "
                "check after %d seconds",
                speaker.name,
                BLUETOOTH_RETRY_PAUSES[retries.used],
            )
        else:
            _LOGGER.debug(
                "%s doesn't support Bluetooth scans, not using it until reload",
                speaker.name,
            )
        self._speakers.pop(device_id, None)
        for key, row in list(self._leases.items()):
            if row.source_id == device_id:
                del self._leases[key]
        if self._history:
            self._history.schedule_save()

    @staticmethod
    def _warn_about_blocking_speakers(answered: list[SpeakerScan], now: float) -> None:
        """Warn once about each speaker that keeps trackers from showing away."""
        for speaker in answered:
            if speaker.covers(now):
                speaker.uncovered_since = None
                speaker.warned = False
            elif speaker.uncovered_since is None:
                speaker.uncovered_since = now
            elif (
                not speaker.warned
                and now - speaker.uncovered_since >= BLUETOOTH_CONFIRMATION_LEASE
            ):
                speaker.warned = True
                _LOGGER.warning(
                    "%s has not provided continuous Bluetooth coverage for %d minutes, "
                    "so Bluetooth trackers cannot show away. If it is out of service, add it to "
                    "'Speakers not used for Bluetooth tracking' in the integration's "
                    "options",
                    speaker.name,
                    BLUETOOTH_CONFIRMATION_LEASE // 60,
                )

    @staticmethod
    def _state(
        device: TrackedDevice,
        now: float,
        covered: bool,
        *,
        confirm: bool = True,
        home_confirm: bool = True,
    ) -> TrackerState:
        """Confirm with new evidence; otherwise retain only the original lease."""
        device.confirmed_now = False
        home = (
            device.last_sighted is not None
            and device.last_sighted > now - BLUETOOTH_PRESENCE_WINDOW
        )
        if home:
            device.pending_departure = None
        delay_until = (
            device.last_sighted + BLUETOOTH_PRESENCE_WINDOW + device.departure_delay
            if device.last_sighted is not None
            else None
        )
        postponing = (
            device.state == TrackerState.HOME
            and device.confirmed_at is not None
            and now < device.confirmed_at + BLUETOOTH_CONFIRMATION_LEASE
            and delay_until is not None
            and now < delay_until
        )
        if confirm and home and home_confirm:
            device.state, device.confirmed_at = TrackerState.HOME, now
            device.confirmed_now = True
        elif confirm and not home and covered:
            if postponing:
                assert device.last_sighted is not None and delay_until is not None
                device.pending_departure = DepartureToken(
                    device.policy_generation, device.last_sighted, delay_until
                )
            else:
                device.pending_departure = None
                device.state, device.confirmed_at = TrackerState.NOT_HOME, now
                device.confirmed_now = True
        elif device.confirmed_at is None:
            return TrackerState.UNKNOWN
        elif now - device.confirmed_at >= BLUETOOTH_CONFIRMATION_LEASE:
            return TrackerState.UNAVAILABLE
        return device.state

    def _tracker_update(
        self, device: TrackedDevice, state: TrackerState, now: float
    ) -> TrackerUpdate:
        """Add the update's readings to the window and return the device's update.

        A state change starts a new window and empties the speakers, so a summary
        never mixes readings from before and after it, and away shows none. A
        completed window replaces the speakers, even with none that qualify.
        """
        if state != device.shown_state:
            if device.shown_state == TrackerState.HOME:
                # Else a late reply could bring back the room it was in before
                device.place = device.room = None
                for speaker in self._speakers.values():
                    if speaker.short is not None:
                        speaker.short.rooms[device.subentry_id].clear()
            device.shown_state, device.window_start = state, now
            device.readings, device.speakers = {}, {}
        for device_id, rssi in device.heard.items():
            device.readings.setdefault(device_id, []).append(rssi)
        if now - device.window_start >= BLUETOOTH_RSSI_WINDOW:
            # Each speaker counts on its own readings, if it still scans: not one
            # that Google stopped listing or that returned 404. Speakers with the
            # same name share an entry, with the strongest median.
            speakers: dict[str, int] = {}
            for device_id, readings in device.readings.items():
                if (
                    len(readings) >= BLUETOOTH_RSSI_MIN_SCANS
                    and (scan := self._speakers.get(device_id)) is not None
                ):
                    rssi = round(median(readings))
                    speakers[scan.name] = max(rssi, speakers.get(scan.name, rssi))
            device.speakers = dict(
                sorted(speakers.items(), key=lambda item: (-item[1], item[0]))
            )
            device.window_start, device.readings = now, {}
        return TrackerUpdate(state, device.speakers, device.room)
