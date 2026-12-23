"""modlearn: learn the line's durations from the execution trace into each resource's Variables/LearnedVariables.

    python -m modlearn --basyx http://<host>:8081 [--influx http://<host>:8086] [--since 30d] [--dry-run]

InfluxDB's origin, organisation and token from --influx, --org and the environment's INFLUX_URL, INFLUX_ORG and
INFLUX_TOKEN.
"""
from __future__ import annotations

import argparse
import os

from .learn import MIN_RUNS
from .run import learn_from_trace, valid_of


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="modlearn", description=__doc__.splitlines()[0])
    parser.add_argument("--basyx", required=True, help="the AAS server the resource AASs are on")
    parser.add_argument("--influx", default=os.environ.get("INFLUX_URL", "http://localhost:8086"))
    parser.add_argument("--org", default=os.environ.get("INFLUX_ORG", "ap2030"))
    parser.add_argument("--bucket", default="execution", help="the trace's bucket (default: execution)")
    parser.add_argument("--since", default="30d", help="how far back runs are read (default: 30d)")
    parser.add_argument("--valid-from", action="append", type=valid_of, default=[], metavar="AAS=TIME",
                        help="runs of this resource, or of this type's, count from then on (its controller changed)")
    parser.add_argument("--min-runs", type=int, default=MIN_RUNS)
    parser.add_argument("--dry-run", action="store_true", help="show what would be written, write nothing")
    args = parser.parse_args(argv)
    token = os.environ.get("INFLUX_TOKEN")
    if not token:
        parser.error("INFLUX_TOKEN is not set")
    for line in learn_from_trace(args.basyx, args.influx, args.org, token, args.bucket, args.since, args.min_runs,
                                 args.dry_run, dict(args.valid_from)):
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
