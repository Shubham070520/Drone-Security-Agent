"""Pair frames with telemetry by event time (architecture §4.2, task 1.6).

Two stages:
1. **Reorder buffer**: events are held until they are `reorder_buffer_s` behind the newest event
   seen, then released in time order (EC-SYNC-04). An event older than what was already released
   is passed through at once and flagged `late` (EC-SYNC-05).
2. **Pairing**: a frame waits until every telemetry sample within `tolerance_s` after it could
   have arrived, then takes the nearest sample within tolerance (inclusive, EC-SYNC-01; ties go
   to the earlier sample, EC-SYNC-02). No sample in range -> `telemetry_missing` (EC-SYNC-03).

Telemetry is passed through as soon as it is released, for storage and drone-safety rules.
"""

import bisect
import heapq
import itertools
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.models import FrameEvent, TelemetryEvent

Event = FrameEvent | TelemetryEvent


@dataclass(frozen=True)
class SyncedFrame:
    frame: FrameEvent
    telemetry: TelemetryEvent | None
    late: bool = False

    @property
    def telemetry_missing(self) -> bool:
        return self.telemetry is None


SyncOutput = SyncedFrame | TelemetryEvent


class Synchroniser:
    def __init__(self, tolerance_s: float = 2.0, reorder_buffer_s: float = 2.0) -> None:
        self._tol = timedelta(seconds=tolerance_s)
        self._buffer = timedelta(seconds=reorder_buffer_s)
        self._heap: list[tuple[datetime, int, Event]] = []
        self._seq = itertools.count()
        self._newest: datetime | None = None
        self._released_upto: datetime | None = None
        # pairing stage: telemetry is kept per drone, so a frame only pairs with its own drone
        self._tel_times: dict[str, list[datetime]] = {}
        self._tel: dict[str, list[TelemetryEvent]] = {}
        self._pending: deque[FrameEvent] = deque()

    def push(self, event: Event) -> list[SyncOutput]:
        out: list[SyncOutput] = []
        if self._released_upto is not None and event.t < self._released_upto:
            self._pair(event, out, late=True)
            return out
        heapq.heappush(self._heap, (event.t, next(self._seq), event))
        if self._newest is None or event.t > self._newest:
            self._newest = event.t
        watermark = self._newest - self._buffer
        while self._heap and self._heap[0][0] <= watermark:
            _, _, ready = heapq.heappop(self._heap)
            self._released_upto = ready.t
            self._pair(ready, out, late=False)
        return out

    def flush(self) -> list[SyncOutput]:
        out: list[SyncOutput] = []
        while self._heap:
            _, _, ready = heapq.heappop(self._heap)
            self._released_upto = ready.t
            self._pair(ready, out, late=False)
        while self._pending:
            frame = self._pending.popleft()
            out.append(SyncedFrame(frame, self._nearest(frame)))
        return out

    # -- pairing stage -------------------------------------------------------

    def _pair(self, event: Event, out: list[SyncOutput], *, late: bool) -> None:
        if isinstance(event, TelemetryEvent):
            # Frames this sample can't pair with go out first, so output stays in time order.
            if not late:
                self._release_frames(event.t, out)
            times = self._tel_times.setdefault(event.drone_id, [])
            samples = self._tel.setdefault(event.drone_id, [])
            index = bisect.bisect_right(times, event.t)
            times.insert(index, event.t)
            samples.insert(index, event)
            out.append(event)
            return
        if late:
            out.append(SyncedFrame(event, self._nearest(event), late=True))
            return
        self._pending.append(event)
        self._release_frames(event.t, out)

    def _release_frames(self, now: datetime, out: list[SyncOutput]) -> None:
        # Strictly after the window closes, so a sample exactly at +tolerance is still seen.
        while self._pending and self._pending[0].t + self._tol < now:
            frame = self._pending.popleft()
            out.append(SyncedFrame(frame, self._nearest(frame)))
        self._prune(now)

    def _nearest(self, frame: FrameEvent) -> TelemetryEvent | None:
        times = self._tel_times.get(frame.drone_id, [])
        samples = self._tel.get(frame.drone_id, [])
        lo = bisect.bisect_left(times, frame.t - self._tol)
        hi = bisect.bisect_right(times, frame.t + self._tol)
        best: TelemetryEvent | None = None
        best_gap: timedelta | None = None
        for candidate in samples[lo:hi]:  # time-ordered, so ties keep the earlier sample
            gap = abs(candidate.t - frame.t)
            if best_gap is None or gap < best_gap:
                best, best_gap = candidate, gap
        return best

    def _prune(self, now: datetime) -> None:
        """Drop telemetry too old to pair with any frame still to come."""
        horizon = now - 2 * self._tol - 2 * self._buffer
        if self._pending:
            horizon = min(horizon, self._pending[0].t - self._tol)
        for drone_id, times in self._tel_times.items():
            cut = bisect.bisect_left(times, horizon)
            if cut:
                del times[:cut]
                del self._tel[drone_id][:cut]
