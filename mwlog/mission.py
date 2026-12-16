"""Compare the cleaned track with the mission plan. Limits come from the plan, not from this flight."""

from __future__ import annotations

import re

from mwlog.clean import added_distance, kept_track, spike_speed_limit
from mwlog.flight import GROUND_M, in_flight
from mwlog.geo import distance_to_polygon, haversine, point_in_polygon, to_xy
from mwlog.models import (
    BatteryRule,
    Finding,
    FlightFacts,
    MissionFacts,
    Plan,
    Sample,
    Span,
    WaypointResult,
    ZoneApproach,
)

NOTE_WAYPOINT = re.compile(r"passed\s+(WP\s*\d+)", re.IGNORECASE)


def compare(samples: list[Sample], facts: FlightFacts, plan: Plan | None) -> tuple[MissionFacts, list[Finding]]:
    mission = MissionFacts()
    findings: list[Finding] = []
    if plan is None:
        mission.unknown_sentences.append("The mission plan could not be read, so none of the plan checks can be answered.")
        mission.succeeded = None
        return mission, findings

    track = [item for item in kept_track(samples) if in_flight(item, facts)]
    if not track:
        mission.unknown_sentences.append("There is no usable track, so the plan cannot be compared with a flight.")
        mission.succeeded = None
        return mission, findings

    mission.waypoints = _waypoints(track, plan)
    mission.hits_follow_order = _hits_follow_order(mission.waypoints)
    findings.extend(_note_against_track(samples, mission))

    mission.fence_runs, mission.fence_status = _geofence(track, plan)
    mission.nofly, mission.nofly_status = _nofly(track, plan)
    mission.altitude_runs, mission.altitude_status = _limit_runs(
        [item for item in track if item.alt is not None and not item.drop_altitude],
        plan.max_altitude_m,
        above=True,
    )
    mission.speed_runs, mission.speed_status = _limit_runs(
        [item for item in track if item.speed_mps is not None and not item.drop_speed],
        plan.max_speed_mps,
        above=True,
        value_of=lambda item: item.speed_mps,
    )
    mission.battery = _battery_rule(track, facts, plan, mission)
    _mark_path(track, plan, mission)
    _verdict(mission, facts, plan)
    return mission, findings


def _waypoints(track: list[Sample], plan: Plan) -> list[WaypointResult]:
    results: list[WaypointResult] = []
    radius = plan.waypoint_radius_m
    for waypoint in plan.waypoints:
        best: Sample | None = None
        best_m = None
        first: Sample | None = None
        for sample in track:
            distance = haversine(sample.lat, sample.lon, waypoint.lat, waypoint.lon)
            if best_m is None or distance < best_m:
                best_m = distance
                best = sample
            if radius is not None and distance <= radius and first is None:
                first = sample
        results.append(
            WaypointResult(
                waypoint=waypoint,
                closest_m=best_m,
                closest_at=best.ts if best else None,
                first_hit=first.ts if first else None,
            )
        )
    return results


def _hits_follow_order(results: list[WaypointResult]) -> bool | None:
    hit = [item for item in results if item.reached and item.first_hit is not None]
    if not hit:
        return None
    times = [item.first_hit for item in hit]
    return times == sorted(times)


def _note_against_track(samples: list[Sample], mission: MissionFacts) -> list[Finding]:
    findings: list[Finding] = []
    by_id = {item.waypoint.id.upper().replace(" ", ""): item for item in mission.waypoints}
    for sample in samples:
        match = NOTE_WAYPOINT.search(sample.note or "")
        if not match or sample.lat is None or sample.ts is None:
            continue
        key = match.group(1).upper().replace(" ", "")
        result = by_id.get(key)
        if result is None or result.closest_m is None:
            continue
        note_distance = haversine(sample.lat, sample.lon, result.waypoint.lat, result.waypoint.lon)
        if result.first_hit is None:
            findings.append(
                Finding(
                    "Flagged",
                    f"line {sample.line}, {sample.ts.strftime('%H:%M:%S')} UTC",
                    f"The pilot note says the drone passed {result.waypoint.id} at this moment. "
                    f"The track never came inside the waypoint radius. At the note, the drone was "
                    f"{note_distance:.0f} m from {result.waypoint.id}. The note was not used as proof of a pass.",
                )
            )
            continue
        skew = abs((sample.ts - result.first_hit).total_seconds())
        if skew > 15 or note_distance > (result.closest_m + 50):
            findings.append(
                Finding(
                    "Flagged",
                    f"line {sample.line}, {sample.ts.strftime('%H:%M:%S')} UTC",
                    f"The pilot note says the drone passed {result.waypoint.id} here. "
                    f"The track entered the waypoint radius at {result.first_hit.strftime('%H:%M:%S')} UTC, "
                    f"{skew:.0f} seconds away from this note, and this note's position is {note_distance:.0f} m "
                    f"from {result.waypoint.id}. The pass time used in the report is the track measurement.",
                )
            )
    return findings


