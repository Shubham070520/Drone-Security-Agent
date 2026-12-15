import asyncio
from datetime import datetime

from app.ingest.bus import EventBus
from app.ingest.clock import ReplayController, ReplayStatus
from tests.conftest import frame_at


class FakeSleep:
    def __init__(self) -> None:
        self.total = 0.0
        self.calls = 0

    async def __call__(self, seconds: float) -> None:
        self.total += seconds
        self.calls += 1
        await asyncio.sleep(0)


def _events(t0: datetime, offsets: list[float]):
    return [frame_at(t0, s, frame_id=i + 1) for i, s in enumerate(offsets)]


async def test_instant_replay_emits_in_order_without_waiting(t0: datetime) -> None:
    sleep = FakeSleep()
    seen: list[int] = []
    status = await ReplayController(None, sleep=sleep).replay(
        _events(t0, [0, 60, 3600]), lambda e: seen.append(e.frame_id)
    )
    assert status is ReplayStatus.COMPLETED
    assert seen == [1, 2, 3]
    assert sleep.calls == 0


async def test_speed_scales_waits_and_long_gaps_are_capped(t0: datetime) -> None:
    sleep = FakeSleep()
    await ReplayController(10, sleep=sleep).replay(_events(t0, [0, 10, 20]), lambda e: None)
    assert abs(sleep.total - 2.0) < 1e-9

    capped = FakeSleep()
    await ReplayController(1, sleep=capped, max_real_wait_s=5).replay(
        _events(t0, [0, 3600]), lambda e: None
    )
    assert abs(capped.total - 5.0) < 1e-6


async def test_ec_clk_02_pause_and_resume(t0: datetime) -> None:
    controller = ReplayController(None)
    controller.pause()
    seen: list[int] = []
    task = asyncio.create_task(controller.replay(_events(t0, [0, 1, 2]), lambda e: seen.append(1)))
    for _ in range(5):
        await asyncio.sleep(0)
    assert seen == [] and controller.paused
    controller.resume()
    assert await task is ReplayStatus.COMPLETED
    assert len(seen) == 3


async def test_ec_clk_03_speed_change_mid_run(t0: datetime) -> None:
    controller: ReplayController

    class Speedup(FakeSleep):
        async def __call__(self, seconds: float) -> None:
            await super().__call__(seconds)
            controller.set_speed(None)  # switch to instant after the first tick

    sleep = Speedup()
    controller = ReplayController(1, sleep=sleep, max_real_wait_s=None)
    status = await controller.replay(_events(t0, [0, 600, 1200]), lambda e: None)
    assert status is ReplayStatus.COMPLETED
    assert sleep.calls == 1


async def test_ec_clk_04_stop_mid_run(t0: datetime) -> None:
    controller = ReplayController(None)
    seen: list[int] = []

    def emit(event) -> None:
        seen.append(event.frame_id)
        if len(seen) == 2:
            controller.stop()

    assert await controller.replay(_events(t0, [0, 1, 2, 3]), emit) is ReplayStatus.STOPPED
    assert seen == [1, 2]


async def test_bus_fans_out_and_drops_oldest_for_slow_subscribers() -> None:
    bus = EventBus(maxsize=2)
    fast, slow = bus.subscribe(), bus.subscribe()
    first = bus.publish("log", "a")
    assert (await fast.get()).payload == "a"
    bus.publish("log", "b")
    bus.publish("log", "c")
    assert slow.dropped == 1
    assert [(await slow.get()).payload for _ in range(2)] == ["b", "c"]
    second = bus.publish("log", "d")
    assert second.seq > first.seq
    await slow.get()
    slow.close()
    bus.publish("log", "e")
    assert slow.queue.empty()
