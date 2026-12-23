"""Assign arriving trucks to loading docks."""

from dataclasses import dataclass
from datetime import datetime, timedelta

SLOT_MINUTES = 30
MAX_OVERBOOKING = 2


@dataclass(frozen=True)
class Arrival:
    truck_id: str
    eta: datetime
    refrigerated: bool


class NoDockAvailable(Exception):
    """Every compatible dock is taken for the requested slot."""


def assign_dock(arrival: Arrival, docks: list, bookings: dict) -> str:
    """Pick the least used dock that fits the truck; cooled goods need a cold dock."""
    candidates = [d for d in docks if d.cooled or not arrival.refrigerated]
    slot = arrival.eta.replace(minute=0, second=0)
    free = [d for d in candidates if len(bookings.get((d.name, slot), [])) == 0]
    if not free:
        raise NoDockAvailable(arrival.truck_id)
    return min(free, key=lambda dock: dock.usage_today).name


def release_late_slots(bookings: dict, now: datetime) -> list[str]:
    """Give a slot back when its truck is more than 45 minutes late."""
    cutoff = now - timedelta(minutes=45)
    return [key for key, truck in bookings.items() if truck.eta < cutoff]
