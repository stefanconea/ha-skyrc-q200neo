"""Async request/reply client for the Q200neo over one GATT characteristic.

No Home Assistant imports. The caller supplies a connected bleak-style client (anything with
`start_notify`, `write_gatt_char`, `disconnect`), so tests can use a fake charger.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Protocol

from . import protocol as p

REPLY_TIMEOUT = 1.5  # seconds per try
TRIES = 3  # 0x5F sometimes gets no reply while the charger is busy
MIN_WRITE_GAP = 0.2  # the app keeps >= 200 ms between writes


class GattClient(Protocol):
    async def start_notify(self, char: str, callback: Any) -> None: ...
    async def write_gatt_char(self, char: str, data: bytes, response: bool = ...) -> None: ...
    async def disconnect(self) -> Any: ...


class ChargerError(Exception):
    """No reply or a refused command."""


@dataclass
class ChannelProgram:
    """The channel's currently configured program (0x5F basic-info reply)."""

    battery_type: int
    cells: int
    mode: int
    charge_ma: int
    discharge_ma: int
    firmware: str
    password_ok: bool


def parse_basic_info(frame: bytes) -> ChannelProgram:
    if len(frame) < 14 or frame[2] != p.CMD_BASIC_INFO:
        raise p.ProtocolError("not a basic-info frame")
    return ChannelProgram(
        battery_type=frame[5], cells=frame[6], mode=frame[7],
        charge_ma=frame[8] * 100, discharge_ma=frame[9] * 100,
        firmware=f"{frame[10]}.{frame[11]:02d}", password_ok=frame[12] == 1,
    )


class Q200Client:
    def __init__(self, gatt: GattClient, password: str) -> None:
        self._gatt = gatt
        self._password = password
        self._asm = p.FrameAssembler()
        self._lock = asyncio.Lock()
        self._waiter: tuple[int, int | None, asyncio.Future[bytes]] | None = None
        self._last_write = 0.0

    async def subscribe(self) -> None:
        await self._gatt.start_notify(p.CHAR_UUID, self._on_notify)

    async def disconnect(self) -> None:
        await self._gatt.disconnect()

    def _on_notify(self, _char: Any, data: bytearray) -> None:
        for frame in self._asm.feed(bytes(data)):
            if not p.checksum_ok(frame) or self._waiter is None:
                continue
            cmd, mask, fut = self._waiter
            if len(frame) > 3 and frame[2] == cmd and (mask is None or frame[3] == mask) and not fut.done():
                fut.set_result(frame)

    async def _write(self, frame: bytes) -> None:
        loop = asyncio.get_running_loop()
        gap = self._last_write + MIN_WRITE_GAP - loop.time()
        if gap > 0:
            await asyncio.sleep(gap)
        await self._gatt.write_gatt_char(p.CHAR_UUID, frame, response=False)
        self._last_write = loop.time()

    async def request(self, frame: bytes, cmd: int, port: int | None) -> bytes:
        """Send `frame` and return the reply for (cmd, port). Retries on silence."""
        mask = p.port_to_mask(port) if port is not None else None
        async with self._lock:
            for _ in range(TRIES):
                fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
                self._waiter = (cmd, mask, fut)
                try:
                    await self._write(frame)
                    return await asyncio.wait_for(fut, REPLY_TIMEOUT)
                except asyncio.TimeoutError:
                    continue
                finally:
                    self._waiter = None
        raise ChargerError(f"no reply to command {cmd:#04x} (port {port})")

    async def status(self, port: int) -> p.ChannelStatus:
        return p.parse_status(await self.request(p.query_status(port), p.CMD_QUERY_STATUS, port))

    async def program(self, port: int) -> ChannelProgram:
        frame = await self.request(p.query_basic_info(port, self._password), p.CMD_BASIC_INFO, port)
        return parse_basic_info(frame)

    async def system_info(self, port: int) -> dict[str, Any]:
        return p.parse_system_info(await self.request(p.query_system_info(port), p.CMD_SYSTEM_INFO, port))

    async def stop(self, port: int) -> None:
        """Stop a channel. The stop reply format is not documented, so we do not wait for one."""
        async with self._lock:
            await self._write(p.stop_charge(port))

    async def start(self, frame: bytes) -> bool | None:
        """Send a start frame built by programs.plan_start, exactly once (never retried).

        Returns True if the charger acknowledged it (reply [4] == 1), None if no reply came
        (the Q200neo reply has not been seen on hardware; check the status instead).
        Raises ChargerError if the charger refused it.
        """
        port = p.mask_to_port(frame[3])
        async with self._lock:
            fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
            self._waiter = (p.CMD_START_CHARGE, None, fut)
            try:
                await self._write(frame)
                reply = await asyncio.wait_for(fut, REPLY_TIMEOUT)
            except asyncio.TimeoutError:
                return None
            finally:
                self._waiter = None
        if len(reply) > 4 and reply[4] != 1:
            raise ChargerError(f"charger refused the start on port {port}")
        return True
