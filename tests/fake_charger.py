"""A fake Q200neo for tests: answers like the real charger, using frames captured from hardware.

Notifications are split into 20-byte chunks (as BLE does at MTU 23) to exercise reassembly.
"""
from __future__ import annotations

import asyncio
from typing import Any

from custom_components.skyrc_q200 import protocol as p

# Real captures (tests/test_protocol.py): port 1 charging NiMH, ports 2 and 4 idle.
RUNNING_PORT1 = bytes.fromhex("0f2255010100040014361d033f0021000001008e5700000000000000000000000001000c")
IDLE_TEMPLATE = bytes.fromhex("0f225502020000000000000000001c000001008e5700000000000000000000000001025e")


def idle_status(port: int, voltage_mv: int = 0) -> bytes:
    """Idle channel; real chargers also report the voltage of an attached pack while idle."""
    f = bytearray(IDLE_TEMPLATE)
    f[3] = p.port_to_mask(port)
    f[9:11] = voltage_mv.to_bytes(2, "big")
    f[-1] = p.checksum(f)
    return bytes(f)


def running_status(port: int) -> bytes:
    f = bytearray(RUNNING_PORT1)
    f[3] = p.port_to_mask(port)
    f[-1] = p.checksum(f)
    return bytes(f)


def basic_info(port: int, password_ok: bool, program: tuple[int, int, int, int, int] = (4, 10, 0, 8, 20)) -> bytes:
    """0x5F reply: type, cells, mode, charge/100 mA, discharge/100 mA, fw 1.05, password flag."""
    t, cells, mode, chg, dchg = program
    return p.build_frame(p.CMD_BASIC_INFO, bytes([p.port_to_mask(port), 2, t, cells, mode, chg, dchg, 1, 5, int(password_ok)]))


class FakeCharger:
    """Implements the bleak-client methods Q200Client uses."""

    def __init__(self, password: str = "5793") -> None:
        self.password = password
        self.status: dict[int, bytes] = {port: idle_status(port) for port in (1, 2, 3, 4)}
        self.written: list[bytes] = []
        self.drop: dict[int, int] = {}  # cmd -> number of requests to ignore (simulates silence)
        self.start_reply: int | None = 1  # None = never answer a start
        self.locked = False  # the charger's button lock (command 0x06)
        self.unlock_reply = True  # False = an older firmware that ignores command 0x06
        self.ignore_start: set[int] = set()  # ports that acknowledge a start but do not start
        self.connected = True
        self._cb: Any = None

    async def start_notify(self, char: str, callback: Any) -> None:
        assert char == p.CHAR_UUID
        self._cb = callback

    async def disconnect(self) -> bool:
        self.connected = False
        return True

    async def write_gatt_char(self, char: str, data: bytes, response: bool = False) -> None:
        assert char == p.CHAR_UUID and p.checksum_ok(data)
        self.written.append(bytes(data))
        cmd = data[2]
        if cmd != p.CMD_LOCK:
            self.locked = True  # measured: any frame arms the lock until 0x06 clears it
        if self.drop.get(cmd):
            self.drop[cmd] -= 1
            return
        reply = self._reply(bytes(data))
        if reply is not None:
            loop = asyncio.get_running_loop()
            for i in range(0, len(reply), 20):
                loop.call_soon(self._cb, p.CHAR_UUID, bytearray(reply[i:i + 20]))

    def _reply(self, f: bytes) -> bytes | None:
        cmd = f[2]
        if cmd == p.CMD_QUERY_STATUS:
            return self.status[p.mask_to_port(f[3])]
        if cmd == p.CMD_BASIC_INFO:
            pw = "".join(str(b) for b in f[4:8])
            return basic_info(p.mask_to_port(f[3]), pw == self.password)
        if cmd == p.CMD_LOCK:
            if not self.unlock_reply:
                return None
            self.locked = f[4] != 0
            return p.build_frame(p.CMD_LOCK, bytes([f[3], 1 if self.locked else 0]))
        if cmd == p.CMD_STOP_CHARGE:
            port = p.mask_to_port(f[3])
            self.status[port] = idle_status(port)
            return None
        if cmd == p.CMD_START_CHARGE:
            port = p.mask_to_port(f[3])
            if self.start_reply is None:
                return None
            if self.start_reply == 1 and port not in self.ignore_start:
                self.status[port] = running_status(port)
            return p.build_frame(p.CMD_START_CHARGE, bytes([f[3], self.start_reply]))
        return None
