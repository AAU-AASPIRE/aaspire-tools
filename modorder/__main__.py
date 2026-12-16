"""modorder: the order manager.

    modorder serve --basyx http://<host>:8081 --controller http://<host>:<port> [--folder orders] [--allow-draft]
"""
from __future__ import annotations

import argparse

from modreg.service import AasServer

from .backends import BtController
from .manager import Manager
from .service import follow, serve


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="modorder", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("serve", help="run the order manager's HTTP API")
    p.add_argument("--basyx", required=True, help="the AAS server: product, nest and Process AASs; the Order AASs")
    p.add_argument("--controller", required=True, help="bt-controller's REST API, e.g. http://<host>:8000")
    p.add_argument("--folder", default="orders", help="where the orders are kept (default: orders)")
    p.add_argument("--allow-draft", action="store_true", help="run Draft Process AASs too, not only Approved ones")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8095)
    p.add_argument("--poll", type=float, default=2.0, help="seconds between progress queries (default: 2)")
    args = parser.parse_args(argv)
    aas = AasServer(args.basyx)
    manager = Manager(args.folder, BtController(args.controller, aas, allow_draft=args.allow_draft), aas)
    follow(manager, args.poll)
    server = serve(manager, args.host, args.port)
    print(f"modorder on {args.host}:{args.port}, {len(manager.orders)} orders kept in {args.folder}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
