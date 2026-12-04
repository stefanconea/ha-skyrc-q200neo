"""Home Assistant setup for the SkyRC Q200neo (loaded by __init__ when HA is present)."""
from __future__ import annotations

from bleak.exc import BleakError
import voluptuous as vol

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.typing import ConfigType
from homeassistant.helpers.update_coordinator import UpdateFailed

from .client import ChargerError
from .const import DOMAIN, PORTS, SERVICE_START
from .coordinator import Q200ConfigEntry, Q200Coordinator
from .programs import VERIFIED_PROGRAMS, plan_start
from .protocol import ProtocolError

PLATFORMS = [Platform.SENSOR, Platform.BUTTON]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_PROGRAMS = [f"{b}/{m}" for b, m in VERIFIED_PROGRAMS]

START_SCHEMA = vol.Schema(
    {
        vol.Required("device_id"): cv.string,
        vol.Required("channel"): vol.All(vol.Coerce(int), vol.In(PORTS)),
        vol.Required("program"): vol.In(_PROGRAMS),
        vol.Required("cells"): vol.All(vol.Coerce(int), vol.Range(min=1, max=15)),
        vol.Required("charge_current"): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=10)),
        vol.Optional("charge_end_voltage"): vol.All(vol.Coerce(float), vol.Range(min=1, max=5)),
        vol.Optional("delta_peak"): vol.All(vol.Coerce(int), vol.Range(min=1, max=20)),
        vol.Optional("trickle_current"): vol.All(vol.Coerce(int), vol.Range(min=0, max=1000)),
    }
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async def start_program(call: ServiceCall) -> None:
        coordinator = _coordinator_for_device(hass, call.data["device_id"])
        port = call.data["channel"]
        battery, mode = call.data["program"].split("/")
        end_v = call.data.get("charge_end_voltage")
        try:
            async with coordinator.async_session() as client:
                status = await client.status(port)  # fresh read: the cached data may be 30 s old
                program = await client.program(port)
                if status.running:
                    raise ServiceValidationError(f"channel {port} is already running; stop it first")
                frame = plan_start(
                    port, battery, mode, call.data["cells"],
                    round(call.data["charge_current"] * 10) * 100,
                    # As the official app does: reuse the channel's configured discharge current.
                    program.discharge_ma,
                    delta_peak_mv=call.data.get("delta_peak"),
                    trickle_ma=call.data.get("trickle_current"),
                    charge_end_mv=round(end_v * 1000) if end_v is not None else None,
                )
                after = await client.start_confirmed(frame)
                if not after.running:
                    raise HomeAssistantError(
                        f"The start command for channel {port} was sent, but the charger did not start it "
                        f"(channel is {after.state_name})"
                    )
        except ProtocolError as err:
            raise ServiceValidationError(str(err)) from err
        except (BleakError, ChargerError, TimeoutError, UpdateFailed) as err:
            raise HomeAssistantError(f"Could not start channel {port}: {err}") from err
        await coordinator.async_request_refresh()

    hass.services.async_register(DOMAIN, SERVICE_START, start_program, schema=START_SCHEMA)
    return True


def _coordinator_for_device(hass: HomeAssistant, device_id: str) -> Q200Coordinator:
    device = dr.async_get(hass).async_get(device_id)
    if device is not None:
        for entry_id in device.config_entries:
            entry = hass.config_entries.async_get_entry(entry_id)
            if entry is not None and entry.domain == DOMAIN and hasattr(entry, "runtime_data"):
                return entry.runtime_data
    raise ServiceValidationError(f"{device_id} is not a loaded SkyRC charger")


async def async_setup_entry(hass: HomeAssistant, entry: Q200ConfigEntry) -> bool:
    coordinator = Q200Coordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    entry.async_on_unload(entry.add_update_listener(_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _options_updated(hass: HomeAssistant, entry: Q200ConfigEntry) -> None:
    """Connection settings are read at setup, so reload when the options change."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: Q200ConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_disconnect()
    return unloaded
