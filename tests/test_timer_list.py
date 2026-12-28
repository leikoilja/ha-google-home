"""Each speaker's Timer list, through Home Assistant's own card messages, triggers and actions.

The speaker's replies are invented. In the expected rows and events, timers are
numbered in the order that the list first showed them, as their IDs are random.
"""

# The list's changes and its actions share the card that watches them
# pylint: disable=too-many-lines

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from pathlib import Path
from typing import NotRequired, TypedDict
from unittest.mock import Mock

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker
from pytest_homeassistant.typing import MockHAClientWebSocket, WebSocketGenerator

from custom_components.google_home.const import (
    API_ENDPOINT_ALARM_DELETE,
    API_ENDPOINT_ALARMS,
    DOMAIN,
    FETCH_DEVICES_INTERVAL,
    UNANSWERED_UPDATES,
)
from custom_components.google_home.exceptions import AlarmsAndTimersNotFetched

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er, intent
from homeassistant.setup import async_setup_component

from .conftest import (
    BEDROOM,
    BEDROOM_ID,
    DELETE,
    INVALID_JSON,
    SPEAKER_ID,
    UNEXPECTED,
    Held,
    Replies,
    kitchen_speaker,
)
from .test_coordinators import runtime, update_account
from .test_fire_times import FIRE, alarm, answer, timer
from .test_missing_devices import ALARM_ID, TIMER_ID as T
from .test_setup import requests, set_up
from .test_unsupported_devices import ALARMS, SPEAKER, VOLUME, Reply

# pylint: enable=wrong-import-order

LIST = "timer_list.kitchen_speaker_timers"
ALARMS_SENSOR = "sensor.kitchen_speaker_alarms"
TIMERS_SENSOR = "sensor.kitchen_speaker_timers"
U = "timer/" + "b" * 36
# The statuses in the speaker's answers
SET, PAUSED, RINGING, UNKNOWN = 1, 2, 3, 99
TRIGGERS = ("created", "paused", "unpaused", "time_changed", "finished", "cancelled")
CONFIRMED: Reply = (HTTPStatus.OK, {"success": True})
NOT_CONFIRMED: Reply = (HTTPStatus.OK, {"success": False})
NOT_FETCHED = "alarms_and_timers_not_fetched"
NOT_DELETED = "alarms_and_timers_not_deleted"

# A timer as the speaker answers
type JsonTimer = dict[str, int | str]
type Event = tuple[str, int]
type Row = tuple[int, str, float]


class ListItem(TypedDict):
    """A timer as Home Assistant sends it to the card."""

    timer_id: str
    name: str | None
    status: str
    created_at: str
    created_duration: float
    total_duration: float
    remaining: NotRequired[float]
    ended_at: str | None


# Each test starts 60 seconds before FIRE. The marker sets the clock before the card's
# access token is made, which isn't valid earlier than that.
pytestmark = [
    pytest.mark.usefixtures("google"),
    pytest.mark.freeze_time(datetime.fromtimestamp(FIRE - 60, UTC)),
]


def paused(left: float | None, timer_id: str = T) -> JsonTimer:
    """Return a paused timer with this many seconds left, or without its time left."""
    item: JsonTimer = {**timer(PAUSED, None, timer_id)}
    if left is not None:
        item["remaining_duration"] = int(left * 1000)
    return item


def listing(*timers: JsonTimer, alarms: tuple[JsonTimer, ...] = ()) -> Reply:
    """Return the speaker's answer with these timers and alarms."""
    return answer(*alarms, timers=timers)


@dataclass
class Watched:
    """The list as an open card and an automation for each of its triggers see it."""

    hass: HomeAssistant
    entry: MockConfigEntry
    replies: Replies
    freezer: FrozenDateTimeFactory
    aioclient_mock: AiohttpClientMocker
    websocket: MockHAClientWebSocket
    ran: list[ServiceCall]
    # The card's rows, changed as the frontend's applyTimerListMessage() does
    rows: dict[str, ListItem] = field(default_factory=dict)
    numbers: dict[str, int] = field(default_factory=dict)
    deltas: list[float] = field(default_factory=list)

    def at(self, seconds: float) -> None:
        """Move the clock to this many seconds after FIRE."""
        self.freezer.move_to(datetime.fromtimestamp(FIRE + seconds, UTC))

    async def open_card(self) -> list[Row]:
        """Subscribe as the card does once the list is available, and return its rows."""
        await self.websocket.send_json_auto_id(
            {"type": "timer_list/item/subscribe", "entity_id": LIST}
        )
        assert (await self.websocket.receive_json())["success"]
        message = (await self.websocket.receive_json())["event"]
        assert message["type"] == "timers"
        self.rows = {item["timer_id"]: item for item in message["timers"]}
        return self.shown()

    def number(self, list_id: str) -> int:
        """Return the timer's number, in the order that the list first showed them."""
        return self.numbers.setdefault(list_id, len(self.numbers) + 1)

    def list_id(self, number: int) -> str:
        """Return the ID in the list of the timer with this number."""
        return next(key for key, value in self.numbers.items() if value == number)

    def shown(self) -> list[Row]:
        """Return the number, status and time left of each of the card's rows."""
        return [
            (self.number(list_id), item["status"], item["remaining"])
            for list_id, item in self.rows.items()
        ]

    async def messages(self) -> tuple[list[Event], dict[str, ListItem]]:
        """Return the events that the card got since the last call, and the list's rows now."""
        await self.hass.async_block_till_done()
        await self.websocket.send_json_auto_id(
            {"type": "timer_list/item/list", "entity_id": LIST}
        )
        events: list[Event] = []
        while (message := await self.websocket.receive_json())["type"] != "result":
            event = message["event"]
            item = event["timer"]
            events.append((event["event_type"], self.number(item["timer_id"])))
            if event["event_type"] == "removed":
                self.rows.pop(item["timer_id"], None)
            else:
                self.rows[item["timer_id"]] = item
            if "delta" in event:
                self.deltas.append(event["delta"])
        # Each event but a removal ran the automation for its type once, in order
        assert [call.data["event"] for call in self.ran] == [
            event_type for event_type, _ in events if event_type != "removed"
        ]
        self.ran.clear()
        listed = {item["timer_id"]: item for item in message["result"]["timers"]}
        return events, listed

    async def seen(self) -> list[Event]:
        """Return the events since the last call, checking that the card shows the list and its count."""
        events, listed = await self.messages()

        # The card counts down by itself
        for list_id, item in self.rows.items():
            item["remaining"] = listed[list_id]["remaining"]
        assert self.rows == listed
        self.rows = listed
        state = self.hass.states.get(LIST)
        assert state is not None
        assert state.state == str(
            sum(item["status"] == "active" for item in listed.values())
        )
        return events

    async def update(self, reply: Reply) -> None:
        """Finish an update that gets this reply, also while a test holds an action."""
        self.replies[SPEAKER][ALARMS] = reply
        await runtime(self.entry).devices[SPEAKER_ID].async_refresh()

    async def poll(self, reply: Reply) -> list[Event]:
        """Finish an update that gets this reply, and return the events."""
        await self.update(reply)
        return await self.seen()

    def start(self, action: str, number: int) -> asyncio.Task[None]:
        """Start the list's action on the timer with this number, as its card does."""
        return asyncio.create_task(self.act(action, self.list_id(number)))

    async def act(self, action: str, list_id: str) -> None:
        """Run the list's action, such as cancel_timer, and wait for it."""
        await self.hass.services.async_call(
            "timer_list",
            action,
            {"entity_id": LIST, "timer_id": list_id},
            blocking=True,
        )

    def sent(self) -> tuple[int, list[list[str]]]:
        """Return how often the timers were asked for since the last call, and the IDs of each delete."""
        calls = requests(self.aioclient_mock)
        self.aioclient_mock.mock_calls.clear()
        return (
            sum(endpoint == API_ENDPOINT_ALARMS for _, endpoint, _ in calls),
            [
                body["ids"]
                for _, endpoint, body in calls
                if endpoint == API_ENDPOINT_ALARM_DELETE and isinstance(body, dict)
            ],
        )

    def sensor_ids(self) -> list[str]:
        """Return the IDs of the timers that the timers sensor shows."""
        state = self.hass.states.get(TIMERS_SENSOR)
        assert state is not None
        return [item["timer_id"] for item in state.attributes["timers"]]


type Watch = Callable[[Reply], Awaitable[Watched]]


@pytest.fixture(name="watch")
async def fixture_watch(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    replies: Replies,
    freezer: FrozenDateTimeFactory,
    aioclient_mock: AiohttpClientMocker,
    hass_ws_client: WebSocketGenerator,
    tmp_path: Path,
) -> AsyncIterator[Watch]:
    """Give a function that sets up the speaker with this reply and watches its list."""

    websockets: list[MockHAClientWebSocket] = []

    async def watch(reply: Reply) -> Watched:
        replies[SPEAKER][ALARMS] = reply
        replies[SPEAKER][DELETE] = CONFIRMED
        await set_up(hass, config_entry)
        # Only the updates that a test starts. A scheduled one would be due once it moves
        # the clock, and could find a change before the action that it tests.
        runtime(config_entry).account.update_interval = None
        await runtime(config_entry).devices[SPEAKER_ID].async_refresh()
        # Where the automation integration adds its blueprints
        hass.config.config_dir = str(tmp_path)
        ran = async_mock_service(hass, "test", "ran")
        assert await async_setup_component(
            hass,
            "automation",
            {
                "automation": {
                    "mode": "queued",
                    "max": 50,
                    "triggers": [
                        {
                            "trigger": f"timer_list.timer_{event_type}",
                            "id": event_type,
                            "target": {"entity_id": LIST},
                        }
                        for event_type in TRIGGERS
                    ],
                    "actions": [
                        {"action": "test.ran", "data": {"event": "{{ trigger.id }}"}}
                    ],
                }
            },
        )
        await hass.async_block_till_done()
        websockets.append(await hass_ws_client(hass))
        watched = Watched(
            hass,
            config_entry,
            replies,
            freezer,
            aioclient_mock,
            websockets[-1],
            ran,
        )
        await watched.open_card()
        aioclient_mock.mock_calls.clear()
        return watched

    yield watch
    for websocket in websockets:
        await websocket.close()


