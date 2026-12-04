"""Polls the charger, connecting only while it is needed (or keeping one connection, if configured)."""
from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import timedelta
import logging

from bleak.exc import BleakError
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    close_stale_connections_by_address,
    establish_connection,
)

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import ChannelProgram, ChargerError, Q200Client, Q200Link
from .const import (
    CONF_PASSWORD,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    OPT_KEEP_CONNECTED,
    OPT_POLL_INTERVAL,
    OPT_UNLOCK_BUTTONS,
    PORTS,
)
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
        interval = entry.options.get(OPT_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
        super().__init__(
            hass, _LOGGER, config_entry=entry, name=DOMAIN, update_interval=timedelta(seconds=interval)
        )
        self.address: str = entry.data[CONF_ADDRESS]
        self._password: str = entry.data[CONF_PASSWORD]
        self.link = Q200Link(
            self._connect,
            keep_open=entry.options.get(OPT_KEEP_CONNECTED, False),
            unlock=entry.options.get(OPT_UNLOCK_BUTTONS, True),
        )

    async def _connect(self) -> Q200Client:
        device = bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)
        if device is None:
            raise UpdateFailed(
                f"{self.address} not found; is it in range, or is the phone app connected? "
                "(the charger accepts one connection at a time)"
            )
        # A connection left behind in BlueZ (e.g. by an older version that stayed connected, or across an HA
        # restart) keeps the charger's only connection and one of the adapter's slots; close it first.
        await close_stale_connections_by_address(device.address)
        gatt = await establish_connection(
            BleakClientWithServiceCache, device, device.name or self.address,
            disconnected_callback=self._on_disconnect,
        )
        client = Q200Client(gatt, self._password)
        try:
            await client.subscribe()
        except BaseException:
            # Never keep a half-set-up connection: it would hold the adapter's connection slot.
            try:
                await gatt.disconnect()
            except Exception:  # noqa: BLE001 - keep the original error
                _LOGGER.debug("disconnect after failed subscribe failed", exc_info=True)
            raise
        return client

    def _on_disconnect(self, _gatt: object) -> None:
        _LOGGER.debug("Disconnected from %s", self.address)
        self.link.mark_disconnected()

    def async_session(self) -> AbstractAsyncContextManager[Q200Client]:
        """Connected client for a command. Connects now and, by default, disconnects when the block ends."""
        return self.link.session()

    async def async_disconnect(self) -> None:
        await self.link.close()

    async def async_read_all(self, client: Q200Client) -> dict[int, ChannelData]:
        data: dict[int, ChannelData] = {}
        for port in PORTS:
            program = await client.program(port)
            if not program.password_ok:
                raise ConfigEntryAuthFailed("charger rejected the password")
            data[port] = ChannelData(status=await client.status(port), program=program)
        return data

    async def _async_update_data(self) -> dict[int, ChannelData]:
        try:
            async with self.link.session() as client:
                return await self.async_read_all(client)
        except (BleakError, ChargerError, ProtocolError, TimeoutError) as err:
            raise UpdateFailed(str(err)) from err
