"""SkyRC Q200neo BLE protocol (framing, commands, parsers).

No Home Assistant imports: pure Python so it can be unit-tested and reused.

Derived by static analysis of the vendor Android app (SkyRC 2.94). Statements are
OBSERVED unless marked INFERRED. See docs/q200neo-ble-protocol.md.
"""
from __future__ import annotations

from dataclasses import dataclass, field

SERVICE_UUID = "0000ffe0-0000-1000-8000-00805f9b34fb"
CHAR_UUID = "0000ffe1-0000-1000-8000-00805f9b34fb"  # write + notify

HEADER = 0x0F

CMD_START_CHARGE = 0x05
CMD_QUERY_STATUS = 0x55
CMD_LOCK = 0x06  # firmware command, not used by the official app: frame byte 4 = 1 lock buttons, 0 unlock
CMD_EDIT_PASSWORD = 0x56
CMD_DEVICE_INFO = 0x57
CMD_VOLTAGE_INFO = 0x58
CMD_SYSTEM_INFO = 0x5A
CMD_BASIC_INFO = 0x5F
CMD_STOP_CHARGE = 0xFE

# Reply to CMD_DEVICE_INFO is a fixed 20-byte frame whose byte 1 is the command (0x57),
# not a length byte (BleDataSourceImpl.handleIncomingBleData).
DEVICE_INFO_FRAME_LEN = 20

# Channel state byte (frame[4]). Names from the app UI (CurveViewModel.notifyData):
# 1 Working, 2 Standby, 3 Done, 4 Error, 5 Ready ("please ensure the battery is connected").
# The app reads error bytes for 4 and 5 but only treats 4 as an error. 6 is shown like 5;
# 7 is a DC-supply mode on other models. Hardware has shown 1 and 2 so far.
STATE_NAMES = {1: "working", 2: "standby", 3: "done", 4: "error", 5: "ready", 6: "ready", 7: "dc_mode"}
STATE_RUNNING = (1,)
STATE_ERROR = (4,)
STATE_HAS_ERROR_BYTES = (4, 5)
STATE_DC_MODE = 7

# Error texts (app resources R.array.errorInfo, used for the Q200neo). Code N -> ERROR_MESSAGES[N - 1].
# The app shows the system code if only it is set, else the charge code; both or neither -> "Other Error".
ERROR_MESSAGES = (
    "Int. temp too high", "Ext. temp too high", "DC input too low", "DC input too high",
    "Over time limit", "Over capacity limit", "Reverse polarity", "Control failed",
    "Connection break", "Input failed", "Connection break", "Cell count and voltage mismatch",
    "Balance connection error", "Battery not connected", "Cell count error",
    "Connection error, check main port", "Charging complete", "Charging not required",
    "Cell error: high voltage", "Connection break", "Connection break", "Connection break",
    "Battery error", "Balance voltage difference too high",
    "Only one mode can be active at a time: charge or DC", "Output overload", "DC mode error",
    "AC-DC too low (param)", "DC power setting error (param)", "Discharger: no current",
    "Discharger: offline", "Over time limit", "Over capacity limit", "Reverse polarity",
    "Uncalibrated", "Reverse discharge cannot be used with other channels/DC",
    "Input voltage above limit for reverse discharge (param V)",
    "Reverse discharge requires lower input (param V)", "Reverse discharge power too low (param W)",
    "In reverse discharge mode this channel can only discharge", "Other error",
)


def error_message(system_code: int | None, charge_code: int | None, param: int = 0) -> str:
    """Port of CurveViewModel.errorInfo (codes 28/29/37/38/39 carry `param`)."""
    s, c = system_code or 0, charge_code or 0
    code = c if (s == 0 and c) else s if (s and c == 0) else 0
    if not code:
        return ERROR_MESSAGES[-1]
    if code < len(ERROR_MESSAGES):
        msg = ERROR_MESSAGES[code - 1]
        return msg.replace("param", str(param)) if "param" in msg else msg
    return f"SYS:{s} CHG:{c}"

_PORT_TO_MASK = {1: 0x01, 2: 0x02, 3: 0x04, 4: 0x08}
_MASK_TO_PORT = {v: k for k, v in _PORT_TO_MASK.items()}  # INFERRED inverse of transformMasque


class ProtocolError(ValueError):
    """Malformed frame or invalid argument."""


