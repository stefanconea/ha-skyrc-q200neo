# SkyRC Q200neo for Home Assistant

Local Bluetooth LE integration for the SkyRC Q200neo 4-channel charger. Reads every channel's status and
can stop channels and start charge programs. No cloud, no phone app.

The protocol was reverse-engineered from the vendor app for interoperability with a charger the author owns.

## Status

| Feature | State |
|---|---|
| Discovery, status sensors, stop button | Works against a simulated charger; protocol verified on hardware via the CLI |
| Start program service | `nimh/charge` started on hardware via the CLI; `lipo/balance` and `liLon/balance` frames match official-app captures |
| Other programs (discharge, storage, cycle, lead-acid, ...) | Not offered. Frames are known from the app code but unverified on hardware |
| Integration on a real Home Assistant | **Not tested yet** |

## Requirements

- Home Assistant with a working Bluetooth adapter (on Proxmox: pass the USB dongle through to the HA VM),
  or an ESPHome Bluetooth proxy within ~10 m of the charger.
- The charger accepts **one** Bluetooth connection. While Home Assistant is connected, the SkyRC phone app
  cannot connect, and vice versa. Disconnect the phone app before setting up.

## Connection behaviour

The charger's own buttons are limited while any Bluetooth device is connected (they can navigate the menus
but not start a charge). So by default the integration **connects only while it needs the charger**: it reads
all four channels, then disconnects (every 30 s), and it connects for each command (stop, start, start all)
and disconnects right after. In between, the charger's buttons and the phone app work normally. For a few
seconds during each read the charger is busy.

Any message the charger receives can lock its buttons for about 20 seconds, so every read or command ends with
an **unlock** (the charger's own command 0x06, checked on a Q200neo). The buttons are then locked only for the
moment of the read. Turn off **Unlock the charger's buttons** under **Configure** if you do not want it.

Under **Configure** you can also change the read interval (10-600 s) or turn on **Keep connected** (one
permanent connection, faster updates, but the phone app is locked out and the buttons are locked briefly during
every read).

## Install

HACS: HACS > three-dot menu > Custom repositories, add `https://github.com/stefanconea/ha-skyrc-q200neo` (category Integration), install, restart HA.

Manual: copy `custom_components/skyrc_q200` to `<config>/custom_components/skyrc_q200`, restart HA.

Then **Settings > Devices & services**: the charger is discovered as `#Charger-XXXX`, or add
"SkyRC Q200neo" by hand. Enter the charger's 4-digit password (factory default `5793`).

## Entities (per channel 1-4)

- Sensors: state (working / standby / done / error / ready), voltage, current, capacity (mAh), duration,
  internal temperature, error message, configured program. Disabled by default: external temperature,
  internal resistance.
- Button: stop.

## Starting a program

Service `skyrc_q200.start_program`:

```yaml
action: skyrc_q200.start_program
data:
  device_id: <your charger>
  channel: 1
  program: nimh/charge      # nimh/charge, lipo/balance, liLon/balance
  cells: 10
  charge_current: 0.8       # A
  # optional: charge_end_voltage (Li, V per cell), delta_peak (NiMH, mV), trickle_current (NiMH, mA)
```

Cell count, currents and voltages are checked against the vendor app's limits for that battery type,
and a running channel is refused. **The charger does what you tell it: a wrong battery type or cell count
can damage or ignite a battery.** Check the settings, and never charge unattended.

## Development

```sh
python -m venv .venv
.venv/Scripts/python -m pip install pytest pytest-homeassistant-custom-component bleak
.venv/Scripts/python -m pytest -q
```

`tests/fake_charger.py` simulates the charger with frames captured from real hardware, so the whole
integration is tested without a charger.

## Disclaimer

Unofficial. Not affiliated with SkyRC. Use at your own risk.
