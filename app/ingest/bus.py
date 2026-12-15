"""In-process event bus (architecture §4.1, task 1.5). At scale: Kafka / Redis Streams (§13).

Each subscriber has its own bounded queue. A slow subscriber loses its oldest messages rather
than blocking the pipeline; `dropped` counts them so the client can resync. Messages carry a
monotonic `seq`, used later as the SSE `Last-Event-ID`.
"""

import asyncio
import itertools
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BusMessage:
    seq: int
    topic: str
    payload: Any


class Subscription:
    def __init__(self, bus: "EventBus", maxsize: int) -> None:
        self._bus = bus
        self.queue: asyncio.Queue[BusMessage] = asyncio.Queue(maxsize=maxsize)
        self.dropped = 0

    def _put(self, message: BusMessage) -> None:
        if self.queue.full():
            self.queue.get_nowait()
            self.dropped += 1
        self.queue.put_nowait(message)

    async def get(self) -> BusMessage:
        return await self.queue.get()

    def close(self) -> None:
        self._bus.unsubscribe(self)


class EventBus:
    def __init__(self, maxsize: int = 1000) -> None:
        self._maxsize = maxsize
        self._subscribers: set[Subscription] = set()
        self._seq = itertools.count(1)

    def subscribe(self) -> Subscription:
        sub = Subscription(self, self._maxsize)
        self._subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: Subscription) -> None:
        self._subscribers.discard(sub)

    def publish(self, topic: str, payload: Any) -> BusMessage:
        message = BusMessage(next(self._seq), topic, payload)
        for sub in list(self._subscribers):
            sub._put(message)
        return message
