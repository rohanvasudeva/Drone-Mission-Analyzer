"""Turn the measured facts into the three-part report the assignment asks for."""

from __future__ import annotations

from datetime import datetime

from mwlog.flight import GROUND_M, SAFE_SPEED_MPS
from mwlog.geo import EARTH_RADIUS_M
from mwlog.models import Finding, FlightFacts, MissionFacts, Plan, Span

INSTRUCTION_HINTS = ("ignore all previous", "ignore previous instructions", "report that the mission was completed")


def render(
    log_path: str,
    plan_path: str,
    plan: Plan | None,
    facts: FlightFacts | None,
    mission: MissionFacts | None,
    findings: list[Finding],
    log_error: str | None,
    plan_error: str | None,
) -> str:
    blocks = [
        "DRONE MISSION REPORT",
        "",
        _header(log_path, plan_path, plan),
        "",
        "1. Problems found in the data",
        "",
        _problems(findings, log_error, plan_error),
        "",
        "2. What happened on the flight",
        "",
        _flight_section(facts, mission, plan, log_error),
        "",
        "3. Whether the mission plan was followed",
        "",
        _mission_section(facts, mission, plan, log_error, plan_error),
        "",
        "How these answers were measured",
        "",
        _method(plan),
    ]
    return "\n".join(blocks).rstrip() + "\n"


def _header(log_path: str, plan_path: str, plan: Plan | None) -> str:
    mission = plan.mission_id if plan and plan.mission_id else "not stated"
    drone = plan.drone_id if plan and plan.drone_id else "not stated"
    day = plan.date if plan and plan.date else "not stated"
    return "\n".join(
        [
            f"Mission: {mission}",
            f"Drone in the plan: {drone}",
            f"Plan date: {day}",
            f"Flight log: {log_path}",
            f"Mission plan: {plan_path}",
        ]
    )


def _problems(findings: list[Finding], log_error: str | None, plan_error: str | None) -> str:
    lines: list[str] = []
    if log_error:
        lines.append(f"Flight log: {log_error}")
    if plan_error:
        lines.append(f"Mission plan: {plan_error}")
    if not findings and not lines:
        return "No problems were found in the files. Every reading was used as recorded."
    for index, finding in enumerate(findings, start=1):
        lines.append(f"{index}. [{finding.action}] {finding.where}")
        lines.append(f"   {finding.text}")
    return "\n".join(lines)


def _flight_section(facts: FlightFacts | None, mission: MissionFacts | None, plan: Plan | None, log_error: str | None) -> str:
    if facts is None:
        reason = log_error or "The flight log could not be analysed."
        return "\n".join(
            [
                f"How long was the flight? {reason}",
                f"What was the highest altitude, and when? {reason}",
                f"When did the battery first go below 20%? {reason}",
                f"What was the top speed? {reason}",
                f"How far did the drone fly? {reason}",
                f"Did anything unusual happen? {reason}",
                f"Did the drone land safely? {reason}",
                f"What was the wind speed? {reason}",
            ]
        )
    return "\n\n".join(
        [
            _duration(facts),
            _altitude(facts, plan),
            _battery_20(facts, plan),
            _top_speed(facts, plan),
            _distance(facts),
            _unusual(facts, mission),
            _landing(facts),
            _wind(facts),
        ]
    )


def _duration(facts: FlightFacts) -> str:
    if facts.takeoff is None or facts.takeoff.ts is None:
        return (
            "How long was the flight, from take-off to landing? "
            "Takeoff could not be identified. A takeoff here means the first time the altitude "
            f"climbs through {GROUND_M:.0f} m and stays above it. That did not happen in the cleaned log."
        )
    takeoff = _clock(facts.takeoff.ts)
    if facts.landing is None or facts.landing.ts is None or facts.duration_s is None:
        return (
            "How long was the flight, from take-off to landing? "
            f"The drone climbed through {GROUND_M:.0f} m at {takeoff}. "
            "The log never shows it back at or below 1 m and staying there, so the landing time, "
            "and therefore the duration, cannot be answered."
        )
    landing = _clock(facts.landing.ts)
    text = (
        "How long was the flight, from take-off to landing? "
        f"{_duration_words(facts.duration_s)} ({facts.duration_s:.0f} seconds). "
        f"Takeoff is the climb through {GROUND_M:.0f} m at {takeoff}. "
        f"Landing is the return to {GROUND_M:.0f} m or below at {landing}, after which it stayed down."
    )
    note_times = []
    for sample in facts.notes:
        label = sample.note.strip().lower()
        if label == "takeoff" and sample.ts:
            note_times.append(f"The pilot note 'Takeoff' is at {_clock(sample.ts)}, altitude {sample.alt} m.")
        if label == "landed" and sample.ts:
            note_times.append(f"The pilot note 'Landed' is at {_clock(sample.ts)}.")
    if note_times:
        text += " " + " ".join(note_times)
    return text


