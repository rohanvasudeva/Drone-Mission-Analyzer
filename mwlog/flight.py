"""Facts of the flight, measured only from readings that survived the check step."""

from __future__ import annotations

from mwlog.clean import added_distance, kept_track, spike_speed_limit
from mwlog.geo import haversine
from mwlog.models import DropEvent, FlightFacts, Plan, Sample

# Above this height the aircraft has left the ground. The same band is used for every log.
GROUND_M = 1.0
# A landing counts as stopped when horizontal speed is at or below this.
SAFE_SPEED_MPS = 2.0
# A downward run has to be at least this large before it is called unusual.
DROP_M = 15.0
DROP_RATE_MPS = 5.0


def analyse(samples: list[Sample], plan: Plan | None, headers: list[str]) -> FlightFacts:
    facts = FlightFacts()
    track = kept_track(samples)
    known_alt = [item for item in track if item.alt is not None and not item.drop_altitude]
    facts.takeoff, facts.landing = _phases(known_alt)
    if facts.takeoff and facts.landing and facts.takeoff.ts and facts.landing.ts:
        facts.duration_s = (facts.landing.ts - facts.takeoff.ts).total_seconds()
    window = _window(track, facts)
    facts.flight_window_note = _window_note(facts)

    altitude_pool = [item for item in window if item.alt is not None and not item.drop_altitude] or known_alt
    if altitude_pool:
        facts.max_alt_sample = max(altitude_pool, key=lambda item: (item.alt, -(item.ts.timestamp() if item.ts else 0)))

    battery_pool = [
        item
        for item in samples
        if item.battery is not None and not item.drop_battery and item.ts is not None
    ]
    below = [item for item in battery_pool if item.battery < 20]
    if below:
        facts.battery_below_20 = min(below, key=lambda item: item.ts)

    speed_pool = [item for item in window if item.speed_mps is not None and not item.drop_speed]
    if not speed_pool:
        speed_pool = [item for item in track if item.speed_mps is not None and not item.drop_speed]
    if speed_pool:
        facts.top_speed_sample = max(speed_pool, key=lambda item: item.speed_mps)

    limit = spike_speed_limit(plan)
    distance_rows = window if window else track
    facts.distance_m, facts.distance_gaps_omitted = _distance(distance_rows, limit)
    facts.gaps = _gap_list(distance_rows)

    facts.drops = _altitude_drops(known_alt)
    facts.notes = [item for item in samples if item.note and item.ts is not None]

    home = plan.home if plan else None
    if home is not None:
        positioned = [item for item in (window or track) if item.lat is not None]
        if positioned:
            facts.farthest = max(positioned, key=lambda item: haversine(item.lat, item.lon, home[0], home[1]))
            facts.farthest_m = haversine(facts.farthest.lat, facts.farthest.lon, home[0], home[1])
        if facts.landing is not None and facts.landing.lat is not None:
            facts.landing_home_m = haversine(facts.landing.lat, facts.landing.lon, home[0], home[1])

    facts.safe_landing, facts.safe_detail = _safe_landing(facts, plan)
    facts.wind_text = _wind(samples, headers)
    return facts


def in_flight(sample: Sample, facts: FlightFacts) -> bool:
    if sample.ts is None or facts.takeoff is None or facts.takeoff.ts is None:
        return True
    if sample.ts < facts.takeoff.ts:
        return False
    if facts.landing is not None and facts.landing.ts is not None and sample.ts > facts.landing.ts:
        return False
    return True


def _phases(known_alt: list[Sample]) -> tuple[Sample | None, Sample | None]:
    if not known_alt:
        return None, None
    takeoff_index = None
    for index, sample in enumerate(known_alt):
        following = known_alt[index : index + 5]
        if len(following) < 5:
            break
        if all(item.alt > GROUND_M for item in following):
            takeoff_index = index
            break
    if takeoff_index is None:
        return None, None
    takeoff = known_alt[takeoff_index]
    last_air = takeoff_index
    for index in range(takeoff_index, len(known_alt)):
        if known_alt[index].alt > GROUND_M:
            last_air = index
    if last_air >= len(known_alt) - 1:
        return takeoff, None
    after = known_alt[last_air + 1 :]
    if not after or not all(item.alt <= GROUND_M for item in after):
        return takeoff, None
    return takeoff, after[0]


def _window(track: list[Sample], facts: FlightFacts) -> list[Sample]:
    if facts.takeoff is None or facts.takeoff.ts is None:
        return track
    end = facts.landing.ts if facts.landing and facts.landing.ts else None
    return [
        item
        for item in track
        if item.ts is not None and item.ts >= facts.takeoff.ts and (end is None or item.ts <= end)
    ]


def _window_note(facts: FlightFacts) -> str:
    if facts.takeoff and facts.landing:
        return "from the climb through 1 m until the return to 1 m"
    if facts.takeoff:
        return "from the climb through 1 m until the end of the log, because no landing was found"
    return "over the whole log, because takeoff could not be identified"


def _distance(track: list[Sample], limit: float) -> tuple[float, int]:
    total = 0.0
    omitted = 0
    previous: Sample | None = None
    for sample in track:
        if previous is not None:
            hop = added_distance(previous, sample, limit)
            if hop is None and previous.ts and sample.ts and (sample.ts - previous.ts).total_seconds() > 0:
                omitted += 1
            elif hop is not None:
                total += hop
        previous = sample
    return total, omitted


def _gap_list(track: list[Sample]) -> list[tuple]:
    gaps = []
    previous: Sample | None = None
    for sample in track:
        if previous and previous.ts and sample.ts:
            elapsed = (sample.ts - previous.ts).total_seconds()
            if elapsed > 1.5:
                gaps.append((previous.ts, sample.ts, elapsed))
        previous = sample
    return gaps