# A length that isn't positive can't be shown
UNUSABLE_RING = {**timer(RINGING), "original_duration": 0}


def error_key(error: pytest.ExceptionInfo[HomeAssistantError]) -> str | None:
    """Return the translation key of the error that an action raised."""
    return error.value.translation_key


# At 30 seconds before FIRE, after a first update that had the timer as given 60 seconds
# before it
@pytest.mark.parametrize(
    ("before", "after", "events", "rows"),
    [
        pytest.param(None, timer(SET), ["created"], [("active", 30)], id="new"),
        pytest.param(None, paused(40), ["paused"], [("paused", 40)], id="new-paused"),
        pytest.param(
            None, timer(RINGING, -31), ["finished"], [("finished", 0)], id="new-ringing"
        ),
        pytest.param(timer(SET), timer(SET), [], [("active", 30)], id="same"),
        pytest.param(
            timer(SET), paused(40), ["paused"], [("paused", 40)], id="running-paused"
        ),
        pytest.param(
            paused(40), timer(SET, 10), ["unpaused"], [("active", 40)], id="resumed"
        ),
        pytest.param(
            timer(SET, -35),
            timer(SET, -35),
            [],
            [("active", 0)],
            id="due-but-not-ringing",
        ),
        pytest.param(
            timer(SET, -35),
            timer(RINGING, -35),
            ["finished"],
            [("finished", 0)],
            id="running-rings",
        ),
        pytest.param(
            paused(40),
            timer(RINGING, -31),
            ["finished"],
            [("finished", 0)],
            id="paused-rings",
        ),
        pytest.param(
            timer(RINGING, -61),
            timer(RINGING, -61),
            [],
            [("finished", 0)],
            id="still-ringing",
        ),
        pytest.param(
            timer(RINGING, -61), None, [], [("finished", 0)], id="silenced-stays"
        ),
        pytest.param(timer(SET), None, ["removed"], [], id="running-gone"),
        pytest.param(paused(40), None, ["removed"], [], id="paused-gone"),
        pytest.param(timer(SET), paused(None), ["removed"], [], id="data-hidden"),
        pytest.param(
            paused(0), paused(0), [], [("paused", 0)], id="paused-with-zero-left"
        ),
    ],
)
async def test_change_between_updates(
    watch: Watch,
    before: JsonTimer | None,
    after: JsonTimer | None,
    events: list[str],
    rows: list[tuple[str, float]],
) -> None:
    """Show each change that an update finds, and publish it once."""
    seen = await watch(listing(*([before] if before else [])))
    seen.at(-30)

    reply = listing(*([after] if after else []))
    assert await seen.poll(reply) == [(event, 1) for event in events]
    assert seen.shown() == [(1, *row) for row in rows]
    # The next update with the same reply changes nothing
    assert await seen.poll(reply) == []


@pytest.mark.parametrize(
    ("before", "after", "delta"),
    [
        pytest.param(timer(SET), timer(SET, 300), 300, id="longer"),
        pytest.param(timer(SET, 300), timer(SET, 240), -60, id="shorter"),
        pytest.param(paused(40), paused(100), 60, id="paused-longer"),
        pytest.param(timer(SET), timer(SET, 2), 2, id="two-seconds"),
    ],
)
async def test_changed_time(
    watch: Watch, before: JsonTimer, after: JsonTimer, delta: float
) -> None:
    """Publish the time added or taken away, with its sign, and keep the timer's original length."""
    seen = await watch(listing(before))

    assert await seen.poll(listing(after)) == [("time_changed", 1)]
    assert seen.deltas == [delta]
    [row] = seen.rows.values()
    assert row["created_duration"] == 60


async def test_total_keeps_the_longest_time_left(watch: Watch) -> None:
    """Keep the longest time left as the total after time is taken away again."""
    seen = await watch(listing(timer(SET)))

    await seen.poll(listing(timer(SET, 300)))
    await seen.poll(listing(timer(SET, 60)))

    [row] = seen.rows.values()
    assert (row["created_duration"], row["total_duration"]) == (60, 360)


async def test_small_shifts_dont_add_up_unseen(watch: Watch) -> None:
    """Compare a shift of a second with what the card shows, not with the last reply."""
    seen = await watch(listing(timer(SET)))

    events = [await seen.poll(listing(timer(SET, shift))) for shift in (1, 2, 3, 4)]

    assert events == [[], [("time_changed", 1)], [], [("time_changed", 1)]]
    assert seen.deltas == [2, 2]
    assert seen.shown() == [(1, "active", 64)]


@pytest.mark.parametrize(
    ("first", "created_at", "total"),
    [
        # Set for a minute, 20 seconds before
        pytest.param(timer(SET, -20), FIRE - 80, 60, id="never-changed"),
        # As if it had run without the pause
        pytest.param(paused(15), FIRE - 105, 60, id="paused"),
        # It can't have been created after it was seen
        pytest.param(timer(SET, 540), FIRE - 60, 600, id="extended"),
        # Without a fire time, it counts as ended when first seen
        pytest.param(timer(RINGING, None), FIRE - 120, 60, id="ringing-without-time"),
    ],
)
async def test_estimated_creation(
    watch: Watch, first: JsonTimer, created_at: int, total: int
) -> None:
    """Estimate when a timer was created from its first data, and never change it.

    The first update is 60 seconds before FIRE, and the timer is a minute long.
    """
    seen = await watch(listing(first))
    [row] = seen.rows.values()
    estimated = datetime.fromtimestamp(created_at, UTC).isoformat()
    assert (row["created_at"], row["created_duration"], row["total_duration"]) == (
        estimated,
        60,
        total,
    )

    seen.at(-50)
    await seen.poll(listing(timer(SET, 900) if row["status"] != "finished" else first))
    [row] = seen.rows.values()
    assert row["created_at"] == estimated


async def test_ringing_without_fire_time_ended_when_first_seen(watch: Watch) -> None:
    """Say that a timer ended when it was first seen ringing, if the speaker doesn't say."""
    seen = await watch(listing(timer(SET)))
    seen.at(5)

    assert await seen.poll(listing(timer(RINGING, None))) == [("finished", 1)]
    seen.at(15)
    assert await seen.poll(listing(timer(RINGING, None))) == []
    [row] = seen.rows.values()
    assert row["ended_at"] == datetime.fromtimestamp(FIRE + 5, UTC).isoformat()


async def test_snoozed_timer_is_a_new_run(watch: Watch) -> None:
    """Give a timer that runs again under the same speaker ID a new ID, each time."""
    seen = await watch(listing(timer(SET)))
    seen.at(2)
    assert await seen.poll(listing(timer(RINGING))) == [("finished", 1)]

    assert await seen.poll(listing(timer(SET, 300))) == [("created", 2)]
    assert seen.shown() == [(1, "finished", 0), (2, "active", 298)]
    seen.at(302)
    assert await seen.poll(listing(timer(RINGING, 300))) == [("finished", 2)]
    assert await seen.poll(listing(paused(30))) == [("paused", 3)]
    # Gone, then set again: also a new run
    assert await seen.poll(listing()) == [("removed", 3)]
    assert await seen.poll(listing(timer(SET, 400))) == [("created", 4)]


async def test_keeps_ten_ended_timers(watch: Watch) -> None:
    """Remove the timer that ended first once more than ten have ended."""
    ids = [f"timer/{n:036}" for n in range(12)]
    seen = await watch(listing(*(timer(SET, n, i) for n, i in enumerate(ids))))
    seen.at(20)

    events = await seen.poll(
        listing(*(timer(RINGING, n, i) for n, i in enumerate(ids)))
    )

    assert events[:10] == [("finished", n) for n in range(1, 11)]
    assert events[10:] == [
        ("finished", 11),
        ("removed", 1),
        ("finished", 12),
        ("removed", 2),
    ]
    # They still ring, which isn't news
    ringing = [timer(RINGING, n, i) for n, i in enumerate(ids)]
    assert await seen.poll(listing(*ringing)) == []

    # A cancelled timer counts too
    assert await seen.poll(listing(*ringing, timer(SET, 100, U))) == [("created", 13)]
    seen.replies[SPEAKER][DELETE] = held = Held(CONFIRMED)
    action = seen.start("cancel_timer", 13)
    await held.asked.wait()
    seen.replies[SPEAKER][ALARMS] = listing(*ringing)
    held.released.set()
    await action
    assert await seen.seen() == [("cancelled", 13), ("removed", 3)]


# Timers whose data can't fill a row
HIDDEN = {
    "set-without-fire-time": timer(SET, None),
    "paused-without-time-left": paused(None),
    "paused-with-negative-time-left": paused(-30),
    "paused-just-below-zero": {**paused(None), "remaining_duration": -1},
    "no-status": timer(0),
    "unknown-status": timer(UNKNOWN),
    "zero-length": {**timer(SET), "original_duration": 0},
    "length-before-year-one": {
        **timer(SET),
        "original_duration": 1_000_000 * 86_400_000,
    },
    "time-left-after-year-9999": paused(10_000_000 * 86_400),
}