def port_to_mask(port: int) -> int:
    """Channel number (1-4) to wire mask. The app maps unknown ports to 1; we refuse."""
    try:
        return _PORT_TO_MASK[port]
    except KeyError:
        raise ProtocolError(f"invalid port {port!r}, expected 1-4") from None


def mask_to_port(mask: int) -> int:
    try:
        return _MASK_TO_PORT[mask]
    except KeyError:
        raise ProtocolError(f"invalid port mask {mask:#04x}") from None


def checksum(frame: bytes) -> int:
    """Sum of bytes[2 .. len-2] modulo 256 (frame includes the trailing checksum slot)."""
    return sum(frame[2:-1]) & 0xFF


def checksum_ok(frame: bytes) -> bool:
    """Port of BleDataSourceImpl.legacyChecksumOk."""
    return len(frame) >= 5 and checksum(frame) == frame[-1]


def build_frame(cmd: int, payload: bytes = b"") -> bytes:
    """Port of Cmd.base: 0F | len(payload)+2 | cmd | payload | checksum."""
    body = bytes([HEADER, len(payload) + 2, cmd]) + payload
    return body + bytes([sum(body[2:]) & 0xFF])


# --------------------------------------------------------------------------- commands
def query_status(port: int) -> bytes:
    return build_frame(CMD_QUERY_STATUS, bytes([port_to_mask(port)]))


def unlock_buttons(port: int = 1) -> bytes:
    """Command 0x06 with byte 4 = 0: clear the charger's "remote connected" button lock.

    Hardware check: the charger answers `0f 04 06 <mask> 00 <checksum>` and its buttons work again."""
    return build_frame(CMD_LOCK, bytes([port_to_mask(port), 0]))


def query_system_info(port: int) -> bytes:
    return build_frame(CMD_SYSTEM_INFO, bytes([port_to_mask(port)]))


def _mac_octets(mac: str) -> list[int]:
    parts = mac.replace("-", ":").split(":")
    if len(parts) != 6:
        raise ProtocolError(f"invalid MAC {mac!r}")
    try:
        return [int(x, 16) & 0xFF for x in parts]
    except ValueError:
        raise ProtocolError(f"invalid MAC {mac!r}") from None


def device_info(mac: str, mtu_gt_23: bool) -> bytes:
    """Port of Cmd.getDeviceInfo: identification handshake that embeds the charger's MAC
    (byte-reversed). The app sends it right after connecting (BleDataSourceImpl line ~1784).

    * mtu_gt_23=True  -> normal frame, base(0x57, 17 bytes) with MAC at payload[1..6]
      (frame[4..9]) in reverse order; standard checksum.
    * mtu_gt_23=False -> fixed 20-byte frame, MAC reversed at frame[3..8], and the
      checksum covers ALL 19 preceding bytes (including the 0x0F/0x57 header bytes).
    Whether the charger actually requires this before answering status queries is unverified.
    """
    o = _mac_octets(mac)  # o[0] is the first (most significant) octet
    if mtu_gt_23:
        payload = bytearray(17)
        for i in range(6):
            payload[6 - i] = o[i]  # payload[6]=first octet ... payload[1]=last octet
        return build_frame(CMD_DEVICE_INFO, bytes(payload))
    frame = bytearray(20)
    frame[0], frame[1] = HEADER, CMD_DEVICE_INFO
    for i in range(6):
        frame[8 - i] = o[i]  # frame[8]=first octet ... frame[3]=last octet
    frame[19] = sum(frame[:19]) & 0xFF
    return bytes(frame)


def query_basic_info(port: int, password: str = "0000") -> bytes:
    """Port of Cmd.queryChannelInfo (cmd 0x5F). The 4-digit password is sent as four
    single-digit bytes. Default '0000' is an assumption, not observed."""
    if len(password) != 4 or not password.isdigit():
        raise ProtocolError("password must be 4 digits")
    return build_frame(
        CMD_BASIC_INFO, bytes([port_to_mask(port)]) + bytes(int(c) for c in password)
    )


def stop_charge(port: int) -> bytes:
    return build_frame(CMD_STOP_CHARGE, bytes([port_to_mask(port)]))


