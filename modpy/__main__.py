"""Serve modules from their specs in Python.

    python -m modpy serve <spec.yaml> [<spec.yaml> ...] [--port 4840] [--speed 1] [--live [<item>,...]]
                          [--announce] [--packages <folder> [--package-port 8088]]
                          [--service-port 8000 [--data <folder>]] [--motion mqtt://<broker>]
    python -m modpy camera <spec.yaml> [--target pi] [--data data] [--port 8001] [--simulate]

Every module is below /Objects/<Module> of one OPC UA server, its devices simulated (``SimPoints``).
``--live`` drives the items that have a ``device`` in their spec instead (``LivePoints``: a robot over
the C3 Bridge, a gripper over TCP); ``--live Robot`` only those items, the rest simulated. ``--announce`` announces the server by mDNS as FORTE does
(``_opcua-tcp._tcp``), so that the registration service finds it (modreg serve --discover);
``--packages`` serves the modules' AASX files (``modreg package``), <Module>.aasx in that folder, where the
service fetches them (http://<host>:8088/<Module>.aasx). ``--service-port`` serves each module's own
service as a Pi's (health, position; modpy.service), its positions kept in ``--data``. ``--motion`` tells of the live
robots' joints over MQTT while they move (modpy.motion).

``camera`` runs only the module's cameras, beside the FORTE that runs the module (modpy.camera_service).
"""
from __future__ import annotations

import argparse
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
from pathlib import Path
import socket
import threading

from modgen import load

from .devices import LivePoints
from .motion import follow
from .points import SimPoints
from .run import Runtime
from .service import ModuleService, send_package

log = logging.getLogger("modpy")
SERVICE = "_opcua-tcp._tcp.local."


def addresses() -> list[str]:
    """This host's IPv4 addresses, without the loopback."""
    import ifaddr
    return [ip.ip for adapter in ifaddr.get_adapters() for ip in adapter.ips
            if isinstance(ip.ip, str) and not ip.ip.startswith("127.")]


def announce(name: str, port: int):
    """Announce the OPC UA server by mDNS, as OPC UA's multicast discovery (LDS-ME) has it."""
    from zeroconf import ServiceInfo, Zeroconf
    info = ServiceInfo(SERVICE, f"{name}.{SERVICE}", port=port, properties={"path": "/"},
                       addresses=[socket.inet_aton(a) for a in addresses()], server=f"{socket.gethostname()}.local.")
    zeroconf = Zeroconf()
    zeroconf.register_service(info)
    return zeroconf, info


def serve_packages(folder: Path, port: int) -> ThreadingHTTPServer:
    """The AASX files in ``folder`` at http://<host>:<port>/<Module>.aasx, read again at every request."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            send_package(self, folder / Path(self.path.split("?")[0]).name)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="modpy", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("serve", help="serve modules over OPC UA, their devices simulated or live")
    p.add_argument("specs", nargs="+", type=Path)
    p.add_argument("--port", type=int, default=4840)
    p.add_argument("--speed", type=float, default=1.0, help="simulated jobs that much quicker")
    p.add_argument("--live", nargs="?", const="", metavar="ITEMS",
                   help="drive the items' devices (all, or these, comma separated) instead of simulating them")
    p.add_argument("--announce", action="store_true", help="announce the server by mDNS")
    p.add_argument("--packages", type=Path, metavar="FOLDER", help="serve the modules' AASX files in this folder")
    p.add_argument("--package-port", type=int, default=8088)
    p.add_argument("--service-port", type=int, help="serve the modules' own service (health, position) on this port")
    p.add_argument("--service-host", default="0.0.0.0", help="the address the service listens on (default: all)")
    p.add_argument("--data", type=Path, default=Path("data"), help="where the service keeps the modules' positions")
    p.add_argument("--motion", metavar="MQTT_URL", help="tell of the live robots' joint angles on aaspire/<line>/robot/<Module>/motion")
    p.add_argument("--line", default="lab", help="the line in that topic")
    c = sub.add_parser("camera", help="serve a module's cameras to the FORTE beside it, over Modbus")
    c.add_argument("spec", type=Path)
    c.add_argument("--target", default="pi", help="the target of the spec this runs on (its Modbus server, its images)")
    c.add_argument("--data", type=Path, default=Path("data"), help="where the count and unsent images are kept")
    c.add_argument("--port", type=int, default=8001, help="the service's own port (health, live picture)")
    c.add_argument("--simulate", action="store_true", help="drawn vials instead of the camera")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if args.command == "camera":
        from .camera_service import serve
        spec = load(args.spec)
        if args.target not in spec.targets:
            parser.error(f"{spec.module} has no target {args.target}: {', '.join(spec.targets)}")
        return serve(spec, args.target, args.data, args.port, args.simulate)

    from .server import ModuleServer             # not above: the camera runs where no OPC UA is installed
    runtimes = []
    paths = [p for given in args.specs                           # a * itself: PowerShell does not expand it
             for p in (sorted(given.parent.glob(given.name)) if "*" in given.name else [given])]
    if not paths:
        parser.error(f"no spec matches {' '.join(map(str, args.specs))}")
    for path in paths:
        spec = load(path)
        if args.live is None:
            points = SimPoints(spec, args.speed)
        else:
            points = LivePoints(spec, args.speed, set(filter(None, args.live.split(","))) or None)
            log.info("%s: live %s", spec.module, sorted(points.devices) or "(no item has a device)")
        runtimes.append(Runtime(spec, points))
    if args.motion:
        try:                                     # the robots are served without it
            follow(runtimes, args.motion, args.line)
        except Exception as e:                   # no paho-mqtt, no such URL
            log.error("the robots' motion is not told: %s", e)
    stop = threading.Event()
    for rt in runtimes:
        threading.Thread(target=rt.loop, args=(stop,), name=rt.spec.module, daemon=True).start()
    announced = announce(f"modpy_{args.port}", args.port) if args.announce else None
    packages = serve_packages(args.packages, args.package_port) if args.packages else None
    service = None
    if args.service_port:
        try:                                     # the modules are served without it, if its port is taken
            service = ModuleService(runtimes, args.service_port, args.data, args.packages, args.service_host).start()
        except OSError as e:
            log.error("the modules' service on %s:%d: %s", args.service_host, args.service_port, e)
    try:
        asyncio.run(ModuleServer(runtimes, args.port).serve())
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        for rt in runtimes:
            rt.points.close()
        if announced:
            announced[0].unregister_service(announced[1])
            announced[0].close()
        if packages:
            packages.shutdown()
        if service:
            service.shutdown()


if __name__ == "__main__":
    main()