@pytest.mark.parametrize("hidden", HIDDEN.values(), ids=HIDDEN)
async def test_timer_that_cant_be_shown(watch: Watch, hidden: JsonTimer) -> None:
    """Leave out only a timer whose data can't fill a row, which the timers sensor still shows."""
    seen = await watch(listing(timer(SET, 100, U)))

    # The other timer still follows the speaker
    assert await seen.poll(listing(hidden, timer(SET, 400, U))) == [("time_changed", 1)]
    assert seen.shown() == [(1, "active", 460)]
    assert set(seen.sensor_ids()) == {T, U}
    # Once it can be shown, it's new
    assert await seen.poll(listing(timer(SET), timer(SET, 400, U))) == [
        ("unpaused" if hidden["status"] == PAUSED else "created", 2)
    ]


async def test_timers_that_share_an_id_are_left_out(watch: Watch) -> None:
    """Leave out timers with the same ID, as a delete can't tell them apart, but no other."""
    seen = await watch(listing(timer(SET), timer(SET, 100, U)))

    both = listing(timer(SET), paused(20), timer(SET, 100, U))
    assert await seen.poll(both) == [("removed", 1)]
    assert seen.shown() == [(2, "active", 160)]
    # It isn't known which of them was paused
    assert await seen.poll(listing(timer(SET), timer(SET, 100, U))) == [("created", 1)]


@pytest.mark.parametrize("action", ["cancel_timer", "remove_timer"])
async def test_timer_that_shares_its_id_with_an_alarm(
    watch: Watch, action: str
) -> None:
    """Never delete an ID that an alarm has too, as the speaker deletes alarms and timers alike."""
    others = timer(SET, 100, U)
    seen = await watch(listing(timer(SET), others))
    both = listing(timer(SET), others, alarms=(alarm(SET, 600, T),))
    seen.replies[SPEAKER][ALARMS] = both

    with pytest.raises(HomeAssistantError) as error:
        await seen.act(action, seen.list_id(1))

    assert error_key(error) == NOT_FETCHED
    assert seen.sent() == (1, [])
    assert await seen.seen() == [("removed", 1)]
    assert seen.shown() == [(2, "active", 160)]
    assert set(seen.sensor_ids()) == {T, U}
    # Once only the timer has it, it's shown again
    assert await seen.poll(listing(timer(SET), others)) == [("created", 1)]


@pytest.mark.parametrize("alarm_id", [ALARM_ID, "alarm"])
async def test_timer_with_an_alarm_id(watch: Watch, alarm_id: str) -> None:
    """Leave out a timer whose ID says that it's an alarm, which the timers sensor still shows."""
    seen = await watch(listing(timer(SET, 0, alarm_id), timer(SET, 100, U)))

    assert seen.shown() == [(1, "active", 160)]
    assert set(seen.sensor_ids()) == {alarm_id, U}


@pytest.mark.parametrize(
    ("label", "name"), [("Pasta", "Pasta"), ("", None), ("  ", None), (7, None)]
)
async def test_name(watch: Watch, label: str | int, name: str | None) -> None:
    """Name a timer after its label, if that's text that says something."""
    seen = await watch(listing({**timer(SET), "label": label}))

    assert [row["name"] for row in seen.rows.values()] == [name]


async def test_changed_name_shows_with_the_next_change(watch: Watch) -> None:
    """Publish nothing for a new label alone, and show it with the timer's next change."""
    seen = await watch(listing({**timer(SET), "label": "Pasta"}))

    assert await seen.poll(listing({**timer(SET), "label": "Rice"})) == []
    await seen.poll(listing({**timer(SET, 300), "label": "Rice"}))

    assert [row["name"] for row in seen.rows.values()] == ["Rice"]


@pytest.mark.parametrize(
    ("replies_after", "expected"),
    [
        pytest.param([timer(RINGING)], ["finished"], id="rings"),
        pytest.param([paused(40)], ["paused"], id="paused"),
        pytest.param([paused(40), timer(SET)], ["paused", "unpaused"], id="then-runs"),
        pytest.param([timer(SET)], ["unpaused"], id="runs"),
        # The pause was seen, though the reply just before didn't show it
        pytest.param([timer(SET, None), timer(SET)], ["unpaused"], id="runs-later"),
    ],
)
async def test_paused_timer_without_time_left_returns(
    watch: Watch, replies_after: list[JsonTimer], expected: list[str]
) -> None:
    """Remove a timer that's paused without its time left, then publish what it's doing once that shows.

    It keeps its ID in the list, so it's the same timer to the card and automations.
    """
    seen = await watch(listing(timer(SET)))
    assert await seen.poll(listing(paused(None))) == [("removed", 1)]
    assert await seen.poll(listing(paused(None))) == []

    events = [
        event for after in replies_after for event in await seen.poll(listing(after))
    ]

    assert events == [(event, 1) for event in expected]


@pytest.mark.parametrize(
    ("first", "hidden", "after", "expected"),
    [
        pytest.param(
            timer(SET),
            timer(SET, None),
            timer(SET),
            ["removed", "created"],
            id="running",
        ),
        pytest.param(
            timer(SET),
            timer(UNKNOWN),
            timer(RINGING),
            ["removed", "finished"],
            id="rings",
        ),
        pytest.param(
            paused(40),
            timer(UNKNOWN),
            timer(SET),
            ["removed", "unpaused"],
            id="resumed",
        ),
        pytest.param(
            timer(RINGING), timer(UNKNOWN), timer(RINGING), [], id="still-ringing"
        ),
    ],
)
async def test_hidden_timer_returns(
    watch: Watch,
    first: JsonTimer,
    hidden: JsonTimer,
    after: JsonTimer,
    expected: list[str],
) -> None:
    """Return a timer whose data was missing with the event for what it's doing, and never finish it twice."""
    seen = await watch(listing(first))

    events = await seen.poll(listing(hidden)) + await seen.poll(listing(after))

    assert events == [(event, 1) for event in expected]


async def test_hidden_timer_that_goes_is_forgotten(watch: Watch) -> None:
    """Publish nothing more for a hidden timer that the speaker stops listing."""
    seen = await watch(listing(timer(SET)))
    await seen.poll(listing(paused(None)))

    assert await seen.poll(listing()) == []
    assert await seen.poll(listing(timer(SET, 100))) == [("created", 2)]


@pytest.mark.parametrize(
    ("fetched", "deletes", "events", "rows"),
    [
        pytest.param(None, [], [("removed", 1)], [], id="silenced"),
        pytest.param(
            timer(SET, 300),
            [],
            [("created", 2), ("removed", 1)],
            [(2, "active", 298)],
            id="snoozed",
        ),
        pytest.param(paused(None), [], [("removed", 1)], [], id="snoozed-and-hidden"),
        pytest.param(timer(RINGING), [[T]], [("removed", 1)], [], id="still-ringing"),
    ],
)
async def test_remove_finished_timer(
    watch: Watch,
    fetched: JsonTimer | None,
    deletes: list[list[str]],
    events: list[Event],
    rows: list[Row],
) -> None:
    """Delete a finished timer from the speaker only if it still rings there.

    What the speaker has by then is first seen by the action itself.
    """
    seen = await watch(listing(timer(SET)))
    seen.at(2)
    assert await seen.poll(listing(timer(RINGING))) == [("finished", 1)]
    seen.sent()
    seen.replies[SPEAKER][ALARMS] = listing(*([fetched] if fetched else []))
    held = Held(CONFIRMED)
    if deletes:
        seen.replies[SPEAKER][DELETE] = held

    action = seen.start("remove_timer", 1)
    if deletes:
        await held.asked.wait()
        # The refresh that follows no longer lists the timer
        seen.replies[SPEAKER][ALARMS] = listing()
        held.released.set()
    await action

    assert seen.sent()[1] == deletes
    assert await seen.seen() == events
    assert seen.shown() == rows


async def test_remove_after_seen_snooze_sends_nothing(watch: Watch) -> None:
    """Remove the finished row of a timer that was seen to run again, without asking the speaker."""
    seen = await watch(listing(timer(RINGING)))
    await seen.poll(listing(timer(SET, 300)))
    seen.sent()

    await seen.act("remove_timer", seen.list_id(1))

    assert seen.sent() == (0, [])
    assert await seen.seen() == [("removed", 1)]
    assert seen.shown() == [(2, "active", 360)]


async def test_snooze_between_fetch_and_delete(watch: Watch) -> None:
    """Remove both runs if a timer is snoozed after Remove found it ringing.

    The speaker deletes by an ID that both have, so it deleted the later one.
    """
    seen = await watch(listing(timer(RINGING)))
    seen.replies[SPEAKER][DELETE] = held = Held(CONFIRMED)
    action = seen.start("remove_timer", 1)
    await held.asked.wait()
    await seen.update(listing(timer(SET, 300)))

    seen.replies[SPEAKER][ALARMS] = listing()
    held.released.set()
    await action

    assert await seen.seen() == [("created", 2), ("removed", 1), ("removed", 2)]
    assert seen.shown() == []