def start_charge(
    port: int,
    chem_type: int,
    cells: int,
    mode: int,
    charge_current_ma: int,
    discharge_current_ma: int,
    discharge_voltage_mv: int,
    charge_voltage_mv: int,
    cycle_mode: int = 0,
    cycle_count: int = 0,
    trickle_ma: int = 0,
) -> bytes:
    """Port of Cmd.startCharge for the common (non-extended) devices. 16-byte payload.

    SAFETY: this is the raw wire builder with only range checks. Callers (the HA layer)
    must validate chemistry/cells/voltages against the device-reported limits.
    Currents are sent in units of 100 mA (one byte). Bytes 14/15 (high bytes of the
    currents) are only used by some models (d200nex, d750, type230) and are left 0.
    """
    for name, val, hi in (
        ("charge_current_ma", charge_current_ma, 25500),
        ("discharge_current_ma", discharge_current_ma, 25500),
        ("discharge_voltage_mv", discharge_voltage_mv, 0xFFFF),
        ("charge_voltage_mv", charge_voltage_mv, 0xFFFF),
        ("trickle_ma", trickle_ma, 0xFFFF),
        ("cells", cells, 255),
        ("chem_type", chem_type, 255),
        ("mode", mode, 255),
        ("cycle_mode", cycle_mode, 255),
        ("cycle_count", cycle_count, 255),
    ):
        if not 0 <= val <= hi:
            raise ProtocolError(f"{name}={val} out of range 0..{hi}")
    p = bytearray(16)
    p[0] = port_to_mask(port)
    p[1] = chem_type
    p[2] = cells
    p[3] = mode
    p[4] = (charge_current_ma // 100) & 0xFF
    p[5] = (discharge_current_ma // 100) & 0xFF
    p[6], p[7] = divmod(discharge_voltage_mv, 256)
    p[8], p[9] = divmod(charge_voltage_mv, 256)
    p[10] = cycle_mode
    p[11] = cycle_count
    p[12], p[13] = divmod(trickle_ma, 256)
    return build_frame(CMD_START_CHARGE, bytes(p))


# ------------------------------------------------------------------------ reassembly
class FrameAssembler:
    """Reassembles notification fragments into complete frames.

    Mirrors handleIncomingBleData: a frame starts with 0x0F, total length is byte1 + 2,
    except the device-info reply (byte1 == 0x57) which is a fixed 20 bytes.
    Bytes before a 0x0F header are discarded (resync).
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    def reset(self) -> None:
        self._buf.clear()

    def feed(self, data: bytes) -> list[bytes]:
        self._buf.extend(data)
        frames: list[bytes] = []
        while True:
            while self._buf and self._buf[0] != HEADER:
                del self._buf[0]
            if len(self._buf) < 2:
                break
            total = (
                DEVICE_INFO_FRAME_LEN
                if self._buf[1] == CMD_DEVICE_INFO
                else self._buf[1] + 2
            )
            if len(self._buf) < total:
                break
            frames.append(bytes(self._buf[:total]))
            del self._buf[:total]
        return frames


# --------------------------------------------------------------------------- parsers
def _u16(b: bytes, i: int) -> int:
    return (b[i] << 8) | b[i + 1]


@dataclass
class ChannelStatus:
    port: int
    state: int
    running: bool = False
    error: bool = False
    capacity_mah: int | None = None
    duration_s: int | None = None
    voltage_mv: int | None = None
    current_ma: int | None = None
    ext_temp: int | None = None
    int_temp: int | None = None
    resistance_mohm: int | None = None
    system_error_code: int | None = None
    charge_error_code: int | None = None
    error_param: int | None = None
    cell_voltages_mv: list[int] = field(default_factory=list)
    raw: bytes = b""

    @property
    def state_name(self) -> str:
        return STATE_NAMES.get(self.state, f"unknown({self.state})")

    @property
    def error_message(self) -> str | None:
        if not self.error:
            return None
        return error_message(self.system_error_code, self.charge_error_code, self.error_param or 0)


def parse_status(frame: bytes) -> ChannelStatus:
    """Port of BleDataSourceImpl.parseQueryStatusInfo.

    Units are INFERRED (mAh, seconds, mV, mA, deg C, mOhm); confirm on hardware.
    """
    if len(frame) < 6 or frame[0] != HEADER or frame[2] != CMD_QUERY_STATUS:
        raise ProtocolError("not a status frame")
    if not checksum_ok(frame):
        raise ProtocolError("bad checksum")
    st = ChannelStatus(port=mask_to_port(frame[3]), state=frame[4], raw=bytes(frame))
    if st.state in STATE_HAS_ERROR_BYTES:
        st.error = st.state in STATE_ERROR
        st.system_error_code = frame[5]
        st.charge_error_code = frame[6] if len(frame) > 6 else None
        st.error_param = _u16(frame, 7) if len(frame) > 9 else 0
    elif st.state != STATE_DC_MODE:
        st.running = st.state in STATE_RUNNING
        # Hardware check: an idle channel with a cell attached also reports its voltage
        # here, so the measurement block is parsed for every non-error, non-DC state.
        if len(frame) >= 17:
            st.capacity_mah = _u16(frame, 5)
            st.duration_s = _u16(frame, 7)
            v = _u16(frame, 9)
            st.voltage_mv = 0 if v == 0xFFFF else v
            c = _u16(frame, 11)
            st.current_ma = 0 if c == 0xFFFF else c
            st.ext_temp = frame[13]
            st.int_temp = frame[14]
            st.resistance_mohm = _u16(frame, 15)
    # Per-cell voltages (the app does this for channel type <= 3, i.e. Li-ion family;
    # we cannot see the type here so callers should ignore them for other chemistries).
    # Hardware check: bytes 17+ carry a constant (01 00 8e 57 ...) in every frame seen on a
    # charger with no balance leads, so they are NOT always cell voltages. Report cells only
    # while running and only when plausible (1.5-5.0 V); stop at the first implausible value.
    cells: list[int] = []
    if st.running and len(frame) > 28:
        raw_cells = [_u16(frame, i) for i in range(17, 29, 2)]
        if len(frame) > 32:
            raw_cells += [_u16(frame, i) for i in range(29, 33, 2)]
        for v in raw_cells:
            if not 1500 <= v <= 5000:
                break
            cells.append(v)
    st.cell_voltages_mv = cells
    return st


def parse_system_info(frame: bytes) -> dict[str, int | bool]:
    """Port of the 0x5A reply handler (BleDataSourceImpl.onNotify). Indices into the whole frame.

    Field names follow the app's SettingBean; units/meaning partly INFERRED (not yet seen on hardware).
    """
    if len(frame) < 19 or frame[0] != HEADER or frame[2] != CMD_SYSTEM_INFO:
        raise ProtocolError("not a system-info frame")
    if not checksum_ok(frame):
        raise ProtocolError("bad checksum")
    out: dict[str, int | bool] = {
        "recycle": frame[4],
        "time_limit_enabled": frame[5] == 1,
        "time_limit_min": _u16(frame, 6),
        "capacity_limit_enabled": frame[8] == 1,
        "capacity_limit_mah": _u16(frame, 9),
        "key_sound": frame[11],
        "system_sound": frame[12],
        "input_low_voltage": _u16(frame, 13),
        "balanced": frame[15] == 1,
        "power": frame[16],
        "temperature": frame[17],
    }
    if len(frame) > 40:
        out.update(dc_enabled=frame[36] == 1, dc_power=frame[37], dc_voltage=frame[38], dc_current=frame[39])
    if len(frame) > 43:
        out.update(end_beep=frame[40], lcd=frame[41], warning=frame[42], sleep_time=frame[43])
    return out

@dataclass
class DeviceInfo:
    """Identification reply (0x57). Layout from BleDataSourceImpl.decodeInfo; UNVERIFIED on hardware."""

    code_hex: str  # the 16-byte device code as 32 hex chars (what the app sends to its update server)
    model_code: str  # first 6 bytes, ASCII digits, e.g. "100197" for the Q200neo
    oem: str  # code chars 16..20
    hardware_version: str  # code char 27
    reserve: str  # code chars 28..30
    firmware: str  # major.minor, frame bytes 14/15 (+1 in the MTU form)


def parse_device_info(frame: bytes) -> DeviceInfo:
    """Parse a 0x57 reply: the 20-byte legacy form (byte1 == 0x57) or the 21-byte MTU form."""
    legacy = len(frame) == DEVICE_INFO_FRAME_LEN and frame[1] == CMD_DEVICE_INFO
    mtu_form = len(frame) == DEVICE_INFO_FRAME_LEN + 1 and frame[2] == CMD_DEVICE_INFO
    if frame[:1] != bytes([HEADER]) or not (legacy or mtu_form):
        raise ProtocolError("not a device-info frame")
    off = 0 if legacy else 1
    raw = frame[3 + off : 19 + off]
    code = raw.hex()
    try:
        model = raw[:6].decode("ascii")
    except UnicodeDecodeError:
        model = raw[:6].hex()
    return DeviceInfo(
        code_hex=code, model_code=model, oem=code[16:20], hardware_version=code[27:28],
        reserve=code[28:30], firmware=f"{frame[14 + off]}.{frame[15 + off]:02d}",
    )

