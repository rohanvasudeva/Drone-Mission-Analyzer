"""Write a self-contained map. It does not need an internet connection.

The drawing is in metres east and north of home, so a no-fly circle stays a circle.
Over a few kilometres this flat grid is close to the real ground distance.
"""

from __future__ import annotations

import html
from pathlib import Path

from mwlog.clean import kept_track
from mwlog.geo import to_xy
from mwlog.models import FlightFacts, MissionFacts, Plan, Sample


def write_map(
    path: str | Path,
    samples: list[Sample],
    plan: Plan | None,
    facts: FlightFacts | None,
    mission: MissionFacts | None,
) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(_document(samples, plan, facts, mission), encoding="utf-8")


def _document(samples: list[Sample], plan: Plan | None, facts: FlightFacts | None, mission: MissionFacts | None) -> str:
    origin = _origin(plan, samples)
    if origin is None:
        body = "<p>The map could not be drawn because the files have no usable position.</p>"
        return _page("Flight map", body)

    points: list[tuple[str, float, float]] = []
    track = kept_track(samples)

    def add(kind: str, lat: float, lon: float) -> tuple[float, float]:
        east, north = to_xy(lat, lon, origin[0], origin[1])
        points.append((kind, east, north))
        return east, north

    track_xy: list[tuple[Sample, float, float]] = []
    for sample in track:
        east, north = add("track", sample.lat, sample.lon)
        track_xy.append((sample, east, north))
    if plan and plan.home:
        add("home", plan.home[0], plan.home[1])
    if plan:
        for corner in plan.fence:
            add("fence", corner[0], corner[1])
        for waypoint in plan.waypoints:
            add("wp", waypoint.lat, waypoint.lon)
        for zone in plan.nofly:
            add("nofly", zone.lat, zone.lon)

    if not points:
        return _page("Flight map", "<p>The map could not be drawn because no positions survived the check.</p>")

    easts = [item[1] for item in points]
    norths = [item[2] for item in points]
    min_e, max_e = min(easts), max(easts)
    min_n, max_n = min(norths), max(norths)
    if plan:
        for zone in plan.nofly:
            centre = to_xy(zone.lat, zone.lon, origin[0], origin[1])
            min_e = min(min_e, centre[0] - zone.radius_m)
            max_e = max(max_e, centre[0] + zone.radius_m)
            min_n = min(min_n, centre[1] - zone.radius_m)
            max_n = max(max_n, centre[1] + zone.radius_m)
    span = max(max_e - min_e, max_n - min_n, 1.0)
    pad_m = span * 0.08
    min_e -= pad_m
    max_e += pad_m
    min_n -= pad_m
    max_n += pad_m
    width_m = max_e - min_e
    height_m = max_n - min_n

    canvas_w, canvas_h = 960.0, 720.0
    margin = 48.0
    scale = min((canvas_w - 2 * margin) / width_m, (canvas_h - 2 * margin) / height_m)

    def sx(east: float) -> float:
        return margin + (east - min_e) * scale

    def sy(north: float) -> float:
        return margin + (max_n - north) * scale

    shapes: list[str] = []
    if plan and len(plan.fence) >= 3:
        corners = " ".join(
            f"{sx(to_xy(lat, lon, origin[0], origin[1])[0]):.1f},{sy(to_xy(lat, lon, origin[0], origin[1])[1]):.1f}"
            for lat, lon in plan.fence
        )
        shapes.append(f'<polygon points="{corners}" class="fence"/>')
    if plan:
        for zone in plan.nofly:
            centre = to_xy(zone.lat, zone.lon, origin[0], origin[1])
            shapes.append(
                f'<circle cx="{sx(centre[0]):.1f}" cy="{sy(centre[1]):.1f}" r="{zone.radius_m * scale:.1f}" class="nofly"/>'
            )
            shapes.append(
                f'<text x="{sx(centre[0]) + 8:.1f}" y="{sy(centre[1]) - zone.radius_m * scale - 6:.1f}" class="label">{_esc(zone.name)}</text>'
            )

    shapes.extend(_path(track_xy, sx, sy))

    if plan and plan.home:
        home = to_xy(plan.home[0], plan.home[1], origin[0], origin[1])
        hx, hy = sx(home[0]), sy(home[1])
        shapes.append(f'<rect x="{hx - 6:.1f}" y="{hy - 6:.1f}" width="12" height="12" class="home"/>')
        shapes.append(f'<text x="{hx + 10:.1f}" y="{hy - 8:.1f}" class="label">Home</text>')
    if plan and mission:
        reached = {item.waypoint.id: item for item in mission.waypoints}
        for waypoint in plan.waypoints:
            point = to_xy(waypoint.lat, waypoint.lon, origin[0], origin[1])
            px, py = sx(point[0]), sy(point[1])
            result = reached.get(waypoint.id)
            kind = "wp-hit" if result is not None and result.reached else "wp-miss"
            shapes.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="6" class="{kind}"/>')
            shapes.append(
                f'<text x="{px + 9:.1f}" y="{py - 8:.1f}" class="label">{_esc(waypoint.id)}</text>'
            )
    elif plan:
        for waypoint in plan.waypoints:
            point = to_xy(waypoint.lat, waypoint.lon, origin[0], origin[1])
            px, py = sx(point[0]), sy(point[1])
            shapes.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="6" class="wp-unknown"/>')
            shapes.append(
                f'<text x="{px + 9:.1f}" y="{py - 8:.1f}" class="label">{_esc(waypoint.id)}</text>'
            )

    bar_m = 1000 if span > 2500 else 500 if span > 800 else 100
    bar_x, bar_y = margin, canvas_h - 28
    shapes.append(f'<line x1="{bar_x:.1f}" y1="{bar_y:.1f}" x2="{bar_x + bar_m * scale:.1f}" y2="{bar_y:.1f}" class="scale"/>')
    shapes.append(f'<text x="{bar_x:.1f}" y="{bar_y - 6:.1f}" class="label">{bar_m:g} m</text>')
    shapes.append(f'<line x1="{canvas_w - 36:.1f}" y1="78" x2="{canvas_w - 36:.1f}" y2="36" class="scale"/>')
    shapes.append(f'<polygon points="{canvas_w - 36:.1f},28 {canvas_w - 42:.1f},44 {canvas_w - 30:.1f},44" class="north"/>')
    shapes.append(f'<text x="{canvas_w - 42:.1f}" y="24" class="label">N</text>')

    title, subtitle = _heading(plan)
    svg = (
        f'<svg viewBox="0 0 {canvas_w:.0f} {canvas_h:.0f}" role="img" aria-label="{_esc(title)}">'
        + "".join(shapes)
        + "</svg>"
    )
    legend = _legend(plan, mission, facts, track_xy)
    body = (
        f"<header><h1>{_esc(title)}</h1><p>{_esc(subtitle)}</p></header>"
        f"<div class='layout'><div class='mapwrap'>{svg}</div>{legend}</div>"
    )
    return _page(title, body)