@pytest.mark.parametrize(
    ("action", "event", "rows"),
    [
        ("cancel_timer", "cancelled", [(1, "cancelled", 0)]),
        ("remove_timer", "removed", []),
    ],
)
@pytest.mark.parametrize("first", [timer(SET), paused(40)], ids=["running", "paused"])
async def test_delete_confirmed(
    watch: Watch, first: JsonTimer, action: str, event: str, rows: list[Row]
) -> None:
    """Delete only this timer, publish one event, then refresh the speaker."""
    seen = await watch(listing(first, timer(SET, 100, U)))
    seen.replies[SPEAKER][DELETE] = held = Held(CONFIRMED)

    started = seen.start(action, 1)
    await held.asked.wait()
    seen.replies[SPEAKER][ALARMS] = refresh = Held(listing(timer(SET, 100, U)))
    held.released.set()
    await refresh.asked.wait()
    # The sensor doesn't wait for the refresh
    assert seen.sensor_ids() == [U]
    refresh.released.set()
    await started

    assert seen.sent() == (2, [[T]])
    assert await seen.seen() == [(event, 1)]
    assert sorted(seen.shown()) == [*rows, (2, "active", 160)]
    # It ended when it was cancelled, 60 seconds before it was due
    cancelled = [row for row in seen.rows.values() if row["status"] == "cancelled"]
    assert [row["ended_at"] for row in cancelled] == [
        datetime.fromtimestamp(FIRE - 60, UTC).isoformat() for _ in rows
    ]


@pytest.mark.parametrize("action", ["cancel_timer", "remove_timer"])
@pytest.mark.parametrize(
    ("refreshed", "events"),
    [
        pytest.param(timer(SET), [], id="still-there"),
        pytest.param(None, [("removed", 1)], id="gone-at-refresh"),
        pytest.param(paused(None), [("removed", 1)], id="hidden-at-refresh"),
    ],
)
async def test_delete_not_confirmed(
    watch: Watch, action: str, refreshed: JsonTimer | None, events: list[Event]
) -> None:
    """Fail and keep the timer until a reply shows that it's gone, as it may be after all."""
    seen = await watch(listing(timer(SET)))
    seen.replies[SPEAKER][DELETE] = held = Held(NOT_CONFIRMED)

    started = seen.start(action, 1)
    await held.asked.wait()
    seen.replies[SPEAKER][ALARMS] = listing(*([refreshed] if refreshed else []))
    held.released.set()
    with pytest.raises(HomeAssistantError) as error:
        await started

    assert error_key(error) == NOT_DELETED
    assert seen.sent() == (2, [[T]])
    assert await seen.seen() == events


async def test_finished_row_stays_if_delete_not_confirmed(watch: Watch) -> None:
    """Keep a ringing timer's row if the speaker doesn't confirm that it deleted it."""
    seen = await watch(listing(timer(RINGING)))
    seen.replies[SPEAKER][DELETE] = NOT_CONFIRMED

    with pytest.raises(HomeAssistantError) as error:
        await seen.act("remove_timer", seen.list_id(1))

    assert error_key(error) == NOT_DELETED
    assert await seen.seen() == []
    assert seen.shown() == [(1, "finished", 0)]


@pytest.mark.parametrize("reported", [None, paused(None)], ids=["gone", "hidden"])
async def test_update_during_delete_publishes_nothing(
    watch: Watch, reported: JsonTimer | None
) -> None:
    """Leave the event to the delete when an update no longer shows the timer before it's confirmed."""
    seen = await watch(listing(timer(SET)))
    seen.replies[SPEAKER][DELETE] = held = Held(CONFIRMED)
    action = seen.start("cancel_timer", 1)
    await held.asked.wait()

    await seen.update(listing(*([reported] if reported else [])))
    held.released.set()
    await action

    assert await seen.seen() == [("cancelled", 1)]
    assert seen.shown() == [(1, "cancelled", 0)]


async def test_one_action_at_a_time(watch: Watch) -> None:
    """Finish one timer's cancel before the next one's begins, such as after two quick taps."""
    seen = await watch(listing(timer(SET), timer(SET, 100, U)))
    seen.replies[SPEAKER][DELETE] = first = Held(CONFIRMED)
    actions = [seen.start("cancel_timer", number) for number in (1, 2)]
    await first.asked.wait()
    # An update that finds the first timer gone leaves its event to its own action
    await seen.update(listing(timer(SET, 100, U)))
    assert seen.sent()[1] == [[T]]

    seen.replies[SPEAKER][DELETE] = CONFIRMED
    first.released.set()
    await asyncio.gather(*actions)

    assert seen.sent()[1] == [[U]]
    assert await seen.seen() == [("cancelled", 1), ("cancelled", 2)]


@pytest.mark.parametrize("refreshed", [None, timer(RINGING)], ids=["gone", "rings-on"])
async def test_timer_rings_while_cancelled(
    watch: Watch, refreshed: JsonTimer | None
) -> None:
    """Keep a timer finished, once, if it rang before the speaker confirmed its delete."""
    seen = await watch(listing(timer(SET)))
    seen.at(1)
    seen.replies[SPEAKER][DELETE] = held = Held(CONFIRMED)
    action = seen.start("cancel_timer", 1)
    await held.asked.wait()
    await seen.update(listing(timer(RINGING)))

    seen.replies[SPEAKER][ALARMS] = listing(*([refreshed] if refreshed else []))
    held.released.set()
    await action

    assert await seen.seen() == [("finished", 1)]
    assert seen.shown() == [(1, "finished", 0)]


@pytest.mark.parametrize(
    ("action", "fetched", "events"),
    [
        pytest.param("cancel_timer", None, [("removed", 1)], id="cancel-gone"),
        pytest.param("remove_timer", None, [("removed", 1)], id="remove-gone"),
        pytest.param(
            "cancel_timer", timer(RINGING), [("finished", 1)], id="cancel-ringing"
        ),
    ],
)
async def test_action_finds_timer_ended(
    watch: Watch, action: str, fetched: JsonTimer | None, events: list[Event]
) -> None:
    """Send no delete if the speaker no longer has the timer, or it rings when it's cancelled."""
    seen = await watch(listing(timer(SET)))
    seen.at(1)
    seen.replies[SPEAKER][ALARMS] = listing(*([fetched] if fetched else []))

    await seen.act(action, seen.list_id(1))

    assert seen.sent() == (1, [])
    assert await seen.seen() == events


async def test_remove_finds_timer_ringing(watch: Watch) -> None:
    """Finish a running timer that rings by the time it's removed, then delete it."""
    seen = await watch(listing(timer(SET)))
    seen.at(1)
    seen.replies[SPEAKER][ALARMS] = listing(timer(RINGING))

    await seen.act("remove_timer", seen.list_id(1))

    assert seen.sent()[1] == [[T]]
    assert await seen.seen() == [("finished", 1), ("removed", 1)]


@pytest.mark.parametrize(
    ("how", "events"),
    [
        ("remove_timer", [("removed", 1)]),
        ("delete_timer", []),
    ],
)
async def test_deleted_timer_that_rings_on(
    watch: Watch, how: str, events: list[Event]
) -> None:
    """Don't finish a timer again if the speaker confirms its delete but it rings on.

    That's still the same ring, until the speaker stops listing it or it runs again.
    """
    rings = listing(timer(RINGING))
    seen = await watch(rings)

    if how == "delete_timer":
        await delete_with_sensor(seen.hass, "timer", T)
    else:
        await seen.act(how, seen.list_id(1))

    assert seen.sent()[1] == [[T]]
    assert await seen.seen() == events
    assert await seen.poll(rings) == []
    assert await seen.poll(listing(timer(UNKNOWN))) == []
    assert await seen.poll(rings) == []
    assert await seen.poll(listing(timer(SET, 300))) == [("created", 2)]
    assert await seen.poll(rings) == [("finished", 2)]
    # Once it was gone, a ring is a new one
    assert await seen.poll(listing()) == []
    assert await seen.poll(rings) == [("finished", 3)]


async def test_delete_timer_removes_a_running_row(watch: Watch) -> None:
    """Remove the row as soon as the speaker confirms the integration's own delete."""
    seen = await watch(listing(timer(SET), timer(SET, 100, U)))

    await delete_with_sensor(seen.hass, "timer", T)

    assert await seen.seen() == [("removed", 1)]
    assert seen.shown() == [(2, "active", 160)]


async def test_delete_all_timers_with_an_alarm_id(watch: Watch) -> None:
    """Remove the rows of a confirmed delete even if its first ID says that it's an alarm."""
    seen = await watch(listing(timer(SET, 0, ALARM_ID), timer(SET, 100, U)))
    assert seen.shown() == [(1, "active", 160)]

    await seen.hass.services.async_call(
        DOMAIN,
        "delete_all_timers",
        {"entity_id": TIMERS_SENSOR, "skip_refresh": True},
        blocking=True,
    )

    assert seen.sent()[1] == [[ALARM_ID, U]]
    assert await seen.seen() == [("removed", 1)]
    assert seen.sensor_ids() == []


async def test_running_timer_still_listed_after_delete(watch: Watch) -> None:
    """Show a timer again, as a new one, if the speaker confirms its delete but still has it."""
    seen = await watch(listing(timer(SET)))

    await seen.act("cancel_timer", seen.list_id(1))

    assert await seen.seen() == [("cancelled", 1), ("created", 2)]
    assert seen.shown() == [(1, "cancelled", 0), (2, "active", 60)]


