"""Async request/reply client for the Q200neo over one GATT characteristic.

No Home Assistant imports. The caller supplies a connected bleak-style client (anything with
`start_notify`, `write_gatt_char`, `disconnect`), so tests can use a fake charger.
"""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
import logging
from typing import Any, Protocol

from . import protocol as p

_LOGGER = logging.getLogger(__name__)

REPLY_TIMEOUT = 1.5  # seconds per try
TRIES = 3  # 0x5F sometimes gets no reply while the charger is busy
MIN_WRITE_GAP = 0.2  # the app keeps >= 200 ms between writes
START_SETTLE = 1.5  # seconds before a started channel is read back; also spaces consecutive starts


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

    async def unlock_buttons(self, port: int = 1) -> bool:
        """Clear the charger's button lock (command 0x06, byte 4 = 0). Best effort: returns False without
        raising when the charger does not answer (an older firmware may not know the command).

        Any frame sent while the "remote connected" flag is armed locks the charger's buttons for about
        20 s, so this is sent last, right before the link is closed."""
        mask = p.port_to_mask(port)
        async with self._lock:
            fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
            self._waiter = (p.CMD_LOCK, mask, fut)
            try:
                await self._write(p.unlock_buttons(port))
                reply = await asyncio.wait_for(fut, REPLY_TIMEOUT)
            except asyncio.TimeoutError:
                return False
            finally:
                self._waiter = None
        return len(reply) > 4 and reply[4] == 0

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

    async def start_confirmed(self, frame: bytes) -> p.ChannelStatus:
        """Send a start frame once, wait START_SETTLE, and return the channel's status read back.

        The charger's start acknowledgement does not say whether the channel started (a busy channel
        gets none, and an ACK can come for a start that was ignored), so only the status can confirm it.
        The caller checks `.running`. Never retries the start.
        """
        port = p.mask_to_port(frame[3])
        await self.start(frame)
        await asyncio.sleep(START_SETTLE)
        return await self.status(port)


class Q200Link:
    """Connection policy for one charger. No Home Assistant imports.

    The charger accepts one Bluetooth connection, and while a client is connected its own buttons cannot
    start a charge (the firmware sets a "remote connected" flag). So by default the link connects only while
    a session is open and disconnects right after (`keep_open=False`). With `keep_open=True` one connection
    is kept between sessions.

    Any frame the charger receives can lock its buttons for about 20 s, so with `unlock=True` every session
    ends with the unlock command (0x06) before the link is closed or left open.

    Sessions are serialised: a poll and a command never use the charger at the same time.
    """

    def __init__(
        self, connect: Callable[[], Awaitable[Q200Client]], keep_open: bool = False, unlock: bool = True
    ) -> None:
        self._connect = connect
        self.keep_open = keep_open
        self.unlock = unlock
        self._client: Q200Client | None = None
        self._lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._client is not None

    def mark_disconnected(self) -> None:
        """Called when the link drops by itself (bleak's disconnected callback)."""
        self._client = None

    @asynccontextmanager
    async def session(self) -> AsyncIterator[Q200Client]:
        """Yield a connected client. Any error inside drops the connection so the next session starts clean."""
        async with self._lock:
            client = self._client
            if client is None:
                client = await self._connect()
            healthy = False
            try:
                yield client
                healthy = await self._unlock(client) if self.unlock else True
            finally:
                if self.keep_open and healthy:
                    self._client = client
                else:
                    self._client = None
                    await self._drop(client)

    async def close(self) -> None:
        async with self._lock:
            client, self._client = self._client, None
            if client is not None:
                await self._drop(client)

    @staticmethod
    async def _unlock(client: Q200Client) -> bool:
        """Send the unlock. False only when the link itself failed (an unanswered unlock is not a failure)."""
        try:
            if not await client.unlock_buttons():
                _LOGGER.debug("charger did not confirm the button unlock")
        except Exception:  # noqa: BLE001 - the session's own work already succeeded
            _LOGGER.debug("button unlock failed", exc_info=True)
            return False
        return True

    @staticmethod
    async def _drop(client: Q200Client) -> None:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001 - a failed disconnect must not hide the original error
            _LOGGER.debug("disconnect failed", exc_info=True)
