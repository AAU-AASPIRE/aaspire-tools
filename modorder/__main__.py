"""modorder: the order manager.

    modorder serve --basyx http://<host>:8081 --controller http://<host>:<port> [--store http://<host>:7878]
"""
from __future__ import annotations

import argparse

from modreg.service import AasServer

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
    p.add_argument("--store", help="the state store (SPARQL): the line's state when an order is planned, and how each "
                                   "unit ended")
    p.add_argument("--planner", help="pddl-planner's folder (default: beside aaspire-tools)")
    p.add_argument("--line", default=LINE, help=f"the line's AAS id, where an order names none (default: {LINE})")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8096)
    p.add_argument("--poll", type=float, default=2.0, help="seconds between progress queries (default: 2)")
    args = parser.parse_args(argv)
    aas = AasServer(args.basyx)
    manager = Manager(aas, BtController(args.controller, aas, store=StoreUnits(args.store) if args.store else None), Planner(args.planner, args.store, args.line))
    follow(manager, args.poll)
    server = serve(manager, args.host, args.port)
    print(f"modorder on {args.host}:{args.port}, {len(manager.orders)} orders on {args.basyx}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