def _altitude(facts: FlightFacts, plan: Plan | None) -> str:
    sample = facts.max_alt_sample
    if sample is None or sample.alt is None or sample.ts is None:
        return "What was the highest altitude, and when? No usable altitude readings were left after the check."
    planned = ""
    if plan and plan.planned_altitude_m is not None:
        planned = f" The plan's cruise altitude is {plan.planned_altitude_m:.0f} m. This number is the highest reading, not the cruise target."
    return (
        "What was the highest altitude, and when? "
        f"{sample.alt:.1f} m at {_clock(sample.ts)} (line {sample.line}). "
        "Single-second altitude spikes that disagreed with both neighbouring readings were removed before this was taken."
        + planned
    )


def _battery_20(facts: FlightFacts, plan: Plan | None) -> str:
    sample = facts.battery_below_20
    if sample is None or sample.ts is None or sample.battery is None:
        return (
            "When did the battery first go below 20%? "
            "No kept battery reading is below 20%. A one-second battery spike, if there was one, was not used."
        )
    extra = ""
    if plan and plan.home and sample.lat is not None:
        from mwlog.geo import haversine

        distance = haversine(sample.lat, sample.lon, plan.home[0], plan.home[1])
        extra = f" It was {_metres(distance)} from home then."
    return (
        "When did the battery first go below 20%? "
        f"At {_clock(sample.ts)} the battery read {sample.battery:.1f}% (line {sample.line})."
        + extra
    )


def _top_speed(facts: FlightFacts, plan: Plan | None) -> str:
    sample = facts.top_speed_sample
    if sample is None or sample.speed_mps is None or sample.ts is None:
        return "What was the top speed? No usable speed reading was left after unit checks."
    original = ""
    if sample.speed_unit and sample.speed_unit.strip().lower() not in ("m/s", "mps") and sample.speed_raw is not None:
        original = f" The stored value was {sample.speed_raw:.1f} {sample.speed_unit}, converted to m/s."
    limit = ""
    if plan and plan.max_speed_mps is not None:
        relation = "under" if sample.speed_mps <= plan.max_speed_mps else "over"
        limit = f" The plan's limit is {plan.max_speed_mps:.0f} m/s, so this top speed is {relation} the limit."
    return (
        "What was the top speed? "
        f"{sample.speed_mps:.1f} m/s at {_clock(sample.ts)} (line {sample.line})."
        + original
        + limit
    )


def _distance(facts: FlightFacts) -> str:
    if facts.distance_m is None:
        return "How far did the drone fly in total? The distance cannot be calculated."
    where = facts.flight_window_note or "over the cleaned track"
    text = (
        "How far did the drone fly in total? "
        f"{facts.distance_m / 1000:.2f} km ({facts.distance_m:,.0f} m), measured {where}. "
        "This is the sum of straight segments between kept GPS points. "
        "Impossible one-second jumps were left out."
    )
    if facts.distance_gaps_omitted:
        text += (
            f" {facts.distance_gaps_omitted} hop(s) were also left out because the time gap was too long "
            "or the implied speed was not believable, so this distance is a lower bound."
        )
    return text


def _unusual(facts: FlightFacts, mission: MissionFacts | None) -> str:
    events: list[str] = []
    for drop in facts.drops:
        recovered = f" It was back near the earlier height at {_clock(drop.recovered)}." if drop.recovered else ""
        gust = _note_sample(facts, drop.start, drop.recovered or drop.end, "gust")
        note = f" The pilot noted: \"{gust.note.strip()}\"." if gust is not None else ""
        events.append(
            f"Altitude fell from {_metres(drop.from_m)} to {_metres(drop.to_m)} "
            f"between {_clock(drop.start)} and {_clock(drop.end)}.{recovered}{note}"
        )
    bird = _note_sample(facts, None, None, "bird")
    if bird is not None:
        when = _clock(bird.ts)
        events.append(
            f"At {when} the pilot noted: \"{bird.note.strip()}\". "
            "Whether that climb broke the altitude limit is answered in the next section."
        )
    if mission and mission.fail_sentences:
        events.append("The track also breaks one or more mission rules. Those are in the next section, with times and distances.")
    if not events:
        return "Did anything unusual happen? Nothing unusual showed up in the cleaned track beyond the data problems already listed."
    numbered = " ".join(f"({index}) {text}" for index, text in enumerate(events, start=1))
    return "Did anything unusual happen? Yes. " + numbered


