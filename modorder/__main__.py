"""modorder: the order manager.

    modorder serve --basyx http://<host>:8081 --controller http://<host>:<port> [--store http://<host>:7878]
"""
from __future__ import annotations

import argparse
import os

from modreg.service import AasServer

from .adapting import Adapting
from .agents import Agents, Gateway
from .backends import BtController, StoreUnits
from .manager import Manager
from .planning import LINE, Planner
from .service import follow, serve


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="modorder", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("serve", help="run the order manager's HTTP API")
    p.add_argument("--basyx", required=True, help="the AAS server: the line, products and nests; the orders and their "
                                                 "Process AASs are kept there")
    p.add_argument("--controller", required=True, help="bt-controller's REST API, e.g. http://<host>:8000")
    p.add_argument("--agents", help="the agents' manager (aaspire_mas --http), e.g. http://<host>:8095: orders may then ask for the "
                                    "agents (D96); needs --gateway")
    p.add_argument("--gateway", help="the line's gateway, e.g. http://<host>:8096: an order is released only while its own orchestrator "
                                     "is in charge, and one for the agents is started, held and aborted there; where it asks for a "
                                     "key: LINE_KEY")
    p.add_argument("--store", help="the state store (SPARQL): the line's state when an order is planned, and how each "
                                   "unit ended")
    p.add_argument("--planner", help="pddl-planner's folder (default: beside aaspire-tools)")
    p.add_argument("--line", default=LINE, help=f"the line's AAS id, where an order names none (default: {LINE})")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8096)
    p.add_argument("--poll", type=float, default=2.0, help="seconds between progress queries (default: 2)")
    p.add_argument("--reconfigure", action="store_true", help="where no module can do a step of an order, plan the skill it "
                   "lacks and create it on the running module (modplan, modsync); without this the order is refused, and says "
                   "which module could be given which skill")
    p.add_argument("--learn", action="store_true", help="after each order, learn the line's durations from the trace "
                   "(modlearn, D65; InfluxDB from INFLUX_URL, INFLUX_ORG, INFLUX_TOKEN)")
    p.add_argument("--learn-valid-from", action="append", default=[], metavar="AAS=TIME", help="runs of this resource, or "
                   "of this type's, are learned from only from then on (its controller changed); may be repeated")
    args = parser.parse_args(argv)
    if args.agents and not args.gateway:
        parser.error("--agents needs --gateway")
    aas = AasServer(args.basyx)
    gateway = Gateway(args.gateway, os.environ.get("LINE_KEY", "")) if args.gateway else None
    learn = None
    if args.learn:
        from modlearn.run import learn_from_trace, valid_of
        valid = dict(map(valid_of, args.learn_valid_from))
        token = os.environ.get("INFLUX_TOKEN")
        influx, org = os.environ.get("INFLUX_URL", "http://influxdb:8086"), os.environ.get("INFLUX_ORG", "ap2030")
        if token:
            learn = lambda: print("\n".join(learn_from_trace(args.basyx, influx, org, token, valid=valid)), flush=True)  # noqa: E731
        else:
            print("--learn without INFLUX_TOKEN: the line's durations are not learned", flush=True)
    manager = Manager(aas, BtController(args.controller, aas, store=StoreUnits(args.store) if args.store else None),
                      Planner(args.planner, args.store, args.line), learn=learn, adapting=Adapting(args.reconfigure),
                      agents=Agents(args.agents, aas, gateway) if args.agents else None, gateway=gateway)
    follow(manager, args.poll)
    server = serve(manager, args.host, args.port)
    print(f"modorder on {args.host}:{args.port}, {len(manager.orders)} orders on {args.basyx}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
