"""Decide, per channel, whether "start all" may start the default program. No HA imports.

A channel is started only if it is idle, reports a battery, its last configured battery type is the
default program's battery type, and the measured pack voltage is plausible for its last cell count.
"""
from __future__ import annotations

from dataclasses import dataclass

from .client import ChannelProgram
from .programs import BATTERIES, battery_name, plan_start
from .protocol import STATE_NAMES, ChannelStatus, ProtocolError

# Plausible resting voltage per cell (mV) for a pack that may be charged. Wide on purpose: the check
# is there to catch a pack with a different cell count or chemistry, not to judge its charge level.
CELL_MV_RANGE: dict[str, tuple[int, int]] = {
    "nimh": (900, 1550),
    "nicd": (900, 1550),
    "lipo": (3000, 4250),
    "liLon": (2800, 4200),
    "life": (2500, 3650),
    "lihv": (3000, 4400),
    "pb": (1800, 2450),
}


@dataclass
class StartDefaults:
    program: str  # "battery/mode", one of programs.VERIFIED_PROGRAMS
    charge_current_ma: int
    delta_peak_mv: int | None = None
    trickle_ma: int | None = None
    charge_end_mv: int | None = None


@dataclass
class ChannelDecision:
    port: int
    frame: bytes | None  # None = skip
    reason: str


def decide(port: int, status: ChannelStatus, program: ChannelProgram, defaults: StartDefaults) -> ChannelDecision:
    battery, mode = defaults.program.split("/")

    def skip(reason: str) -> ChannelDecision:
        return ChannelDecision(port, None, reason)

    state = STATE_NAMES.get(status.state, f"state {status.state}")
    if status.state not in (2, 3):  # only standby or done
        return skip(f"channel is {state}")
    last = battery_name(program.battery_type)
    if last != battery:
        return skip(f"last battery type was {last}, default program is for {battery}")
    cells = program.cells
    if cells not in BATTERIES.get(program.battery_type, {}).get("cells", []):
        return skip(f"last cell count {cells} is not valid for {battery}")
    voltage = status.voltage_mv or 0
    if voltage == 0:
        return skip("no battery voltage measured")
    lo, hi = CELL_MV_RANGE[battery]
    if not lo * cells <= voltage <= hi * cells:
        return skip(
            f"{voltage / 1000:.2f} V does not fit {cells} {battery} cells "
            f"({lo * cells / 1000:.1f}-{hi * cells / 1000:.1f} V)"
        )
    try:
        frame = plan_start(
            port, battery, mode, cells, defaults.charge_current_ma, program.discharge_ma,
            delta_peak_mv=defaults.delta_peak_mv, trickle_ma=defaults.trickle_ma,
            charge_end_mv=defaults.charge_end_mv,
        )
    except ProtocolError as err:
        return skip(str(err))
    return ChannelDecision(
        port, frame, f"{battery} {mode}, {cells} cells, {defaults.charge_current_ma / 1000:.1f} A"
    )
