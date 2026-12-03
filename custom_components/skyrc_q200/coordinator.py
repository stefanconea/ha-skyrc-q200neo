"""Polls the charger over one persistent BLE connection."""
from __future__ import annotations

from dataclasses import dataclass
import logging

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import ChannelProgram, ChargerError, Q200Client
from .const import CONF_PASSWORD, DOMAIN, PORTS, SCAN_INTERVAL
from .protocol import ChannelStatus, ProtocolError

_LOGGER = logging.getLogger(__name__)


@dataclass
class ChannelData:
    status: ChannelStatus
    program: ChannelProgram


type Q200ConfigEntry = ConfigEntry[Q200Coordinator]


class Q200Coordinator(DataUpdateCoordinator[dict[int, ChannelData]]):
    config_entry: Q200ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: Q200ConfigEntry) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=SCAN_INTERVAL)
        self.address: str = entry.data[CONF_ADDRESS]
        self._password: str = entry.data[CONF_PASSWORD]
        self._client: Q200Client | None = None

    async def async_client(self) -> Q200Client:
        """Return a connected client, connecting if needed."""
        if self._client is not None:
            return self._client
        device = bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)
        if device is None:
            raise UpdateFailed(
                f"{self.address} not found; is it in range, or is the phone app connected? "
                "(the charger accepts one connection at a time)"
            )
        gatt = await establish_connection(
            BleakClientWithServiceCache, device, device.name or self.address,
            disconnected_callback=self._on_disconnect,
        )
        client = Q200Client(gatt, self._password)
        await client.subscribe()
        self._client = client
        return client

    def _on_disconnect(self, _gatt: object) -> None:
        _LOGGER.debug("Disconnected from %s", self.address)
        self._client = None

    async def async_disconnect(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.disconnect()

    async def _async_update_data(self) -> dict[int, ChannelData]:
        try:
            client = await self.async_client()
            data: dict[int, ChannelData] = {}
            for port in PORTS:
                program = await client.program(port)
                if not program.password_ok:
                    await self.async_disconnect()
                    raise ConfigEntryAuthFailed("charger rejected the password")
                data[port] = ChannelData(status=await client.status(port), program=program)
            return data
        except (BleakError, ChargerError, ProtocolError, TimeoutError) as err:
            await self.async_disconnect()
            raise UpdateFailed(str(err)) from err