def _origin(plan: Plan) -> tuple[float, float] | None:
    if plan.home is not None:
        return plan.home
    if plan.fence:
        return plan.fence[0]
    return None


def _geofence(track: list[Sample], plan: Plan) -> tuple[list[Span], str]:
    if len(plan.fence) < 3:
        return [], "not_in_plan"
    origin = _origin(plan)
    if origin is None:
        return [], "unknown"
    polygon = [to_xy(lat, lon, origin[0], origin[1]) for lat, lon in plan.fence]
    outside: list[tuple[Sample, float]] = []
    runs: list[Span] = []
    current: list[tuple[Sample, float]] = []

    def close() -> None:
        if not current:
            return
        farthest = max(current, key=lambda pair: pair[1])
        runs.append(
            Span(
                start=current[0][0].ts,
                end=current[-1][0].ts,
                count=len(current),
                extreme=farthest[1],
                extreme_at=farthest[0].ts,
            )
        )
        current.clear()

    for sample in track:
        point = to_xy(sample.lat, sample.lon, origin[0], origin[1])
        inside = point_in_polygon(point[0], point[1], polygon)
        sample.outside_fence = not inside
        if inside:
            close()
            continue
        edge = distance_to_polygon(point[0], point[1], polygon)
        if current and sample.ts and current[-1][0].ts:
            if (sample.ts - current[-1][0].ts).total_seconds() > 5:
                close()
        current.append((sample, edge))
        outside.append((sample, edge))
    close()
    return runs, "breached" if runs else "inside"


def _nofly(track: list[Sample], plan: Plan) -> tuple[list[ZoneApproach], str]:
    if not plan.nofly:
        return [], "not_in_plan"
    approaches: list[ZoneApproach] = []
    any_entered = False
    for zone in plan.nofly:
        approach = ZoneApproach(zone=zone)
        inside_rows: list[Sample] = []
        for sample in track:
            distance = haversine(sample.lat, sample.lon, zone.lat, zone.lon)
            if approach.closest_m is None or distance < approach.closest_m:
                approach.closest_m = distance
                approach.closest_at = sample.ts
            if distance <= zone.radius_m:
                inside_rows.append(sample)
                sample.inside_nofly = True
        if inside_rows:
            approach.entered = True
            any_entered = True
            approach.entry_count = len(inside_rows)
            approach.entry_start = inside_rows[0].ts
            approach.entry_end = inside_rows[-1].ts
        approaches.append(approach)
    return approaches, "entered" if any_entered else "clear"


def _limit_runs(samples: list[Sample], limit: float | None, above: bool, value_of=None) -> tuple[list[Span], str]:
    """Group consecutive readings that are past a limit. This does not edit the samples."""
    if limit is None:
        return [], "not_in_plan"
    if value_of is None:
        value_of = lambda item: item.alt
    runs: list[Span] = []
    current: list[Sample] = []

    def close() -> None:
        if not current:
            return
        picker = max if above else min
        extreme_sample = picker(current, key=value_of)
        runs.append(
            Span(
                start=current[0].ts,
                end=current[-1].ts,
                count=len(current),
                extreme=value_of(extreme_sample),
                extreme_at=extreme_sample.ts,
            )
        )
        current.clear()

    for sample in samples:
        value = value_of(sample)
        if value is None or sample.ts is None:
            close()
            continue
        breached = value > limit if above else value < limit
        if not breached:
            close()
            continue
        if current and (sample.ts - current[-1].ts).total_seconds() > 5:
            close()
        current.append(sample)
    close()
    return runs, "breached" if runs else "inside"


