import pytest

from custom_components.skyrc_q200 import protocol as p


def test_golden_commands():
    # checksum = sum(bytes[2:-1]) & 0xFF
    assert p.query_status(1).hex() == "0f03550156"
    assert p.query_status(3).hex() == "0f03550459"  # port 3 -> mask 0x04
    assert p.stop_charge(1).hex() == "0f03fe01ff"
    assert p.query_system_info(2).hex() == "0f035a025c"


def test_device_info_variants():
    mac = "AA:BB:CC:DD:EE:FF"
    f20 = p.device_info(mac, False)
    assert len(f20) == 20 and f20[:2] == b"\x0f\x57"
    assert f20[3:9] == bytes([0xFF, 0xEE, 0xDD, 0xCC, 0xBB, 0xAA])  # reversed
    assert f20[19] == sum(f20[:19]) & 0xFF                          # checksum covers header too
    fm = p.device_info(mac, True)
    assert len(fm) == 21 and fm[1] == 19 and fm[2] == 0x57
    assert fm[4:10] == bytes([0xFF, 0xEE, 0xDD, 0xCC, 0xBB, 0xAA])
    assert p.checksum_ok(fm)
    with pytest.raises(p.ProtocolError):
        p.device_info("nonsense", True)


def test_query_basic_info():
    f = p.query_basic_info(1, "1234")
    assert f.hex() == "0f07" + "5f" + "01" + "01020304" + f"{(0x5F+1+1+2+3+4)&0xFF:02x}"
    with pytest.raises(p.ProtocolError):
        p.query_basic_info(1, "12a4")


def test_invalid_port():
    with pytest.raises(p.ProtocolError):
        p.query_status(0)
    with pytest.raises(p.ProtocolError):
        p.stop_charge(5)


def test_checksum_roundtrip():
    f = p.build_frame(0x42, bytes(range(10)))
    assert p.checksum_ok(f)
    assert f[1] == 12
    assert not p.checksum_ok(f[:-1] + bytes([(f[-1] + 1) & 0xFF]))


def test_start_charge_layout():
    f = p.start_charge(
        port=2, chem_type=1, cells=4, mode=0,
        charge_current_ma=2000, discharge_current_ma=500,
        discharge_voltage_mv=3000, charge_voltage_mv=4200,
        cycle_mode=0, cycle_count=0, trickle_ma=0,
    )
    assert f[0] == 0x0F and f[1] == 18 and f[2] == p.CMD_START_CHARGE
    assert p.checksum_ok(f)
    pl = f[3:-1]
    assert len(pl) == 16
    assert pl[0] == 0x02            # port 2 mask
    assert pl[1:4] == bytes([1, 4, 0])
    assert pl[4] == 20 and pl[5] == 5
    assert pl[6:8] == (3000).to_bytes(2, "big")
    assert pl[8:10] == (4200).to_bytes(2, "big")
    assert pl[14:] == b"\x00\x00"


def test_start_charge_matches_official_app_capture():
    # Captured from the official app (HCI snoop): port 1, type 4, 10 cells, 0.8 A charge.
    real = bytes.fromhex("0f120501040a00080502580006000000320000b3")
    mine = p.start_charge(
        port=1, chem_type=4, cells=10, mode=0,
        charge_current_ma=800, discharge_current_ma=500,
        discharge_voltage_mv=600, charge_voltage_mv=6,
        cycle_mode=0, cycle_count=0, trickle_ma=50,
    )
    assert mine == real
    assert p.stop_charge(1) == bytes.fromhex("0f03fe01ff")  # also seen in the capture


def test_start_charge_variants_from_capture():
    base = dict(port=1, chem_type=4, cells=10, mode=0, charge_current_ma=800,
                discharge_current_ma=500, discharge_voltage_mv=600, charge_voltage_mv=6,
                cycle_mode=0, cycle_count=0, trickle_ma=50)
    # Same program with payload[8-9] changed 6 -> 5 (the app's delta-peak setting).
    assert p.start_charge(**{**base, "charge_voltage_mv": 5}) == bytes.fromhex(
        "0f120501040a00080502580005000000320000b2")
    # Same program with trickle current 50 -> 0.
    assert p.start_charge(**{**base, "trickle_ma": 0}) == bytes.fromhex(
        "0f120501040a0008050258000600000000000081")


