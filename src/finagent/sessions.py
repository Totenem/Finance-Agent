"""Kill zones (entry windows) and time-based exits. All clock times are New York time (DST-aware), the ICT convention."""
from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


def _hhmm(text: str) -> time:
    h, m = text.strip().split(":")
    return time(int(h), int(m))


def parse_zones(spec: str) -> list[tuple[str, time, time]]:
    """'london:02:00-05:00,ny:07:00-10:00' -> [(name, start, end), ...] (end exclusive)."""
    zones = []
    for part in (p.strip() for p in spec.split(",") if p.strip()):
        name, _, rng = part.partition(":")
        start, _, end = rng.partition("-")
        zones.append((name.strip(), _hhmm(start), _hhmm(end)))
    return zones


def parse_times(spec: str) -> list[time]:
    return [_hhmm(p) for p in spec.split(",") if p.strip()]


def flatten_in_window(start: datetime, end: datetime, times: list[time]) -> bool:
    """True if a weekday flatten time (NY clock) falls in [start, end)."""
    s, e = start.astimezone(NY), end.astimezone(NY)
    for day in {s.date(), e.date()}:
        for ft in times:
            at = datetime.combine(day, ft, tzinfo=NY)
            if at.weekday() < 5 and s <= at < e:
                return True
    return False


def kill_zone(ts: datetime, zones: list[tuple[str, time, time]]) -> str | None:
    """Name of the kill zone `ts` falls in (weekdays only, NY time), else None."""
    local = ts.astimezone(NY)
    if local.weekday() >= 5:
        return None
    now = local.time()
    for name, start, end in zones:
        if start <= now < end:
            return name
    return None
