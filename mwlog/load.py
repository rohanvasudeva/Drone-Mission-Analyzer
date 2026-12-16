"""Open the flight log and the mission plan without letting a bad file crash."""

from __future__ import annotations

import csv
import json
from datetime import datetime, timezone
from pathlib import Path

from mwlog.models import Finding, NoFlyZone, Plan, Sample, Waypoint

# Header names we accept. The assignment names come first.
COLUMN_ALIASES = {
    "timestamp": ("timestamp", "time", "datetime"),
    "drone_id": ("drone_id", "drone"),
    "latitude": ("latitude", "lat"),
    "longitude": ("longitude", "lon", "lng"),
    "altitude_m": ("altitude_m", "altitude", "alt_m", "alt"),
    "speed": ("speed",),
    "speed_unit": ("speed_unit", "speed unit", "unit"),
    "battery_pct": ("battery_pct", "battery", "battery_percent"),
    "pilot_notes": ("pilot_notes", "notes", "note"),
    "wind": ("wind_speed", "wind_mps", "wind_speed_mps", "wind"),
    "wind_unit": ("wind_unit", "wind_speed_unit"),
}

TIME_FORMATS = (
    "%d/%m/%Y %H:%M:%S",
    "%m/%d/%Y %H:%M:%S",
    "%Y/%m/%d %H:%M:%S",
    "%d-%m-%Y %H:%M:%S",
    "%Y-%m-%d %H:%M:%S",
)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def time_candidates(text: str) -> tuple[list[datetime], bool]:
    """Return possible timestamps, and whether the text was already ISO-8601."""
    raw = (text or "").strip()
    if not raw:
        return [], False
    iso_hit: list[datetime] = []
    try:
        iso_hit.append(_aware(datetime.fromisoformat(raw.replace("Z", "+00:00"))))
    except ValueError:
        pass
    found: list[datetime] = list(iso_hit)
    for fmt in TIME_FORMATS:
        try:
            found.append(_aware(datetime.strptime(raw, fmt)))
        except ValueError:
            continue
    unique: list[datetime] = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique, bool(iso_hit)


def _blank_number(text: str | None) -> tuple[float | None, str | None]:
    if text is None:
        return None, None
    raw = str(text).strip()
    if raw == "":
        return None, None
    try:
        return float(raw), None
    except ValueError:
        return None, raw


def _header_map(fieldnames: list[str] | None) -> dict[str, str]:
    lookup = {(name or "").strip().lower(): name for name in (fieldnames or [])}
    mapping: dict[str, str] = {}
    for canonical, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if alias in lookup:
                mapping[canonical] = lookup[alias]
                break
    return mapping


def load_log(path: str | Path) -> tuple[list[Sample], list[str], list[Finding], str | None]:
    """Read the CSV. A bad row is recorded; it does not stop the rest of the file."""
    findings: list[Finding] = []
    source = str(path)
    file_path = Path(path)
    if not file_path.is_file():
        return [], [], findings, f"The flight log was not found at {source}."
    try:
        handle = file_path.open(encoding="utf-8-sig", newline="")
    except OSError as exc:
        return [], [], findings, f"The flight log could not be opened ({exc})."

    samples: list[Sample] = []
    with handle:
        try:
            reader = csv.DictReader(handle, restkey="_extra")
        except csv.Error as exc:
            return [], [], findings, f"The flight log is not readable as CSV ({exc})."
        mapping = _header_map(reader.fieldnames)
        headers = [name for name in (reader.fieldnames or []) if name]
        missing = [name for name in ("timestamp", "latitude", "longitude") if name not in mapping]
        if missing:
            joined = ", ".join(missing)
            return [], headers, findings, (
                f"The flight log is missing required columns: {joined}. "
                "Takeoff, distance, and the mission checks cannot be answered."
            )
        for optional in ("altitude_m", "speed", "speed_unit", "battery_pct"):
            if optional not in mapping:
                findings.append(
                    Finding(
                        "Flagged",
                        "file header",
                        f"The log has no '{optional}' column. Questions that need it will say so.",
                    )
                )
        for line_no, row in enumerate(reader, start=2):
            try:
                samples.append(_sample_from_row(line_no, row, mapping, findings))
            except csv.Error as exc:
                findings.append(
                    Finding("Removed", f"line {line_no}", f"This row could not be read ({exc}) and was skipped.")
                )
            except Exception as exc:  # one bad row must not stop the file
                findings.append(
                    Finding("Removed", f"line {line_no}", f"This row could not be read ({exc}) and was skipped.")
                )
    if not samples:
        return [], headers, findings, "The flight log has no data rows."
    return samples, headers, findings, None


