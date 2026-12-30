"""Records die de simulator bijhoudt. De veldnamen van Alarm, Calibration en DeviceEvent zijn de kolomnamen."""

from dataclasses import dataclass
from datetime import datetime


# eq=False: twee records zijn alleen gelijk als het hetzelfde object is (zie Buffer.close_record)
@dataclass(eq=False)
class Alarm:
    id: int
    code: str
    start_time: datetime
    end_time: datetime | None = None


@dataclass(eq=False)
class Calibration:
    id: int
    product: str
    start_time: datetime
    reason: str
    end_time: datetime | None = None
    attempts: int = 0
    first_time_right: bool | None = None
    scrap: int = 0


@dataclass(eq=False)
class DeviceEvent:
    id: int
    device_id: int
    code: int
    event_type: str
    start_time: datetime
    details: str
    end_time: datetime | None = None


@dataclass
class Valve:
    cycles: int = 0
    activation_s: float = 0.0
    short_circuits: int = 0
    open_circuits: int = 0


@dataclass
class Tool:
    strokes: int = 0  # persslagen sinds montage
    changes: int = 0  # HMI-teller wissel_count
