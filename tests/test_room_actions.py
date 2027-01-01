"""Test that the speakers' actions leave out the room sensors of tracked devices."""

from collections.abc import Iterator
from unittest.mock import AsyncMock, Mock, patch

import pytest
from pytest_homeassistant.common import MockUser
from pytest_homeassistant.test_util.aiohttp import AiohttpClientMocker

from custom_components.google_home.const import DOMAIN, FETCH_DEVICES_INTERVAL

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
from homeassistant.core import Context
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import entity_registry as er

# The home fixture is imported for pytest, which finds it here by its name
# pylint: disable-next=unused-import
from .speaker_home import (
    BEDROOM,
    KITCHEN,
    ROOM,
    TRACKER,
    Home,
    fixture_home,  # noqa: F401
)
from .test_coordinators import BEDROOM_ALARMS, KITCHEN_ALARMS, asked, runtime

# pylint: enable=wrong-import-order

pytestmark = [pytest.mark.virtual_time, pytest.mark.usefixtures("two_speakers")]

BOTH = [BEDROOM, KITCHEN]


@pytest.fixture(name="rebooted")
def fixture_rebooted() -> Iterator[AsyncMock]:
    """Take the reboot requests to the speakers."""
    with patch(
        "custom_components.google_home.api.GlocaltokensApiClient.reboot_google_device"
    ) as reboot:
        yield reboot


async def call(
    home: Home, action: str, target: str | list[str], user: MockUser | None = None
) -> None:
    """Run an action on entities, or on the tag's device."""
    if target == "tag":
        entity = er.async_get(home.hass).async_get(ROOM)
        assert entity is not None
        data: dict[str, object] = {"device_id": entity.device_id}
    else:
        data = {"entity_id": target}
    await home.hass.services.async_call(
        DOMAIN,
        action,
        data,
        blocking=True,
        context=Context(user_id=user.id) if user else None,
    )


@pytest.mark.parametrize(
    ("target", "speakers"),
    [
        (ROOM, []),
        ("tag", []),
        ([ROOM, KITCHEN_ALARMS], [KITCHEN]),
        ("all", BOTH),
    ],
)
async def test_reboot(
    home: Home, rebooted: AsyncMock, target: str | list[str], speakers: list[str]
) -> None:
    """Reboot each targeted speaker once, and do nothing for a room sensor."""
    await home.start()
    await call(home, "reboot_device", target)
    devices = [args.args[0].device_id for args in rebooted.await_args_list]
    assert sorted(devices) == speakers


async def test_reboot_all_without_a_speaker(
    home: Home, google: Mock, clock: Mock, rebooted: AsyncMock
) -> None:
    """Do nothing if the room sensor is the only sensor that is available."""
    await home.start()
    google.return_value = []
    clock.return_value = FETCH_DEVICES_INTERVAL
    await runtime(home.entry).account.async_refresh()
    for entity_id in (KITCHEN_ALARMS, BEDROOM_ALARMS):
        state = home.hass.states.get(entity_id)
        assert state is not None
        assert state.state == "unavailable"
    state = home.hass.states.get(ROOM)
    assert state is not None
    assert state.state == "unknown"
    await call(home, "reboot_device", "all")
    rebooted.assert_not_called()


@pytest.mark.parametrize(
    ("target", "refreshes"),
    [(ROOM, False), ("tag", False), ([ROOM, KITCHEN_ALARMS], True), ("all", True)],
)
async def test_refresh(
    home: Home,
    aioclient_mock: AiohttpClientMocker,
    target: str | list[str],
    refreshes: bool,
) -> None:
    """Refresh the speakers for a speaker's sensor, but not for a room sensor."""
    await home.start()
    asked(aioclient_mock)
    await call(home, "refresh_devices", target)
    await home.hass.async_block_till_done()
    assert bool(asked(aioclient_mock)) is refreshes


async def test_refresh_needs_an_enabled_sensor_of_a_speaker(
    home: Home, aioclient_mock: AiohttpClientMocker
) -> None:
    """Don't take the room sensor for a sensor that could refresh the speakers."""
    await home.start()
    account = runtime(home.entry).account
    assert account.async_can_refresh_devices()
    entities = er.async_get(home.hass)
    for entity in er.async_entries_for_config_entry(entities, home.entry.entry_id):
        if entity.entity_id not in {ROOM, TRACKER}:
            entities.async_update_entity(
                entity.entity_id, disabled_by=er.RegistryEntryDisabler.USER
            )
    await home.hass.async_block_till_done()
    assert not account.async_can_refresh_devices()
    asked(aioclient_mock)
    await call(home, "refresh_devices", "all")
    await home.hass.async_block_till_done()
    assert asked(aioclient_mock) == []


@pytest.mark.parametrize("action", ["reboot_device", "refresh_devices"])
async def test_control_of_the_room_sensor(
    home: Home, rebooted: AsyncMock, hass_read_only_user: MockUser, action: str
) -> None:
    """Still refuse a user who may not control every targeted entity."""
    policy = {"entities": {"entity_ids": {KITCHEN_ALARMS: True}}}
    hass_read_only_user.mock_policy(policy)
    await home.start()
    with pytest.raises(Unauthorized) as error:
        await call(home, action, [ROOM, KITCHEN_ALARMS], hass_read_only_user)
    assert error.value.entity_id == ROOM
    rebooted.assert_not_called()
