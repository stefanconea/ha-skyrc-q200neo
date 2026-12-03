from custom_components.skyrc_q200.client import ChannelProgram
from custom_components.skyrc_q200.protocol import ChannelStatus
from custom_components.skyrc_q200.start_all import StartDefaults, decide

NIMH = StartDefaults(program="nimh/charge", charge_current_ma=800)


def prog(battery_type=4, cells=10, discharge_ma=2000):
    return ChannelProgram(battery_type, cells, 0, 800, discharge_ma, "1.05", True)


def status(state=2, voltage_mv=13000):
    return ChannelStatus(port=1, state=state, voltage_mv=voltage_mv)


def test_starts_matching_idle_channel_with_last_cell_count():
    d = decide(1, status(), prog(cells=10), NIMH)
    assert d.frame is not None and d.frame[5] == 10      # cells byte from the last program
    assert d.frame[4] == 4 and d.frame[7] == 8            # nimh, 0.8 A
    assert "10 cells" in d.reason


def test_done_channel_may_restart():
    assert decide(1, status(state=3), prog(), NIMH).frame is not None


def test_skips_running_error_and_no_battery():
    assert "working" in decide(1, status(state=1), prog(), NIMH).reason
    assert "error" in decide(1, status(state=4), prog(), NIMH).reason
    assert "ready" in decide(1, status(state=5), prog(), NIMH).reason
    assert "no battery voltage" in decide(1, status(voltage_mv=0), prog(), NIMH).reason


def test_skips_other_battery_type():
    d = decide(1, status(voltage_mv=4000), prog(battery_type=0, cells=1), NIMH)
    assert d.frame is None and "lipo" in d.reason


def test_skips_when_voltage_does_not_fit_cell_count():
    # 10-cell NiMH configured, but a 6-cell pack (~7.8 V) is plugged in
    d = decide(1, status(voltage_mv=7800), prog(cells=10), NIMH)
    assert d.frame is None and "does not fit" in d.reason


def test_lipo_default_uses_charge_end_voltage():
    lipo = StartDefaults(program="lipo/balance", charge_current_ma=1000, charge_end_mv=4150)
    d = decide(1, status(voltage_mv=11400), prog(battery_type=0, cells=3), lipo)
    assert d.frame is not None and int.from_bytes(d.frame[11:13], "big") == 4150


def test_skips_when_defaults_out_of_range():
    d = decide(1, status(), prog(), StartDefaults(program="nimh/charge", charge_current_ma=800, delta_peak_mv=40))
    assert d.frame is None and "delta-peak" in d.reason