def test_start_charge_lithium_captures():
    # Two single-cell programs captured from the official app (types 0 and 1, mode 0).
    assert p.start_charge(1, 0, 1, 0, 1500, 500, 3300, 4200) == bytes.fromhex(
        "0f1205010001000f050ce4106800000000000083")
    assert p.start_charge(1, 1, 1, 0, 2000, 2000, 3050, 4100) == bytes.fromhex(
        "0f12050101010014140bea100400000000000039")


def test_start_charge_range_check():
    with pytest.raises(p.ProtocolError):
        p.start_charge(1, 1, 4, 0, 99999, 0, 3000, 4200)


def test_assembler_fragments_and_multiple_frames():
    a = p.FrameAssembler()
    f1 = p.query_status(1)
    f2 = p.stop_charge(1)
    blob = f1 + f2
    out = []
    for i in range(0, len(blob), 3):          # 3-byte fragments
        out += a.feed(blob[i:i + 3])
    assert out == [f1, f2]


def test_assembler_resync_and_single_header_byte():
    a = p.FrameAssembler()
    f = p.query_status(4)
    assert a.feed(b"\x00\xff" + f[:1]) == []   # garbage then lone header
    assert a.feed(f[1:]) == [f]


def test_assembler_device_info_fixed_length():
    a = p.FrameAssembler()
    info = bytes([0x0F, 0x57]) + bytes(range(18))
    assert len(info) == 20
    assert a.feed(info[:7]) == []
    assert a.feed(info[7:]) == [info]


def _status(state, body=b"", port=1):
    mask = {1: 1, 2: 2, 3: 4, 4: 8}[port]
    return p.build_frame(p.CMD_QUERY_STATUS, bytes([mask, state]) + body)


def test_parse_running_status():
    body = (
        (1234).to_bytes(2, "big")      # capacity
        + (600).to_bytes(2, "big")     # duration
        + (3850).to_bytes(2, "big")    # voltage
        + (1500).to_bytes(2, "big")    # current
        + bytes([25, 31])              # ext/int temp
        + (45).to_bytes(2, "big")      # resistance
    )
    st = p.parse_status(_status(1, body, port=3))
    assert st.port == 3 and st.running and not st.error
    assert (st.capacity_mah, st.duration_s, st.voltage_mv, st.current_ma) == (1234, 600, 3850, 1500)
    assert (st.ext_temp, st.int_temp, st.resistance_mohm) == (25, 31, 45)


def test_parse_ffff_means_zero():
    body = (
        b"\x00\x00\x00\x00" + b"\xff\xff" + b"\xff\xff" + bytes([20, 20]) + b"\x00\x00"
    )
    st = p.parse_status(_status(3, body))
    assert st.voltage_mv == 0 and st.current_ma == 0


def test_parse_error_status():
    st = p.parse_status(_status(4, bytes([7, 9])))
    assert st.error and not st.running
    assert (st.system_error_code, st.charge_error_code) == (7, 9)


def test_parse_cell_voltages():
    cells = [4100, 4101, 4102, 4103, 4104, 4105, 4106, 4107]
    # bytes 5..16 = 12 bytes of capacity/time/voltage/current/temps/resistance, then cells at 17..32
    f = _status(1, bytes(12) + b"".join(v.to_bytes(2, "big") for v in cells))
    assert p.parse_status(f).cell_voltages_mv == cells


def test_real_capture_running_port1():
    # Captured from a real Q200neo, port 1 charging ~20 s (voltage 13.853 V, 831 mA).
    f = bytes.fromhex("0f2255010100040014361d033f0021000001008e5700000000000000000000000001000c")
    st = p.parse_status(f)
    assert st.port == 1 and st.running
    assert (st.capacity_mah, st.duration_s) == (4, 20)
    assert (st.voltage_mv, st.current_ma, st.int_temp) == (13853, 831, 33)
    assert st.cell_voltages_mv == []      # constant bytes are not cell voltages


