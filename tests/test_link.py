import asyncio

import pytest

from custom_components.skyrc_q200 import client as c
from tests.fake_charger import FakeCharger


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(c, "REPLY_TIMEOUT", 0.05)
    monkeypatch.setattr(c, "MIN_WRITE_GAP", 0.0)


def run(coro):
    return asyncio.run(coro)


def _link(keep_open: bool, unlock: bool = True):
    fake = FakeCharger()
    connects = 0

    async def connect():
        nonlocal connects
        connects += 1
        fake.connected = True
        cl = c.Q200Client(fake, "5793")
        await cl.subscribe()
        return cl

    link = c.Q200Link(connect, keep_open=keep_open, unlock=unlock)
    return fake, link, lambda: connects


def test_on_demand_connects_per_session_and_disconnects_after():
    async def go():
        fake, link, connects = _link(keep_open=False)
        async with link.session() as cl:
            assert fake.connected and not link.connected
            assert (await cl.status(1)).port == 1
        assert not fake.connected and not link.connected
        async with link.session() as cl:
            await cl.status(2)
        assert connects() == 2 and not fake.connected
    run(go())


def test_every_session_ends_with_the_unlock():
    async def go():
        for keep_open in (False, True):
            fake, link, _connects = _link(keep_open=keep_open)
            async with link.session() as cl:
                await cl.status(1)
                assert fake.locked                            # the poll locked the buttons
            assert fake.written[-1] == bytes.fromhex("0f0406010007")  # unlock is the last frame
            assert not fake.locked
            await link.close()
    run(go())


def test_unlock_can_be_turned_off_and_skipped_after_an_error():
    async def go():
        fake, link, _connects = _link(keep_open=False, unlock=False)
        async with link.session() as cl:
            await cl.status(1)
        assert fake.locked and all(w[2] != 0x06 for w in fake.written)

        fake, link, _connects = _link(keep_open=False)
        with pytest.raises(RuntimeError):
            async with link.session():
                raise RuntimeError("boom")
        assert all(w[2] != 0x06 for w in fake.written)
    run(go())


def test_unanswered_unlock_does_not_fail_the_session_or_drop_a_kept_link():
    async def go():
        fake, link, connects = _link(keep_open=True)
        fake.unlock_reply = False
        for _ in range(2):
            async with link.session() as cl:
                await cl.status(1)
        assert connects() == 1 and link.connected
    run(go())


def test_keep_open_reuses_one_connection():
    async def go():
        fake, link, connects = _link(keep_open=True)
        for port in (1, 2, 3):
            async with link.session() as cl:
                await cl.status(port)
        assert connects() == 1 and fake.connected and link.connected
        await link.close()
        assert not fake.connected and not link.connected
    run(go())


def test_error_inside_session_drops_the_connection():
    async def go():
        fake, link, connects = _link(keep_open=True)
        with pytest.raises(RuntimeError):
            async with link.session():
                raise RuntimeError("boom")
        assert not fake.connected and not link.connected
        async with link.session() as cl:
            await cl.status(1)
        assert connects() == 2
    run(go())


def test_sessions_are_serialised():
    async def go():
        _fake, link, _connects = _link(keep_open=False)
        order: list[str] = []

        async def user(name: str):
            async with link.session():
                order.append(f"{name} in")
                await asyncio.sleep(0.02)
                order.append(f"{name} out")

        await asyncio.gather(user("a"), user("b"))
        assert order in (["a in", "a out", "b in", "b out"], ["b in", "b out", "a in", "a out"])
    run(go())


def test_connect_failure_propagates_and_leaves_link_usable():
    async def go():
        attempts = 0
        fake = FakeCharger()

        async def connect():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OSError("busy")
            cl = c.Q200Client(fake, "5793")
            await cl.subscribe()
            return cl

        link = c.Q200Link(connect, keep_open=False)
        with pytest.raises(OSError):
            async with link.session():
                pass
        async with link.session() as cl:
            assert (await cl.status(1)).port == 1
    run(go())


def test_disconnect_failure_does_not_mask_result():
    async def go():
        fake, link, _connects = _link(keep_open=False)

        async def bad_disconnect():
            raise OSError("already gone")

        fake.disconnect = bad_disconnect
        async with link.session() as cl:
            assert (await cl.status(1)).port == 1
    run(go())
