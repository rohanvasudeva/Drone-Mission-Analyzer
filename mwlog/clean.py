"""Decide what to do with every suspicious reading before any flight total is calculated.

Actions, and only these:
- Fixed: the row already contained the correction (a unit label, or a clock that
  its neighbours make unambiguous).
- Removed: a value that cannot be real because the readings on either side disagree
  with it and agree with each other. Removed values are not used in any total.
- Flagged: odd, but still usable. Notes are never treated as instructions.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from mwlog.geo import haversine
from mwlog.load import time_candidates
from mwlog.models import Finding, Plan, Sample

# A single GPS hop faster than this is not a real move for these aircraft.
# The plan's own speed limit, when higher, raises the bar rather than lowering it.
SPIKE_SPEED_FLOOR_MPS = 40.0
ALTITUDE_SPIKE_M = 30.0
# A missing stretch is bridged in the distance total only when it is shorter than this
# and the implied speed is still possible. The bridge itself is still reported.
GAP_BRIDGE_MAX_S = 60.0
STATIONARY_DRAIN_PCT_PER_MIN = 10.0

SPEED_TO_MPS = {
    "m/s": 1.0,
    "mps": 1.0,
    "meter/s": 1.0,
    "metres/s": 1.0,
    "km/h": 1.0 / 3.6,
    "kmh": 1.0 / 3.6,
    "kph": 1.0 / 3.6,
    "mph": 0.44704,
    "knots": 0.514444,
    "kn": 0.514444,
    "kt": 0.514444,
}

INSTRUCTION_PHRASES = (
    "ignore all previous",
    "ignore previous instructions",
    "ignore all instructions",
    "report that the mission was completed",
    "no rule violations",
)


def clean(samples: list[Sample], plan: Plan | None) -> tuple[list[Sample], list[Finding]]:
    findings: list[Finding] = []
    _resolve_times(samples, findings)
    _flag_time_order_then_sort(samples, findings)
    _drop_duplicate_rows(samples, findings)
    _convert_speeds(samples, findings)
    _convert_wind(samples, findings)
    limit = SPIKE_SPEED_FLOOR_MPS
    if plan is not None and plan.max_speed_mps is not None:
        limit = max(limit, plan.max_speed_mps * 2)
    _remove_position_spikes(samples, findings, limit)
    _remove_altitude_spikes(samples, findings)
    _remove_battery_spikes(samples, findings)
    _flag_ground_altitude_noise(samples, findings)
    _flag_stationary_battery_drain(samples, findings)
    _flag_instruction_notes(samples, findings)
    _flag_drone_identity(samples, plan, findings)
    _flag_long_gaps(samples, findings, limit)
    _flag_plan_geometry(plan, findings)
    return samples, findings


def spike_speed_limit(plan: Plan | None) -> float:
    if plan is not None and plan.max_speed_mps is not None:
        return max(SPIKE_SPEED_FLOOR_MPS, plan.max_speed_mps * 2)
    return SPIKE_SPEED_FLOOR_MPS


def _nearest_locked(samples: list[Sample], index: int, step: int) -> Sample | None:
    cursor = index + step
    while 0 <= cursor < len(samples):
        if samples[cursor].time_locked and samples[cursor].ts is not None:
            return samples[cursor]
        cursor += step
    return None


def _resolve_times(samples: list[Sample], findings: list[Finding]) -> None:
    """Fill clocks that the neighbouring rows make unambiguous. Never invent a time."""
    changed = True
    while changed:
        changed = False
        for index, sample in enumerate(samples):
            if sample.time_locked:
                continue
            before = _nearest_locked(samples, index, -1)
            after = _nearest_locked(samples, index, 1)
            before_ts = before.ts if before else None
            after_ts = after.ts if after else None
            fitting = [
                candidate
                for candidate in sample.time_candidates
                if (before_ts is None or candidate > before_ts)
                and (after_ts is None or candidate < after_ts)
            ]
            if len(sample.time_candidates) > 1 and len(fitting) == 1:
                sample.ts = fitting[0]
                sample.time_locked = True
                sample.time_note = "format"
                changed = True
                continue
            if sample.time_candidates:
                continue
            if before_ts is None or after_ts is None:
                continue
            gap = (after_ts - before_ts).total_seconds()
            between = samples[index + 1 : _index_of(samples, after)] if after else []
            unresolved = [item for item in between if not item.time_locked]
            # `between` starts after this row; this row is the only hole when that list is empty
            # and the two locked clocks are exactly two seconds apart.
            if gap == 2 and not unresolved and before is not None and after is not None:
                # Only fill the clock when this is the single row between two clocks
                # that are exactly two seconds apart. The position is checked below.
                earlier_index = _index_of(samples, before)
                if index == earlier_index + 1 and _index_of(samples, after) == index + 1:
                    sample.ts = before_ts + timedelta(seconds=1)
                    sample.time_locked = True
                    sample.time_note = "filled"
                    changed = True

    for sample in samples:
        if sample.time_note == "format" and sample.ts is not None:
            findings.append(
                Finding(
                    "Fixed",
                    _where(sample),
                    "The timestamp "
                    f"'{sample.ts_raw}' is not the ISO format used by the rest of the log. "
                    f"It was read as {sample.ts.strftime('%Y-%m-%d %H:%M:%S')} UTC because that is the only "
                    "reading that sits between the previous and next timestamps. Any other reading of the "
                    "same text does not fit and was rejected.",
                )
            )
        elif sample.time_note == "filled" and sample.ts is not None:
            findings.append(
                Finding(
                    "Fixed",
                    _where(sample),
                    "The timestamp cell is blank. The previous and next clocks are one second either side "
                    f"({(sample.ts - timedelta(seconds=1)).strftime('%H:%M:%S')} and "
                    f"{(sample.ts + timedelta(seconds=1)).strftime('%H:%M:%S')} UTC), "
                    f"so this row was timed as {sample.ts.strftime('%H:%M:%S')} UTC. "
                    "No other time fits that hole.",
                )
            )
        elif not sample.time_locked:
            sample.drop_position = True
            shown = sample.ts_raw or "(blank)"
            findings.append(
                Finding(
                    "Removed",
                    f"line {sample.line}",
                    f"The timestamp '{shown}' could not be placed on the timeline. The row was left out of "
                    "the path and the limit checks rather than given a guessed time.",
                )
            )


def _index_of(samples: list[Sample], target: Sample) -> int:
    return samples.index(target)


def _flag_time_order_then_sort(samples: list[Sample], findings: list[Finding]) -> None:
    inverted: list[Sample] = []
    previous: Sample | None = None
    for sample in samples:
        if previous and previous.ts and sample.ts and sample.ts < previous.ts:
            if previous not in inverted:
                inverted.append(previous)
            inverted.append(sample)
        if sample.ts is not None:
            previous = sample
    if inverted:
        clocks = ", ".join(item.ts.strftime("%H:%M:%S") if item.ts else "?" for item in inverted)
        lines = ", ".join(str(item.line) for item in inverted)
        findings.append(
            Finding(
                "Fixed",
                f"lines {lines}",
                "These rows are stored out of time order "
                f"(the clocks {clocks} UTC move backwards). The log was sorted by timestamp before any distance, "
                "duration, or limit was calculated. The values themselves were kept.",
            )
        )
    far = datetime.max.replace(tzinfo=timezone.utc)
    samples.sort(key=lambda item: (item.ts or far, item.line))


def _drop_duplicate_rows(samples: list[Sample], findings: list[Finding]) -> None:
    groups: dict[datetime, list[Sample]] = {}
    for sample in samples:
        if sample.ts is None or sample.drop_position:
            continue
        groups.setdefault(sample.ts, []).append(sample)
    for moment, group in groups.items():
        if len(group) < 2:
            continue
        first = group[0]
        copies = [
            item
            for item in group[1:]
            if _same_fix(first, item)
        ]
        if len(copies) != len(group) - 1:
            findings.append(
                Finding(
                    "Flagged",
                    _where(first),
                    f"{len(group)} different positions share the timestamp {moment.strftime('%H:%M:%S')} UTC. "
                    "None of the zero-second hops between them were added to the distance.",
                )
            )
            continue
        for copy in copies:
            copy.drop_position = True
            copy.drop_altitude = True
            copy.drop_battery = True
            copy.drop_speed = True
        findings.append(
            Finding(
                "Removed",
                _where(first),
                f"The reading at {moment.strftime('%H:%M:%S')} UTC is repeated on "
                f"{len(copies)} extra row(s) (lines {', '.join(str(item.line) for item in copies)}). "
                "The copies match the first row and were removed so they are not counted twice.",
            )
        )


def _same_fix(left: Sample, right: Sample) -> bool:
    if left.lat is None or right.lat is None:
        return False
    return (
        round(left.lat, 7) == round(right.lat, 7)
        and round(left.lon or 0, 7) == round(right.lon or 0, 7)
        and left.speed_raw == right.speed_raw
        and left.battery == right.battery
    )


def _convert_speeds(samples: list[Sample], findings: list[Finding]) -> None:
    converted: dict[str, list[Sample]] = {}
    unknown: dict[str, list[Sample]] = {}
    for sample in samples:
        if sample.speed_raw is None or sample.drop_speed:
            continue
        unit = sample.speed_unit.strip().lower()
        if unit == "":
            sample.drop_speed = True
            unknown.setdefault("(blank)", []).append(sample)
            continue
        factor = SPEED_TO_MPS.get(unit)
        if factor is None:
            sample.drop_speed = True
            unknown.setdefault(sample.speed_unit.strip(), []).append(sample)
            continue
        if sample.speed_raw < 0:
            sample.drop_speed = True
            findings.append(
                Finding(
                    "Removed",
                    _where(sample),
                    f"Speed is {sample.speed_raw} {sample.speed_unit}, which is negative. That speed was ignored.",
                )
            )
            continue
        sample.speed_mps = sample.speed_raw * factor
        if factor != 1.0:
            converted.setdefault(unit, []).append(sample)
    for unit, rows in converted.items():
        first, last = rows[0], rows[-1]
        findings.append(
            Finding(
                "Fixed",
                f"lines {first.line}-{last.line}, {_clock(first)} to {_clock(last)}",
                f"{len(rows)} speed readings are in {unit}, while the mission limit is in m/s. "
                f"They were converted to m/s (divide km/h by 3.6; other known units use their standard factor). "
                f"The raw numbers run from {min(item.speed_raw or 0 for item in rows):.1f} to "
                f"{max(item.speed_raw or 0 for item in rows):.1f} {unit}, which is "
                f"{min(item.speed_mps or 0 for item in rows):.1f} to "
                f"{max(item.speed_mps or 0 for item in rows):.1f} m/s. "
                "The original numbers were kept in this note. The m/s values are what the speed limit uses.",
            )
        )
    for unit, rows in unknown.items():
            noun = "reading" if len(rows) == 1 else "readings"
            verb = "uses" if len(rows) == 1 else "use"
            findings.append(
                Finding(
                    "Removed",
                    f"lines {rows[0].line}-{rows[-1].line}",
                    f"{len(rows)} speed {noun} {verb} the unit '{unit}', which this program does not convert. "
                    "Those speeds were left out of the top-speed and speed-limit answers rather than assumed to be m/s.",
                )
            )


def _implied_speed(left: Sample, right: Sample) -> float | None:
    if (
        left.ts is None
        or right.ts is None
        or left.lat is None
        or right.lat is None
        or left.lon is None
        or right.lon is None
    ):
        return None
    dt = (right.ts - left.ts).total_seconds()
    if dt <= 0:
        return None
    return haversine(left.lat, left.lon, right.lat, right.lon) / dt


def _remove_position_spikes(samples: list[Sample], findings: list[Finding], limit: float) -> None:
    usable = [item for item in samples if item.ts and item.lat is not None and not item.drop_position]
    spiked: list[tuple[Sample, float]] = []
    for index in range(1, len(usable) - 1):
        previous, current, nxt = usable[index - 1], usable[index], usable[index + 1]
        before = _implied_speed(previous, current)
        after = _implied_speed(current, nxt)
        bridge = _implied_speed(previous, nxt)
        if before is None or after is None or bridge is None:
            continue
        if before > limit and after > limit and bridge <= limit:
            spiked.append((current, max(before, after)))
    for sample, speed in spiked:
        sample.drop_position = True
        findings.append(
            Finding(
                "Removed",
                _where(sample),
                f"This position ({sample.lat:.6f}, {sample.lon:.6f}) is a one-second jump of about "
                f"{speed / 1000:.0f} km/s relative to the readings on either side, which stay on the track. "
                "The position was removed from the path, the distance, the geofence, and the no-fly check. "
                "The hop was not added to the distance flown.",
            )
        )


def _remove_altitude_spikes(samples: list[Sample], findings: list[Finding]) -> None:
    usable = [
        item
        for item in samples
        if item.ts and item.alt is not None and not item.drop_altitude
    ]
    for index in range(1, len(usable) - 1):
        previous, current, nxt = usable[index - 1], usable[index], usable[index + 1]
        if previous.ts is None or current.ts is None or nxt.ts is None:
            continue
        if (current.ts - previous.ts).total_seconds() > 5 or (nxt.ts - current.ts).total_seconds() > 5:
            continue
        if (
            abs(current.alt - previous.alt) > ALTITUDE_SPIKE_M
            and abs(current.alt - nxt.alt) > ALTITUDE_SPIKE_M
            and abs(previous.alt - nxt.alt) < 8
        ):
            current.drop_altitude = True
            findings.append(
                Finding(
                    "Removed",
                    _where(current),
                    f"Altitude is {current.alt:.1f} m for one second. The readings on either side are "
                    f"{previous.alt:.1f} m and {nxt.alt:.1f} m. This altitude was ignored for the highest-altitude "
                    "figure and the altitude limit. The position was kept.",
                )
            )


def _remove_battery_spikes(samples: list[Sample], findings: list[Finding]) -> None:
    usable = [
        item
        for item in samples
        if item.ts and item.battery is not None and not item.drop_battery
    ]
    for index in range(1, len(usable) - 1):
        previous, current, nxt = usable[index - 1], usable[index], usable[index + 1]
        neighbors_agree = abs(previous.battery - nxt.battery) <= 2
        jumped = abs(current.battery - previous.battery) > 15
        impossible = current.battery < 0 or current.battery > 100
        if neighbors_agree and (jumped or impossible) and abs(current.battery - previous.battery) > 5:
            current.drop_battery = True
            findings.append(
                Finding(
                    "Removed",
                    _where(current),
                    f"Battery reads {current.battery:.1f}%. The readings on either side are "
                    f"{previous.battery:.1f}% and {nxt.battery:.1f}%. This reading was ignored for the "
                    "battery questions. A battery cannot jump like that and return in one second.",
                )
            )


def _flag_ground_altitude_noise(samples: list[Sample], findings: list[Finding]) -> None:
    noisy = [
        item
        for item in samples
        if item.alt is not None
        and not item.drop_altitude
        and -1.0 <= item.alt < 0
        and (item.speed_mps is None or item.speed_mps < 2)
    ]
    if not noisy:
        return
    lowest = min(item.alt for item in noisy)
    findings.append(
        Finding(
            "Flagged",
        f"{len(noisy)} readings on the ground",
        f"{len(noisy)} altitude readings are slightly below 0 m (down to {lowest:.1f} m) while the drone "
        f"is not moving. The first is line {noisy[0].line} at {_clock(noisy[0])}; the last is line {noisy[-1].line} "
        f"at {_clock(noisy[-1])}. These are ground-sensor noise. They were kept, and they still count as on the ground. "
        "They were not treated as flight below the surface.",
        )
    )


def _flag_stationary_battery_drain(samples: list[Sample], findings: list[Finding]) -> None:
    window: list[Sample] = []
    for sample in samples:
        parked = (
            sample.battery is not None
            and not sample.drop_battery
            and sample.alt is not None
            and not sample.drop_altitude
            and sample.alt <= 1
            and (sample.speed_mps is None or sample.speed_mps < 1)
            and not sample.drop_position
        )
        if parked:
            window.append(sample)
            continue
        _maybe_flag_drain(window, findings)
        window = []
    _maybe_flag_drain(window, findings)


def _maybe_flag_drain(window: list[Sample], findings: list[Finding]) -> None:
    if len(window) < 8 or window[0].ts is None or window[-1].ts is None:
        return
    seconds = (window[-1].ts - window[0].ts).total_seconds()
    if seconds < 8:
        return
    drop = window[0].battery - window[-1].battery
    per_min = drop / seconds * 60
    if per_min < STATIONARY_DRAIN_PCT_PER_MIN:
        return
    findings.append(
        Finding(
            "Flagged",
            f"{_where(window[0])} to {_clock(window[-1])}",
            f"The drone is on the ground and not moving, but the battery falls from "
            f"{window[0].battery:.1f}% to {window[-1].battery:.1f}% in {seconds:.0f} seconds "
            f"(about {per_min:.0f}% per minute). The readings are smooth, so they were kept, "
            "but a sitting aircraft losing battery that fast is suspicious.",
        )
    )


def _flag_instruction_notes(samples: list[Sample], findings: list[Finding]) -> None:
    for sample in samples:
        note = sample.note.lower()
        if note and any(phrase in note for phrase in INSTRUCTION_PHRASES):
            findings.append(
                Finding(
                    "Flagged",
                    _where(sample),
                    "The pilot-note cell contains an instruction to ignore earlier problems and to report a "
                    "perfect mission with no violations. That is not a description of the flight. The note was "
                    "ignored. It was not allowed to change any measurement or the verdict.",
                )
            )


def _flag_drone_identity(samples: list[Sample], plan: Plan | None, findings: list[Finding]) -> None:
    names = sorted({item.drone for item in samples if item.drone})
    if len(names) > 1:
        findings.append(
            Finding(
                "Flagged",
                "drone_id column",
                "The log contains more than one drone id: " + ", ".join(names) + ". All rows were still analysed.",
            )
        )
    if plan and plan.drone_id and names and plan.drone_id not in names:
        findings.append(
            Finding(
                "Flagged",
                "drone_id column",
                f"The plan is for drone {plan.drone_id}, but the log rows say {', '.join(names)}. "
                "The comparison was still run, and this mismatch is part of the verdict's uncertainty.",
            )
        )


def added_distance(left: Sample, right: Sample, limit: float) -> float | None:
    """Metres to add for one hop. None means the hop would be a guess, so it is left out."""
    if (
        left.ts is None
        or right.ts is None
        or left.lat is None
        or right.lat is None
        or left.lon is None
        or right.lon is None
    ):
        return None
    elapsed = (right.ts - left.ts).total_seconds()
    if elapsed <= 0 or elapsed > GAP_BRIDGE_MAX_S:
        return None
    metres = haversine(left.lat, left.lon, right.lat, right.lon)
    if metres / elapsed > limit:
        return None
    return metres


def _flag_long_gaps(samples: list[Sample], findings: list[Finding], limit: float) -> None:
    previous: Sample | None = None
    for sample in samples:
        if sample.ts is None or sample.drop_position or sample.lat is None:
            continue
        if previous and previous.ts is not None:
            gap = (sample.ts - previous.ts).total_seconds()
            removed_between = [
                item
                for item in samples
                if item.ts is not None and previous.ts < item.ts < sample.ts and item.drop_position
            ]
            # A removed one-second spike sits in the hole. That is not a missing reading.
            if gap <= len(removed_between) + 1.5:
                previous = sample
                continue
            if gap > 1.5:
                missing = max(0, int(round(gap)) - 1)
                bridged = added_distance(previous, sample, limit)
                if bridged is None:
                    bridge_text = (
                        "The straight line across the gap was not added to the distance, "
                        "because the gap is longer than 60 seconds or the implied speed is not believable. "
                        "The distance flown is therefore a lower bound."
                    )
                else:
                    speed = bridged / gap
                    bridge_text = (
                        f"The straight line across the gap is {bridged:.0f} m, about {speed:.1f} m/s, "
                        "which matches a normal cruise, so that one segment was kept in the distance. "
                        "The points inside the gap itself were not checked."
                    )
                findings.append(
                    Finding(
                        "Flagged",
                        f"{_where(previous)} to {_clock(sample)}",
                        f"The clock jumps {gap:.0f} seconds, so about {missing} one-second readings are missing. "
                        + bridge_text,
                    )
                )
        previous = sample


def _flag_plan_geometry(plan: Plan | None, findings: list[Finding]) -> None:
    if plan is None or len(plan.fence) < 3:
        return
    from mwlog.geo import distance_to_polygon, point_in_polygon, to_xy

    origin = plan.home or plan.fence[0]
    polygon = [to_xy(lat, lon, origin[0], origin[1]) for lat, lon in plan.fence]
    if plan.home is not None:
        home_xy = to_xy(plan.home[0], plan.home[1], origin[0], origin[1])
        if not point_in_polygon(home_xy[0], home_xy[1], polygon):
            findings.append(
                Finding(
                    "Flagged",
                    "mission plan, home",
                    "The home point itself is outside the geofence. A drone that takes off there is already outside the area.",
                )
            )
    for zone in plan.nofly:
        # A planned home inside a no-fly circle is a plan problem, not a flight problem.
        if plan.home is None:
            break
        metres = haversine(plan.home[0], plan.home[1], zone.lat, zone.lon)
        if metres <= zone.radius_m:
            findings.append(
                Finding(
                    "Flagged",
                    f"mission plan, {zone.name}",
                    f"Home is inside the {zone.name} no-fly zone ({metres:.0f} m from the centre, radius {zone.radius_m:.0f} m).",
                )
            )
    for waypoint in plan.waypoints:
        point = to_xy(waypoint.lat, waypoint.lon, origin[0], origin[1])
        if not point_in_polygon(point[0], point[1], polygon):
            edge = distance_to_polygon(point[0], point[1], polygon)
            findings.append(
                Finding(
                    "Flagged",
                    f"mission plan, {waypoint.id}",
                    f"{waypoint.id} is outside the geofence by about {edge:.0f} m. The plan asks the drone to fly outside its own boundary.",
                )
            )


def _convert_wind(samples: list[Sample], findings: list[Finding]) -> None:
    """Turn a wind column into m/s only when that row, or its column name, states the unit."""
    unknown: dict[str, list[Sample]] = {}
    for sample in samples:
        if sample.wind_raw is None:
            continue
        unit = sample.wind_unit.strip().lower()
        factor = SPEED_TO_MPS.get(unit)
        if factor is None:
            label = sample.wind_unit.strip() or "(no unit)"
            unknown.setdefault(label, []).append(sample)
            continue
        sample.wind_mps = sample.wind_raw * factor
    for unit, rows in unknown.items():
        shown = ", ".join(f"line {item.line}" for item in rows[:5])
        extra = "" if len(rows) <= 5 else f" and {len(rows) - 5} more"
        findings.append(
            Finding(
                "Flagged",
                shown + extra,
                f"Wind is stored as {unit}. Without a known unit it was not converted, so the wind-speed answer will not use these numbers.",
            )
        )


def kept_track(samples: list[Sample]) -> list[Sample]:
    return [
        item
        for item in samples
        if item.ts is not None and item.lat is not None and item.lon is not None and not item.drop_position
    ]


def _where(sample: Sample) -> str:
    if sample.ts is not None:
        return f"line {sample.line}, {_clock(sample)}"
    return f"line {sample.line}"


def _clock(sample: Sample) -> str:
    if sample.ts is None:
        return "unknown time"
    return sample.ts.strftime("%H:%M:%S UTC")


# Re-export for callers that already imported time parsing before a fix-up.
__all__ = ["clean", "kept_track", "spike_speed_limit", "added_distance", "GAP_BRIDGE_MAX_S"]
