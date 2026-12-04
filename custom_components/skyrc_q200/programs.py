"""Q200neo battery-type / mode catalog and start-frame decoding.

Catalog data comes from the vendor app (`q200neo_programs.json`, see tools/extract_catalog.py).
`position` values in the catalog are the codes used on the wire in the start command.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .protocol import CMD_START_CHARGE, HEADER, ProtocolError, checksum_ok, mask_to_port

_CATALOG: dict[str, Any] = json.loads(
    (Path(__file__).with_name("q200neo_programs.json")).read_text()
)

# Wire code -> battery entry
BATTERIES: dict[int, dict[str, Any]] = {b["position"]: b for b in _CATALOG["batteries"]}


def battery_name(code: int) -> str:
    return BATTERIES[code]["name"] if code in BATTERIES else f"unknown({code})"


def mode_name(battery_code: int, mode_code: int) -> str:
    for m in BATTERIES.get(battery_code, {}).get("model", []):
        if m["position"] == mode_code:
            return m["name"]
    return f"unknown({mode_code})"


# Battery/mode combinations whose start frames have been captured from the official app.
# Everything else is refused until it has been captured and verified on hardware.
VERIFIED_PROGRAMS: dict[tuple[str, str], tuple[int, int]] = {
    ("nimh", "charge"): (4, 0),
    ("lipo", "balance"): (0, 0),
    ("liLon", "balance"): (1, 0),
}


def _option(mode: dict[str, Any], opt_id: int) -> dict[str, Any] | None:
    for o in mode.get("options", []):
        if o["id"] == opt_id:
            return o
    return None


def _check(name: str, value: float, lo: float, hi: float) -> None:
    if not lo <= value <= hi:
        raise ProtocolError(f"{name}={value} outside allowed range {lo}..{hi}")


def all_programs() -> list[tuple[str, str]]:
    """Every (battery, mode) name pair in the vendor catalog (verified or not)."""
    return [(b["name"], m["name"]) for b in BATTERIES.values() for m in b["model"]]


def plan_start(
    port: int,
    battery: str,
    mode: str,
    cells: int,
    charge_current_ma: int,
    discharge_current_ma: int,
    *,
    delta_peak_mv: int | None = None,
    trickle_ma: int | None = None,
    charge_end_mv: int | None = None,
    discharge_end_mv: int | None = None,
    cycle_model: int | None = None,
    cycle_count: int | None = None,
    repeak_number: int | None = None,
    allow_unverified: bool = False,
) -> bytes:
    """Build a validated start frame, mirroring the vendor app's Cmd.startCharge.

    Defaults for every unset value come from the catalog (what the app pre-fills).
    Limits come from the catalog options (option ids: 0 charge A, 1 discharge A,
    2 voltage, 3 trickle mA, 4 cycle model, 5 cycle count, 6 re-peak count, 7 delta-peak mV).

    Only combinations in VERIFIED_PROGRAMS have been checked against a real charger.
    Others are built exactly as the app would, but refused unless `allow_unverified=True`.
    `discharge_current_ma` should be the channel's configured value (as the app does).
    """
    from .protocol import start_charge  # local import avoids a cycle at module load

    b_code = next((c for c, b in BATTERIES.items() if b["name"] == battery), None)
    m_code = None
    if b_code is not None:
        m_code = next((m["position"] for m in BATTERIES[b_code]["model"] if m["name"] == mode), None)
    if b_code is None or m_code is None:
        raise ProtocolError(f"unknown program {battery}/{mode}; known: " + ", ".join(f"{b}/{m}" for b, m in all_programs()))
    if (battery, mode) not in VERIFIED_PROGRAMS and not allow_unverified:
        raise ProtocolError(
            f"{battery}/{mode} not verified on hardware yet; verified: "
            + ", ".join(f"{b}/{m}" for b, m in VERIFIED_PROGRAMS)
            + " (pass allow_unverified=True to use the app's frame layout anyway)"
        )
    batt = BATTERIES[b_code]
    mode_cfg = next(m for m in batt["model"] if m["position"] == m_code)
    family = batt["type"]

    if cells not in batt["cells"]:
        raise ProtocolError(f"cells={cells} not allowed for {battery} (allowed {batt['cells']})")
    if charge_current_ma % 100 or discharge_current_ma % 100:
        raise ProtocolError("currents must be multiples of 100 mA")
    if not 0 <= discharge_current_ma <= 25500:
        raise ProtocolError("discharge current must be 0..25500 mA")

    cur = _option(mode_cfg, 0)
    if cur:
        _check("charge current (A)", charge_current_ma / 1000, cur["min"], cur["max"])
    dcur = _option(mode_cfg, 1)
    if dcur and mode_cfg["name"] in ("discharge", "cycle", "storage"):
        _check("discharge current (A)", discharge_current_ma / 1000, dcur["min"], dcur["max"])

    low = mode_cfg["voltageDischarge"]
    high = mode_cfg["voltageCharge"]
    vopt = _option(mode_cfg, 2)
    if vopt:
        if "discharge" in vopt["name"]:
            if discharge_end_mv is not None:
                low = discharge_end_mv
            _check("discharge-end voltage (V)", low / 1000, vopt["min"], vopt["max"])
        else:
            if charge_end_mv is not None:
                high = charge_end_mv
            _check("charge-end voltage (V)", high / 1000, vopt["min"], vopt["max"])
    if family == "Ni":
        dopt = _option(mode_cfg, 7)
        high = mode_cfg["v"] if delta_peak_mv is None else delta_peak_mv
        if dopt:
            _check("delta-peak (mV)", high, dopt["min"], dopt["max"])
    elif family == "Li" and mode == "storage":
        high = low  # the app sends the storage voltage in both fields

    trickle = mode_cfg["trickleCurrent"] if trickle_ma is None else trickle_ma
    topt = _option(mode_cfg, 3)
    if topt and trickle != 0:  # 0 switches trickle off (seen in the app capture)
        _check("trickle (mA)", trickle, topt["min"], topt["max"])

    cyc_m = mode_cfg["cycleModel"] if cycle_model is None else cycle_model
    cyc_n = mode_cfg["cycleNumber"] if cycle_count is None else cycle_count
    if family == "Ni" and m_code == 3:  # re_peak: the app sends the re-peak count as "cycle mode"
        cyc_m = mode_cfg["repeakNumber"] if repeak_number is None else repeak_number
        cyc_n = 0
    elif family == "Pb":
        cyc_m = cyc_n = 0
    for oid, val in ((4, cyc_m), (5, cyc_n)):
        o = _option(mode_cfg, oid)
        if o and mode_cfg["name"] == "cycle":
            _check(o["name"], val, o["min"], o["max"])

    return start_charge(
        port, b_code, cells, m_code, charge_current_ma, discharge_current_ma,
        low, high, cycle_mode=cyc_m, cycle_count=cyc_n, trickle_ma=trickle,
    )


def decode_start_frame(frame: bytes) -> dict[str, Any]:
    """Describe a captured start command with names (does not validate safety)."""
    if len(frame) != 20 or frame[0] != HEADER or frame[2] != CMD_START_CHARGE:
        raise ProtocolError("not a 16-byte start frame")
    if not checksum_ok(frame):
        raise ProtocolError("bad checksum")
    pl = frame[3:-1]
    family = BATTERIES.get(pl[1], {}).get("type")  # 'Li' / 'Ni' / 'Pb'
    out: dict[str, Any] = {
        "port": mask_to_port(pl[0]),
        "battery": battery_name(pl[1]),
        "mode": mode_name(pl[1], pl[3]),
        "cells": pl[2],
        "charge_current_ma": pl[4] * 100,
        "discharge_current_ma": pl[5] * 100,
        "trickle_ma": int.from_bytes(pl[12:14], "big"),
        "cycle_mode": pl[10],
        "cycle_count": pl[11],
    }
    low = int.from_bytes(pl[6:8], "big")
    high = int.from_bytes(pl[8:10], "big")
    if family == "Ni":
        out["discharge_cutoff_mv"] = low
        out["delta_peak_mv"] = high
    else:  # Li / Pb
        out["lower_voltage_mv"] = low
        out["charge_end_voltage_mv"] = high
    return out
