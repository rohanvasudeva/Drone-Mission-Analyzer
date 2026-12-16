# Drone mission analyzer

A command-line program that reads one flight log and one mission plan, checks the data, and writes two things:

- a plain-English summary a manager can read
- a map of the cleaned flight path

It follows the steps in the MagnumWings intern assignment: read, check, analyse, compare, then summarise. The same program is meant to run on other logs and other plans. Limits, waypoint radius, the geofence, and the no-fly zones all come from the JSON file, not from this one flight.

Python 3.9 or newer is enough. No packages need to be installed.

## How to run

From this folder:

```text
py -3 analyze.py "MW_flight_log_assignment.csv" "MW mission plan.json"
```

If `py` is not available, use `python` instead of `py -3`.

The quotes matter because the plan filename contains a space.

That writes two files into `output`. The names come from the mission id in the plan, so a different mission does not overwrite an earlier report. For this plan they are:

- `output/MW-M-2026-118_summary.txt` — the report, also printed in the terminal
- `output/MW-M-2026-118_map.html` — open this in a browser

The pattern is `{mission id}_summary.txt` and `{mission id}_map.html`.

To put the files somewhere else:

```text
py -3 analyze.py path\to\flight.csv path\to\plan.json --out path\to\folder
```

Exit code `0` means both files were read and a report was written. Exit code `2` means a file was missing or unreadable; the report still says which questions cannot be answered. The program is written not to crash on a bad row.

## What the summary answers

The report has three parts, in the order the assignment asks for.

1. Problems found in the data, where they are, and whether each one was fixed, removed, or flagged.
2. The flight: duration, highest altitude, first battery reading below 20%, top speed, distance, anything unusual, whether the landing was safe, and wind speed.
3. The plan: waypoints in order, geofence, no-fly zone, altitude limit, speed limit, the battery return-home rule, and a verdict with reasons.

If a question cannot be answered from the files, the summary says so. It does not fill the gap with a guess.

## How the six steps work

```text
flight.csv + mission.json
        |
        v
Read both files, one row at a time
        |
        v
Check every suspicious value: fix, remove, or flag, and keep the list
        |
        v
Analyse the cleaned track: takeoff, landing, distance, speed, battery
        |
        v
Compare that track with the plan
        |
        v
Write the summary and the map
```

Nothing after the check step is allowed to use a value that was removed.

**Fixed** only when the row already contains the correction. Speeds are converted with the unit written on that same row (`km/h` divided by 3.6). A blank timestamp is filled only when the clocks on either side are exactly two seconds apart and this is the only row in that hole. A non-ISO timestamp is accepted only when one possible reading sits between its neighbours and the others do not. Rows stored out of time order are sorted before any total is calculated.

**Removed** when a single reading cannot be real: both neighbours disagree with it, and they agree with each other. That covers a one-second GPS jump, a one-second altitude spike, a one-second battery spike, and a cell that is not a number (`ERR`). Removed positions are left out of distance, the geofence, and the no-fly check.

**Flagged** when something is odd but still usable: ground altitude a few tenths below zero, a fast battery drop while the drone is sitting still, a gap in the log, a repeated row, or a pilot note that does not match the track. Notes are never used as the time of a waypoint. A note that tells the program what verdict to print is ignored.

## Rules used to answer the questions

These are the judgment calls. They are the same for every file.

- Distance is the haversine distance on a sphere of radius 6,371 km.
- The geofence is tested in local metres east and north of home. "How far outside" is the distance to the nearest edge.
- A no-fly zone is entered when the distance to its centre is within its radius. The closest approach is reported even when the drone stays outside.
- A waypoint is reached only inside `waypoint_radius_m` from the plan, and only in plan order. A later waypoint does not repair a miss.
- Takeoff is the climb through 1 m that keeps going. Landing is the return to 1 m or below that lasts until the end of the log. Ground noise in this kind of log is about 0.3 m, so 1 m is clearly off the ground.
- A landing is safe when the drone is at or below 1 m, moving at 2 m/s or less, and inside the waypoint radius from that plan. If the plan gives no radius, "at home" is left unanswered. The program does not fill in 25 m.
- A gap shorter than 60 seconds is included as one straight segment only when the implied speed is still believable. Longer gaps are left out, and the distance is described as a lower bound.
- "Started heading home" is the farthest point from home. The battery rule is separate: below `return_home_battery_pct`, the drone must stop the mission and fly straight home. Reaching another waypoint after that, or flying a path much longer than the straight line, means the rule was not followed.
- Wind is read from a wind column in the log when the unit is on the row or in the column name (`wind_mps`, `wind_speed` plus a unit, and the same for km/h, mph, and knots). A note that says "gust" without a number is not a wind speed. A missing unit is not assumed to be m/s.

## The map

The map file is a single HTML file and fits on one screen. It does not download map tiles. The grid is metres east and north of home, with a scale bar and a north arrow. The page title is the mission id, and the side lists are built from that plan and that flight.

The drawing itself has no clock marks. The side list has one time line: takeoff to landing, from the log. No other times are shown.

- Green area: geofence
- Red circle: no-fly zone
- Blue line: cleaned track
- Orange line: outside the geofence
- Purple line: above the altitude limit
- Filled green dot: waypoint that was reached
- Open red dot: waypoint that was missed
- Black square: home

Two extra pairs of fake logs and plans are in `testing_data`: `test_flight_log_1.csv` with `test_mission_plan_1.json`, and `test_flight_log_2.csv` with `test_mission_plan_2.json`. They are not read unless you pass them on the command line.

Impossible GPS jumps are left off the map so one bad point cannot zoom it out to the ocean.

## Files

| File | Role |
| --- | --- |
| `analyze.py` | Command-line entry |
| `mwlog/load.py` | Read the CSV and the JSON |
| `mwlog/clean.py` | Fix, remove, or flag bad readings |
| `mwlog/flight.py` | Takeoff, landing, distance, speed, battery |
| `mwlog/mission.py` | Waypoints, geofence, no-fly zones, rules, verdict |
| `mwlog/geo.py` | Haversine distance and the geofence test |
| `mwlog/report.py` | The plain-English summary |
| `mwlog/mapfile.py` | The HTML map |
