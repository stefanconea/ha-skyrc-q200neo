"""Stop button per channel and a "start all" button per charger."""
from __future__ import annotations

import logging

from bleak.exc import BleakError

from homeassistant.components import persistent_notification
from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import UpdateFailed

from .client import ChargerError
from .const import (
    OPT_CHARGE_CURRENT,
    OPT_CHARGE_END_VOLTAGE,
    OPT_DELTA_PEAK,
    OPT_PROGRAM,
    OPT_TRICKLE,
    PORTS,
)
from .coordinator import Q200ConfigEntry
from .entity import Q200Entity
from .protocol import ProtocolError
from .start_all import StartDefaults, decide

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: Q200ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities([*(Q200StopButton(coordinator, port) for port in PORTS), Q200StartAllButton(coordinator)])


class Q200StopButton(Q200Entity, ButtonEntity):
    def __init__(self, coordinator, port: int) -> None:
        super().__init__(coordinator, port, "stop")

    async def async_press(self) -> None:
        try:
            async with self.coordinator.async_session() as client:
                await client.stop(self.port)
                # The stop frame has no reply. Reading the status back (answered in order) shows the charger
                # got it before the link is closed.
                await client.status(self.port)
        except (BleakError, ChargerError, TimeoutError, UpdateFailed) as err:
            raise HomeAssistantError(f"Could not stop channel {self.port}: {err}") from err
        await self.coordinator.async_request_refresh()


class Q200StartAllButton(Q200Entity, ButtonEntity):
    """Start the default program on every idle channel whose last battery matches it."""

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, 0, "start_all")
        self._attr_translation_placeholders = {}
        self._attr_unique_id = f"{coordinator.address}_start_all"

    @property
    def available(self) -> bool:
        return self.coordinator.last_update_success and bool(self.coordinator.data)

    async def async_press(self) -> None:
        opts = self.coordinator.config_entry.options
        if not opts.get(OPT_PROGRAM):
            raise HomeAssistantError(
                "Set the default program first: Settings > Devices & services > SkyRC Q200neo > Configure"
            )
        end_v = opts.get(OPT_CHARGE_END_VOLTAGE)
        defaults = StartDefaults(
            program=opts[OPT_PROGRAM],
            charge_current_ma=round(opts[OPT_CHARGE_CURRENT] * 10) * 100,
            delta_peak_mv=opts.get(OPT_DELTA_PEAK),
            trickle_ma=opts.get(OPT_TRICKLE),
            charge_end_mv=round(end_v * 1000) if end_v is not None else None,
        )
        lines: list[str] = []
        try:
            async with self.coordinator.async_session() as client:
                data = await self.coordinator.async_read_all(client)  # decide on fresh data
                self.coordinator.async_set_updated_data(data)
                for port in PORTS:
                    ch = data[port]
                    d = decide(port, ch.status, ch.program, defaults)
                    if d.frame is None:
                        lines.append(f"Channel {port}: skipped, {d.reason}")
                        continue
                    try:
                        after = await client.start_confirmed(d.frame)
                        if after.running:
                            lines.append(f"Channel {port}: started, {d.reason}")
                        else:
                            lines.append(
                                f"Channel {port}: start command sent, but the charger did not start it "
                                f"(channel is {after.state_name})"
                            )
                    except ChargerError as err:
                        lines.append(f"Channel {port}: not started, {err}")
        except ConfigEntryAuthFailed as err:
            raise HomeAssistantError(f"Charger rejected the password; nothing was started ({err})") from err
        except (BleakError, ChargerError, ProtocolError, TimeoutError, UpdateFailed) as err:
            lines.append(f"Connection lost: {err}")
            if not any(": started," in line for line in lines):
                lines.append("Nothing was started.")
        summary = "\n".join(lines)
        _LOGGER.info("Start all on %s:\n%s", self.coordinator.address, summary)
        persistent_notification.async_create(
            self.hass, summary, title=f"{self.coordinator.config_entry.title}: start all",
            notification_id=f"skyrc_q200_start_all_{self.coordinator.address}",
        )
        await self.coordinator.async_request_refresh()