def test_real_capture_idle_ports():
    for hexs, port in (
        ("0f225502020000000000000000001c000001008e5700000000000000000000000001025e", 2),
        ("0f225508020000000000000000001e000001008e57000000000000000000000000010266", 4),
    ):
        st = p.parse_status(bytes.fromhex(hexs))
        assert st.port == port and not st.running and not st.error
        assert st.voltage_mv == 0 and st.current_ma == 0 and st.cell_voltages_mv == []


def test_parse_rejects_bad_checksum_and_wrong_cmd():
    f = bytearray(_status(1, bytes(12)))
    f[-1] ^= 0xFF
    with pytest.raises(p.ProtocolError):
        p.parse_status(bytes(f))
    with pytest.raises(p.ProtocolError):
        p.parse_status(p.stop_charge(1))


# --- From the decompiled app (2.94): state names, error texts, 0x5A system info ---

def _st(state, body=b""):
    from custom_components.skyrc_q200.protocol import build_frame
    return build_frame(0x55, bytes([0x01, state]) + body)


def test_state_names_from_app():
    from custom_components.skyrc_q200.protocol import parse_status
    assert parse_status(_st(1, bytes(12))).state_name == "working"
    done = parse_status(_st(3, bytes(12)))
    assert done.state_name == "done" and not done.running and not done.error
    ready = parse_status(_st(5, bytes([0, 14, 0, 0])))
    assert ready.state_name == "ready" and not ready.error and ready.error_message is None


def test_error_message_lookup():
    from custom_components.skyrc_q200.protocol import error_message, parse_status
    st = parse_status(_st(4, bytes([0, 7, 0, 0])))
    assert st.error and st.error_message == "Reverse polarity"
    assert error_message(1, 0) == "Int. temp too high"
    assert error_message(0, 0) == error_message(3, 4) == "Other error"
    assert error_message(0, 28, 12) == "AC-DC too low (12)"
    assert error_message(0, 200) == "SYS:0 CHG:200"


def test_parse_system_info():
    from custom_components.skyrc_q200.protocol import build_frame, parse_system_info
    payload = bytes([1, 5, 1, 0x00, 0x78, 1, 0x07, 0xD0, 1, 0, 0x2E, 0xE0, 1, 80, 45]) + bytes(20)
    d = parse_system_info(build_frame(0x5A, payload))
    assert d["time_limit_enabled"] and d["time_limit_min"] == 120
    assert d["capacity_limit_mah"] == 2000 and d["input_low_voltage"] == 12000
    assert d["balanced"] and d["temperature"] == 45


# --- 0x57 identification reply. SYNTHETIC frames built from the app's decodeInfo layout, not captures. ---

def _code(model="100197", oem="0010", fw=(1, 5), hw=3, reserve=0):
    raw = bytearray(16)
    raw[0:6] = model.encode()
    raw[8:10] = bytes.fromhex(oem)
    raw[11:13] = bytes(fw)
    raw[13] = hw
    raw[14] = reserve
    return bytes(raw)


def test_parse_device_info_legacy_and_mtu_forms():
    code = _code()
    legacy = bytearray([0x0F, 0x57, 0x00]) + code + b"\x00"
    legacy[19] = sum(legacy[:19]) & 0xFF
    info = p.parse_device_info(bytes(legacy))
    assert (info.model_code, info.oem, info.firmware, info.hardware_version) == ("100197", "0010", "1.05", "3")
    assert info.code_hex == code.hex() and len(info.code_hex) == 32

    mtu = p.build_frame(0x57, b"\x00" + code)         # 21 bytes: payload offset by one
    assert len(mtu) == 21 and p.parse_device_info(mtu) == info


def test_parse_device_info_rejects_other_frames():
    with pytest.raises(p.ProtocolError):
        p.parse_device_info(p.query_status(1))
