"""The modules' own service, as a module's Pi has one (deploy's module_service), for the modules modpy
serves: what each module is, where it stands and how it is, over HTTP, for the registration
(deploy/register.py) and the web UI's production pages.

    GET /                               the modules served here and these endpoints
    GET /modules/<Module>/health        ok, degraded or down, the problems, the module and its devices
    GET /modules/<Module>/position      where it stands (404 until the registration set it)
    PUT /modules/<Module>/position      ... as the registration found it; kept in ``data`` across restarts
    GET /modules/<Module>/aas           its AASX file: its AAS and its components', with their pictures and CAD

Serving one module, it answers at /health, /position and /aas too, as a Pi's service does. ``<Module>``
is its object below /Objects of the OPC UA server (Loading). The module is read from the running
program itself, not over OPC UA: its state, whether it is occupied, its offered skills' states, and
each device: a robot's C3 Bridge connected or not, an item simulated. Plain HTTP, any origin may read
(the lab network is closed).
"""
from __future__ import annotations

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import threading

from modgen.library import SKILL_STATES, STATES

from .machines import name_of
from .run import Runtime

log = logging.getLogger(__name__)

AASX = ".aasx"
TROUBLED = {"Aborting", "Aborted"}       # a stopped module is as it should be when the line is not running


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def object_name(rt: Runtime) -> str:
    return rt.spec.opcua_root.rstrip("/").rsplit("/", 1)[-1]


def devices(rt: Runtime) -> dict:
    """Each item: driven (its driver, where, connected or why not) or simulated."""
    from .devices import C3Robot, Gripper, LivePoints        # (devices builds on run)
    driven = rt.points.devices if isinstance(rt.points, LivePoints) else {}
    found = {}
    for item in rt.spec.equipment:
        drv = driven.get(item)
        if isinstance(drv, C3Robot):
            found[item] = {"driver": "c3bridge", "address": f"{drv.bridge.host}:{drv.bridge.port}",
                           "connected": drv.connected, **({"trouble": drv.trouble} if drv.trouble else {})}
        elif isinstance(drv, Gripper):
            found[item] = {"driver": "tcp", "address": f"{drv.link.host}:{drv.link.port}"}
        else:
            found[item] = {"driver": "simulated"}
    return found


def module(rt: Runtime) -> dict:
    with rt.lock:
        inputs = {item: rt.equipment[item].inputs() for item in rt.spec.equipment}
        return {"name": object_name(rt), "state": name_of(STATES, rt.module.state),
                "occupied": rt.module.occupation.occupied,
                "skills": {name: name_of(SKILL_STATES, skill.state) for name, skill in rt.offered.items()},
                "inputs": inputs}


def judge(found: dict) -> tuple[str, list[str]]:
    """ok, degraded or down, and why: a robot not reached is down; a robot whose program waits for no
    job and runs none, an item simulated while others are live, or an aborted module is degraded."""
    down, degraded = [], []
    live = any(d["driver"] != "simulated" for d in found["devices"].values())
    for item, d in found["devices"].items():
        if d["driver"] == "c3bridge" and not d["connected"]:
            down.append(f"{item}: no answer from its C3 Bridge at {d['address']}{': ' + d['trouble'] if d.get('trouble') else ''}")
        elif d["driver"] == "c3bridge":
            seen = found["module"]["inputs"].get(item, {})
            if {"Ready", "Busy"} <= set(seen) and not seen["Ready"] and not seen["Busy"]:
                degraded.append(f"{item}: its program runs no job and waits for none (not Ready): select it on the smartPAD and run it")
        elif d["driver"] == "simulated" and live:
            degraded.append(f"{item}: simulated")
    if found["module"]["state"] in TROUBLED:
        degraded.append(f"module {found['module']['state']}")
    return ("down" if down else "degraded" if degraded else "ok"), down + degraded


def host() -> dict:
    """The computer the modules run on, as a Pi's service reports its Pi: load, memory, disk, uptime."""
    found = {}
    try:
        found["load"] = [float(v) for v in Path("/proc/loadavg").read_text().split()[:3]]
        found["uptime_s"] = int(float(Path("/proc/uptime").read_text().split()[0]))
        info = {k: int(v.split()[0]) for k, v in (line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())}
        found["memory_used"] = round(1 - info["MemAvailable"] / info["MemTotal"], 3)
        disk = os.statvfs("/")
        found["disk_used"] = round(1 - disk.f_bavail / disk.f_blocks, 3)
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    return found


def health(rt: Runtime) -> dict:
    found = {"at": now(), "containers": None, "ports": {"opcua": True, "management": False},
             "program": {"deployed": True, "application": f"modpy: {rt.spec.project}"},
             "module": module(rt), "devices": devices(rt), "pi": host()}
    found["status"], found["problems"] = judge(found)
    return found


