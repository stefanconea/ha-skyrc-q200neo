import asyncio

import pytest

from custom_components.skyrc_q200 import client as c
from custom_components.skyrc_q200 import protocol as p
from custom_components.skyrc_q200.programs import plan_start
from tests.fake_charger import FakeCharger, running_status


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(c, "REPLY_TIMEOUT", 0.05)
    monkeypatch.setattr(c, "MIN_WRITE_GAP", 0.0)
    monkeypatch.setattr(c, "START_SETTLE", 0.0)


def run(coro):
    return asyncio.run(coro)


async def _client(fake, password="5793"):
    cl = c.Q200Client(fake, password)
    await cl.subscribe()
    return cl


def test_status_from_real_frames_with_fragmentation():
    async def go():
        fake = FakeCharger()
        fake.status[1] = running_status(1)
        cl = await _client(fake)
        s1, s2 = await cl.status(1), await cl.status(2)
        assert s1.state_name == "working" and s1.voltage_mv == 13853 and s1.current_ma == 831
        assert s2.state_name == "standby" and s2.port == 2
    run(go())


def test_program_and_password_flag():
    async def go():
        prog = await (await _client(FakeCharger())).program(1)
        assert (prog.battery_type, prog.cells, prog.charge_ma, prog.discharge_ma) == (4, 10, 800, 2000)
        assert prog.password_ok and prog.firmware == "1.05"
        assert not (await (await _client(FakeCharger(), "0000")).program(1)).password_ok
    run(go())


def test_retries_on_silence_then_gives_up():
    async def go():
        fake = FakeCharger()
        fake.drop[p.CMD_BASIC_INFO] = 2
        cl = await _client(fake)
        assert (await cl.program(3)).password_ok          # third try answers
        fake.drop[p.CMD_QUERY_STATUS] = 99
        with pytest.raises(c.ChargerError):
            await cl.status(1)
    run(go())


def test_start_sent_once_and_stop():
    async def go():
        fake = FakeCharger()
        cl = await _client(fake)
        frame = plan_start(2, "nimh", "charge", 10, 800, 2000)
        assert await cl.start(frame) is True
        assert (await cl.status(2)).running
        await cl.stop(2)
        assert (await cl.status(2)).state_name == "standby"

        fake.start_reply = None                               # silent charger: no retry, no error
        before = len(fake.written)
        assert await cl.start(frame) is None
        assert len(fake.written) == before + 1

        fake.start_reply = 0                                  # refused
        with pytest.raises(c.ChargerError):
            await cl.start(frame)
    run(go())


def test_start_confirmed_reads_the_status_back():
    async def go():
        fake = FakeCharger()
        cl = await _client(fake)
        frame = plan_start(2, "nimh", "charge", 10, 800, 2000)
        assert (await cl.start_confirmed(frame)).running

        await cl.stop(2)
        fake.ignore_start = {2}                               # ACK comes back, channel stays idle
        before = len(fake.written)
        after = await cl.start_confirmed(frame)
        assert not after.running and after.state_name == "standby"
        starts = [w for w in fake.written[before:] if w[2] == p.CMD_START_CHARGE]
        assert len(starts) == 1                               # never retried
    run(go())


def test_unlock_buttons_clears_the_lock_and_tolerates_silence():
    async def go():
        fake = FakeCharger()
        cl = await _client(fake)
        await cl.status(1)
        assert fake.locked                                    # any frame locks the buttons
        assert await cl.unlock_buttons() is True
        assert not fake.locked
        assert fake.written[-1] == bytes.fromhex("0f0406010007")

        fake.unlock_reply = False                             # firmware that ignores command 0x06
        assert await cl.unlock_buttons() is False             # no exception
    run(go())


def test_concurrent_requests_are_serialised():
    async def go():
        cl = await _client(FakeCharger())
        results = await asyncio.gather(*(cl.status(port) for port in (1, 2, 3, 4)))
        assert [r.port for r in results] == [1, 2, 3, 4]
    run(go())
