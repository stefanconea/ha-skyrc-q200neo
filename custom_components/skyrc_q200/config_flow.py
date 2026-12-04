"""Config flow: Bluetooth discovery (or pick from discovered chargers) plus the charger password."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from bleak.exc import BleakError
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    close_stale_connections_by_address,
    establish_connection,
)
import voluptuous as vol

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback

from .client import ChargerError, Q200Client
from .const import (
    CONF_PASSWORD,
    DEFAULT_PASSWORD,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    NAME_PREFIX,
    OPT_CHARGE_CURRENT,
    OPT_CHARGE_END_VOLTAGE,
    OPT_DELTA_PEAK,
    OPT_KEEP_CONNECTED,
    OPT_POLL_INTERVAL,
    OPT_UNLOCK_BUTTONS,
    OPT_PROGRAM,
    OPT_TRICKLE,
)
from .programs import BATTERIES, VERIFIED_PROGRAMS, plan_start
from .protocol import ProtocolError


def _password_ok(value: str) -> bool:
    return len(value) == 4 and value.isdigit()


async def validate(hass, address: str, password: str) -> str | None:
    """Connect once and check the password. Returns an error key or None."""
    device = bluetooth.async_ble_device_from_address(hass, address, connectable=True)
    if device is None:
        return "cannot_connect"
    try:
        await close_stale_connections_by_address(device.address)
        gatt = await establish_connection(BleakClientWithServiceCache, device, device.name or address)
    except (BleakError, TimeoutError):
        return "cannot_connect"
    client = Q200Client(gatt, password)
    try:
        await client.subscribe()
        program = await client.program(1)
    except (BleakError, ChargerError, ProtocolError, TimeoutError):
        return "cannot_connect"
    finally:
        try:
            await client.unlock_buttons()  # leave the charger's buttons usable
        except Exception:  # noqa: BLE001 - best effort
            pass
        await client.disconnect()
    return None if program.password_ok else "invalid_auth"


class Q200ConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return Q200OptionsFlow()

    def __init__(self) -> None:
        self._discovery: BluetoothServiceInfoBleak | None = None
        self._discovered: dict[str, str] = {}

    async def async_step_bluetooth(self, discovery_info: BluetoothServiceInfoBleak) -> ConfigFlowResult:
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        self._discovery = discovery_info
        self.context["title_placeholders"] = {"name": discovery_info.name}
        return await self.async_step_password()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            self._discovery = next(
                (i for i in bluetooth.async_discovered_service_info(self.hass) if i.address == address), None
            )
            return await self.async_step_password()

        current = self._async_current_ids(include_ignore=False)
        for info in bluetooth.async_discovered_service_info(self.hass, connectable=True):
            if info.name and info.name.startswith(NAME_PREFIX) and info.address not in current:
                self._discovered[info.address] = f"{info.name} ({info.address})"
        if not self._discovered:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(self._discovered)})
        )

    async def async_step_password(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self.unique_id is not None
        name = self._discovery.name if self._discovery else self.unique_id
        errors: dict[str, str] = {}
        if user_input is not None:
            password = user_input[CONF_PASSWORD]
            if not _password_ok(password):
                errors[CONF_PASSWORD] = "invalid_password_format"
            elif (err := await validate(self.hass, self.unique_id, password)) is not None:
                errors["base"] = err
            else:
                return self.async_create_entry(
                    title=name, data={CONF_ADDRESS: self.unique_id, CONF_PASSWORD: password}
                )
        return self.async_show_form(
            step_id="password",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD, default=DEFAULT_PASSWORD): str}),
            description_placeholders={"name": name},
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            password = user_input[CONF_PASSWORD]
            if not _password_ok(password):
                errors[CONF_PASSWORD] = "invalid_password_format"
            elif (err := await validate(self.hass, entry.data[CONF_ADDRESS], password)) is not None:
                errors["base"] = err
            else:
                return self.async_update_reload_and_abort(entry, data_updates={CONF_PASSWORD: password})
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            errors=errors,
        )


def check_defaults(options: dict[str, Any]) -> str | None:
    """Validate start-all defaults against the catalog. Returns an error message or None."""
    battery, mode = options[OPT_PROGRAM].split("/")
    b_code, _ = VERIFIED_PROGRAMS[(battery, mode)]
    end_v = options.get(OPT_CHARGE_END_VOLTAGE)
    try:
        plan_start(
            1, battery, mode, BATTERIES[b_code]["cells"][0],
            round(options[OPT_CHARGE_CURRENT] * 10) * 100, 0,
            delta_peak_mv=options.get(OPT_DELTA_PEAK),
            trickle_ma=options.get(OPT_TRICKLE),
            charge_end_mv=round(end_v * 1000) if end_v is not None else None,
        )
    except ProtocolError as err:
        return str(err)
    return None


class Q200OptionsFlow(OptionsFlow):
    """Connection settings and the defaults used by the "Start all" button."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders = {"detail": ""}
        if user_input is not None:
            if (msg := check_defaults(user_input)) is None:
                return self.async_create_entry(data=user_input)
            errors["base"] = "invalid_defaults"
            placeholders["detail"] = msg
        current = user_input or dict(self.config_entry.options)
        programs = [f"{b}/{m}" for b, m in VERIFIED_PROGRAMS]

        def opt(key: str) -> vol.Optional:
            return vol.Optional(key, description={"suggested_value": current.get(key)})

        schema = vol.Schema(
            {
                vol.Required(OPT_KEEP_CONNECTED, default=current.get(OPT_KEEP_CONNECTED, False)): bool,
                vol.Required(OPT_UNLOCK_BUTTONS, default=current.get(OPT_UNLOCK_BUTTONS, True)): bool,
                vol.Required(OPT_POLL_INTERVAL, default=current.get(OPT_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)): vol.All(
                    vol.Coerce(int), vol.Range(min=10, max=600)
                ),
                vol.Required(OPT_PROGRAM, default=current.get(OPT_PROGRAM, programs[0])): vol.In(programs),
                vol.Required(OPT_CHARGE_CURRENT, default=current.get(OPT_CHARGE_CURRENT, 1.0)): vol.All(
                    vol.Coerce(float), vol.Range(min=0.1, max=10)
                ),
                opt(OPT_DELTA_PEAK): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
                opt(OPT_TRICKLE): vol.All(vol.Coerce(int), vol.Range(min=0, max=1000)),
                opt(OPT_CHARGE_END_VOLTAGE): vol.All(vol.Coerce(float), vol.Range(min=1, max=5)),
            }
        )
        return self.async_show_form(
            step_id="init", data_schema=schema, errors=errors, description_placeholders=placeholders
        )
