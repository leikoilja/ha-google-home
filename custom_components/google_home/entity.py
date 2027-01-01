"""Defines base entities for Google Home."""

from abc import ABC, abstractmethod
from functools import partial
import logging
from typing import override

from homeassistant.config_entries import ConfigSubentry
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .api import GlocaltokensApiClient
from .bluetooth import TrackerState, TrackerUpdate
from .const import DOMAIN, MANUFACTURER, UNANSWERED_UPDATES
from .coordinator import GoogleHomeDeviceCoordinator
from .exceptions import DeviceRequestFailed
from .models import GoogleHomeDevice
from .types import GoogleHomeConfigEntry

_LOGGER: logging.Logger = logging.getLogger(__package__)


class GoogleHomeBaseEntity(CoordinatorEntity[GoogleHomeDeviceCoordinator], ABC):
    """Base entity base for Google Home sensors."""

    # Subclasses name only themselves, and Home Assistant adds the device's
    # current name. So entities added after the user renames the device in
    # Home Assistant use its new name, not its Google Home name.
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: GoogleHomeDeviceCoordinator,
        client: GlocaltokensApiClient,
        device_id: str,
        device_name: str,
        device_model: str | None,
    ):
        """Create Google Home base entity."""
        super().__init__(coordinator)
        self.client = client
        self.device_id = device_id
        self.device_name = device_name
        self.device_model = device_model

    @property
    @abstractmethod
    def label(self) -> str:
        """Label to use for unique id."""

    @property
    @override
    def unique_id(self) -> str:
        """Return a unique ID to use for this entity."""
        return f"{self.device_id}/{self.label}"

    @property
    @override
    def available(self) -> bool:
        """Return whether Google still lists the device and it answers."""
        device = self.get_device()
        return (
            super().available
            and device is not None
            and device.unanswered_updates < UNANSWERED_UPDATES
        )

    @property
    @override
    def device_info(self) -> DeviceInfo | None:
        """Return device info, with the firmware version once the device has said it."""
        info = DeviceInfo(
            identifiers={(DOMAIN, self.device_id)},
            name=self.device_name,
            manufacturer=MANUFACTURER,
            model=self.device_model,
        )
        # Never None, which would clear the version that the device page shows
        if (device := self.get_device()) is not None and device.sw_version is not None:
            info.sw_version = device.sw_version
        return info

    def get_device(self) -> GoogleHomeDevice | None:
        """Return the entity's device, if Google lists it."""
        return self.coordinator.data

    @callback
    def async_show_device_changes(self) -> None:
        """Show a change to the device's data now, on each of its entities."""
        # The device's other entities show its data too
        self.coordinator.async_update_listeners()

    async def async_reboot_device(self) -> None:
        """Reboot the device."""
        device = self.get_device()

        if device is None:
            _LOGGER.error("Device %s is not found.", self.device_name)
            raise DeviceRequestFailed(self.device_name, "request_failed")

        await self.client.reboot_google_device(device)


class GoogleHomeAddressedEntity(GoogleHomeBaseEntity):
    """Base entity for the device sensor, Wi-Fi, firmware and reboot, which need the device's address."""

    @property
    @override
    def available(self) -> bool:
        """Return whether Google still lists the device, it answers and it was found on the network."""
        device = self.get_device()
        return (
            super().available and device is not None and device.ip_address is not None
        )


class GoogleHomeFeatureEntity(GoogleHomeBaseEntity):
    """Base entity for alarms, timers and their settings, which some devices don't have."""

    @property
    @override
    def available(self) -> bool:
        """Return whether Google still lists the device, it answers and it has these features.

        They don't need its address until it has had none for UNANSWERED_UPDATES
        updates: before then they show what the device object has. Once it has an
        address, only the other conditions apply.
        """
        device = self.get_device()
        return (
            super().available
            and device is not None
            and not device.alarms_unsupported
            and (
                device.ip_address is not None
                or device.addressless_updates < UNANSWERED_UPDATES
            )
        )


class GoogleHomeBluetoothEntity(
    CoordinatorEntity[DataUpdateCoordinator[dict[str, TrackerUpdate]]]
):
    """Base entity of a tracked Bluetooth device."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: DataUpdateCoordinator[dict[str, TrackerUpdate]],
        subentry: ConfigSubentry,
    ) -> None:
        """Create an entity of a tracked device."""
        super().__init__(coordinator)
        self._subentry_id = subentry.subentry_id
        self._subentry_title = subentry.title

    @property
    @override
    def device_info(self) -> DeviceInfo:
        """Return the tracked device, named as the user named it."""
        return DeviceInfo(
            identifiers={(DOMAIN, self._subentry_id)}, name=self._subentry_title
        )

    @property
    def tracker_update(self) -> TrackerUpdate:
        """Return the latest update.

        Each update writes it, and Home Assistant adds no history row while the
        state and attributes stay the same.
        """
        data = self.coordinator.data or {}
        return data.get(self._subentry_id, TrackerUpdate(TrackerState.UNKNOWN, {}))


def async_add_device_entities(
    entry: GoogleHomeConfigEntry,
    async_add_entities: AddEntitiesCallback,
    *entity_classes: type[GoogleHomeBaseEntity],
    needs_answer: bool = True,
) -> None:
    """Add these entities for each device, at setup or when a later update finds it.

    With needs_answer, a device gets them only once it answers: one that is
    offline or doesn't support alarms, timers and settings gets none. Each device's
    coordinator is watched from when the account's coordinator adds it, which also
    keeps it updating before the device has entities.
    """
    client = entry.runtime_data.client
    # By coordinator, as a device that is removed and listed again gets a new one
    added: set[GoogleHomeDeviceCoordinator] = set()
    watched: set[GoogleHomeDeviceCoordinator] = set()

    @callback
    def add_entities(coordinator: GoogleHomeDeviceCoordinator) -> None:
        device = coordinator.data
        if (
            device is None
            or coordinator in added
            or (
                needs_answer
                and not (
                    device.auth_token
                    and device.available
                    and not device.alarms_unsupported
                )
            )
        ):
            return
        added.add(coordinator)
        async_add_entities(
            [
                entity_class(
                    coordinator, client, device.device_id, device.name, device.hardware
                )
                for entity_class in entity_classes
            ]
        )

    @callback
    def watch_devices() -> None:
        for coordinator in entry.runtime_data.devices.values():
            if coordinator in watched:
                continue
            watched.add(coordinator)
            # Its first update may have finished already
            add_entities(coordinator)
            # ponytail: a removed device's coordinator keeps this listener until
            # unload, though it never updates again
            entry.async_on_unload(
                coordinator.async_add_listener(partial(add_entities, coordinator))
            )

    watch_devices()
    entry.async_on_unload(entry.runtime_data.account.async_add_listener(watch_devices))
