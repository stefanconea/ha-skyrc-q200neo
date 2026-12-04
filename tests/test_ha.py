"""Home Assistant tests against the fake charger. Skipped when HA's test harness is not installed:
    .venv/Scripts/python -m pip install pytest-homeassistant-custom-component
"""
from unittest.mock import patch

import pytest

pytest.importorskip("pytest_homeassistant_custom_component")

from bleak.backends.device import BLEDevice  # noqa: E402
from pytest_homeassistant_custom_component.common import MockConfigEntry  # noqa: E402

from homeassistant.config_entries import SOURCE_USER, ConfigEntryState  # noqa: E402
from homeassistant.const import CONF_ADDRESS  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.data_entry_flow import FlowResultType  # noqa: E402
from homeassistant.exceptions import ServiceValidationError  # noqa: E402
from homeassistant.helpers import device_registry as dr  # noqa: E402

from custom_components.skyrc_q200 import client as c  # noqa: E402
from custom_components.skyrc_q200.const import CONF_PASSWORD, DOMAIN  # noqa: E402
from tests.fake_charger import FakeCharger, running_status  # noqa: E402

ADDRESS = "AA:BB:CC:DD:EE:FF"
NAME = "#Charger-EEFF"


@pytest.fixture(autouse=True)
def auto_enable(enable_custom_integrations, monkeypatch):
    monkeypatch.setattr(c, "REPLY_TIMEOUT", 0.05)
    monkeypatch.setattr(c, "MIN_WRITE_GAP", 0.0)
    monkeypatch.setattr(c, "START_SETTLE", 0.0)


@pytest.fixture
def fake():
    return FakeCharger()


@pytest.fixture
def ble(fake):
    """Route HA's Bluetooth lookup and connection to the fake charger."""
    device = BLEDevice(ADDRESS, NAME, None)

    async def connect(*_a, **_k):
        fake.connected = True
        return fake

    with (
        patch("custom_components.skyrc_q200.coordinator.bluetooth.async_ble_device_from_address", return_value=device),
        patch("custom_components.skyrc_q200.config_flow.bluetooth.async_ble_device_from_address", return_value=device),
        patch("custom_components.skyrc_q200.coordinator.establish_connection", side_effect=connect),
        patch("custom_components.skyrc_q200.config_flow.establish_connection", side_effect=connect),
        patch("custom_components.skyrc_q200.coordinator.close_stale_connections_by_address") as stale,
        patch("custom_components.skyrc_q200.config_flow.close_stale_connections_by_address"),
    ):
        fake.close_stale = stale
        yield fake


async def _setup(hass: HomeAssistant, password: str = "5793", options: dict | None = None) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=ADDRESS, title=NAME, data={CONF_ADDRESS: ADDRESS, CONF_PASSWORD: password},
        options=options or {},
    )
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_sensors_from_fake_charger(hass: HomeAssistant, ble) -> None:
    ble.status[1] = running_status(1)
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.charger_eeff_channel_1_state").state == "working"
    assert float(hass.states.get("sensor.charger_eeff_channel_1_voltage").state) == pytest.approx(13.853)
    assert float(hass.states.get("sensor.charger_eeff_channel_1_current").state) == pytest.approx(0.83, abs=0.01)
    assert hass.states.get("sensor.charger_eeff_channel_2_state").state == "standby"
    assert hass.states.get("sensor.charger_eeff_channel_1_program").state == "nimh charge 10S 0.8 A"


async def test_connects_only_while_needed_by_default(hass: HomeAssistant, ble) -> None:
    """The charger's buttons are limited while a client is connected, so the link must not stay open."""
    await _setup(hass)
    assert hass.states.get("sensor.charger_eeff_channel_2_state").state == "standby"
    assert ble.connected is False
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.charger_eeff_channel_1_stop"}, blocking=True
    )
    assert bytes.fromhex("0f03fe01ff") in ble.written
    assert ble.connected is False


async def test_buttons_are_unlocked_after_a_read_and_a_command(hass: HomeAssistant, ble) -> None:
    await _setup(hass)
    assert ble.written[-1] == bytes.fromhex("0f0406010007") and not ble.locked  # first read ends with the unlock
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.charger_eeff_channel_1_stop"}, blocking=True
    )
    assert not ble.locked


async def test_unlock_option_off_leaves_the_charger_as_is(hass: HomeAssistant, ble) -> None:
    await _setup(hass, options={"unlock_buttons": False})
    assert ble.locked and all(w[2] != 0x06 for w in ble.written)


async def test_stale_connections_are_closed_before_connecting(hass: HomeAssistant, ble) -> None:
    await _setup(hass)
    ble.close_stale.assert_awaited_with(ADDRESS)


async def test_failed_subscribe_does_not_leave_a_connection(hass: HomeAssistant, ble) -> None:
    async def broken(*_a, **_k):
        raise TimeoutError("no notify")

    ble.start_notify = broken
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert ble.connected is False


async def test_keep_connected_option_holds_the_connection(hass: HomeAssistant, ble) -> None:
    await _setup(hass, options={"keep_connected": True, "poll_interval": 10})
    assert ble.connected is True


async def test_stop_button(hass: HomeAssistant, ble) -> None:
    ble.status[1] = running_status(1)
    await _setup(hass)
    await hass.services.async_call(
        "button", "press", {"entity_id": "button.charger_eeff_channel_1_stop"}, blocking=True
    )
    assert bytes.fromhex("0f03fe01ff") in ble.written
    assert hass.states.get("sensor.charger_eeff_channel_1_state").state == "standby"


