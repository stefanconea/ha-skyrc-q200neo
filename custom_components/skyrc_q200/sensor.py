"""Per-channel sensors."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import PORTS
from .coordinator import ChannelData, Q200ConfigEntry
from .entity import Q200Entity
from .programs import battery_name, mode_name
from .protocol import STATE_NAMES

STATE_OPTIONS = sorted(set(STATE_NAMES.values()) | {"unknown"})


def _state(d: ChannelData) -> str:
    return STATE_NAMES.get(d.status.state, "unknown")


def _measure(attr: str) -> Callable[[ChannelData], Any]:
    """Measurements are only meaningful while the measurement block is present."""
    return lambda d: getattr(d.status, attr)


def _program(d: ChannelData) -> str:
    pr = d.program
    return (
        f"{battery_name(pr.battery_type)} {mode_name(pr.battery_type, pr.mode)} "
        f"{pr.cells}S {pr.charge_ma / 1000:.1f} A"
    )


@dataclass(frozen=True, kw_only=True)
class Q200SensorDescription(SensorEntityDescription):
    value: Callable[[ChannelData], Any]


SENSORS: tuple[Q200SensorDescription, ...] = (
    Q200SensorDescription(
        key="state", device_class=SensorDeviceClass.ENUM, options=STATE_OPTIONS, value=_state,
    ),
    Q200SensorDescription(
        key="voltage", device_class=SensorDeviceClass.VOLTAGE, state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricPotential.MILLIVOLT,
        suggested_unit_of_measurement=UnitOfElectricPotential.VOLT, suggested_display_precision=3,
        value=_measure("voltage_mv"),
    ),
    Q200SensorDescription(
        key="current", device_class=SensorDeviceClass.CURRENT, state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        suggested_unit_of_measurement=UnitOfElectricCurrent.AMPERE, suggested_display_precision=2,
        value=_measure("current_ma"),
    ),
    Q200SensorDescription(
        key="capacity", native_unit_of_measurement="mAh", state_class=SensorStateClass.MEASUREMENT,
        value=_measure("capacity_mah"),
    ),
    Q200SensorDescription(
        key="duration", device_class=SensorDeviceClass.DURATION, native_unit_of_measurement=UnitOfTime.SECONDS,
        state_class=SensorStateClass.MEASUREMENT, value=_measure("duration_s"),
    ),
    Q200SensorDescription(
        key="internal_temperature", device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value=_measure("int_temp"),
    ),
    Q200SensorDescription(
        key="external_temperature", device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        entity_registry_enabled_default=False, value=_measure("ext_temp"),
    ),
    Q200SensorDescription(
        key="internal_resistance", native_unit_of_measurement="mΩ", state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC, entity_registry_enabled_default=False,
        value=_measure("resistance_mohm"),
    ),
    Q200SensorDescription(key="error", value=lambda d: d.status.error_message),
    Q200SensorDescription(key="program", value=_program),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: Q200ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(Q200Sensor(coordinator, port, d) for port in PORTS for d in SENSORS)


class Q200Sensor(Q200Entity, SensorEntity):
    entity_description: Q200SensorDescription

    def __init__(self, coordinator, port: int, description: Q200SensorDescription) -> None:
        super().__init__(coordinator, port, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value(self.channel) if self.channel else None