@pytest.mark.parametrize(
    ("fetched", "events"),
    [
        pytest.param(None, [("finished", 1)], id="silenced"),
        pytest.param(timer(SET, 300), [("finished", 1), ("created", 2)], id="snoozed"),
    ],
)
async def test_cancel_keeps_timer_that_rang_while_it_fetched(
    watch: Watch, fetched: JsonTimer | None, events: list[Event]
) -> None:
    """Keep the finished row if an update saw the timer ring before the action's own reply."""
    seen = await watch(listing(timer(SET)))
    seen.at(1)
    seen.replies[SPEAKER][ALARMS] = rings = Held(listing(timer(RINGING)))
    coordinator = runtime(seen.entry).devices[SPEAKER_ID]
    update = asyncio.create_task(coordinator.async_refresh())
    await rings.asked.wait()
    seen.replies[SPEAKER][ALARMS] = fetch = Held(
        listing(*([fetched] if fetched else []))
    )
    action = seen.start("cancel_timer", 1)
    await fetch.asked.wait()
    rings.released.set()
    await update

    fetch.released.set()
    await action

    assert seen.sent()[1] == []
    assert await seen.seen() == events
    assert (1, "finished", 0) in seen.shown()


@pytest.mark.parametrize(
    ("action", "events", "rows"),
    [
        pytest.param(
            "cancel_timer",
            [("finished", 1), ("created", 2)],
            [(1, "finished", 0), (2, "active", 299)],
            id="cancel",
        ),
        pytest.param(
            "remove_timer",
            [("finished", 1), ("created", 2), ("removed", 1)],
            [(2, "active", 299)],
            id="remove",
        ),
    ],
)
@pytest.mark.parametrize("starts", ["before-ring", "after-ring"])
@pytest.mark.parametrize("found_by", ["update", "delete_alarm"])
async def test_ring_replaced_before_the_list_reads_it(
    watch: Watch,
    found_by: str,
    starts: str,
    action: str,
    events: list[Event],
    rows: list[Row],
) -> None:
    """Don't delete a snoozed timer whose ring is known only from a reply still being handled.

    An update asks for the alarm volume, and Delete alarm sends its delete, between
    getting the timers and showing them. The action gets them again meanwhile.
    """
    seen = await watch(listing(timer(SET), alarms=(alarm(SET, 600),)))
    seen.at(1)
    seen.replies[SPEAKER][ALARMS] = rings = Held(
        listing(timer(RINGING), alarms=(alarm(SET, 600),))
    )
    if found_by == "update":
        pending = seen.replies[SPEAKER][VOLUME] = Held((HTTPStatus.OK, {"volume": 0.7}))
        coordinator = runtime(seen.entry).devices[SPEAKER_ID]
        other = asyncio.create_task(coordinator.async_refresh())
    else:
        pending = seen.replies[SPEAKER][DELETE] = Held(CONFIRMED)
        other = asyncio.create_task(delete_with_sensor(seen.hass, "alarm", ALARM_ID))
    await rings.asked.wait()
    if starts == "after-ring":
        rings.released.set()
        await pending.asked.wait()
    seen.replies[SPEAKER][ALARMS] = fetch = Held(listing(timer(SET, 300)))
    started = seen.start(action, 1)
    await fetch.asked.wait()
    if starts == "before-ring":
        rings.released.set()
        await pending.asked.wait()
    # So that a wrong delete fails the test instead of waiting for the held reply
    seen.replies[SPEAKER][DELETE] = CONFIRMED

    fetch.released.set()
    await started
    pending.released.set()
    await other

    assert [T] not in seen.sent()[1]
    assert await seen.seen() == events
    assert seen.shown() == rows


@pytest.mark.parametrize("action", ["cancel_timer", "remove_timer"])
@pytest.mark.parametrize(
    "rings",
    [
        pytest.param([UNUSABLE_RING], id="no-length"),
        pytest.param([timer(RINGING), timer(SET, 300)], id="id-twice"),
    ],
)
async def test_ring_that_cant_be_shown(
    watch: Watch, rings: list[JsonTimer], action: str
) -> None:
    """Take a timer that runs after such a ring for a new one, which an old button can't delete."""
    seen = await watch(listing(timer(SET)))
    seen.at(1)
    seen.replies[SPEAKER][ALARMS] = first = Held(listing(*rings))
    coordinator = runtime(seen.entry).devices[SPEAKER_ID]
    update = asyncio.create_task(coordinator.async_refresh())
    await first.asked.wait()
    seen.replies[SPEAKER][ALARMS] = fetch = Held(listing(timer(SET, 300)))
    started = seen.start(action, 1)
    await fetch.asked.wait()
    first.released.set()
    await update
    fetch.released.set()
    await started

    assert seen.sent()[1] == []
    assert await seen.seen() == [("removed", 1), ("created", 2)]
    assert seen.shown() == [(2, "active", 299)]


async def test_ring_that_can_be_shown_later(watch: Watch) -> None:
    """Finish a timer once if only a later reply about the same ring can be shown."""
    seen = await watch(listing(timer(SET)))

    assert await seen.poll(listing(UNUSABLE_RING)) == [("removed", 1)]
    assert await seen.poll(listing(timer(RINGING))) == [("finished", 1)]
    assert await seen.poll(listing(UNUSABLE_RING)) == []
    assert await seen.poll(listing(timer(RINGING))) == []


@pytest.mark.parametrize("times", [1, 2])
@pytest.mark.parametrize(
    ("reply", "ended"), [(CONFIRMED, "cancelled"), (NOT_CONFIRMED, "removed")]
)
async def test_ring_that_cant_be_shown_during_delete(
    watch: Watch, reply: Reply, ended: str, times: int
) -> None:
    """Leave no old row if a timer rang and was snoozed, also twice, while its delete was sent."""
    seen = await watch(listing(timer(SET)))
    seen.replies[SPEAKER][DELETE] = held = Held(reply)
    action = seen.start("cancel_timer", 1)
    await held.asked.wait()
    for _ in range(times):
        await seen.update(listing(UNUSABLE_RING))
        await seen.update(listing(timer(SET, 300)))

    held.released.set()
    with suppress(HomeAssistantError):
        await action

    events = await seen.seen()
    assert [event for event, number in events if number == 1] == [ended]
    # Only the speaker's one timer still runs
    assert [status for _, status, _ in seen.shown()].count("active") == 1


@pytest.mark.parametrize("how", ["update-fails", "outage", "listed-again"])
async def test_ring_reported_just_before_a_break(
    watch: Watch, google: Mock, clock: Mock, how: str
) -> None:
    """Remember a ring that the list hadn't read when it stopped following the speaker.

    So a button from before that can't delete the snoozed timer afterwards.
    """
    others = (alarm(SET, 600),)
    snoozed = listing(timer(SET, 300), alarms=others)
    seen = await watch(listing(timer(SET), alarms=others))
    seen.at(1)
    coordinator = runtime(seen.entry).devices[SPEAKER_ID]
    rings = listing(timer(RINGING), alarms=others)
    if how == "update-fails":
        seen.replies[SPEAKER][ALARMS] = rings
        seen.replies[SPEAKER][VOLUME] = UNEXPECTED
        await coordinator.async_refresh()
        seen.replies[SPEAKER][VOLUME] = (HTTPStatus.OK, {"volume": 0.7})
    elif how == "outage":
        # An update is about to be the last unanswered one when two actions get the ring
        # and then the snoozed timer
        for _ in range(UNANSWERED_UPDATES - 1):
            await seen.update(TimeoutError())
        seen.replies[SPEAKER][ALARMS] = unanswered = Held(TimeoutError())
        update = asyncio.create_task(coordinator.async_refresh())
        await unanswered.asked.wait()
        deletes = []
        for reply in (rings, snoozed):
            seen.replies[SPEAKER][ALARMS] = reply
            seen.replies[SPEAKER][DELETE] = confirms = Held(CONFIRMED)
            delete = delete_with_sensor(seen.hass, "alarm", ALARM_ID)
            deletes.append((confirms, asyncio.create_task(delete)))
            await confirms.asked.wait()
        unanswered.released.set()
        await update
        assert list_state(seen.hass) == STATE_UNAVAILABLE
        for confirms, deleted in deletes:
            confirms.released.set()
            await deleted
    else:
        seen.replies[SPEAKER][ALARMS] = rings
        seen.replies[SPEAKER][VOLUME] = volume = Held((HTTPStatus.OK, {"volume": 0.7}))
        update = asyncio.create_task(coordinator.async_refresh())
        await volume.asked.wait()
        google.return_value = []
        clock.return_value = FETCH_DEVICES_INTERVAL
        await runtime(seen.entry).account.async_refresh()
        volume.released.set()
        await update
        seen.replies[SPEAKER][ALARMS] = snoozed
        google.return_value = [kitchen_speaker()]
        clock.return_value = 2 * FETCH_DEVICES_INTERVAL
        await runtime(seen.entry).account.async_refresh()
    await seen.update(snoozed)
    assert list_state(seen.hass) == "1"
    seen.sent()

    await seen.act("cancel_timer", seen.list_id(1))

    assert seen.sent()[1] == []
    assert await seen.open_card() == [(1, "finished", 0), (2, "active", 299)]


async def test_ring_replaced_twice_before_the_list_reads_it(watch: Watch) -> None:
    """Read every reply since the last time, not only the last two."""
    others = (alarm(SET, 600),)
    seen = await watch(listing(timer(SET), alarms=others))
    seen.at(1)
    seen.replies[SPEAKER][ALARMS] = listing(timer(RINGING), alarms=others)
    seen.replies[SPEAKER][VOLUME] = volume = Held((HTTPStatus.OK, {"volume": 0.7}))
    coordinator = runtime(seen.entry).devices[SPEAKER_ID]
    update = asyncio.create_task(coordinator.async_refresh())
    await volume.asked.wait()
    seen.replies[SPEAKER][ALARMS] = listing(timer(SET, 300), alarms=others)
    seen.replies[SPEAKER][DELETE] = confirms = Held(CONFIRMED)
    delete = asyncio.create_task(delete_with_sensor(seen.hass, "alarm", ALARM_ID))
    await confirms.asked.wait()
    seen.replies[SPEAKER][DELETE] = CONFIRMED

    await seen.start("cancel_timer", 1)
    volume.released.set()
    confirms.released.set()
    await asyncio.gather(update, delete)

    assert seen.sent()[1] == [[ALARM_ID]]
    assert await seen.seen() == [("finished", 1), ("created", 2)]