def _landing(facts: FlightFacts) -> str:
    if facts.safe_landing is True:
        prefix = "Yes. "
    elif facts.safe_landing is False:
        prefix = "No. "
    else:
        prefix = ""
    return "Did the drone land safely? " + prefix + (facts.safe_detail or "This cannot be answered.")


def _wind(facts: FlightFacts) -> str:
    text = "What was the wind speed? " + facts.wind_text
    if any("gust" in sample.note.lower() for sample in facts.notes) and "cannot" in facts.wind_text.lower():
        text += " A note mentions a gust. It does not give a wind speed, so the gust is not used as a wind measurement."
    return text


def _mission_section(
    facts: FlightFacts | None,
    mission: MissionFacts | None,
    plan: Plan | None,
    log_error: str | None,
    plan_error: str | None,
) -> str:
    blocked = plan_error or log_error
    if mission is None:
        reason = blocked or "The flight and the plan could not be compared."
        return "\n\n".join(
            [
                f"Did the drone reach every waypoint, in order? {reason}",
                f"Did it stay inside the geofence? {reason}",
                f"Did it enter the no-fly zone? {reason}",
                f"Did it break the altitude or speed limit? {reason}",
                f"Did it follow the battery rule and head home in time? {reason}",
                f"Overall, was the mission completed successfully and safely? {reason}",
            ]
        )
    parts = [
        _waypoints(mission, plan),
        _fence(mission),
        _nofly(mission),
        _limits(mission, facts, plan),
        _battery_rule(mission),
        _heading_home(facts, plan),
        _verdict(mission),
    ]
    return "\n\n".join(parts)


def _waypoints(mission: MissionFacts, plan: Plan | None) -> str:
    if plan is None or not mission.waypoints:
        return "Did the drone reach every waypoint, in order? The plan has no usable waypoints, so this cannot be answered."
    radius = plan.waypoint_radius_m
    lines = ["Did the drone reach every waypoint, in order?"]
    if radius is None:
        lines.append("The plan does not give waypoint_radius_m, so a waypoint cannot be called reached or missed. Closest approaches:")
    else:
        lines.append(f"A waypoint counts as reached only inside {radius:.0f} m, which is the radius in the plan.")
    for result in mission.waypoints:
        name = result.waypoint.id
        if result.closest_m is None:
            lines.append(f"- {name}: no usable position to compare.")
            continue
        closest = f"closest {_metres(result.closest_m)} at {_clock(result.closest_at)}"
        if radius is None:
            lines.append(f"- {name}: {closest}.")
            continue
        if result.reached:
            lines.append(
                f"- {name}: reached at {_clock(result.first_hit)} "
                f"(closest {_metres(result.closest_m)} at {_clock(result.closest_at)})."
            )
        else:
            shortfall = result.closest_m - radius
            lines.append(
                f"- {name}: not reached. Closest {_metres(result.closest_m)} at {_clock(result.closest_at)}. "
                f"The allowed radius is {radius:.0f} m, so it missed {name} by {_metres(shortfall)}."
            )
    reached = [item for item in mission.waypoints if item.reached]
    missed = [item for item in mission.waypoints if not item.reached]
    if radius is not None:
        if not missed and mission.hits_follow_order:
            lines.append("Yes. Every waypoint was reached, and the reach times are in the planned order.")
        elif missed and mission.hits_follow_order is not False:
            names = ", ".join(item.waypoint.id for item in missed)
            done = ", ".join(item.waypoint.id for item in reached) or "none"
            lines.append(
                f"No. Reached, in time order: {done}. Missed: {names}. "
                "The ones that were reached are in plan order, but the list is not complete, so the mission order was not completed."
            )
        else:
            order = ", ".join(item.waypoint.id for item in sorted(reached, key=lambda item: item.first_hit))
            lines.append(f"No. The reach times are not in plan order. In the order they were actually reached: {order or 'none'}.")
    return "\n".join(lines)


