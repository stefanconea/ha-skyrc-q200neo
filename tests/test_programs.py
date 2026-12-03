import pytest

from custom_components.skyrc_q200.programs import (
    BATTERIES, decode_start_frame, mode_name, plan_start,
)
from custom_components.skyrc_q200.protocol import ProtocolError


def test_plan_start_reproduces_captures():
    assert plan_start(1, "nimh", "charge", 10, 800, 500).hex() == "0f120501040a00080502580006000000320000b3"
    assert plan_start(1, "nimh", "charge", 10, 800, 500, delta_peak_mv=5).hex() == "0f120501040a00080502580005000000320000b2"
    assert plan_start(1, "nimh", "charge", 10, 800, 500, trickle_ma=0).hex() == "0f120501040a0008050258000600000000000081"
    assert plan_start(1, "lipo", "balance", 1, 1500, 500).hex() == "0f1205010001000f050ce4106800000000000083"
    assert plan_start(1, "liLon", "balance", 1, 2000, 2000).hex() == "0f12050101010014140bea100400000000000039"


@pytest.mark.parametrize("kwargs", [
    dict(battery="pb", mode="charge", cells=6, charge_current_ma=1000),        # not captured yet
    dict(battery="lipo", mode="charge", cells=1, charge_current_ma=1000),      # mode not captured
    dict(battery="lipo", mode="balance", cells=9, charge_current_ma=1000),     # too many cells
    dict(battery="lipo", mode="balance", cells=1, charge_current_ma=15000),    # current too high
    dict(battery="lipo", mode="balance", cells=1, charge_current_ma=1050),     # not a 100 mA step
    dict(battery="lipo", mode="balance", cells=1, charge_current_ma=1000, charge_end_mv=4500),  # over-voltage
    dict(battery="nimh", mode="charge", cells=10, charge_current_ma=800, delta_peak_mv=30),
])
def test_plan_start_refuses_unsafe(kwargs):
    with pytest.raises(ProtocolError):
        plan_start(1, discharge_current_ma=500, **kwargs)


def test_catalog_battery_codes():
    assert {k: v["name"] for k, v in BATTERIES.items()} == {
        0: "lipo", 1: "liLon", 2: "life", 3: "lihv", 4: "nimh", 5: "nicd", 6: "pb",
    }
    assert mode_name(0, 0) == "balance" and mode_name(0, 1) == "charge"
    assert mode_name(4, 0) == "charge" and mode_name(4, 3) == "re_peak"
    assert mode_name(6, 1) == "discharge" and mode_name(6, 2) == "agm"


def test_decode_captured_programs():
    nimh = decode_start_frame(bytes.fromhex("0f120501040a00080502580006000000320000b3"))
    assert (nimh["battery"], nimh["mode"], nimh["cells"]) == ("nimh", "charge", 10)
    assert (nimh["charge_current_ma"], nimh["delta_peak_mv"], nimh["trickle_ma"]) == (800, 6, 50)

    lipo = decode_start_frame(bytes.fromhex("0f1205010001000f050ce4106800000000000083"))
    assert (lipo["battery"], lipo["mode"], lipo["cells"]) == ("lipo", "balance", 1)
    assert (lipo["charge_current_ma"], lipo["charge_end_voltage_mv"]) == (1500, 4200)

    lion = decode_start_frame(bytes.fromhex("0f12050101010014140bea100400000000000039"))
    assert (lion["battery"], lion["mode"]) == ("liLon", "balance")
    assert (lion["charge_current_ma"], lion["charge_end_voltage_mv"]) == (2000, 4100)


# --- Programs not yet verified on hardware: frames follow the vendor app's Cmd.startCharge ---

def _plan(*a, **k):
    from custom_components.skyrc_q200.programs import plan_start
    return plan_start(*a, allow_unverified=True, **k)


def test_unverified_refused_by_default():
    import pytest
    from custom_components.skyrc_q200.programs import plan_start
    from custom_components.skyrc_q200.protocol import ProtocolError
    with pytest.raises(ProtocolError):
        plan_start(1, "lipo", "charge", 4, 1000, 1000)


def test_lipo_charge_and_storage_layout():
    from custom_components.skyrc_q200.programs import decode_start_frame
    d = decode_start_frame(_plan(1, "lipo", "charge", 4, 2000, 1000))
    assert (d["battery"], d["mode"], d["cells"]) == ("lipo", "charge", 4)
    assert d["lower_voltage_mv"] == 3300 and d["charge_end_voltage_mv"] == 4200
    s = decode_start_frame(_plan(1, "lipo", "storage", 4, 1000, 1000))
    assert s["lower_voltage_mv"] == s["charge_end_voltage_mv"] == 3850  # app sends storage V in both


def test_nimh_repeak_and_cycle_bytes():
    from custom_components.skyrc_q200.programs import decode_start_frame
    r = decode_start_frame(_plan(1, "nimh", "re_peak", 4, 1000, 1000))
    assert r["cycle_mode"] == 1 and r["cycle_count"] == 0 and r["delta_peak_mv"] == 6
    c = decode_start_frame(_plan(1, "nimh", "cycle", 4, 1000, 1000))
    assert c["cycle_mode"] == 0 and c["cycle_count"] == 2


def test_lead_acid_and_range_checks():
    import pytest
    from custom_components.skyrc_q200.programs import decode_start_frame
    from custom_components.skyrc_q200.protocol import ProtocolError
    d = decode_start_frame(_plan(1, "pb", "agm", 6, 1000, 1000))
    assert d["charge_end_voltage_mv"] == 2450 and d["cycle_count"] == 0
    with pytest.raises(ProtocolError):
        _plan(1, "pb", "agm", 6, 1000, 1000, charge_end_mv=3000)
    with pytest.raises(ProtocolError):
        _plan(1, "lipo", "discharge", 4, 0, 3000)  # above 2 A discharge limit


def test_every_catalog_program_builds():
    from custom_components.skyrc_q200.programs import BATTERIES, all_programs
    for bat, mode in all_programs():
        b = next(x for x in BATTERIES.values() if x["name"] == bat)
        m = next(x for x in b["model"] if x["name"] == mode)
        chg = 0 if mode == "discharge" else 1000
        assert len(_plan(1, bat, mode, b["cells"][0], chg, 1000)) == 20