@pytest.mark.parametrize(
    ("reported", "events", "rows"),
    [
        pytest.param(
            timer(RINGING), [("finished", 1)], [(1, "finished", 0)], id="rings"
        ),
        pytest.param(
            timer(SET), [("cancelled", 1)], [(1, "cancelled", 0)], id="still-runs"
        ),
    ],
)
async def test_delete_confirmed_before_the_list_reads_a_reply(
    watch: Watch, reported: JsonTimer, events: list[Event], rows: list[Row]
) -> None:
    """Take what an unfinished update got before the confirmation into account, and nothing more.

    A ring counts, and a timer that still ran isn't a new one.
    """
    seen = await watch(listing(timer(SET)))
    seen.at(1)
    seen.replies[SPEAKER][DELETE] = confirms = Held(CONFIRMED)
    action = seen.start("cancel_timer", 1)
    await confirms.asked.wait()
    seen.replies[SPEAKER][ALARMS] = listing(reported)
    seen.replies[SPEAKER][VOLUME] = volume = Held((HTTPStatus.OK, {"volume": 0.7}))
    coordinator = runtime(seen.entry).devices[SPEAKER_ID]
    update = asyncio.create_task(coordinator.async_refresh())
    await volume.asked.wait()

    seen.replies[SPEAKER][ALARMS] = listing()
    confirms.released.set()
    await action
    volume.released.set()
    await update

    assert seen.sent()[1] == [[T]]
    assert await seen.seen() == events
    assert seen.shown() == rows


@pytest.mark.parametrize("request_held", [None, ALARMS, DELETE])
async def test_no_copies_kept_without_a_list(
    watch: Watch, request_held: str | None
) -> None:
    """Don't collect copies of the timers that no list reads, also after it's disabled.

    An action that is waiting for this request then ends after the list is gone.
    """
    seen = await watch(listing(timer(SET)))
    device = runtime(seen.entry).devices[SPEAKER_ID].data
    assert device is not None
    for at in range(3):
        await seen.poll(listing(timer(SET, at)))
    assert device.unread_timer_copies == []

    held = Held(CONFIRMED if request_held == DELETE else listing(timer(SET, 2)))
    action = None
    if request_held is not None:
        seen.replies[SPEAKER][request_held] = held
        action = seen.start("cancel_timer", 1)
        await held.asked.wait()
    er.async_get(seen.hass).async_update_entity(
        LIST, disabled_by=er.RegistryEntryDisabler.USER
    )
    # Not async_block_till_done(), which waits for the action too
    for _ in range(100):
        await asyncio.sleep(0)
    assert seen.hass.states.get(LIST) is None
    if action is not None:
        held.released.set()
        with suppress(HomeAssistantError):
            await action
    for at in range(3):
        await seen.update(listing(timer(SET, at)))

    assert device.unread_timer_copies is None


async def test_reload_while_action_fetches(watch: Watch) -> None:
    """Don't delete a snoozed timer if the integration reloads while the action gets the timers.

    The action then belongs to a list that updates no longer reach.
    """
    seen = await watch(listing(timer(RINGING)))
    seen.replies[SPEAKER][ALARMS] = held = Held(listing(timer(SET, 300)))
    action = seen.start("remove_timer", 1)
    await held.asked.wait()
    seen.replies[SPEAKER][ALARMS] = listing(timer(SET, 300))
    assert await seen.hass.config_entries.async_reload(seen.entry.entry_id)

    held.released.set()
    await action

    assert seen.sent()[1] == []


@pytest.mark.parametrize("action", ["cancel_timer", "remove_timer"])
@pytest.mark.parametrize("how", ["disabled", "reloaded", "outage", "listed-again"])
async def test_action_from_before_a_break(
    watch: Watch, google: Mock, clock: Mock, how: str, action: str
) -> None:
    """Send no delete if the list stopped following the speaker since, as it can miss a ring.

    Neither does an action that waited for that one.
    """
    seen = await watch(listing(timer(SET)))
    seen.at(1)
    seen.replies[SPEAKER][ALARMS] = held = Held(listing(timer(SET, 300)))
    actions = [seen.start(action, 1), seen.start(action, 1)]
    await held.asked.wait()

    # The list doesn't see that it rang before this
    seen.replies[SPEAKER][ALARMS] = listing(timer(SET, 300))
    if how == "disabled":
        er.async_get(seen.hass).async_update_entity(
            LIST, disabled_by=er.RegistryEntryDisabler.USER
        )
        for _ in range(100):
            await asyncio.sleep(0)
        assert seen.hass.states.get(LIST) is None
    elif how == "reloaded":
        assert await seen.hass.config_entries.async_reload(seen.entry.entry_id)
    elif how == "outage":
        await make_unavailable(seen)
        await seen.update(listing(timer(SET, 300)))
    else:
        for number, speakers in enumerate(([], [kitchen_speaker()]), 1):
            google.return_value = speakers
            clock.return_value = number * FETCH_DEVICES_INTERVAL
            await runtime(seen.entry).account.async_refresh()
        await seen.update(listing(timer(SET, 300)))
    held.released.set()
    results = await asyncio.gather(*actions, return_exceptions=True)

    assert [
        isinstance(error, HomeAssistantError) and error.translation_key
        for error in results
    ] == [NOT_FETCHED, NOT_FETCHED]
    assert seen.sent()[1] == []


async def test_changed_entity_id(watch: Watch) -> None:
    """Keep the rows, and still read every reply in order, after the entity ID changes."""
    others = (alarm(SET, 600),)
    seen = await watch(listing(timer(SET), alarms=others))
    renamed = "timer_list.renamed"
    er.async_get(seen.hass).async_update_entity(LIST, new_entity_id=renamed)
    await seen.hass.async_block_till_done()
    state = seen.hass.states.get(renamed)
    assert state is not None
    assert state.state == "1"

    seen.at(1)
    seen.replies[SPEAKER][ALARMS] = listing(timer(RINGING), alarms=others)
    seen.replies[SPEAKER][DELETE] = confirms = Held(CONFIRMED)
    delete = asyncio.create_task(delete_with_sensor(seen.hass, "alarm", ALARM_ID))
    await confirms.asked.wait()
    seen.replies[SPEAKER][ALARMS] = listing(timer(SET, 300), alarms=others)
    seen.replies[SPEAKER][DELETE] = CONFIRMED
    await seen.hass.services.async_call(
        "timer_list",
        "cancel_timer",
        {"entity_id": renamed, "timer_id": seen.list_id(1)},
        blocking=True,
    )
    confirms.released.set()
    await delete

    assert seen.sent()[1] == [[ALARM_ID]]


async def test_unknown_and_ended_timers(watch: Watch) -> None:
    """Refuse an ID that the list doesn't have, and do nothing to cancel an ended timer."""
    seen = await watch(listing(timer(SET)))
    with pytest.raises(ServiceValidationError) as error:
        await seen.act("cancel_timer", T)
    assert (error.value.translation_domain, error_key(error)) == (
        "timer_list",
        "timer_not_found",
    )
    seen.at(1)
    await seen.poll(listing(timer(RINGING)))
    seen.sent()

    await seen.act("cancel_timer", seen.list_id(1))

    assert seen.sent() == (0, [])
    assert await seen.seen() == []


@pytest.mark.parametrize(
    ("first", "action", "fetched", "events"),
    [
        pytest.param(
            timer(SET),
            "cancel_timer",
            (paused(None),),
            [("removed", 1)],
            id="cancel-paused",
        ),
        pytest.param(
            timer(SET),
            "remove_timer",
            (paused(None),),
            [("removed", 1)],
            id="remove-paused",
        ),
        pytest.param(
            timer(SET),
            "cancel_timer",
            (timer(SET), timer(SET)),
            [("removed", 1)],
            id="cancel-listed-twice",
        ),
        pytest.param(
            timer(RINGING),
            "remove_timer",
            (timer(UNKNOWN),),
            [],
            id="remove-finished-unknown",
        ),
        pytest.param(
            timer(RINGING),
            "remove_timer",
            (timer(RINGING), timer(RINGING)),
            [],
            id="remove-finished-listed-twice",
        ),
    ],
)
async def test_action_finds_timer_that_cant_be_shown(
    watch: Watch,
    first: JsonTimer,
    action: str,
    fetched: tuple[JsonTimer, ...],
    events: list[Event],
) -> None:
    """Send no delete and say so if the action's own fetch has the timer without usable data."""
    seen = await watch(listing(first))
    seen.replies[SPEAKER][ALARMS] = listing(*fetched)

    with pytest.raises(HomeAssistantError) as error:
        await seen.act(action, seen.list_id(1))

    assert error_key(error) == NOT_FETCHED
    assert seen.sent() == (1, [])
    assert await seen.seen() == events
    assert set(seen.sensor_ids()) == {T}


async def test_cancel_after_hidden_timer_returns(watch: Watch) -> None:
    """Cancel a timer that a first try couldn't, once its data is back."""
    seen = await watch(listing(timer(SET)))
    seen.replies[SPEAKER][ALARMS] = listing(paused(None))
    with pytest.raises(HomeAssistantError):
        await seen.act("cancel_timer", seen.list_id(1))
    assert await seen.poll(listing(paused(40))) == [("removed", 1), ("paused", 1)]
    seen.sent()

    await seen.act("cancel_timer", seen.list_id(1))

    assert seen.sent()[1] == [[T]]
    assert (await seen.seen())[0] == ("cancelled", 1)


