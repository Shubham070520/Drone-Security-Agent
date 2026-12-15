"""Per (entity, zone) dwell timers (architecture §4.3, task 2.2).

- A timer starts at the first sighting and extends on each sighting.
- If the zone is *watched* and the entity is absent for longer than `max_gap`, the timer closes.
- If the drone is looking elsewhere, the timer survives a gap up to `max_unobserved` (EC-DWELL-05).
- An entity seen in another zone has left: its timers elsewhere close (no combined dwell across
  zones, EC-DWELL-04).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta


@dataclass
class DwellTimer:
    entity_id: str
    zone: str
    start: datetime
    last_seen: datetime

    def seconds(self, now: datetime | None = None) -> float:
        return ((now or self.last_seen) - self.start).total_seconds()


class DwellTracker:
    def __init__(
        self, max_gap_s: float, max_unobserved_s: float, timers: list[DwellTimer] | None = None
    ) -> None:
        self._max_gap = timedelta(seconds=max_gap_s)
        self._max_unobserved = timedelta(seconds=max(max_unobserved_s, max_gap_s))
        self.timers: dict[tuple[str, str], DwellTimer] = {
            (t.entity_id, t.zone): t for t in timers or []
        }

    def observe(self, entity_id: str, zone: str, t: datetime) -> tuple[float, list[DwellTimer]]:
        """Record a sighting; returns (dwell seconds, timers closed because the entity moved)."""
        closed = [
            timer for (eid, z), timer in list(self.timers.items()) if eid == entity_id and z != zone
        ]
        for timer in closed:
            del self.timers[(timer.entity_id, timer.zone)]
        timer = self.timers.get((entity_id, zone))
        if timer is not None and t - timer.last_seen <= self._max_unobserved:
            timer.last_seen = max(timer.last_seen, t)
        else:
            timer = DwellTimer(entity_id, zone, t, t)
            self.timers[(entity_id, zone)] = timer
        return timer.seconds(), closed

    def zone_observed(self, zone: str, t: datetime, present: set[str]) -> list[DwellTimer]:
        """The drone looked at `zone` at `t`; close timers of entities absent too long."""
        closed = []
        for (eid, z), timer in list(self.timers.items()):
            if z == zone and eid not in present and t - timer.last_seen > self._max_gap:
                closed.append(timer)
                del self.timers[(eid, z)]
        return closed