def _heading(plan: Plan | None) -> tuple[str, str]:
    """Title and subtitle come from this plan. A different mission does not reuse them."""
    if plan is None:
        return "No mission plan", "The plan file could not be read, so limits and waypoints are not drawn."
    title = plan.mission_id or "Mission id not in the plan"
    bits = []
    if plan.drone_id:
        bits.append(f"Drone {plan.drone_id}")
    if plan.date:
        bits.append(plan.date)
    if plan.planned_altitude_m is not None:
        bits.append(f"Cruise {plan.planned_altitude_m:.0f} m")
    subtitle = " · ".join(bits) if bits else "Drone, date, and cruise height are not in the plan."
    return title, subtitle


def _legend(plan: Plan | None, mission: MissionFacts | None, facts: FlightFacts | None, track_xy: list[tuple[Sample, float, float]]) -> str:
    colours = _colour_key(plan, mission, track_xy)
    notes = _flight_notes(plan, mission, facts)
    colour_items = "".join(
        f"<li><span class='swatch {css}'></span><span>{_esc(text)}</span></li>" for css, text in colours
    )
    note_items = "".join(f"<li>{_esc(text)}</li>" for text in notes)
    return (
        "<aside>"
        "<h2>Colours</h2>"
        f"<ul class='key'>{colour_items}</ul>"
        "<h2>This flight</h2>"
        f"<ul class='notes'>{note_items}</ul>"
        "</aside>"
    )


