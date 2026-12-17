"""Tests for the exclusive access to the box."""
import asyncio
import threading
import time

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.airsend import box as box_module
from custom_components.airsend.box import Box, get_box
from custom_components.airsend.device import Device, TransferResult

from .conftest import ADDON_URL, DEVICES, SPURL, AiohttpClientMockResponse

UP = {"method": 1, "type": 0, "value": "UP"}
STOP = {"method": 1, "type": 0, "value": "STOP"}


def _device(hass: HomeAssistant) -> Device:
    return Device("x", DEVICES["Volet bureau"], ADDON_URL, async_get_clientsession(hass))


def test_one_lock_per_box() -> None:
    assert get_box(SPURL) is get_box("sp://token@192.168.1.50")
    assert get_box(SPURL) is not get_box("sp://token@192.168.1.51")


async def test_commands_are_sent_one_at_a_time(hass: HomeAssistant, aioclient_mock) -> None:
    active = peak = 0

    async def answer(method, url, data):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return AiohttpClientMockResponse(method, url, status=200)

    aioclient_mock.post(ADDON_URL + "airsend/transfer", side_effect=answer)
    results = await asyncio.gather(
        *(_device(hass).async_transfer(UP, f"cover.x{i}") for i in range(10))
    )
    assert results == [TransferResult.SUCCESS] * 10
    assert peak == 1


async def test_gap_between_commands(monkeypatch) -> None:
    monkeypatch.setattr(box_module, "COMMAND_GAP", 0.1)
    box = Box()
    async with box.command():
        pass
    started = time.monotonic()
    async with box.command():
        assert time.monotonic() - started >= 0.09


@pytest.mark.parametrize(
    ("note", "calls"),
    [
        (UP, 3),
        ({"method": 1, "type": 9, "value": 40}, 3),
        (STOP, 1),
        ({"method": 1, "type": 0, "value": "TOGGLE"}, 1),
        ({"method": "QUERY", "type": "STATE"}, 1),
    ],
)
async def test_only_repeatable_commands_are_retried(
    hass: HomeAssistant, aioclient_mock, note, calls
) -> None:
    aioclient_mock.post(ADDON_URL + "airsend/transfer", status=500)
    assert await _device(hass).async_transfer(note, "cover.x") is TransferResult.SERVER_ERROR
    assert aioclient_mock.call_count == calls


async def test_stop_is_not_delayed_by_retries(hass: HomeAssistant, aioclient_mock) -> None:
    sent = []

    async def answer(method, url, data):
        sent.append("STOP" if "STOP" in data else "UP")
        await asyncio.sleep(0.01)
        return AiohttpClientMockResponse(method, url, status=500)

    aioclient_mock.post(ADDON_URL + "airsend/transfer", side_effect=answer)
    device = _device(hass)
    await asyncio.gather(
        device.async_transfer(UP, "cover.x"), device.async_transfer(STOP, "cover.x")
    )
    assert sent == ["UP", "STOP"]


async def test_command_interrupts_and_waits_for_the_reading() -> None:
    box = Box()
    started = asyncio.Event()
    loop = asyncio.get_running_loop()
    order = []

    def job(stop):
        loop.call_soon_threadsafe(started.set)
        while not stop.is_set():
            time.sleep(0.005)
        time.sleep(0.05)  # restoring the radio
        order.append("restored")

    reading = asyncio.create_task(box.read(job))
    await started.wait()
    async with box.command():
        order.append("command")
    await reading
    assert order == ["restored", "command"]


async def test_cancelled_reading_keeps_the_box_until_it_is_restored() -> None:
    box = Box()
    started, done = threading.Event(), threading.Event()

    def job(stop):
        started.set()
        while not stop.is_set():
            time.sleep(0.005)
        time.sleep(0.05)
        done.set()

    reading = asyncio.create_task(box.read(job))
    while not started.is_set():
        await asyncio.sleep(0.005)
    reading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reading
    assert done.is_set() and not box.busy


async def test_order_interrupts_a_reading_but_not_the_reverse() -> None:
    box = Box()
    started = threading.Event()
    order = []

    def reading(stop):
        started.set()
        while not stop.is_set():
            time.sleep(0.005)
        order.append("interrupted")

    def command(stop):
        time.sleep(0.05)
        assert not stop.is_set()
        order.append("sent")

    first = asyncio.create_task(box.read(reading))
    while not started.is_set():
        await asyncio.sleep(0.005)
    await asyncio.gather(box.order(command, threading.Event()),
                         box.order(command, threading.Event()), first)
    assert order == ["interrupted", "sent", "sent"]


async def test_order_waits_for_the_end_of_a_one_way_command(monkeypatch) -> None:
    monkeypatch.setattr(box_module, "TWO_WAY_GAP", 0.2)
    box = Box()

    async def elapsed() -> float:
        start = time.monotonic()
        await box.order(lambda stop: None, threading.Event())
        return time.monotonic() - start

    assert await elapsed() < 0.1
    async with box.command():
        pass
    assert await elapsed() >= 0.19
    assert await elapsed() < 0.1