def _battery_rule(track: list[Sample], facts: FlightFacts, plan: Plan, mission: MissionFacts) -> BatteryRule:
    threshold = plan.return_home_battery_pct
    if threshold is None:
        return BatteryRule("unknown", "The plan does not state a return-home battery level.")
    if plan.home is None:
        return BatteryRule("unknown", "The plan does not state a home position, so 'fly straight home' cannot be checked.")
    armed = [
        item
        for item in track
        if item.battery is not None and not item.drop_battery and item.battery < threshold
    ]
    if not armed:
        readable = [item for item in track if item.battery is not None and not item.drop_battery]
        if not readable:
            return BatteryRule("unknown", "Battery readings are missing, so the return-home rule cannot be checked.")
        lowest = min(item.battery for item in readable)
        return BatteryRule(
            "not_triggered",
            f"The battery stayed at or above {threshold:.0f}% for the whole flight (lowest kept reading {lowest:.1f}%). "
            "The return-home rule never came into force.",
        )
    crossed = min(armed, key=lambda item: item.ts)
    home_m = haversine(crossed.lat, crossed.lon, plan.home[0], plan.home[1])
    after_ids = [
        item.waypoint.id
        for item in mission.waypoints
        if item.first_hit is not None and crossed.ts is not None and item.first_hit > crossed.ts
    ]
    limit = spike_speed_limit(plan)
    path_m = 0.0
    previous = None
    near_home_at = None
    radius = plan.waypoint_radius_m
    for sample in track:
        if crossed.ts is None or sample.ts is None or sample.ts < crossed.ts:
            continue
        if previous is not None:
            hop = added_distance(previous, sample, limit)
            if hop is not None:
                path_m += hop
        if radius is not None:
            distance_home = haversine(sample.lat, sample.lon, plan.home[0], plan.home[1])
            if near_home_at is None and distance_home <= radius:
                near_home_at = sample.ts
        previous = sample
    straight = home_m
    wandered = bool(after_ids) or (straight > 0 and path_m > straight * 1.25)
    # Also fail if, 30 seconds later, the drone is farther from home.
    later = None
    if crossed.ts is not None:
        for sample in track:
            if sample.ts and sample.ts >= crossed.ts + _seconds(30):
                later = sample
                break
    flew_away = False
    if later is not None and plan.home is not None:
        later_m = haversine(later.lat, later.lon, plan.home[0], plan.home[1])
        if later_m > home_m + 50:
            flew_away = True
    if wandered or flew_away:
        detail = _battery_detail(threshold, crossed, home_m, after_ids, path_m, straight, near_home_at, radius, False)
        status = "not_followed"
    else:
        detail = _battery_detail(threshold, crossed, home_m, after_ids, path_m, straight, near_home_at, radius, True)
        status = "followed"
    return BatteryRule(
        status,
        detail,
        crossed,
        home_m,
        after_ids,
        path_m,
        straight,
        near_home_at,
    )


def _seconds(value: float):
    from datetime import timedelta

    return timedelta(seconds=value)


def _battery_detail(threshold, crossed, home_m, after_ids, path_m, straight, near_home_at, radius, followed) -> str:
    when = crossed.ts.strftime("%H:%M:%S") if crossed.ts else "an unknown time"
    base = (
        f"At {when} UTC the battery fell below {threshold:.0f}% (reading {crossed.battery:.1f}%). "
        f"The drone was still {home_m:,.0f} m from home."
    )
    if after_ids:
        names = ", ".join(after_ids)
        base += f" After that it still reached {names}, so it did not stop the mission."
    elif followed:
        base += " It did not reach any further waypoint after that."
    if near_home_at is not None:
        base += f" It was back within the home radius at {near_home_at.strftime('%H:%M:%S')} UTC."
    elif radius is not None and not followed:
        base += " It did not get back inside the home radius in this log."
    elif radius is None:
        base += " The plan does not give a home radius, so the time of return inside that radius was not guessed."
    if straight and path_m:
        base += f" The straight line home was {straight:,.0f} m. The path it actually flew after the threshold was {path_m:,.0f} m."
    if followed:
        base += " That is a return straight home, started when the rule required it."
    else:
        base += " That is not 'stop the mission and fly straight home'."
    return base


