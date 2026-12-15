"""Simulated event-time clock and replay controller (architecture §4.1, §8; task 1.4).

Events are released in event-time order. Speed only changes how long we *wait* between events,
never what is emitted, so a replay at any speed produces the same results (invariant I3).
"""

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any

from app.models import FrameEvent, TelemetryEvent

Event = FrameEvent | TelemetryEvent
Sleep = Callable[[float], Awaitable[Any]]
Emit = Callable[[Event], Any]


class ReplayStatus(StrEnum):
    COMPLETED = "completed"
    STOPPED = "stopped"


class ReplayController:
    """Plays events with pause / resume / speed change / stop (EC-CLK-02..04).

    `speed` is event-seconds per real second (10 = ten times faster). `None` or <= 0 = instant.
    `max_real_wait_s` caps a single wait so long quiet stretches don't stall a demo.
    """

    TICK_S = 0.1  # real seconds between checks for pause/stop/speed changes while waiting
    YIELD_EVERY = 25  # instant replays yield to the event loop this often

    def __init__(
        self,
        speed: float | None = None,
        *,
        sleep: Sleep = asyncio.sleep,
        max_real_wait_s: float | None = 5.0,
    ) -> None:
        self._speed = speed if speed and speed > 0 else None
        self._sleep = sleep
        self._max_real_wait_s = max_real_wait_s
        self._running = asyncio.Event()
        self._running.set()
        self._stopped = False
        self.current_time: datetime | None = None
        self.emitted = 0

    @property
    def speed(self) -> float | None:
        return self._speed

    @property
    def paused(self) -> bool:
        return not self._running.is_set()

    def set_speed(self, speed: float | None) -> None:
        self._speed = speed if speed and speed > 0 else None

    def pause(self) -> None:
        self._running.clear()

    def resume(self) -> None:
        self._running.set()

    def stop(self) -> None:
        self._stopped = True
        self._running.set()  # wake a paused replay so it can exit

    async def replay(self, events: Sequence[Event], emit: Emit) -> ReplayStatus:
        previous: datetime | None = None
        for event in events:
            await self._running.wait()
            if self._stopped:
                return ReplayStatus.STOPPED
            if previous is not None:
                await self._wait((event.t - previous).total_seconds())
                if self._stopped:
                    return ReplayStatus.STOPPED
            self.current_time = event.t
            result = emit(event)
            if inspect.isawaitable(result):
                await result
            self.emitted += 1
            previous = event.t
            if self._speed is None and self.emitted % self.YIELD_EVERY == 0:
                await asyncio.sleep(0)  # instant replay: let the server serve other requests
        return ReplayStatus.COMPLETED

    async def _wait(self, event_seconds: float) -> None:
        remaining = max(event_seconds, 0.0)  # event-seconds still to wait
        real_budget = self._max_real_wait_s
        while remaining > 1e-9 and not self._stopped:
            await self._running.wait()
            speed = self._speed  # read once: may change while we sleep
            if self._stopped or speed is None:
                return
            real_step = min(self.TICK_S, remaining / speed)
            if real_budget is not None:
                if real_budget <= 1e-9:
                    return
                real_step = min(real_step, real_budget)
                real_budget -= real_step
            await self._sleep(real_step)
            remaining -= real_step * speed
