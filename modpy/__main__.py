"""Serve modules from their specs in Python.

    python -m modpy serve <spec.yaml> [<spec.yaml> ...] [--port 4840] [--speed 1] [--live [<item>,...]]
                          [--announce] [--packages <folder> [--package-port 8088]]
                          [--service-port 8000 [--data <folder>]] [--motion mqtt://<broker>] [--target <target>]

Every module is below /Objects/<Module> of one OPC UA server, its devices simulated (``SimPoints``).
``--live`` drives the items that have a ``device`` in their spec instead (``LivePoints``: a robot over
the C3 Bridge, a gripper over TCP, a USB camera); ``--live Robot`` only those items, the rest simulated. ``--announce`` announces the server by mDNS as FORTE does
(``_opcua-tcp._tcp``), so that the registration service finds it (modreg serve --discover), and a single module's own service as its Pi does
(``_aaspire-module._tcp``);
``--packages`` serves the modules' AASX files (``modreg package``), <Module>.aasx in that folder, where the
service fetches them (http://<host>:8088/<Module>.aasx). ``--service-port`` serves each module's own
service as a Pi's (health, position; modpy.service), its positions kept in ``--data``. ``--motion`` tells of the live
robots' joints over MQTT while they move (modpy.motion). ``--target``: the target of the specs this runs on, whose
``images`` say where its cameras' images go (their count and those not sent yet are kept in ``--data``).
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
from .server import ModuleServer
from .service import ModuleService, mac, object_name, send_package

log = logging.getLogger("modpy")
SERVICE = "_opcua-tcp._tcp.local."
MODULE_SERVICE = "_aaspire-module._tcp.local."         # a module's own service on its Pi, as deploy's module_service has it


def addresses() -> list[str]:
    """This host's IPv4 addresses, without the loopback; the cable's (eth0) first, by which the switch knows it."""
    import ifaddr
    found = sorted(ifaddr.get_adapters(), key=lambda adapter: adapter.name != "eth0")
    return [ip.ip for adapter in found for ip in adapter.ips if isinstance(ip.ip, str) and not ip.ip.startswith("127.")]


class Announced:
    """Services announced by mDNS as soon as this host has an address (a Pi's modules start before its network does):
    (type, name, port, properties) each. ``close`` takes them back, so that who listens hears it at once."""

    def __init__(self, services: list[tuple[str, str, int, dict]], retry: float = 2.0):
        self.services, self.retry = services, retry
        self.zeroconf, self.halt = None, threading.Event()
        self.thread = threading.Thread(target=self._announce, name="mdns", daemon=True)
        self.thread.start()

    def _announce(self) -> None:
        from zeroconf import ServiceInfo, Zeroconf
        while not (at := addresses()):
            if self.halt.wait(self.retry):
                return
        zeroconf = Zeroconf()
        try:
            for kind, name, port, properties in self.services:
                zeroconf.register_service(ServiceInfo(kind, f"{name}.{kind}", port=port, properties=properties,
                                                      parsed_addresses=at, server=f"{socket.gethostname()}.local."))
        except Exception as error:               # noqa: BLE001 (the modules are served without it, and a scan finds them)
            log.error("not announced by mDNS: %s", error)
        self.zeroconf = zeroconf

    def close(self) -> None:
        self.halt.set()
        self.thread.join(10)
        if self.zeroconf is not None:
            self.zeroconf.unregister_all_services()
            self.zeroconf.close()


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
    p.add_argument("--target", help="the target of the specs this runs on: where a live camera's images go")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("asyncua").setLevel(logging.WARNING)     # it tells of every read: on a Pi's SD card, for months
    runtimes = []
    paths = [p for given in args.specs                           # a * itself: PowerShell does not expand it
             for p in (sorted(given.parent.glob(given.name)) if "*" in given.name else [given])]
    if not paths:
        parser.error(f"no spec matches {' '.join(map(str, args.specs))}")
    for path in paths:
        spec = load(path)
        if args.target and args.target not in spec.targets:
            parser.error(f"{spec.module} has no target {args.target}: {', '.join(spec.targets)}")
        if args.live is None:
            points = SimPoints(spec, args.speed)
        else:
            points = LivePoints(spec, args.speed, set(filter(None, args.live.split(","))) or None,
                                images=(spec.targets[args.target].images or "") if args.target else "", data=args.data)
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
    packages = serve_packages(args.packages, args.package_port) if args.packages else None
    service = None
    if args.service_port:
        try:                                     # the modules are served without it, if its port is taken
            service = ModuleService(runtimes, args.service_port, args.data, args.packages, args.service_host).start()
        except OSError as e:
            log.error("the modules' service on %s:%d: %s", args.service_host, args.service_port, e)
    announced = None
    if args.announce:
        told = [(SERVICE, f"modpy_{args.port}", args.port, {"path": "/"})]
        if service and len(runtimes) == 1:       # a module on its own Pi: the registration asks it (deploy's register.py)
            told.append((MODULE_SERVICE, socket.gethostname().split(".")[0], args.service_port,
                         {"module": object_name(runtimes[0]), "mac": mac() or "", "path": "/"}))
        announced = Announced(told)
    try:
        asyncio.run(ModuleServer(runtimes, args.port).serve())
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        for rt in runtimes:
            rt.points.close()
        if announced:
            announced.close()
        if packages:
            packages.shutdown()
        if service:
            service.shutdown()


if __name__ == "__main__":
    main()
