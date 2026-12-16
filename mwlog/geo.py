"""Distances and regions on the Earth's surface.

Latitude and longitude are angles, so they are converted to metres before any
comparison with a radius or a geofence. The haversine distance is the
great-circle distance on a sphere. The local x/y conversion is only used for
the geofence, and only over a few kilometres, where the ground is nearly flat.
"""

from __future__ import annotations

import math

EARTH_RADIUS_M = 6_371_000.0


def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Return the distance in metres between two GPS points."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    a = min(1.0, max(0.0, a))
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


def to_xy(lat: float, lon: float, lat0: float, lon0: float) -> tuple[float, float]:
    """Project a GPS point to metres east (x) and north (y) of a reference point."""
    x = math.radians(lon - lon0) * EARTH_RADIUS_M * math.cos(math.radians(lat0))
    y = math.radians(lat - lat0) * EARTH_RADIUS_M
    return x, y


def point_in_polygon(x: float, y: float, polygon: list[tuple[float, float]]) -> bool:
    """Even-odd test. `polygon` is a list of (x, y) metres, closed implicitly."""
    inside = False
    count = len(polygon)
    for i in range(count):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % count]
        if (y1 > y) != (y2 > y):
            x_cross = (x2 - x1) * (y - y1) / (y2 - y1) + x1
            if x < x_cross:
                inside = not inside
    return inside


def _distance_to_segment(
    px: float, py: float, ax: float, ay: float, bx: float, by: float
) -> float:
    dx = bx - ax
    dy = by - ay
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def distance_to_polygon(x: float, y: float, polygon: list[tuple[float, float]]) -> float:
    """Metres from a point to the nearest edge of a polygon."""
    count = len(polygon)
    return min(
        _distance_to_segment(
            x,
            y,
            polygon[i][0],
            polygon[i][1],
            polygon[(i + 1) % count][0],
            polygon[(i + 1) % count][1],
        )
        for i in range(count)
    )