def _mark_path(track: list[Sample], plan: Plan, mission: MissionFacts) -> None:
    # Geofence and no-fly flags are set while those checks run.
    # Altitude flags are set in _limit_runs when the value being tested is altitude.
    if plan.max_altitude_m is None:
        return
    for sample in track:
        if sample.alt is not None and not sample.drop_altitude and sample.alt > plan.max_altitude_m:
            sample.over_altitude = True


def _verdict(mission: MissionFacts, facts: FlightFacts, plan: Plan) -> None:
    fails: list[str] = []
    holds: list[str] = []
    unknowns: list[str] = []

    if not plan.waypoints:
        unknowns.append("The plan lists no waypoints, so the waypoint question cannot be answered.")
    elif plan.waypoint_radius_m is None:
        unknowns.append("The plan does not say how close the drone must come for a waypoint to count.")
    else:
        missed = [item for item in mission.waypoints if not item.reached]
        if missed or mission.hits_follow_order is False:
            names = ", ".join(
                f"{item.waypoint.id} (closest {item.closest_m:.0f} m)" if item.closest_m is not None else item.waypoint.id
                for item in missed
            )
            if missed and mission.hits_follow_order is False:
                fails.append(f"It missed {names}, and the waypoints it did reach were not in plan order.")
            elif missed:
                fails.append(f"It did not reach every waypoint in order. Missed: {names}.")
            else:
                fails.append("It reached the waypoints, but not in the planned order.")
        else:
            holds.append("It reached every waypoint in order.")

    if mission.fence_status == "not_in_plan":
        unknowns.append("The plan has no usable geofence.")
    elif mission.fence_status == "breached":
        worst = max(mission.fence_runs, key=lambda run: run.extreme)
        times = "once" if len(mission.fence_runs) == 1 else f"{len(mission.fence_runs)} times"
        fails.append(
            f"It left the geofence ({times}, farthest {worst.extreme:.0f} m outside)."
        )
    elif mission.fence_status == "inside":
        holds.append("It stayed inside the geofence.")

    if mission.nofly_status == "not_in_plan":
        unknowns.append("The plan has no no-fly zone.")
    elif mission.nofly_status == "entered":
        names = ", ".join(item.zone.name for item in mission.nofly if item.entered)
        fails.append(f"It entered a no-fly zone ({names}).")
    elif mission.nofly_status == "clear":
        holds.append("It did not enter a no-fly zone.")

    if mission.altitude_status == "not_in_plan":
        unknowns.append("The plan states no altitude limit.")
    elif mission.altitude_status == "breached":
        worst = max(mission.altitude_runs, key=lambda run: run.extreme)
        fails.append(f"It broke the altitude limit (up to {worst.extreme:.1f} m).")
    else:
        holds.append("It stayed within the altitude limit.")

    if mission.speed_status == "not_in_plan":
        unknowns.append("The plan states no speed limit.")
    elif mission.speed_status == "breached":
        worst = max(mission.speed_runs, key=lambda run: run.extreme)
        fails.append(f"It broke the speed limit (up to {worst.extreme:.1f} m/s).")
    else:
        holds.append("It stayed within the speed limit.")

    if mission.battery is None or mission.battery.status == "unknown":
        unknowns.append(mission.battery.detail if mission.battery else "The battery rule could not be checked.")
    elif mission.battery.status == "not_followed":
        fails.append("It did not stop the mission and fly straight home when the battery rule required it.")
    elif mission.battery.status == "not_triggered":
        holds.append("The return-home battery rule never came into force, and the battery stayed above it.")
    else:
        holds.append("It followed the battery rule and headed home.")

    if facts.safe_landing is True:
        holds.append("It landed safely at home.")
    elif facts.safe_landing is False:
        fails.append("It did not land safely at home.")
    else:
        unknowns.append("A safe landing at home could not be judged.")

    mission.fail_sentences = fails
    mission.hold_sentences = holds
    mission.unknown_sentences = unknowns
    if fails:
        mission.succeeded = False
    elif unknowns:
        mission.succeeded = None
    else:
        mission.succeeded = True
