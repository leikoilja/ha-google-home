"""Each speaker's timers in Home Assistant's Timer list, with their countdowns."""

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import override

from homeassistant.components.timer_list import (
    DOMAIN as TIMER_LIST_DOMAIN,
    TimerItem,
    TimerListEntity,
    TimerListEntityFeature,
    TimerListEventType,
    TimerStatus,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util
from homeassistant.util.ulid import ulid_now

from .api import GlocaltokensApiClient
from .const import LABEL_TIMER_LIST
from .coordinator import GoogleHomeDeviceCoordinator
from .entity import GoogleHomeFeatureEntity, async_add_device_entities
from .exceptions import AlarmsAndTimersNotDeleted, AlarmsAndTimersNotFetched
from .models import (
    GoogleHomeDevice,
    GoogleHomeTimer,
    GoogleHomeTimerStatus,
    TimerCopy,
    is_alarm_id,
)
from .types import GoogleHomeConfigEntry

PARALLEL_UPDATES = 0

# As many finished and cancelled timers as Home Assistant's own Timer lists keep
MAX_ENDED = 10
# The speaker's times are rounded to seconds, so a smaller shift isn't a change
SMALL_SHIFT = timedelta(seconds=1)
RUNNING_OR_PAUSED = (TimerStatus.ACTIVE, TimerStatus.PAUSED)


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: GoogleHomeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Add a Timer list for each device that answers."""
    async_add_device_entities(entry, async_add_entities, GoogleHomeTimerList)


@dataclass
class Run:
    """One run of a timer, until the speaker no longer lists it or it runs again after ringing.

    The speaker can use a timer's ID again, such as when it's snoozed. Each run has its
    own ID in the list, so a button on an ended timer can't act on a later run.
    """

    list_id: str
    first_seen: datetime
    # As last shown, also while its data can't be shown
    item: TimerItem | None = None
    # Whether the last reply lists it with data that can't be shown or used to delete it
    hidden: bool = False
    # Whether a reply had it paused since it was last shown running
    pause_seen: bool = False
    # Whether a reply had it ringing, also with data that can't be shown
    ring_seen: bool = False

    @property
    def rang(self) -> bool:
        """Return whether the run is shown as finished."""
        return self.item is not None and self.item.status is TimerStatus.FINISHED

    def shown_as(self, timer: GoogleHomeTimer, now: datetime) -> TimerItem | None:
        """Return the timer as a list item, or None if its data can't fill one."""
        fires_at = (
            None
            if timer.fire_time is None
            else dt_util.utc_from_timestamp(timer.fire_time)
        )
        left = timedelta(0)
        try:
            match timer.status:
                case GoogleHomeTimerStatus.SET if fires_at is not None:
                    status, ends_at, left = TimerStatus.ACTIVE, fires_at, fires_at - now
                case GoogleHomeTimerStatus.PAUSED if timer.time_left is not None:
                    status, left = TimerStatus.PAUSED, timer.time_left
                    ends_at = now + left
                case GoogleHomeTimerStatus.RINGING:
                    status, ends_at = TimerStatus.FINISHED, fires_at or now
                case _:
                    return None
            if timer.length <= timedelta(0):
                return None
            # An estimate, exact unless the timer was paused or changed before
            created_at = min(ends_at - timer.length, self.first_seen)
        # A length or time left that reaches beyond the years a date can have
        except OverflowError:
            return None
        known = self.item
        length = known.created_duration if known else timer.length
        return TimerItem(
            timer_id=self.list_id,
            name=(
                timer.label
                if isinstance(timer.label, str) and timer.label.strip()
                else None
            ),
            status=status,
            created_duration=length,
            created_at=known.created_at if known else created_at,
            total_duration=max(
                known.total_duration if known else length,
                left,
            ),
            finishes_at=ends_at if status is TimerStatus.ACTIVE else None,
            paused_remaining=left if status is TimerStatus.PAUSED else None,
            ended_at=ends_at if status is TimerStatus.FINISHED else None,
        )


def time_added(old: TimerItem, new: TimerItem) -> timedelta:
    """Return the time added between two items that both run or are both paused."""
    if old.finishes_at is not None and new.finishes_at is not None:
        return new.finishes_at - old.finishes_at
    assert old.paused_remaining is not None and new.paused_remaining is not None
    return new.paused_remaining - old.paused_remaining


class GoogleHomeTimerList(GoogleHomeFeatureEntity, TimerListEntity):
    """The timers that the speaker reports, and those that ended recently.

    After each update and action, it compares its rows with each copy of the timers that
    the device got since the last time, in order. It's available once a request made
    since setup, or since the speaker became unavailable, got the timers. Those replace
    its rows without events, as nobody saw what happened meanwhile, before its state
    shows that it's available.
    """

    _attr_translation_key = "timers"
    _attr_supported_features = (
        TimerListEntityFeature.CANCEL_TIMER | TimerListEntityFeature.REMOVE_TIMER
    )

    def __init__(
        self,
        coordinator: GoogleHomeDeviceCoordinator,
        client: GlocaltokensApiClient,
        device_id: str,
        device_name: str,
        device_model: str | None,
    ) -> None:
        """Create an empty list, which isn't available yet."""
        super().__init__(coordinator, client, device_id, device_name, device_model)
        # CoordinatorEntity's __init__() doesn't call it
        TimerListEntity.__init__(self)
        # The rows, by their ID in the list
        self._items: dict[str, TimerItem] = {}
        # The run that has each timer ID the speaker lists
        self._runs: dict[str, Run] = {}
        # Whether the rows follow the device object they were last compared with, and
        # the timer_number that its copy's request must be above until they do
        self._following = False
        self._followed: GoogleHomeDevice | None = None
        self._outdated = 0
        # Whether the speaker was available then, so that each outage counts from its start
        self._speaker_available = False
        # One action at a time, and the speaker's ID of the timer it's deleting
        self._lock = asyncio.Lock()
        self._deleting: str | None = None
        # How often the rows stopped following the speaker. An action from before that
        # deletes nothing, as a ring may have been missed.
        self._breaks = 0
        # Whether this list was removed, which Assist can still use to cancel more timers
        self._removed = False

    @property
    @override
    def label(self) -> str:
        """Label to use for unique id."""
        return LABEL_TIMER_LIST

    @property
    @override
    def available(self) -> bool:
        """Return whether the speaker is available and the rows are up to date."""
        return super().available and self._following

    @property
    @override
    def timers(self) -> list[TimerItem]:
        """Return the rows, or none while unavailable, as Assist doesn't check that."""
        return list(self._items.values()) if self.available else []

    @override
    async def async_added_to_hass(self) -> None:
        """Start with the timers that the speaker has."""
        self._follow()
        await super().async_added_to_hass()

    @override
    async def async_will_remove_from_hass(self) -> None:
        """Stop following the timers, also for an action that outlasts this list."""
        self._removed = True
        await super().async_will_remove_from_hass()
        self._breaks += 1
        if self._followed is not None:
            self._followed.unread_timer_copies = None

    @callback
    @override
    def async_entity_id_changed(self, old_entity_id: str) -> None:
        """Do nothing, as nothing here depends on the entity ID.

        Without this method, Home Assistant removes this list and adds it again.
        """

    @callback
    @override
    def _handle_coordinator_update(self) -> None:
        """Follow the timers that an update or an action got."""
        self._follow()
        super()._handle_coordinator_update()

    @callback
    def _follow(self) -> None:
        """Compare the rows with the timers the speaker has, and publish each change."""
        device = self.get_device()
        if device is not self._followed:
            self._following = False
            self._breaks += 1
            if self._followed is not None:
                # Only the old object may have been told of a ring
                self._read_copies(self._followed)
            self._followed, self._outdated = device, 0
            # From now on, the device keeps each copy until it's read here
            if device is not None:
                device.unread_timer_copies = []
        if device is None:
            return
        was_available = self._speaker_available
        self._speaker_available = super().available
        if was_available and not self._speaker_available:
            self._following, self._outdated = False, device.timer_number
            self._breaks += 1
        # Also while the speaker is unavailable, so that no ring is forgotten
        self._read_copies(device)
        if (
            self._speaker_available
            and device.timer_copy is not None
            and device.timer_copy.request > self._outdated
        ):
            self._following = True

    @callback
    def _read_copies(self, device: GoogleHomeDevice) -> None:
        """Compare the rows with each copy that the device got since the last time, in order."""
        # Not started again once this list was removed, which an action can outlast
        if unread := device.unread_timer_copies or []:
            device.unread_timer_copies = []
        for copy in (*unread, device.timer_copy):
            if copy is not None:
                self._follow_copy(copy)

    @callback
    def _follow_copy(self, copy: TimerCopy) -> None:
        """Compare the rows with one copy of the timers, and publish each change."""
        now = dt_util.utcnow()
        # None for an ID that another timer or an alarm has too, or that says it's an
        # alarm's. The speaker deletes alarms and timers alike, by their ID alone.
        listed: dict[str, GoogleHomeTimer | None] = {}
        for timer in copy.timers:
            unclear = (
                timer.timer_id in listed
                or timer.timer_id in copy.alarm_ids
                or is_alarm_id(timer.timer_id)
            )
            listed[timer.timer_id] = None if unclear else timer
        for speaker_id, run in list(self._runs.items()):
            if speaker_id in listed or speaker_id == self._deleting:
                continue
            # A timer can ring on after its delete was confirmed, which is no new ring
            if run.rang and copy.after_delete:
                continue
            del self._runs[speaker_id]
            if run.list_id in self._items and not run.rang:
                self._publish(TimerListEventType.REMOVED, self._items.pop(run.list_id))
        for speaker_id, listed_timer in listed.items():
            self._follow_timer(speaker_id, listed_timer, now)
        for timer in copy.timers:
            if timer.status is GoogleHomeTimerStatus.RINGING:
                self._runs[timer.timer_id].ring_seen = True

    @callback
    def _follow_timer(
        self, speaker_id: str, timer: GoogleHomeTimer | None, now: datetime
    ) -> None:
        """Show the timer that the speaker lists under this ID, and publish its change."""
        paused = timer is not None and timer.status is GoogleHomeTimerStatus.PAUSED
        runs = timer is not None and timer.status is GoogleHomeTimerStatus.SET
        run = self._runs.get(speaker_id)
        if run is None or (run.ring_seen and (paused or runs)):
            run = self._runs[speaker_id] = Run(ulid_now(), now)
        run.pause_seen |= paused
        new = None if timer is None else run.shown_as(timer, now)
        run.hidden = new is None
        if run.rang:
            return
        old = self._items.get(run.list_id)
        if new is None:
            if old is not None and speaker_id != self._deleting:
                del self._items[run.list_id]
                self._publish(TimerListEventType.REMOVED, old)
            return
        added: timedelta | None = None
        if new.status is TimerStatus.FINISHED:
            event_type = TimerListEventType.FINISHED
        elif old is not None and old.status is new.status:
            event_type, added = TimerListEventType.TIME_CHANGED, time_added(old, new)
            # Compared with the row again next time, so that small shifts can't add up
            if abs(added) <= SMALL_SHIFT:
                return
        elif paused:
            event_type = TimerListEventType.PAUSED
        elif run.pause_seen:
            event_type = TimerListEventType.UNPAUSED
        else:
            event_type = TimerListEventType.CREATED
        if runs:
            run.pause_seen = False
        run.item = self._items[run.list_id] = new
        self._publish(event_type, new, added)
        self._drop_oldest_ended()

    @callback
    def _publish(
        self,
        event_type: TimerListEventType,
        item: TimerItem,
        added: timedelta | None = None,
    ) -> None:
        """Publish a change that the speaker reported, unless the rows are just being replaced."""
        if self._following:
            self._notify(event_type, item, added)

    @callback
    def _drop_oldest_ended(self) -> None:
        """Remove the timers that ended first, beyond the number to keep."""
        ended = sorted(
            (item.ended_at, item.timer_id)
            for item in self._items.values()
            if item.ended_at is not None
        )
        for _, list_id in ended[: max(0, len(ended) - MAX_ENDED)]:
            self._publish(TimerListEventType.REMOVED, self._items.pop(list_id))

    @override
    async def async_cancel_timer(self, timer_id: str) -> None:
        """Delete a running or paused timer from the speaker, and keep it as cancelled."""
        breaks = self._breaks
        async with self._lock:
            await self._delete(timer_id, breaks, cancel=True)

    @override
    async def async_remove_timer(self, timer_id: str) -> None:
        """Remove a timer from the list, and from the speaker if it still has that run."""
        breaks = self._breaks
        async with self._lock:
            await self._delete(timer_id, breaks, cancel=False)

    async def _delete(self, list_id: str, breaks: int, *, cancel: bool) -> None:
        """Delete a row's timer from the speaker, if the speaker still has the same run.

        With the number of breaks when the action began.
        """
        if (item := self._items.get(list_id)) is None:
            raise ServiceValidationError(
                translation_domain=TIMER_LIST_DOMAIN,
                translation_key="timer_not_found",
                translation_placeholders={"timer_id": list_id},
            )
        if cancel and item.status not in RUNNING_OR_PAUSED:
            return
        if self._removed or not self.available:
            raise AlarmsAndTimersNotFetched(self.device_name)
        speaker_id, run = next(
            (
                (speaker_id, run)
                for speaker_id, run in self._runs.items()
                if run.list_id == list_id
            ),
            ("", None),
        )
        if run is None:
            self._remove_row(list_id)
            return
        device = await self._fetch()
        if self._runs.get(speaker_id) is not run:
            # The speaker no longer has it, or it runs again. Only the row of a timer that
            # rang is still there, which Cancel keeps.
            if not cancel:
                self._remove_row(list_id)
            return
        if run.hidden:
            raise AlarmsAndTimersNotFetched(self.device_name)
        if cancel and run.rang:
            return
        # Such as when the speaker became unavailable or the integration was reloaded
        if self._breaks != breaks:
            raise AlarmsAndTimersNotFetched(self.device_name)
        try:
            await self._send_delete(device, speaker_id, run, cancel=cancel)
        except AlarmsAndTimersNotDeleted:
            # It may still have happened
            await self.coordinator.async_request_refresh()
            raise
        await self.coordinator.async_request_refresh()

    async def _send_delete(
        self, device: GoogleHomeDevice, speaker_id: str, run: Run, *, cancel: bool
    ) -> None:
        """Delete a run from the speaker, and publish that once the speaker confirms it."""
        self._deleting = speaker_id
        try:
            await self.client.delete_alarm_or_timer(device, [speaker_id])
            # It may have rung according to a reply from before the confirmation
            self._follow()
            if self._runs.get(speaker_id) is run and not run.rang:
                del self._runs[speaker_id]
            if not cancel:
                self._remove_row(run.list_id)
            elif not run.rang:
                self._cancel_row(run.list_id)
        finally:
            self._deleting = None
            # No run has a row now if its timer rang, which couldn't be shown, and was
            # snoozed meanwhile
            current = {other.list_id for other in self._runs.values()}
            for row in list(self._items.values()):
                if row.status in RUNNING_OR_PAUSED and row.timer_id not in current:
                    self._remove_row(row.timer_id)
            # Reads the copy again, as this timer's changes were held back until now
            self.async_show_device_changes()

    async def _fetch(self) -> GoogleHomeDevice:
        """Get the timers that the speaker has now, publish what changed and return its device."""
        device = self.get_device()
        assert device is not None
        asked_after = device.timer_number
        while device.timer_copy is None or device.timer_copy.request <= asked_after:
            # Again if a confirmed delete came after this request, so its reply wasn't
            # taken and the copy may be older than this action
            asked_after = device.timer_number
            await self.client.update_alarms_and_timers(device, polling=False)
        # Updates no longer reach this list if it was removed or reloaded meanwhile
        self._follow()
        self.async_show_device_changes()
        return device

    @callback
    def _remove_row(self, list_id: str) -> None:
        """Remove a row, if it's still there, as the action asked."""
        if (item := self._items.pop(list_id, None)) is not None:
            self._notify(TimerListEventType.REMOVED, item)

    @callback
    def _cancel_row(self, list_id: str) -> None:
        """Keep a row as cancelled once the speaker has confirmed its delete."""
        item = self._items[list_id] = replace(
            self._items[list_id],
            status=TimerStatus.CANCELLED,
            finishes_at=None,
            paused_remaining=None,
            ended_at=dt_util.utcnow(),
        )
        self._notify(TimerListEventType.CANCELLED, item)
        self._drop_oldest_ended()
