"""Plain data objects passed between the six steps of the analysis."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Sample:
    line: int
    ts: datetime | None
    ts_raw: str
    drone: str
    lat: float | None
    lon: float | None
    alt: float | None
    speed_raw: float | None
    speed_unit: str
    speed_mps: float | None
    battery: float | None
    note: str
    wind_raw: float | None = None
    wind_unit: str = ""
    wind_mps: float | None = None
    time_candidates: list[datetime] = field(default_factory=list)
    time_locked: bool = False
    time_note: str = ""
    drop_position: bool = False
    drop_altitude: bool = False
    drop_battery: bool = False
    drop_speed: bool = False
    outside_fence: bool = False
    over_altitude: bool = False
    inside_nofly: bool = False
    raw_alt_text: str = ""


@dataclass
class Finding:
    action: str  # Fixed, Removed, or Flagged
    where: str
    text: str


@dataclass
class Waypoint:
    id: str
    order: int
    lat: float
    lon: float


@dataclass
class NoFlyZone:
    name: str
    lat: float
    lon: float
    radius_m: float


@dataclass
class Plan:
    mission_id: str | None = None
    drone_id: str | None = None
    date: str | None = None
    home: tuple[float, float] | None = None
    waypoints: list[Waypoint] = field(default_factory=list)
    fence: list[tuple[float, float]] = field(default_factory=list)
    nofly: list[NoFlyZone] = field(default_factory=list)
    max_altitude_m: float | None = None
    max_speed_mps: float | None = None
    waypoint_radius_m: float | None = None
    return_home_battery_pct: float | None = None
    planned_altitude_m: float | None = None
    source: str = ""


@dataclass
class DropEvent:
    start: datetime
    end: datetime
    from_m: float
    to_m: float
    recovered: datetime | None
    note: str


@dataclass
class FlightFacts:
    takeoff: Sample | None = None
    landing: Sample | None = None
    duration_s: float | None = None
    max_alt_sample: Sample | None = None
    battery_below_20: Sample | None = None
    top_speed_sample: Sample | None = None
    distance_m: float | None = None
    distance_gaps_omitted: int = 0
    gaps: list[tuple[datetime, datetime, float]] = field(default_factory=list)
    drops: list[DropEvent] = field(default_factory=list)
    farthest: Sample | None = None
    farthest_m: float | None = None
    notes: list[Sample] = field(default_factory=list)
    landing_home_m: float | None = None
    safe_landing: bool | None = None
    safe_detail: str = ""
    wind_text: str = ""
    flight_window_note: str = ""


@dataclass
class WaypointResult:
    waypoint: Waypoint
    closest_m: float | None = None
    closest_at: datetime | None = None
    first_hit: datetime | None = None

    @property
    def reached(self) -> bool:
        return self.first_hit is not None


@dataclass
class Span:
    start: datetime
    end: datetime
    count: int
    extreme: float
    extreme_at: datetime


@dataclass
class ZoneApproach:
    zone: NoFlyZone
    closest_m: float | None = None
    closest_at: datetime | None = None
    entered: bool = False
    entry_count: int = 0
    entry_start: datetime | None = None
    entry_end: datetime | None = None


@dataclass
class BatteryRule:
    status: str  # followed, not_followed, not_triggered, unknown
    detail: str
    crossed: Sample | None = None
    home_m: float | None = None
    waypoints_after: list[str] = field(default_factory=list)
    path_m: float | None = None
    straight_m: float | None = None
    near_home_at: datetime | None = None


@dataclass
class MissionFacts:
    waypoints: list[WaypointResult] = field(default_factory=list)
    hits_follow_order: bool | None = None
    fence_runs: list[Span] = field(default_factory=list)
    fence_status: str = "unknown"  # inside, breached, unknown, not_in_plan
    nofly: list[ZoneApproach] = field(default_factory=list)
    nofly_status: str = "unknown"
    altitude_runs: list[Span] = field(default_factory=list)
    altitude_status: str = "unknown"
    speed_runs: list[Span] = field(default_factory=list)
    speed_status: str = "unknown"
    battery: BatteryRule | None = None
    fail_sentences: list[str] = field(default_factory=list)
    hold_sentences: list[str] = field(default_factory=list)
    unknown_sentences: list[str] = field(default_factory=list)
    succeeded: bool | None = None