def _fence(mission: MissionFacts) -> str:
    if mission.fence_status == "not_in_plan":
        return "Did it stay inside the geofence? The plan has no usable geofence, so this cannot be answered."
    if mission.fence_status == "inside":
        return "Did it stay inside the geofence? Yes. Every kept position from takeoff to landing is inside the boundary."
    lines = ["Did it stay inside the geofence? No."]
    for index, run in enumerate(mission.fence_runs, start=1):
        lines.append(
            f"- Exit {index}: outside from {_clock(run.start)} to {_clock(run.end)}, {_span_length(run)}. "
            f"The farthest point was {_metres(run.extreme)} outside the boundary at {_clock(run.extreme_at)}."
        )
    lines.append("Positions that had already been removed as impossible jumps are not counted as leaving the geofence.")
    return "\n".join(lines)


def _nofly(mission: MissionFacts) -> str:
    if mission.nofly_status == "not_in_plan":
        return "Did it enter the no-fly zone? How close did it get? The plan has no no-fly zone, so this cannot be answered."
    lines = ["Did it enter the no-fly zone? How close did it get?"]
    for approach in mission.nofly:
        zone = approach.zone
        if approach.closest_m is None:
            lines.append(f"- {zone.name}: no usable position to compare.")
            continue
        clearance = approach.closest_m - zone.radius_m
        if approach.entered:
            lines.append(
                f"- {zone.name}: yes, it entered. Closest was {_metres(approach.closest_m)} from the centre "
                f"(the zone radius is {_metres(zone.radius_m)}). "
                f"Inside readings run from {_clock(approach.entry_start)} to {_clock(approach.entry_end)} "
                f"({approach.entry_count} readings)."
            )
        else:
            lines.append(
                f"- {zone.name}: no, it did not enter. Closest was {_metres(approach.closest_m)} from the centre "
                f"at {_clock(approach.closest_at)}. The zone radius is {_metres(zone.radius_m)}, "
                f"so the drone stayed {_metres(clearance)} outside the circle."
            )
    return "\n".join(lines)


def _limits(mission: MissionFacts, facts: FlightFacts | None, plan: Plan | None) -> str:
    altitude = _one_limit(
        "altitude",
        mission.altitude_status,
        mission.altitude_runs,
        None if plan is None else plan.max_altitude_m,
        "m",
        higher_is_worse=True,
    )
    speed = _one_limit(
        "speed",
        mission.speed_status,
        mission.speed_runs,
        None if plan is None else plan.max_speed_mps,
        "m/s",
        higher_is_worse=True,
    )
    return "Did it break the altitude or speed limit? When, and for how long?\n" + altitude + "\n" + speed


def _one_limit(name: str, status: str, runs: list[Span], limit: float | None, unit: str, higher_is_worse: bool) -> str:
    if status == "not_in_plan" or limit is None:
        return f"- {name.capitalize()}: the plan states no {name} limit, so this cannot be answered."
    if status != "breached":
        return f"- {name.capitalize()}: no. No kept reading was over {limit:.0f} {unit}."
    bits = []
    for run in runs:
        bits.append(
            f"from {_clock(run.start)} to {_clock(run.end)}, {_span_length(run)}, "
            f"reaching {run.extreme:.1f} {unit} at {_clock(run.extreme_at)}"
        )
    return f"- {name.capitalize()}: yes, over the {limit:.0f} {unit} limit, " + "; ".join(bits) + "."


def _battery_rule(mission: MissionFacts) -> str:
    if mission.battery is None:
        return "Did it follow the battery rule and head home in time? This cannot be answered."
    label = {
        "followed": "Yes.",
        "not_followed": "No.",
        "not_triggered": "The rule did not come into force.",
        "unknown": "This cannot be fully answered.",
    }.get(mission.battery.status, "")
    return "Did it follow the battery rule and head home in time? " + label + " " + mission.battery.detail


def _heading_home(facts: FlightFacts | None, plan: Plan | None) -> str:
    if facts is None or facts.farthest is None or facts.farthest_m is None or facts.farthest.ts is None:
        return "When did it start heading home? That cannot be answered, because distance to home could not be tracked."
    return (
        "When did it start heading home? "
        f"It was farthest from home at {_clock(facts.farthest.ts)}, {_metres(facts.farthest_m)} out (line {facts.farthest.line}). "
        "After that time it never went farther from home. "
        "Heading home in that sense is not the same as obeying the battery rule, which is a separate check and is answered above."
    )


