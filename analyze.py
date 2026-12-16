"""Command-line drone mission analyzer.

Usage:
    py -3 analyze.py FLIGHT_LOG.csv MISSION_PLAN.json
    py -3 analyze.py FLIGHT_LOG.csv MISSION_PLAN.json --out output
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from mwlog.clean import clean
from mwlog.flight import analyse
from mwlog.mapfile import write_map
from mwlog.load import load_log, load_plan
from mwlog.mission import compare
from mwlog.report import render


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read a flight log and a mission plan, then write a plain-English summary and a map."
    )
    parser.add_argument("log", help="Flight log CSV (what the drone did)")
    parser.add_argument("plan", help="Mission plan JSON (what the drone was supposed to do)")
    parser.add_argument(
        "--out",
        default="output",
        help="Folder for the summary and the map (default: output). File names use the mission id.",
    )
    args = parser.parse_args(argv)
    try:
        return run(args.log, args.plan, args.out)
    except Exception as exc:  # a bad file should already be handled; this is a last resort
        print(f"The program hit an unexpected problem and did not finish the report.\n{exc}", file=sys.stderr)
        return 1


def run(log_path: str, plan_path: str, out_dir: str) -> int:
    samples, headers, log_findings, log_error = load_log(log_path)
    plan, plan_findings, plan_error = load_plan(plan_path)
    findings = list(log_findings) + list(plan_findings)

    facts = None
    mission = None
    if samples and log_error is None:
        samples, clean_findings = clean(samples, plan)
        findings.extend(clean_findings)
        facts = analyse(samples, plan, headers)
        if plan is not None and plan_error is None:
            mission, compare_findings = compare(samples, facts, plan)
            findings.extend(compare_findings)

    text = render(log_path, plan_path, plan, facts, mission, findings, log_error, plan_error)
    folder = Path(out_dir)
    folder.mkdir(parents=True, exist_ok=True)
    summary_name, map_name = _output_names(plan)
    summary_path = folder / summary_name
    map_path = folder / map_name
    summary_path.write_text(text, encoding="utf-8")
    write_map(map_path, samples, plan, facts, mission)

    print(f"Wrote {summary_path}")
    print(f"Wrote {map_path}")
    print()
    print(text)
    if log_error or plan_error:
        return 2
    return 0


def _output_names(plan) -> tuple[str, str]:
    """Name the report from the mission id, so a different mission does not overwrite this one."""
    mission_id = plan.mission_id if plan is not None and plan.mission_id else "unknown_mission"
    stem = _safe_stem(mission_id)
    return f"{stem}_summary.txt", f"{stem}_map.html"


def _safe_stem(path: str) -> str:
    raw = path.strip() or "unknown_mission"
    cleaned = []
    for character in raw:
        if character.isalnum() or character in "-_":
            cleaned.append(character)
        else:
            cleaned.append("_")
    name = "".join(cleaned).strip("_")
    while "__" in name:
        name = name.replace("__", "_")
    return name or "file"


if __name__ == "__main__":
    sys.exit(main())
