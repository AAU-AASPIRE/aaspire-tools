"""The camera service: a module's cameras beside the FORTE that runs the module, on the same Raspberry Pi.

    python -m modpy camera <spec.yaml> [--target pi] [--data data] [--port 8001] [--simulate]

Each item with a ``device: {camera: ...}`` has its points served over Modbus at the address the spec gives
them (``modbus: {host, port}``: this computer only), where FORTE reads and writes them as any other IO. Its
images go to the target's ``images`` (an S3 bucket's URL), with the key in IMAGE_STORE_KEY and
IMAGE_STORE_SECRET; without it they are not kept. ``--simulate``: drawn vials instead of the camera.

Over HTTP, for the person at the station (<Item> may be left out where there is one camera):

    GET  /health                 ok or down, the troubles, each camera's points and the images still to be sent
    GET  /<Item>/snapshot.jpg    what the camera sees now
    GET  /<Item>/stream.mjpg     ... live, as a moving JPEG
    POST /<Item>/teach           the vial in front of the camera is a good one: ?limit=25&region=0.3,0.1,0.7,0.9
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
import os
from pathlib import Path
import threading
import time
import urllib.parse

from modgen.spec import ModuleSpec

from .camera import Camera, SimEye, UsbEye
from .images import S3, Images, Numbers
from .points import Points

log = logging.getLogger(__name__)


class Cameras(Points):
    """The cameras of a module as its points."""

    def __init__(self, spec: ModuleSpec, data: Path, store: S3 | None = None, simulate: bool = False):
        self.cameras: dict[str, Camera] = {}
        for name, eq in spec.equipment.items():
            if "camera" not in eq.device:
                continue
            folder = data / name
            numbers = Numbers(folder / "last")
            if store is None:
                numbers.known = True                      # nothing kept anywhere: nothing to replace
            images = Images(folder / "waiting", store, f"{spec.module}/{name}", numbers) if store else None
            eye = SimEye(eq.sim.get("camera") or {}, draw=True) if simulate else UsbEye(eq.device["camera"], folder)
            self.cameras[name] = Camera(name, eq, eye, spec.module, numbers, images)
        if not self.cameras:
            raise ValueError(f"{spec.module}: no item with a camera (device: {{camera: ...}})")

    def read(self, item: str, name: str):
        return self.cameras[item].read(name)

    def write(self, item: str, name: str, value) -> None:
        self.cameras[item].write(name, value)

    def tick(self, now: float) -> None:
        for camera in self.cameras.values():
            camera.tick(now)

    def close(self) -> None:
        for camera in self.cameras.values():
            camera.close()


def health(spec: ModuleSpec, points: Cameras) -> dict:
    problems, found = [], {}
    for name, camera in points.cameras.items():
        if camera.trouble:
            problems.append(f"{name}: {camera.trouble}")
        images = camera.images
        if images is not None and images.trouble:
            problems.append(f"{name}: images: {images.trouble}")
        found[name] = {"points": {p: camera.read(p) for p in camera_points()}, "simulated": isinstance(camera.eye, SimEye),
                       "images": None if images is None else {"store": f"{images.store.url}/{images.prefix}/",
                                                              "waiting": len(images.waiting())}}
    down = any(camera.trouble for camera in points.cameras.values())
    return {"module": spec.module, "status": "down" if down else "degraded" if problems else "ok", "problems": problems,
            "cameras": found}


def camera_points() -> list[str]:
    return ["Ready", "Done", "Passed", "Forced", "Armed", "ImageNo", "FailingEvery"]


def http(spec: ModuleSpec, points: Cameras, port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    """The service over HTTP, running in a thread."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path.strip("/")
            if path in ("", "health"):
                return self._json(200, health(spec, points))
            camera, what = self._camera(path)
            if camera is None or what not in ("snapshot.jpg", "stream.mjpg"):
                return self._json(404, {"error": "GET /health, /<camera>/snapshot.jpg or /<camera>/stream.mjpg"})
            if (shot := self._shot(camera)) is None:
                return self._json(503, {"error": camera.trouble or "no image"})
            if what == "snapshot.jpg":
                return self._send(200, "image/jpeg", shot)
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            try:
                while shot is not None:
                    self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n%b\r\n" % (len(shot), shot))
                    time.sleep(0.1)
                    shot = self._shot(camera)
            except OSError:                                # the viewer has gone
                pass

        def do_POST(self):
            url = urllib.parse.urlsplit(self.path)
            camera, what = self._camera(url.path.strip("/"))
            if camera is None or what != "teach":
                return self._json(404, {"error": "POST /<camera>/teach"})
            if not hasattr(camera.eye, "teach"):
                return self._json(409, {"error": "a simulated camera is not taught"})
            asked = dict(urllib.parse.parse_qsl(url.query))
            try:
                region = tuple(float(v) for v in asked["region"].split(",")) if "region" in asked else None
                limit = float(asked["limit"]) if "limit" in asked else None
                if region is not None and not (len(region) == 4 and 0 <= region[0] < region[2] <= 1 and 0 <= region[1] < region[3] <= 1):
                    raise ValueError("region: left, top, right, bottom as fractions of the image")
                return self._json(200, camera.eye.teach(limit, region))
            except ValueError as e:
                return self._json(400, {"error": str(e)})
            except RuntimeError as e:
                return self._json(503, {"error": str(e)})

        @staticmethod
        def _camera(path: str):
            item, _, what = path.rpartition("/")
            if not item and len(points.cameras) == 1:
                item = next(iter(points.cameras))
            return points.cameras.get(item), what

        @staticmethod
        def _shot(camera: Camera) -> bytes | None:
            image = camera.eye.newest()
            if image is None:
                return None
            data = io.BytesIO()
            image.save(data, "JPEG", quality=80)
            return data.getvalue()

        def _json(self, code: int, body: dict) -> None:
            self._send(code, "application/json", json.dumps(body, indent=1).encode())

        def _send(self, code: int, kind: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
    return server


def serve(spec: ModuleSpec, target: str, data: Path, port: int, simulate: bool = False, stop: threading.Event | None = None) -> None:
    """Until ``stop`` (or Ctrl+C)."""
    from .modbus import ModbusServer, PointsRegisters
    place = spec.targets[target]
    store = S3(place.images, os.environ.get("IMAGE_STORE_KEY", ""), os.environ.get("IMAGE_STORE_SECRET", "")) if place.images else None
    at = place.modbus or spec.modbus
    points = Cameras(spec, data, store, simulate)
    registers = PointsRegisters(spec, points, set(points.cameras))
    try:
        with ModbusServer(registers, registers.step, at.host, at.port):
            server = http(spec, points, port)
            log.info("%s: %s over Modbus at %s:%d, http://<this computer>:%d/health, images to %s", spec.module,
                     ", ".join(points.cameras), at.host, at.port, port, place.images or "nowhere")
            try:
                (stop or threading.Event()).wait()
            except KeyboardInterrupt:
                pass
            finally:
                server.shutdown()
                server.server_close()
    finally:
        points.close()