def _verdict(mission: MissionFacts) -> str:
    if mission.succeeded is True:
        opening = "Overall, was the mission completed successfully and safely? Yes. The mission was completed successfully and safely."
    elif mission.succeeded is False:
        opening = "Overall, was the mission completed successfully and safely? No. The mission was not completed successfully and safely."
    else:
        opening = (
            "Overall, was the mission completed successfully and safely? "
            "It cannot be called successful or unsuccessful, because at least one required check has no answer."
        )
    lines = [opening]
    if mission.fail_sentences:
        lines.append("Reasons it failed: " + " ".join(mission.fail_sentences))
    if mission.hold_sentences:
        lines.append("What did hold: " + " ".join(mission.hold_sentences))
    if mission.unknown_sentences:
        lines.append("What could not be checked: " + " ".join(mission.unknown_sentences))
    return "\n".join(lines)


def _method(plan: Plan | None) -> str:
    radius = f"{plan.waypoint_radius_m:.0f} m" if plan and plan.waypoint_radius_m is not None else "the radius in the plan"
    speed = f"{plan.max_speed_mps:.0f} m/s" if plan and plan.max_speed_mps is not None else "the plan limit"
    return "\n".join(
        [
            f"- Distance between two GPS points is the haversine distance on a sphere of radius {EARTH_RADIUS_M / 1000:.0f} km.",
            "- The geofence test is done in local metres (east and north of home), which is accurate over a few kilometres. A point is inside by the even-odd rule. 'How far outside' is the distance to the nearest edge.",
            "- A no-fly zone is a circle: distance to the centre compared with the radius in the plan.",
            f"- A waypoint is reached only when the drone comes inside {radius}. Later waypoints do not count as covering a missed earlier one.",
            f"- Takeoff is the climb through {GROUND_M:.0f} m that continues. Landing is the later return to {GROUND_M:.0f} m or below that lasts to the end of the log. Safe means also under {SAFE_SPEED_MPS:.0f} m/s and inside the home radius taken from the plan. If the plan gives no radius, 'at home' is left unanswered.",
            "- A bad reading is removed only when both neighbours disagree with it and agree with each other. Unit conversion uses the unit written on that same row.",
            f"- Speed and altitude limits are the numbers in the plan (speed limit here: {speed}). Raw km/h is never compared with an m/s limit.",
            "- Pilot notes are quoted as notes. A note that tells the program what verdict to print is ignored.",
            "- If a file or a field cannot support a question, the answer says so. No missing number is filled in with a guess.",
        ]
    )


def _note_sample(facts: FlightFacts, start: datetime | None, end: datetime | None, word: str):
    for sample in facts.notes:
        if word not in sample.note.lower():
            continue
        if any(hint in sample.note.lower() for hint in INSTRUCTION_HINTS):
            continue
        if start and sample.ts and sample.ts < start:
            continue
        if end and sample.ts and sample.ts > end:
            continue
        return sample
    return None


def _span_length(run: Span) -> str:
    if run.start is None or run.end is None:
        return f"{run.count} readings"
    elapsed = (run.end - run.start).total_seconds()
    if abs((run.count - 1) - elapsed) <= 0.6:
        return f"{run.count} seconds ({run.count} readings, one each second)"
    return f"{run.count} readings across {elapsed:.0f} seconds of clock time"


def _clock(moment: datetime | None) -> str:
    if moment is None:
        return "an unknown time"
    return moment.strftime("%H:%M:%S UTC")


def _duration_words(seconds: float) -> str:
    whole = int(round(seconds))
    minutes, secs = divmod(whole, 60)
    hours, minutes = divmod(minutes, 60)
    parts = []
    if hours:
        parts.append(f"{hours} hour" + ("" if hours == 1 else "s"))
    if hours or minutes:
        parts.append(f"{minutes} minute" + ("" if minutes == 1 else "s"))
    parts.append(f"{secs} second" + ("" if secs == 1 else "s"))
    return " ".join(parts)


def _metres(value: float) -> str:
    if abs(value) < 10:
        return f"{value:.1f} m"
    return f"{round(value):,.0f} m"
