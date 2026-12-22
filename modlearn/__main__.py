"""modlearn: learn the line's durations from the execution trace into each resource's LearnedDurations.

    python -m modlearn --basyx http://<host>:8081 [--influx http://<host>:8086] [--since 30d] [--dry-run]

InfluxDB's origin, organisation and token from --influx, --org and the environment's INFLUX_URL, INFLUX_ORG and
INFLUX_TOKEN.
"""
from __future__ import annotations

import argparse
import os

from modreg.service import AasServer

from .learn import MIN_RUNS, learn, write
from .model import Aas
from .trace import flux, parse_csv, query, runs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="modlearn", description=__doc__.splitlines()[0])
    parser.add_argument("--basyx", required=True, help="the AAS server the resource AASs are on")
    parser.add_argument("--influx", default=os.environ.get("INFLUX_URL", "http://localhost:8086"))
    parser.add_argument("--org", default=os.environ.get("INFLUX_ORG", "ap2030"))
    parser.add_argument("--bucket", default="execution", help="the trace's bucket (default: execution)")
    parser.add_argument("--since", default="30d", help="how far back runs are read (default: 30d)")
    parser.add_argument("--min-runs", type=int, default=MIN_RUNS)
    parser.add_argument("--dry-run", action="store_true", help="show what would be written, write nothing")
    args = parser.parse_args(argv)
    token = os.environ.get("INFLUX_TOKEN")
    if not token:
        parser.error("INFLUX_TOKEN is not set")
    text = flux(args.bucket, args.since)
    found = runs(parse_csv(query(args.influx, args.org, token, text)))
    print(f"{len(found)} runs since {args.since}")
    aas = Aas(AasServer(args.basyx))
    learned = learn(aas, found, f"{args.bucket}: exec_node, exec_step since {args.since}", args.min_runs)
    for item in learned:
        name = f"{item.resource.rsplit('/', 1)[-1]} {item.capability}"
        if item.fit is None:
            print(f"  {name}: skipped ({item.skipped})")
            continue
        q = item.fit.quantiles
        params = ", ".join(f"${i} = {v:.4g}" for i, v in sorted(item.fit.parameters.items()))
        print(f"  {name}: {item.fit.count} runs, {item.fit.residual} P50 {q['P50']:.3f}"
              + (f", P95 {q['P95']:.3f}" if "P95" in q else "") + (f"; {params}" if params else ""))
        for note in item.notes:
            print(f"      {note}")
    if not args.dry_run:
        for done in write(aas, learned):
            print(done)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