def _colour_key(plan: Plan | None, mission: MissionFacts | None, track_xy: list[tuple[Sample, float, float]]) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    if track_xy:
        items.append(("path", "Path flown"))
    if any(sample.outside_fence for sample, _, _ in track_xy):
        items.append(("fence-out", "Outside the allowed area"))
    if any(sample.over_altitude for sample, _, _ in track_xy):
        items.append(("alt", "Above the altitude limit"))
    if any(sample.inside_nofly for sample, _, _ in track_xy):
        items.append(("nofly-in", "Inside a no-fly zone"))
    if plan and len(plan.fence) >= 3:
        items.append(("area", "Allowed area"))
    if plan:
        for zone in plan.nofly:
            items.append(("zone", zone.name))
    if plan and plan.home:
        items.append(("home", "Home"))
    if mission is not None and plan and plan.waypoints:
        if any(item.reached for item in mission.waypoints):
            items.append(("hit", "Waypoint reached"))
        if any(not item.reached for item in mission.waypoints):
            items.append(("miss", "Waypoint missed"))
    elif plan and plan.waypoints:
        items.append(("unknown", "Waypoint, reach not checked"))
    return items


def _flight_notes(plan: Plan | None, mission: MissionFacts | None, facts: FlightFacts | None) -> list[str]:
    notes: list[str] = []
    window = _flight_window(facts)
    if window:
        notes.append(window)
    if plan is None:
        notes.append("No plan was loaded, so this picture is only the track.")
        return notes
    if mission is None:
        notes.append("The plan was not compared with the track, so reach and rule results are not marked.")
        return notes
    if mission.succeeded is True:
        notes.append("Completed successfully and safely.")
    elif mission.succeeded is False:
        notes.append("Not completed successfully and safely.")
    else:
        notes.append("Verdict incomplete. A required check had no answer.")
    missed = [item.waypoint.id for item in mission.waypoints if not item.reached]
    if missed:
        notes.append("Missed " + ", ".join(missed) + ".")
    elif plan.waypoints and mission.hits_follow_order:
        notes.append("Reached every waypoint in order.")
    if mission.fence_status == "breached":
        count = len(mission.fence_runs)
        word = "once" if count == 1 else f"{count} times"
        notes.append(f"Left the allowed area {word}.")
    elif mission.fence_status == "inside":
        notes.append("Stayed inside the allowed area.")
    elif mission.fence_status == "not_in_plan":
        notes.append("This plan has no allowed area.")
    for approach in mission.nofly:
        if approach.entered:
            notes.append(f"Entered {approach.zone.name}.")
        else:
            notes.append(f"Stayed out of {approach.zone.name}.")
    if mission.nofly_status == "not_in_plan":
        notes.append("This plan has no no-fly zone.")
    if mission.altitude_status == "breached" and plan.max_altitude_m is not None:
        notes.append(f"Above the {plan.max_altitude_m:.0f} m altitude limit.")
    elif mission.altitude_status == "inside" and plan.max_altitude_m is not None:
        notes.append(f"Within the {plan.max_altitude_m:.0f} m altitude limit.")
    if mission.speed_status == "breached" and plan.max_speed_mps is not None:
        notes.append(f"Above the {plan.max_speed_mps:.0f} m/s speed limit.")
    elif mission.speed_status == "inside" and plan.max_speed_mps is not None:
        notes.append(f"Within the {plan.max_speed_mps:.0f} m/s speed limit.")
    if mission.battery is not None:
        if mission.battery.status == "not_followed":
            notes.append("Did not fly straight home at the battery limit.")
        elif mission.battery.status == "followed":
            notes.append("Flew home when the battery rule required it.")
        elif mission.battery.status == "not_triggered":
            notes.append("Battery stayed above the return-home level.")
    return notes


def _flight_window(facts: FlightFacts | None) -> str:
    """Takeoff and landing only. No other clock is shown."""
    if facts is None or facts.takeoff is None or facts.takeoff.ts is None:
        return ""
    if facts.landing is None or facts.landing.ts is None:
        return ""
    start = facts.takeoff.ts.strftime("%H:%M:%S")
    end = facts.landing.ts.strftime("%H:%M:%S")
    return f"Takeoff to landing {start}–{end} UTC."


def _path(track_xy: list[tuple[Sample, float, float]], sx, sy) -> list[str]:
    if len(track_xy) < 2:
        return []
    pieces: list[str] = []
    chunk: list[str] = []
    current = ""
    for index in range(1, len(track_xy)):
        sample, east, north = track_xy[index]
        kind = _segment_class(sample)
        x1, y1 = sx(track_xy[index - 1][1]), sy(track_xy[index - 1][2])
        x2, y2 = sx(east), sy(north)
        if kind != current:
            if chunk:
                pieces.append(f'<polyline points="{" ".join(chunk)}" class="{current}"/>')
            chunk = [f"{x1:.1f},{y1:.1f}", f"{x2:.1f},{y2:.1f}"]
            current = kind
        else:
            chunk.append(f"{x2:.1f},{y2:.1f}")
    if chunk:
        pieces.append(f'<polyline points="{" ".join(chunk)}" class="{current}"/>')
    return pieces