def send_package(request: BaseHTTPRequestHandler, path: Path) -> None:
    """Answer with an AASX file; 304 without it to who has this one already (its ETag), 404 if there is none."""
    try:
        if path.suffix != AASX:
            raise OSError("not an AASX file")
        stat, data = path.stat(), path.read_bytes()
    except OSError:
        return request.send_error(404)
    tag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
    known = request.headers.get("If-None-Match") == tag
    request.send_response(304 if known else 200)
    request.send_header("ETag", tag)
    request.send_header("Access-Control-Allow-Origin", "*")
    if not known:
        request.send_header("Content-Type", "application/asset-administration-shell-package")
        request.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        request.send_header("Content-Length", str(len(data)))
    request.end_headers()
    if not known:
        request.wfile.write(data)


class ModuleService:
    """The service of the modules ``runtimes``, on ``port``, their positions kept in ``data``."""

    def __init__(self, runtimes: list[Runtime], port: int = 8000, data: Path = Path("data"),
                 packages: Path | None = None, host: str = "0.0.0.0"):
        self.runtimes = {object_name(rt): rt for rt in runtimes}
        self.data, self.packages = Path(data), packages
        self.lock = threading.Lock()
        service = self

        class Handler(BaseHTTPRequestHandler):
            def do_OPTIONS(self):
                self.send_response(204)
                self._cors()
                self.end_headers()

            def do_GET(self):
                service.answer(self, "GET")

            def do_PUT(self):
                service.answer(self, "PUT")

            def _cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, PUT, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "*")

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.port = self.server.server_address[1]

    def start(self) -> "ModuleService":
        threading.Thread(target=self.server.serve_forever, name="module-service", daemon=True).start()
        return self

    def shutdown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def answer(self, request: BaseHTTPRequestHandler, method: str) -> None:
        parts = [p for p in request.path.split("?")[0].split("/") if p]
        if parts[:1] == ["modules"] and len(parts) == 3:
            name, what = parts[1], parts[2]
        elif len(parts) == 1 and len(self.runtimes) == 1:            # one module: a Pi's paths
            name, what = next(iter(self.runtimes)), parts[0]
        elif not parts and method == "GET":
            return self._send(request, 200, {"module": next(iter(self.runtimes)) if len(self.runtimes) == 1 else None,
                                             "modules": list(self.runtimes), "mac": None,
                                             "endpoints": [f"/modules/<Module>/{e}" for e in ("health", "position", "aas")]})
        else:
            return self._send(request, 404, {"detail": "not found"})
        rt = self.runtimes.get(name)
        if rt is None:
            return self._send(request, 404, {"detail": f"no module {name} here: {', '.join(self.runtimes)}"})
        if what == "health" and method == "GET":
            return self._send(request, 200, health(rt))
        if what == "position" and method == "GET":
            found = self._position(name)
            return self._send(request, 200, found) if found else \
                self._send(request, 404, {"detail": "not placed yet: the registration sets it"})
        if what == "position" and method == "PUT":
            try:
                length = int(request.headers.get("Content-Length") or 0)
                position = json.loads(request.rfile.read(length) or b"{}")
                if not isinstance(position, dict) or not isinstance(position.get("pose"), dict):
                    raise ValueError("a position has a pose")
            except ValueError as e:
                return self._send(request, 422, {"detail": str(e)})
            position["at"] = position.get("at") or now()
            self._keep(name, position)
            return self._send(request, 200, position)
        if what == "aas" and method == "GET":
            if self.packages is None:
                return self._send(request, 404, {"detail": "no AASX file: modreg package writes it, --packages names its folder"})
            return send_package(request, self.packages / f"{name}{AASX}")
        return self._send(request, 404, {"detail": "not found"})

    def _position(self, name: str) -> dict | None:
        try:
            return json.loads((self.data / f"{name}.position.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _keep(self, name: str, position: dict) -> None:
        with self.lock:
            self.data.mkdir(parents=True, exist_ok=True)
            tmp = self.data / f"{name}.position.json.tmp"
            tmp.write_text(json.dumps(position, indent=2), encoding="utf-8")
            tmp.replace(self.data / f"{name}.position.json")

    @staticmethod
    def _send(request: BaseHTTPRequestHandler, code: int, body: dict) -> None:
        data = json.dumps(body).encode("utf-8")
        request.send_response(code)
        request.send_header("Content-Type", "application/json")
        request.send_header("Content-Length", str(len(data)))
        request.send_header("Access-Control-Allow-Origin", "*")
        request.end_headers()
        request.wfile.write(data)