async def test_start_service(hass: HomeAssistant, ble) -> None:
    entry = await _setup(hass)
    [device] = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    data = {"device_id": device.id, "channel": 2, "program": "nimh/charge", "cells": 10, "charge_current": 0.8}
    await hass.services.async_call(DOMAIN, "start_program", data, blocking=True)
    starts = [w for w in ble.written if w[2] == 0x05]
    # Same frame as the official app's capture, except port 2 and the channel's discharge value (2.0 A).
    assert starts == [bytes.fromhex("0f120502040a00081402580006000000320000c3")]
    assert hass.states.get("sensor.charger_eeff_channel_2_state").state == "working"

    with pytest.raises(ServiceValidationError):  # already running
        await hass.services.async_call(DOMAIN, "start_program", data, blocking=True)
    with pytest.raises(ServiceValidationError):  # lipo allows 1-6 cells (catalog check in plan_start)
        await hass.services.async_call(
            DOMAIN, "start_program", {**data, "channel": 3, "program": "lipo/balance", "cells": 7}, blocking=True
        )
    assert entry.state is ConfigEntryState.LOADED


async def test_wrong_password_starts_reauth(hass: HomeAssistant, ble) -> None:
    entry = await _setup(hass, password="0000")
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert any(f["context"]["source"] == "reauth" for f in flows)


async def test_unavailable_when_silent(hass: HomeAssistant, ble) -> None:
    ble.drop[0x5F] = 999
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_config_flow_user_and_password(hass: HomeAssistant, ble) -> None:
    from homeassistant.components.bluetooth import BluetoothServiceInfoBleak

    info = BluetoothServiceInfoBleak(
        name=NAME, address=ADDRESS, rssi=-60, manufacturer_data={}, service_data={}, service_uuids=[],
        source="local", device=BLEDevice(ADDRESS, NAME, None), advertisement=None, connectable=True,
        time=0, tx_power=None,
    )
    with patch("custom_components.skyrc_q200.config_flow.bluetooth.async_discovered_service_info", return_value=[info]):
        result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        assert result["step_id"] == "user"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ADDRESS: ADDRESS})
    assert result["step_id"] == "password"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PASSWORD: "12"})
    assert result["errors"] == {CONF_PASSWORD: "invalid_password_format"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PASSWORD: "1111"})
    assert result["errors"] == {"base": "invalid_auth"}
    with patch("custom_components.skyrc_q200.ha_setup.Q200Coordinator._async_update_data", return_value={}):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_PASSWORD: "5793"})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {CONF_ADDRESS: ADDRESS, CONF_PASSWORD: "5793"}


async def test_options_flow_validates_defaults(hass: HomeAssistant, ble) -> None:
    entry = await _setup(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"default_program": "nimh/charge", "charge_current": 0.8, "delta_peak": 15}
    )
    assert result["errors"] == {"base": "invalid_defaults"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"default_program": "nimh/charge", "charge_current": 0.8}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        "default_program": "nimh/charge", "charge_current": 0.8, "keep_connected": False,
        "unlock_buttons": True, "poll_interval": 30,
    }


async def test_start_all_button(hass: HomeAssistant, ble) -> None:
    from tests.fake_charger import idle_status

    ble.status[1] = idle_status(1, 13000)  # 10 NiMH cells, matches -> start
    ble.status[2] = idle_status(2, 7800)   # 6-cell pack on a 10-cell program -> skip
    ble.status[3] = running_status(3)      # running -> skip
    # channel 4: no voltage -> skip
    entry = await _setup(hass)
    hass.config_entries.async_update_entry(entry, options={"default_program": "nimh/charge", "charge_current": 0.8})
    await hass.async_block_till_done()  # changing options reloads the entry; wait for it to finish
    with patch("custom_components.skyrc_q200.button.persistent_notification.async_create") as note:
        await hass.services.async_call(
            "button", "press", {"entity_id": "button.charger_eeff_start_all"}, blocking=True
        )
        await hass.async_block_till_done()
    starts = [w for w in ble.written if w[2] == 0x05]
    assert [w[3] for w in starts] == [0x01]  # only channel 1
    assert hass.states.get("sensor.charger_eeff_channel_1_state").state == "working"
    text = note.call_args.args[1]
    assert "Channel 1: started" in text and "Channel 2: skipped" in text and "does not fit" in text
    assert "Channel 3: skipped, channel is working" in text and "Channel 4: skipped" in text


async def test_start_all_reports_a_start_the_charger_ignored(hass: HomeAssistant, ble) -> None:
    from tests.fake_charger import idle_status

    ble.status[1] = idle_status(1, 13000)
    ble.status[2] = idle_status(2, 13000)
    ble.ignore_start = {2}  # acknowledges the start frame but the channel stays idle
    entry = await _setup(hass)
    hass.config_entries.async_update_entry(entry, options={"default_program": "nimh/charge", "charge_current": 0.8})
    await hass.async_block_till_done()
    with patch("custom_components.skyrc_q200.button.persistent_notification.async_create") as note:
        await hass.services.async_call(
            "button", "press", {"entity_id": "button.charger_eeff_start_all"}, blocking=True
        )
        await hass.async_block_till_done()
    text = note.call_args.args[1]
    assert "Channel 1: started" in text
    assert "Channel 2: start command sent, but the charger did not start it (channel is standby)" in text


async def test_start_all_needs_defaults(hass: HomeAssistant, ble) -> None:
    from homeassistant.exceptions import HomeAssistantError

    await _setup(hass)
    with pytest.raises(HomeAssistantError, match="default program"):
        await hass.services.async_call(
            "button", "press", {"entity_id": "button.charger_eeff_start_all"}, blocking=True
        )