def _segment_class(sample: Sample) -> str:
    if sample.inside_nofly:
        return "path-nofly"
    if sample.outside_fence:
        return "path-fence"
    if sample.over_altitude:
        return "path-alt"
    return "path"


def _origin(plan: Plan | None, samples: list[Sample]) -> tuple[float, float] | None:
    if plan and plan.home:
        return plan.home
    for sample in samples:
        if sample.lat is not None and sample.lon is not None and not sample.drop_position:
            return sample.lat, sample.lon
    return None


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _page(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>{_esc(title)}</title>
<style>
  html, body {{ height: 100%; margin: 0; overflow: hidden; }}
  body {{
    height: 100vh; display: flex; flex-direction: column; box-sizing: border-box;
    font-family: "Segoe UI", sans-serif; color: #1c1c1c; background: #f4f1ea;
  }}
  header {{ flex: 0 0 auto; padding: 10px 16px 6px; }}
  h1 {{ margin: 0; font-size: 18px; font-weight: 650; }}
  header p {{ margin: 2px 0 0; font-size: 13px; color: #444; }}
  .layout {{ flex: 1 1 auto; min-height: 0; display: flex; gap: 12px; padding: 0 12px 12px; }}
  .mapwrap {{ flex: 1 1 auto; min-width: 0; min-height: 0; background: #fbfaf7; border: 1px solid #d9d3c7; }}
  svg {{ width: 100%; height: 100%; display: block; }}
  aside {{ flex: 0 0 228px; min-height: 0; overflow: hidden; font-size: 13px; }}
  aside h2 {{ margin: 4px 0 6px; font-size: 11px; letter-spacing: 0.04em; text-transform: uppercase; color: #666; font-weight: 650; }}
  ul {{ list-style: none; margin: 0 0 10px; padding: 0; }}
  .key li, .notes li {{ display: flex; align-items: flex-start; gap: 8px; margin: 0 0 5px; line-height: 1.25; }}
  .notes li::before {{ content: ""; width: 5px; height: 5px; margin-top: 6px; border-radius: 50%; background: #1c1c1c; flex: 0 0 5px; }}
  .swatch {{ width: 14px; height: 10px; margin-top: 3px; flex: 0 0 14px; box-sizing: border-box; }}
  .swatch.path {{ background: #1d4e89; }}
  .swatch.fence-out {{ background: #e67e22; }}
  .swatch.alt {{ background: #7d3c98; }}
  .swatch.nofly-in {{ background: #c0392b; }}
  .swatch.area {{ background: #e5f0dc; border: 1px solid #2f6f3e; }}
  .swatch.zone {{ background: rgba(192, 57, 43, 0.2); border: 2px solid #c0392b; border-radius: 50%; }}
  .swatch.home {{ background: #1c1c1c; }}
  .swatch.hit {{ background: #1e8449; border-radius: 50%; }}
  .swatch.miss {{ background: #fff; border: 2px solid #c0392b; border-radius: 50%; }}
  .swatch.unknown {{ background: #f4f1ea; border: 1.5px solid #555; border-radius: 50%; }}
  .fence {{ fill: #e5f0dc; stroke: #2f6f3e; stroke-width: 2; }}
  .nofly {{ fill: rgba(192, 57, 43, 0.13); stroke: #c0392b; stroke-width: 2; }}
  .path {{ fill: none; stroke: #1d4e89; stroke-width: 2.5; stroke-linejoin: round; stroke-linecap: round; }}
  .path-fence {{ fill: none; stroke: #e67e22; stroke-width: 3.5; }}
  .path-alt {{ fill: none; stroke: #7d3c98; stroke-width: 3.5; }}
  .path-nofly {{ fill: none; stroke: #c0392b; stroke-width: 3.5; }}
  .home {{ fill: #1c1c1c; }}
  .wp-hit {{ fill: #1e8449; stroke: #145a32; stroke-width: 1; }}
  .wp-miss {{ fill: #fdfefe; stroke: #c0392b; stroke-width: 2.5; }}
  .wp-unknown {{ fill: #f4f1ea; stroke: #555; stroke-width: 1.5; }}
  .label {{ font-size: 12px; font-family: "Segoe UI", sans-serif; fill: #1c1c1c; }}
  .scale {{ stroke: #1c1c1c; stroke-width: 2; }}
  .north {{ fill: #1c1c1c; }}
</style>
</head>
<body>
{body}
</body>
</html>
"""