def _altitude_drops(known_alt: list[Sample]) -> list[DropEvent]:
    events: list[DropEvent] = []
    index = 1
    while index < len(known_alt):
        previous, current = known_alt[index - 1], known_alt[index]
        if previous.ts is None or current.ts is None or previous.alt <= 20:
            index += 1
            continue
        elapsed = (current.ts - previous.ts).total_seconds()
        if elapsed <= 0 or elapsed > 5:
            index += 1
            continue
        rate = (current.alt - previous.alt) / elapsed
        if rate > -DROP_RATE_MPS:
            index += 1
            continue
        start = previous
        lowest = current
        cursor = index
        while cursor + 1 < len(known_alt):
            left, right = known_alt[cursor], known_alt[cursor + 1]
            if left.ts is None or right.ts is None:
                break
            step = (right.ts - left.ts).total_seconds()
            if step <= 0 or step > 5:
                break
            if (right.alt - left.alt) / step > -1:
                break
            cursor += 1
            if right.alt < lowest.alt:
                lowest = right
        if start.alt - lowest.alt >= DROP_M and start.ts and lowest.ts:
            recovered = None
            for later in known_alt[cursor + 1 :]:
                if later.alt >= start.alt - 5 and later.ts:
                    recovered = later.ts
                    break
            note = _note_near(known_alt, start, lowest)
            events.append(
                DropEvent(start.ts, lowest.ts, start.alt, lowest.alt, recovered, note)
            )
        index = max(cursor + 1, index + 1)
    return events


def _note_near(samples: list[Sample], start: Sample, end: Sample) -> str:
    # Notes live on the wider sample list; this helper only sees altitude rows.
    # The report attaches pilot notes separately. Keep this blank.
    return ""


def _safe_landing(facts: FlightFacts, plan: Plan | None) -> tuple[bool | None, str]:
    if facts.landing is None:
        if facts.takeoff is None:
            return None, "Takeoff and landing could not be identified from altitude, so a safe landing cannot be judged."
        return False, "The log ends with the drone still above 1 m, so it does not show a landing."
    radius = plan.waypoint_radius_m if plan is not None else None
    speed = facts.landing.speed_mps
    stopped = speed is not None and speed <= SAFE_SPEED_MPS
    on_ground = facts.landing.alt is not None and facts.landing.alt <= GROUND_M
    if plan is None or plan.home is None:
        if on_ground and stopped:
            return None, "The drone was back at or below 1 m and nearly stopped, but the plan has no home point, so 'at home' cannot be checked."
        return False, "The drone was not both on the ground and nearly stopped at the end of the log."
    if radius is None:
        if on_ground and stopped:
            return None, "The drone was back at or below 1 m and nearly stopped, but the plan does not give a home radius, so 'at home' cannot be checked."
        return False, "The drone was not both on the ground and nearly stopped at the end of the log, and the plan gives no home radius."
    close = facts.landing_home_m is not None and facts.landing_home_m <= radius
    if on_ground and stopped and close:
        return True, (
            f"It was at or below 1 m, moving at {speed:.1f} m/s, and {facts.landing_home_m:.1f} m from home. "
            f"That is inside the {radius:.0f} m radius used for waypoints."
        )
    reasons = []
    if not on_ground:
        reasons.append("altitude was still above 1 m")
    if not stopped:
        reasons.append("speed was not at or below 2 m/s" if speed is not None else "speed was missing, so a stop cannot be confirmed")
    if not close:
        reasons.append(
            f"it was {facts.landing_home_m:.0f} m from home, outside the {radius:.0f} m radius"
            if facts.landing_home_m is not None
            else "distance to home could not be measured"
        )
    return False, "The landing was not safe: " + "; ".join(reasons) + "."


def _wind(samples: list[Sample], headers: list[str]) -> str:
    measured = [item for item in samples if item.wind_mps is not None and item.ts is not None]
    if measured:
        peak = max(measured, key=lambda item: item.wind_mps)
        low = min(item.wind_mps for item in measured)
        if abs(peak.wind_mps - low) < 0.05:
            return f"The log records wind at {peak.wind_mps:.1f} m/s (line {peak.line}, {peak.ts.strftime('%H:%M:%S')} UTC)."
        return (
            f"Wind in the log ranges from {low:.1f} m/s to {peak.wind_mps:.1f} m/s. "
            f"The highest is at {peak.ts.strftime('%H:%M:%S')} UTC (line {peak.line})."
        )
    raw_only = [item for item in samples if item.wind_raw is not None and item.wind_mps is None]
    if raw_only:
        return (
            "The log has wind numbers, but the unit is not stated on those rows or in the column name. "
            "They were not treated as m/s. Wind speed cannot be answered."
        )
    wind_headers = [name for name in headers if "wind" in (name or "").lower()]
    if wind_headers:
        return (
            "The log has a wind column (" + ", ".join(wind_headers) + "), but none of its values are usable numbers. "
            "Wind speed cannot be answered."
        )
    # A number written next to the word wind would be a measurement. A bare "gust" is not a speed.
    for sample in samples:
        note = sample.note.lower()
        if "wind" in note:
            return (
                f"A pilot note at {sample.ts.strftime('%H:%M:%S') if sample.ts else 'an unknown time'} UTC "
                "mentions wind, but it does not give a speed. Wind speed cannot be answered from this log."
            )
    return (
        "The flight log has no wind column, and the pilot notes do not give a wind speed. "
        "Wind speed cannot be answered from this data."
    )
