"""Base entity: one charger device, entities per channel."""
from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import ChannelData, Q200Coordinator


class Q200Entity(CoordinatorEntity[Q200Coordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: Q200Coordinator, port: int, key: str) -> None:
        super().__init__(coordinator)
        self.port = port
        self._attr_translation_key = key
        self._attr_translation_placeholders = {"channel": str(port)}
        self._attr_unique_id = f"{coordinator.address}_{port}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.address)},
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            manufacturer="SkyRC",
            model="Q200neo",
            name=coordinator.config_entry.title,
        )

    @property
    def channel(self) -> ChannelData | None:
        return (self.coordinator.data or {}).get(self.port)

    @property
    def available(self) -> bool:
        return super().available and self.channel is not None