def _cell(row: dict, mapping: dict[str, str], key: str) -> str:
    column = mapping.get(key)
    if column is None:
        return ""
    value = row.get(column)
    if value is None:
        return ""
    return str(value).strip()


def _sample_from_row(line_no: int, row: dict, mapping: dict[str, str], findings: list[Finding]) -> Sample:
    if row.get("_extra"):
        findings.append(
            Finding(
                "Flagged",
                f"line {line_no}",
                "This row has more fields than the header. The extra fields were ignored.",
            )
        )
    ts_raw = _cell(row, mapping, "timestamp")
    candidates, iso_ok = time_candidates(ts_raw)
    lat, lat_err = _blank_number(_cell(row, mapping, "latitude"))
    lon, lon_err = _blank_number(_cell(row, mapping, "longitude"))
    alt_text = _cell(row, mapping, "altitude_m")
    alt, alt_err = _blank_number(alt_text)
    speed, speed_err = _blank_number(_cell(row, mapping, "speed"))
    battery, bat_err = _blank_number(_cell(row, mapping, "battery_pct"))
    wind, wind_err = _blank_number(_cell(row, mapping, "wind"))
    wind_unit = _wind_unit(_cell(row, mapping, "wind_unit"), mapping.get("wind", ""))
    sample = Sample(
        line=line_no,
        ts=candidates[0] if iso_ok and len(candidates) == 1 else None,
        ts_raw=ts_raw,
        drone=_cell(row, mapping, "drone_id"),
        lat=lat,
        lon=lon,
        alt=alt,
        speed_raw=speed,
        speed_unit=_cell(row, mapping, "speed_unit"),
        speed_mps=None,
        battery=battery,
        note=_cell(row, mapping, "pilot_notes"),
        wind_raw=wind,
        wind_unit=wind_unit,
        time_candidates=candidates,
        time_locked=bool(iso_ok and len(candidates) == 1),
        raw_alt_text=alt_text,
    )
    if lat_err or lon_err:
        sample.drop_position = True
        findings.append(
            Finding(
                "Removed",
                f"line {line_no}",
                f"The position '{lat_err or lon_err}' is not a number, so this point was left out of the path.",
            )
        )
    elif lat is None or lon is None:
        sample.drop_position = True
        findings.append(
            Finding(
                "Removed",
                f"line {line_no}",
                "Latitude or longitude is blank, so this point was left out of the path.",
            )
        )
    elif not (-90 <= lat <= 90 and -180 <= lon <= 180):
        sample.drop_position = True
        findings.append(
            Finding(
                "Removed",
                f"line {line_no}",
                f"The position {lat}, {lon} is outside the valid GPS range and was left out of the path.",
            )
        )
    if alt_err:
        sample.drop_altitude = True
        findings.append(
            Finding(
                "Removed",
                f"line {line_no}, altitude",
                f"Altitude is '{alt_err}', not a number. The altitude was ignored. The position was kept if it is valid.",
            )
        )
    if speed_err:
        sample.drop_speed = True
        findings.append(
            Finding(
                "Removed",
                f"line {line_no}, speed",
                f"Speed is '{speed_err}', not a number. That speed was ignored.",
            )
        )
    if bat_err:
        sample.drop_battery = True
        findings.append(
            Finding(
                "Removed",
                f"line {line_no}, battery",
                f"Battery is '{bat_err}', not a number. That battery reading was ignored.",
            )
        )
    if wind_err:
        findings.append(
            Finding(
                "Removed",
                f"line {line_no}, wind",
                f"Wind is '{wind_err}', not a number. That wind reading was ignored.",
            )
        )
    return sample


def _wind_unit(stated: str, column: str) -> str:
    """Use the unit written on the row, or the one implied by the column name. Never invent m/s."""
    if stated:
        return stated
    lowered = (column or "").lower()
    if "mps" in lowered or "m/s" in lowered:
        return "m/s"
    if "km" in lowered:
        return "km/h"
    if "mph" in lowered:
        return "mph"
    if "knot" in lowered or lowered.endswith("kt") or lowered.endswith("kn"):
        return "knots"
    return ""