@pytest.mark.parametrize(
    "reply",
    [TimeoutError(), HTTPStatus.INTERNAL_SERVER_ERROR, (HTTPStatus.OK, {"alarm": []})],
    ids=["timeout", "error", "unreadable"],
)
async def test_failed_requests_change_nothing(watch: Watch, reply: Reply) -> None:
    """Keep the timers after a failed update, and fail an action that can't get them."""
    seen = await watch(listing(timer(SET)))

    assert await seen.poll(reply) == []
    seen.sent()
    with pytest.raises(HomeAssistantError) as error:
        await seen.act("cancel_timer", seen.list_id(1))

    assert error_key(error) == NOT_FETCHED
    assert seen.sent()[1] == []
    assert await seen.seen() == []
    # The next reply is compared with what the card still shows
    assert await seen.poll(listing(paused(40))) == [("paused", 1)]


async def delete_with_sensor(
    hass: HomeAssistant, kind: str, item_id: str, *, skip_refresh: bool = True
) -> None:
    """Delete an alarm or a timer with the integration's own action."""
    await hass.services.async_call(
        DOMAIN,
        f"delete_{kind}",
        {
            "entity_id": ALARMS_SENSOR if kind == "alarm" else TIMERS_SENSOR,
            f"{kind}_id": item_id,
            "skip_refresh": skip_refresh,
        },
        blocking=True,
    )


@pytest.mark.parametrize("native", [True, False], ids=["cancel", "delete_timer"])
async def test_late_reply_of_alarm_delete(watch: Watch, native: bool) -> None:
    """Don't return a deleted timer when an alarm's delete began before and ends after.

    That action gets the timers before they're deleted, but its reply comes late, and
    the integration's sensors take it, whichever action deleted the timer.
    """
    both = listing(timer(SET), alarms=(alarm(SET, 600),))
    seen = await watch(both)
    seen.replies[SPEAKER][ALARMS] = late = Held(both)
    alarm_action = asyncio.create_task(delete_with_sensor(seen.hass, "alarm", ALARM_ID))
    await late.asked.wait()

    seen.replies[SPEAKER][ALARMS] = both
    seen.replies[SPEAKER][DELETE] = confirms = Held(CONFIRMED)
    if native:
        action = seen.start("cancel_timer", 1)
    else:
        action = asyncio.create_task(
            delete_with_sensor(seen.hass, "timer", T, skip_refresh=False)
        )
    await confirms.asked.wait()
    # The refresh that follows
    seen.replies[SPEAKER][ALARMS] = listing(alarms=(alarm(SET, 600),))
    confirms.released.set()
    await action
    assert await seen.seen() == [("cancelled" if native else "removed", 1)]
    assert seen.sensor_ids() == []

    seen.replies[SPEAKER][DELETE] = CONFIRMED
    late.released.set()
    await alarm_action

    assert await seen.seen() == []
    # As before this list: until the next update
    assert seen.sensor_ids() == [T]
    assert seen.sent()[1] == [[T], [ALARM_ID]]
    assert await seen.poll(listing()) == []
    assert seen.sensor_ids() == []


@pytest.mark.parametrize("native", [True, False], ids=["cancel", "delete_timer"])
@pytest.mark.parametrize("asked", ["before-action", "during-delete"])
async def test_late_reply_of_update(watch: Watch, asked: str, native: bool) -> None:
    """Don't return a deleted timer when an update got it before the delete was confirmed.

    Asked during the delete, the update is later than every other request, so only the
    confirmation itself makes its reply out of date.
    """
    seen = await watch(listing(timer(SET)))
    update = Held(listing(timer(SET)))
    seen.replies[SPEAKER][DELETE] = confirms = Held(CONFIRMED)

    async def start_update() -> asyncio.Task[None]:
        seen.replies[SPEAKER][ALARMS] = update
        coordinator = runtime(seen.entry).devices[SPEAKER_ID]
        task = asyncio.create_task(coordinator.async_refresh())
        await update.asked.wait()
        return task

    poll = await start_update() if asked == "before-action" else None
    seen.replies[SPEAKER][ALARMS] = listing(timer(SET))
    action = (
        seen.start("cancel_timer", 1)
        if native
        else asyncio.create_task(delete_with_sensor(seen.hass, "timer", T))
    )
    await confirms.asked.wait()
    if poll is None:
        poll = await start_update()
    confirms.released.set()
    # The refresh it asks for waits for the running update
    await action
    seen.replies[SPEAKER][ALARMS] = listing()
    update.released.set()
    await poll

    assert await seen.seen() == [("cancelled" if native else "removed", 1)]
    assert seen.sensor_ids() == [T]
    assert await seen.poll(listing()) == []


async def test_alarm_delete_keeps_earlier_replies(watch: Watch) -> None:
    """Take a reply to a request from before an alarm's delete, as that says nothing about timers."""
    seen = await watch(listing(timer(SET), alarms=(alarm(SET, 600),)))
    seen.replies[SPEAKER][DELETE] = confirms = Held(CONFIRMED)
    action = asyncio.create_task(delete_with_sensor(seen.hass, "alarm", ALARM_ID))
    await confirms.asked.wait()
    seen.replies[SPEAKER][ALARMS] = held = Held(listing(paused(40)))
    coordinator = runtime(seen.entry).devices[SPEAKER_ID]
    update = asyncio.create_task(coordinator.async_refresh())
    await held.asked.wait()
    confirms.released.set()
    await action

    held.released.set()
    await update

    assert await seen.seen() == [("paused", 1)]


async def test_late_reply_of_another_timers_delete(watch: Watch) -> None:
    """Don't return a cancelled timer when another timer's delete began before and ends after."""
    both = listing(timer(SET), timer(SET, 100, U))
    seen = await watch(both)
    seen.replies[SPEAKER][ALARMS] = late = Held(both)
    other = asyncio.create_task(delete_with_sensor(seen.hass, "timer", U))
    await late.asked.wait()
    seen.replies[SPEAKER][ALARMS] = both
    seen.replies[SPEAKER][DELETE] = confirms = Held(CONFIRMED)
    action = seen.start("cancel_timer", 1)
    await confirms.asked.wait()
    seen.replies[SPEAKER][ALARMS] = listing(timer(SET, 100, U))
    confirms.released.set()
    await action
    assert await seen.seen() == [("cancelled", 1)]

    seen.replies[SPEAKER][DELETE] = CONFIRMED
    late.released.set()
    await other

    assert await seen.seen() == [("removed", 2)]
    assert seen.shown() == [(1, "cancelled", 0)]


@pytest.mark.parametrize(
    ("status", "deletes", "event"),
    [
        pytest.param(SET, [[T]], "cancelled", id="still-running"),
        pytest.param(RINGING, [], "finished", id="rings-by-then"),
    ],
)
async def test_delete_overtakes_the_actions_fetch(
    watch: Watch, status: int, deletes: list[list[str]], event: str
) -> None:
    """Fetch again if another timer's delete was confirmed while the action fetched.

    The action's first reply is then out of date, so it decides by the second.
    """
    both = listing(timer(SET), timer(SET, 100, U))
    seen = await watch(both)
    seen.at(1)
    seen.replies[SPEAKER][DELETE] = confirms = Held(CONFIRMED)
    other = asyncio.create_task(delete_with_sensor(seen.hass, "timer", U))
    await confirms.asked.wait()
    seen.replies[SPEAKER][ALARMS] = overtaken = Held(both)
    action = seen.start("cancel_timer", 1)
    await overtaken.asked.wait()
    seen.sent()

    confirms.released.set()
    await other
    seen.replies[SPEAKER][ALARMS] = again = Held(listing(timer(status)))
    seen.replies[SPEAKER][DELETE] = CONFIRMED
    overtaken.released.set()
    await again.asked.wait()
    seen.replies[SPEAKER][ALARMS] = listing()
    again.released.set()
    await action

    assert seen.sent()[1] == deletes
    assert await seen.seen() == [("removed", 2), (event, 1)]


async def make_unavailable(seen: Watched) -> None:
    """Fail as many updates as make the speaker's entities unavailable."""
    for _ in range(UNANSWERED_UPDATES):
        await seen.update(TimeoutError())


def list_state(hass: HomeAssistant) -> str:
    """Return the list's state."""
    state = hass.states.get(LIST)
    assert state is not None
    return state.state


async def test_outage(watch: Watch) -> None:
    """Replace the rows without events after an outage, once a reply can be read.

    A timer that still runs keeps its ID. Meanwhile the list has no timers for Assist
    and refuses actions without asking the speaker.
    """
    seen = await watch(listing(timer(SET), timer(SET, 100, U)))
    await make_unavailable(seen)
    assert await seen.messages() == ([], {})
    assert list_state(seen.hass) == STATE_UNAVAILABLE
    seen.sent()
    entity = seen.hass.data["timer_list"].get_entity(LIST)
    with pytest.raises(HomeAssistantError) as error:
        await entity.async_cancel_timer(seen.list_id(1))
    assert error_key(error) == NOT_FETCHED
    assert seen.sent() == (0, [])

    # It answers again, but its timers can't be read yet
    await seen.update((HTTPStatus.OK, INVALID_JSON))
    await seen.hass.async_block_till_done()
    alarms_sensor = seen.hass.states.get(ALARMS_SENSOR)
    assert alarms_sensor is not None and "alarms" in alarms_sensor.attributes
    assert list_state(seen.hass) == STATE_UNAVAILABLE

    seen.at(1)
    await seen.update(listing(timer(RINGING, 0, U), timer(SET, 50)))
    events, _ = await seen.messages()
    assert events == []
    assert list_state(seen.hass) == "1"
    assert sorted(await seen.open_card()) == [(1, "active", 49), (2, "finished", 0)]


async def test_outage_while_action_fetches(watch: Watch) -> None:
    """Send no delete if the speaker became unavailable while the action got its timers.

    Its reply is to a request from before the outage, so it doesn't end the outage either.
    """
    seen = await watch(listing(timer(SET)))
    seen.replies[SPEAKER][ALARMS] = held = Held(listing(timer(SET, 200)))
    action = seen.start("cancel_timer", 1)
    await held.asked.wait()
    await make_unavailable(seen)

    held.released.set()
    with pytest.raises(HomeAssistantError) as error:
        await action

    assert error_key(error) == NOT_FETCHED
    assert seen.sent()[1] == []
    await seen.update((HTTPStatus.OK, INVALID_JSON))
    assert list_state(seen.hass) == STATE_UNAVAILABLE


async def test_second_outage_before_recovery(watch: Watch) -> None:
    """Wait for a request from after the second outage if the list hadn't recovered from the first."""
    both = listing(timer(SET), timer(SET, 100, U))
    seen = await watch(both)
    await make_unavailable(seen)
    # It answers, but its timers can't be read
    await seen.update((HTTPStatus.OK, INVALID_JSON))
    seen.replies[SPEAKER][ALARMS] = held = Held(both)
    action = asyncio.create_task(delete_with_sensor(seen.hass, "timer", U))
    await held.asked.wait()
    await make_unavailable(seen)

    held.released.set()
    await action
    await seen.update((HTTPStatus.OK, INVALID_JSON))
    assert list_state(seen.hass) == STATE_UNAVAILABLE

    await seen.update(listing(timer(SET)))
    assert list_state(seen.hass) == "1"


async def test_delete_confirmed_during_outage(watch: Watch) -> None:
    """Publish a confirmed cancel even if the speaker became unavailable, but stay unavailable.

    The confirmation doesn't say which other timers the speaker has.
    """
    seen = await watch(listing(timer(SET), timer(SET, 100, U)))
    seen.replies[SPEAKER][DELETE] = held = Held(CONFIRMED)
    action = seen.start("cancel_timer", 1)
    await held.asked.wait()
    await make_unavailable(seen)
    held.released.set()
    await action

    assert await seen.messages() == ([("cancelled", 1)], {})
    assert list_state(seen.hass) == STATE_UNAVAILABLE
    await seen.update(listing(timer(SET, 100, U)))
    assert await seen.open_card() == [(1, "cancelled", 0), (2, "active", 160)]


async def test_reload(watch: Watch) -> None:
    """Start again after a reload, with new IDs and without events."""
    seen = await watch(listing(timer(SET)))

    assert await seen.hass.config_entries.async_reload(seen.entry.entry_id)
    await seen.hass.async_block_till_done()

    events, _ = await seen.messages()
    assert events == []
    assert await seen.open_card() == [(2, "active", 60)]
    # The automations follow the new entity
    assert await seen.poll(listing(paused(40))) == [("paused", 2)]


async def test_speaker_listed_again(watch: Watch, google: Mock, clock: Mock) -> None:
    """Stay unavailable after Google lists the speaker again, until its timers were read."""
    seen = await watch(listing(timer(SET)))
    google.return_value = []
    clock.return_value = FETCH_DEVICES_INTERVAL
    await update_account(seen.hass, seen.entry)
    assert list_state(seen.hass) == STATE_UNAVAILABLE

    google.return_value = [kitchen_speaker()]
    clock.return_value = 2 * FETCH_DEVICES_INTERVAL
    seen.replies[SPEAKER][ALARMS] = HTTPStatus.INTERNAL_SERVER_ERROR
    await update_account(seen.hass, seen.entry)
    assert list_state(seen.hass) == STATE_UNAVAILABLE

    await seen.update(listing(timer(SET)))
    events, _ = await seen.messages()
    assert events == []
    assert await seen.open_card() == [(1, "active", 60)]


async def test_speaker_unlisted_while_action_fetches(
    watch: Watch, google: Mock, clock: Mock
) -> None:
    """Send no delete if Google stops listing the speaker while the action gets its timers."""
    seen = await watch(listing(timer(SET)))
    seen.replies[SPEAKER][ALARMS] = held = Held(listing(timer(SET)))
    action = seen.start("cancel_timer", 1)
    await held.asked.wait()
    google.return_value = []
    clock.return_value = FETCH_DEVICES_INTERVAL
    await runtime(seen.entry).account.async_refresh()

    held.released.set()
    with pytest.raises(HomeAssistantError) as error:
        await action

    assert error_key(error) == NOT_FETCHED
    assert seen.sent()[1] == []


async def test_actions_the_speaker_cant_do(watch: Watch) -> None:
    """Refuse what the speaker's local API has no request for."""
    seen = await watch(listing(timer(SET)))

    with pytest.raises(HomeAssistantError):
        await seen.act("pause_timer", seen.list_id(1))

    assert seen.sent() == (0, [])


async def cancel_all_timers(hass: HomeAssistant) -> object:
    """Say "cancel all timers" to Assist, and return how many it says it cancelled."""
    response = await intent.async_handle(hass, "test", "HassCancelAllTimers", {})
    return response.speech_slots["canceled"]


@pytest.mark.usefixtures("two_speakers")
async def test_assist_cancels_timers_on_available_speakers(watch: Watch) -> None:
    """Cancel each speaker's timers with Assist, leaving out a speaker that's unavailable."""
    seen = await watch(listing(timer(SET)))
    assert await async_setup_component(seen.hass, "intent", {})
    seen.replies[BEDROOM][DELETE] = CONFIRMED
    seen.replies[BEDROOM][ALARMS] = listing(timer(SET, 100, U))
    bedroom = runtime(seen.entry).devices[BEDROOM_ID]
    await bedroom.async_refresh()
    await make_unavailable(seen)
    seen.sent()

    assert await cancel_all_timers(seen.hass) == 1
    assert seen.sent()[1] == [[U]]

    # The speaker answers again
    seen.replies[BEDROOM][ALARMS] = listing()
    await bedroom.async_refresh()
    await seen.update(listing(timer(SET)))
    assert await cancel_all_timers(seen.hass) == 1
    assert seen.sent()[1] == [[T]]


@pytest.mark.usefixtures("two_speakers")
async def test_assist_stops_at_a_speaker_that_fails(watch: Watch) -> None:
    """Fail to cancel all timers at the first that a speaker doesn't confirm, as the docs say."""
    seen = await watch(listing(timer(SET), timer(SET, 100, U)))
    assert await async_setup_component(seen.hass, "intent", {})
    seen.replies[SPEAKER][DELETE] = NOT_CONFIRMED

    with pytest.raises(HomeAssistantError):
        await cancel_all_timers(seen.hass)

    assert seen.sent()[1] == [[T]]
    assert await seen.seen() == []


@pytest.mark.parametrize("how", ["disabled", "reloaded"])
async def test_assist_goes_on_with_a_removed_list(watch: Watch, how: str) -> None:
    """Delete nothing more once the list is removed while Assist cancels all timers.

    Assist gets the timers once and goes on with that list, which no longer sees a ring.
    """
    both = listing(timer(SET, 100, U), timer(SET))
    seen = await watch(both)
    assert await async_setup_component(seen.hass, "intent", {})
    seen.replies[SPEAKER][DELETE] = confirms = Held(CONFIRMED)
    cancel = asyncio.create_task(cancel_all_timers(seen.hass))
    await confirms.asked.wait()
    seen.replies[SPEAKER][DELETE] = CONFIRMED

    seen.replies[SPEAKER][ALARMS] = listing(timer(SET, 100, U), timer(RINGING))
    if how == "reloaded":
        assert await seen.hass.config_entries.async_reload(seen.entry.entry_id)
    else:
        er.async_get(seen.hass).async_update_entity(
            LIST, disabled_by=er.RegistryEntryDisabler.USER
        )
        # Not async_block_till_done(), which waits for Assist too
        for _ in range(100):
            await asyncio.sleep(0)
        assert seen.hass.states.get(LIST) is None
        await seen.update(listing(timer(SET, 100, U), timer(RINGING)))
    await seen.update(listing(timer(SET, 100, U), timer(SET, 300)))
    confirms.released.set()
    (error,) = await asyncio.gather(cancel, return_exceptions=True)

    assert seen.sent()[1] == [[U]]
    # Assist raises its own error from the list's
    assert isinstance(error, HomeAssistantError)
    assert isinstance(error.__cause__, AlarmsAndTimersNotFetched)


async def test_assist_leaves_out_a_disabled_list(
    watch: Watch, entity_registry: er.EntityRegistry
) -> None:
    """Keep a speaker's timers from Assist once its list, enabled by default, is disabled."""
    seen = await watch(listing(timer(SET)))
    assert await async_setup_component(seen.hass, "intent", {})
    entity_registry.async_update_entity(LIST, disabled_by=er.RegistryEntryDisabler.USER)
    await seen.hass.async_block_till_done()
    async_fire_time_changed(seen.hass)
    await seen.hass.async_block_till_done(wait_background_tasks=True)
    seen.sent()

    assert await cancel_all_timers(seen.hass) == 0

    assert seen.sent()[1] == []