def _number(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def load_plan(path: str | Path) -> tuple[Plan | None, list[Finding], str | None]:
    """Read the mission JSON. Missing limits stay empty so the report can say so."""
    findings: list[Finding] = []
    source = str(path)
    file_path = Path(path)
    if not file_path.is_file():
        return None, findings, f"The mission plan was not found at {source}."
    try:
        data = json.loads(file_path.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        return None, findings, f"The mission plan could not be opened ({exc})."
    except json.JSONDecodeError as exc:
        return None, findings, f"The mission plan is not valid JSON ({exc})."
    if not isinstance(data, dict):
        return None, findings, "The mission plan JSON is not an object, so the plan could not be read."

    plan = Plan(source=source)
    plan.mission_id = _text(data.get("mission_id"))
    plan.drone_id = _text(data.get("drone_id"))
    plan.date = _text(data.get("date"))
    plan.planned_altitude_m = _number(data.get("planned_altitude_m"))

    home = data.get("home") if isinstance(data.get("home"), dict) else {}
    home_lat = _number(home.get("lat"))
    home_lon = _number(home.get("lon"))
    if home_lat is None or home_lon is None:
        findings.append(
            Finding(
                "Flagged",
                "mission plan, home",
                "The plan has no usable home position. Landing 'at home' and the return-home rule cannot be fully checked.",
            )
        )
    else:
        plan.home = (home_lat, home_lon)

    rules = data.get("rules") if isinstance(data.get("rules"), dict) else {}
    if "rules" not in data:
        findings.append(
            Finding(
                "Flagged",
                "mission plan",
                "The plan has no rules block. Altitude, speed, waypoint radius, and the battery rule will be reported as not stated.",
            )
        )
    plan.max_altitude_m = _number(rules.get("max_altitude_m"))
    plan.max_speed_mps = _number(rules.get("max_speed_mps"))
    plan.waypoint_radius_m = _number(rules.get("waypoint_radius_m"))
    plan.return_home_battery_pct = _number(rules.get("return_home_battery_pct"))

    plan.waypoints = _waypoints(data.get("waypoints"), findings)
    plan.fence = _fence(data.get("geofence"), findings)
    plan.nofly = _nofly(data.get("no_fly_zones", data.get("no_fly_zone")), findings)
    return plan, findings, None


def _text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _waypoints(raw, findings: list[Finding]) -> list[Waypoint]:
    if not isinstance(raw, list):
        findings.append(Finding("Flagged", "mission plan, waypoints", "The plan has no waypoint list."))
        return []
    points: list[Waypoint] = []
    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            findings.append(Finding("Removed", f"waypoint {index}", "This waypoint is not an object and was skipped."))
            continue
        lat = _number(item.get("lat"))
        lon = _number(item.get("lon"))
        name = _text(item.get("id")) or f"WP{index}"
        if lat is None or lon is None:
            findings.append(
                Finding("Removed", f"waypoint {name}", "This waypoint has no usable latitude and longitude and was skipped.")
            )
            continue
        order = _number(item.get("order"))
        if order is None:
            order = float(index)
            findings.append(
                Finding("Flagged", f"waypoint {name}", "This waypoint has no order number. File order was used.")
            )
        points.append(Waypoint(name, int(order), lat, lon))
    points.sort(key=lambda item: (item.order, item.id))
    return points


def _fence(raw, findings: list[Finding]) -> list[tuple[float, float]]:
    points_raw = raw.get("points") if isinstance(raw, dict) else raw
    if not isinstance(points_raw, list):
        findings.append(Finding("Flagged", "mission plan, geofence", "The plan has no geofence."))
        return []
    points: list[tuple[float, float]] = []
    for index, item in enumerate(points_raw, start=1):
        if not isinstance(item, dict):
            continue
        lat = _number(item.get("lat"))
        lon = _number(item.get("lon"))
        if lat is None or lon is None:
            findings.append(
                Finding("Removed", f"geofence point {index}", "A geofence corner has no usable position and was skipped.")
            )
            continue
        points.append((lat, lon))
    if len(points) < 3:
        findings.append(
            Finding(
                "Flagged",
                "mission plan, geofence",
                "The geofence has fewer than 3 corners, so inside-or-outside cannot be checked.",
            )
        )
        return []
    return points


def _nofly(raw, findings: list[Finding]) -> list[NoFlyZone]:
    if raw is None:
        findings.append(Finding("Flagged", "mission plan, no-fly zones", "The plan has no no-fly zone list."))
        return []
    items = raw if isinstance(raw, list) else [raw]
    zones: list[NoFlyZone] = []
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        centre = item.get("center") if isinstance(item.get("center"), dict) else item
        lat = _number(centre.get("lat"))
        lon = _number(centre.get("lon"))
        radius = _number(item.get("radius_m"))
        name = _text(item.get("name")) or f"no-fly zone {index}"
        if lat is None or lon is None or radius is None:
            findings.append(
                Finding("Removed", name, "This no-fly zone is missing a centre or a radius and was skipped.")
            )
            continue
        zones.append(NoFlyZone(name, lat, lon, radius))
    return zones
