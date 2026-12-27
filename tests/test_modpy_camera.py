"""The inspection module's camera (modpy.camera, images, modbus, camera_service): the points' logic, vials made to
fail, the images kept and sent, the evaluation, and the points over Modbus as FORTE reads them."""
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request

import pytest

from modgen.spec import ModuleSpec
from modgen.library import SKILL_STATES as S, STATES as M
from modpy.camera import Camera, Look, SimEye, UsbEye, vial
from modpy.camera_service import Cameras, health, http
from modpy.images import S3, Images, Numbers
from modpy.modbus import ModbusServer, PointsRegisters
from modpy.points import SimPoints
from modpy.run import Runtime

EVERY = {"minimum": 0, "maximum": 100, "default": 0}
SPEC = {
    "module": "Inspection", "project": "InspectionModule", "package": "inspection", "opcua_root": "/Objects/Inspection",
    "equipment": {"SideCamera": {
        "kind": "Camera",
        "inputs": {"Ready": {"modbus": "d0"}, "Done": {"modbus": "d1"}, "Passed": {"modbus": "d2"}, "Forced": {"modbus": "d3"},
                   "Armed": {"modbus": "d4"}, "ImageNo": {"type": "LREAL", "modbus": "i0"},
                   "FailingEvery": {"type": "LREAL", "modbus": "i1"}},
        "outputs": {"Trigger": {"modbus": "c0"}, "FailNext": {"modbus": "c1"}, "SetEvery": {"modbus": "c2"},
                    "Every": {"type": "LREAL", "modbus": "h0"}},
        "commands": {"Idle": {}, "Capture": ["Trigger"], "FailNext": ["FailNext"],
                     "SetEvery": [{"Every": "Arg", "for": "100ms"}, {"Every": "Arg", "SetEvery": True}]},
        "sim": {"camera": {"seconds": 0.4, "bad": [2]}}, "device": {"camera": {"source": 0}}}},
    "skills": {
        "CaptureSide": {"equipment": "SideCamera", "command": "Capture", "precondition": "Ready AND NOT Done",
                        "postcondition": "Done", "timeout": "5s",
                        "results": {"Passed": "Passed", "ImageNo": "ImageNo", "Forced": "Forced"}},
        "ArmFailure": {"equipment": "SideCamera", "command": "FailNext", "postcondition": "Armed", "timeout": "2s"},
        "SetFailureRate": {"equipment": "SideCamera", "command": "SetEvery", "parameters": {"Vials": EVERY}, "arg": "Vials",
                           "postcondition": "ABS(FailingEvery - Vials) <= 0.5 AND NOT Armed", "timeout": "2s"}},
    "composites": {
        "Inspection": {"execute": ["CaptureSide"], "results": {r: f"CaptureSide.{r}" for r in ("Passed", "ImageNo", "Forced")}},
        "FailNext": {"execute": ["ArmFailure"]},
        "FailEvery": {"parameters": {"Vials": EVERY}, "execute": [{"SetFailureRate": {"Vials": "Vials"}}]}},
}


def spec(**changes) -> ModuleSpec:
    return ModuleSpec.model_validate({**SPEC, **changes})


class Bench:
    """The module on a clock of the test's own."""

    def __init__(self, given: ModuleSpec):
        self.now = 0.0
        self.points = SimPoints(given)
        self.rt = Runtime(given, self.points, clock=lambda: self.now)
        self.camera = self.points.cameras["SideCamera"]
        self.rt.module.occupation.occupy("test")
        assert self.rt.module.command("Reset", "test") == (True, 0)
        self.until(lambda: self.rt.module.state == M["Idle"])
        assert self.rt.module.command("Start", "test") == (True, 0)
        self.until(lambda: self.rt.module.state == M["Execute"])

    def until(self, what, seconds=10.0):
        ends = self.now + seconds
        while not what():
            assert self.now < ends, "too late"
            self.now += 0.01
            self.rt.tick()

    def run(self, name, **parameters) -> dict:
        skill = self.rt.offered[name]
        accepted, error = skill.start("test", parameters)
        assert accepted, error
        self.until(lambda: skill.state in (S["Succeeded"], S["Failed"]))
        assert skill.state == S["Succeeded"], skill.error
        found = dict(skill.results)
        self.until(lambda: skill.state == S["Idle"])
        return found


def test_an_inspection_reports_the_verdict_and_the_images_number():
    bench = Bench(spec())
    found = [bench.run("Inspection") for _ in range(3)]
    assert [f["Passed"] for f in found] == [True, False, True]            # the simulated camera's second vial is bad
    assert [f["ImageNo"] for f in found] == [1.0, 2.0, 3.0]
    assert not any(f["Forced"] for f in found)


def test_fail_next_rejects_the_next_vial_only_and_says_it_was_told_to():
    bench = Bench(spec())
    bench.run("FailNext")
    assert bench.camera.armed
    bench.run("FailNext")                                                  # already armed: still one vial
    first, second, third = (bench.run("Inspection") for _ in range(3))
    assert (first["Passed"], first["Forced"]) == (False, True)
    assert (second["Passed"], second["Forced"]) == (False, False)          # on the simulated camera's list
    assert (third["Passed"], third["Forced"]) == (True, False)


def test_fail_every_rejects_every_nth_vial_until_it_is_zero():
    bench = Bench(spec(equipment={"SideCamera": {**SPEC["equipment"]["SideCamera"], "sim": {"camera": {"seconds": 0.1}}}}))
    bench.run("Inspection")
    bench.run("FailEvery", Vials=3.0)
    assert [bench.run("Inspection")["Forced"] for _ in range(6)] == [False, False, True, False, False, True]
    bench.run("FailNext")
    bench.run("FailEvery", Vials=0.0)                                      # drops the armed one too
    assert not any(bench.run("Inspection")["Forced"] for _ in range(4))


def test_a_look_cut_short_is_not_counted_and_done_waits_for_the_verdicts_points():
    eq = spec().equipment["SideCamera"]
    camera = Camera("SideCamera", eq, SimEye({"seconds": 1.0}))
    camera.write("Trigger", True)
    camera.tick(0.0)
    camera.tick(0.5)
    camera.write("Trigger", False)
    camera.tick(2.0)
    assert not camera.read("Done") and camera.read("ImageNo") == 0
    camera.write("Trigger", True)
    camera.tick(3.0)
    camera.tick(4.0)
    assert camera.read("ImageNo") == 1 and camera.read("Passed") and not camera.read("Done")
    camera.tick(4.11)
    assert camera.read("Done")
    camera.write("Trigger", False)
    assert not camera.read("Done") and camera.read("Passed")


# The image store ----------------------------------------------------------------------------------------------

class Store:
    """A bucket in memory with S3's PUT, GET, DELETE and list; ``down``: it answers 503. ``days``: how long ago it got
    an object (0)."""

    def __init__(self):
        self.objects, self.down, self.signed, self.days = {}, False, [], {}
        store = self

        class Handler(BaseHTTPRequestHandler):
            def do_PUT(self):
                data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                store.signed.append(self.headers.get("Authorization", ""))
                if not store.down and self.path.count("/") > 1:
                    store.objects[self.path.split("/", 2)[2]] = data
                self._answer(503 if store.down else 200)

            def do_GET(self):
                if self.path.count("/") > 1:
                    data = store.objects.get(self.path.split("/", 2)[2])
                    return self._answer(404 if data is None else 200, (data or b"").decode("latin-1"))
                now = datetime.now(timezone.utc)
                keys = "".join(f"<Contents><Key>{k}</Key><LastModified>{now - timedelta(days=store.days.get(k, 0)):%Y-%m-%dT%H:%M:%SZ}"
                               "</LastModified></Contents>" for k in sorted(store.objects))
                self._answer(503 if store.down else 200, f"<ListBucketResult xmlns='http://s3'><IsTruncated>false</IsTruncated>{keys}</ListBucketResult>")

            def do_DELETE(self):
                store.objects.pop(self.path.split("/", 2)[2], None)
                self._answer(204)

            def _answer(self, code, body=""):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body.encode())

            def log_message(self, *args):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.s3 = S3(f"http://127.0.0.1:{self.server.server_port}/inspection", "key", "secret")


@pytest.fixture
def store():
    found = Store()
    yield found
    found.server.shutdown()
    found.server.server_close()


def soon(what, seconds=5.0):
    ends = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < ends, "too late"
        time.sleep(0.02)


def test_images_wait_on_the_disk_until_the_store_has_them(tmp_path, store):
    store.down = True
    numbers = Numbers(tmp_path / "last")
    numbers.start_after(0)
    images = Images(tmp_path / "waiting", store.s3, "Inspection/SideCamera", numbers, retry=0.05)
    camera = Camera("SideCamera", spec().equipment["SideCamera"], SimEye({"seconds": 0.0, "bad": [2]}, draw=True), "Inspection",
                    numbers, images)
    camera.write("FailNext", True)
    for n in range(2):
        camera.write("Trigger", True)
        camera.tick(float(n))
        camera.tick(n + 0.5)
        assert camera.read("Done")                                        # the verdict does not wait for the store
        camera.write("Trigger", False)
    soon(lambda: images.trouble)
    assert len(images.waiting()) == 6 and not store.objects
    store.down = False
    soon(lambda: not images.waiting())
    camera.close()
    assert sorted(store.objects) == [f"Inspection/SideCamera/{n}.{t}" for n in (1, 2) for t in ("jpg", "json", "png")]
    said = json.loads(store.objects["Inspection/SideCamera/1.json"])
    assert (said["verdict"], said["passed"], said["forced"], said["evaluation"]) == ("NOK", False, True, "simulated")
    assert store.objects["Inspection/SideCamera/2.png"].startswith(b"\x89PNG")
    assert re.match(r"AWS4-HMAC-SHA256 Credential=key/\d{8}/us-east-1/s3/aws4_request, SignedHeaders=host;", store.signed[-1])


def test_the_images_of_good_vials_go_after_their_days_and_those_of_bad_ones_stay(tmp_path, store):
    prefix = "Inspection/SideCamera"
    for number, passed, days in ((1, True, 3), (2, False, 30), (3, True, 1), (4, None, 30)):
        for kind in ("png", "jpg", "json"):
            store.objects[f"{prefix}/{number}.{kind}"] = json.dumps({"passed": passed}).encode()
            store.days[f"{prefix}/{number}.{kind}"] = days
    store.objects[f"{prefix}/5.png"], store.days[f"{prefix}/5.png"] = b"", 30          # its JSON not there yet
    before = set(store.objects)
    numbers = Numbers(tmp_path / "last")
    images = Images(tmp_path / "waiting", store.s3, prefix, numbers, retry=0.05, keep_passed_days=2)
    soon(lambda: f"{prefix}/1.jpg" not in store.objects)                    # by itself, as it starts
    images.close()
    assert before - set(store.objects) == {f"{prefix}/1.png", f"{prefix}/1.jpg"}
    assert images.sweep() == [] and numbers.next() == 6


def test_images_stay_for_ever_unless_the_spec_says_how_long(tmp_path, store):
    store.objects["Inspection/SideCamera/1.png"] = b""
    store.objects["Inspection/SideCamera/1.json"] = b'{"passed": true}'
    store.days = dict.fromkeys(store.objects, 1000)
    images = Images(tmp_path / "waiting", store.s3, "Inspection/SideCamera", Numbers(tmp_path / "last"), retry=0.05)
    soon(lambda: images.numbers.known)
    time.sleep(0.1)
    images.close()
    assert len(store.objects) == 2


def test_the_count_goes_on_after_what_the_store_holds_when_this_computer_has_none(tmp_path, store):
    store.objects["Inspection/SideCamera/41.jpg"] = b""
    store.objects["Inspection/SideCamera/7.jpg"] = b""
    store.down = True
    numbers = Numbers(tmp_path / "last")
    images = Images(tmp_path / "waiting", store.s3, "Inspection/SideCamera", numbers, retry=0.05)
    camera = Camera("SideCamera", spec().equipment["SideCamera"], SimEye({}), "Inspection", numbers, images)
    assert not camera.read("Ready") and "not known" in camera.trouble     # else image 1 would be replaced
    store.down = False
    soon(lambda: camera.read("Ready"))
    camera.close()
    assert numbers.next() == 42
    assert Numbers(tmp_path / "last").next() == 43                         # kept over a restart
    numbers.last = 65535
    assert numbers.used_up and "used up" in camera.trouble


# Beside FORTE: over Modbus --------------------------------------------------------------------------------------

class Client:
    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=3)
        self.answers = self.sock.makefile("rb")

    def ask(self, fc, address, value):
        self.sock.sendall(struct.pack(">HHHBBHH", 1, 0, 6, 1, fc, address, value))
        return self.answers.read(struct.unpack(">HHHB", self.answers.read(7))[2] - 1)

    def bit(self, address):
        return bool(self.ask(2, address, 1)[2] & 1)

    def register(self, address):
        return struct.unpack(">H", self.ask(4, address, 1)[2:4])[0]

    def coil(self, address, on):
        self.ask(5, address, 0xFF00 if on else 0)


@pytest.fixture
def service(tmp_path):
    points = Cameras(spec(), tmp_path, simulate=True)
    registers = PointsRegisters(points=points, spec=spec(), items=set(points.cameras))
    with ModbusServer(registers, registers.step, port=0) as server:
        client = Client(server.server_address[1])
        yield points, client
        client.sock.close()
    points.close()


def test_the_points_over_modbus_as_forte_reads_and_writes_them(service):
    _, client = service
    assert client.bit(0) and not client.bit(1)                            # Ready, not Done
    client.ask(6, 0, 2)                                                    # Every
    client.coil(2, True)                                                   # SetEvery
    assert client.register(1) == 2
    client.coil(2, False)
    verdicts = []
    for _ in range(2):
        client.coil(0, True)
        soon(lambda: client.bit(1))
        verdicts.append((client.bit(2), client.bit(3), client.register(0)))
        client.coil(0, False)
        assert not client.bit(1)
    assert verdicts == [(True, False, 1), (False, True, 2)]                # the second: bad, and told to fail
    assert client.ask(43, 0, 0) == bytes([43 | 0x80, 1])                   # a function it does not have


def test_the_service_says_how_the_camera_is_and_shows_what_it_sees(service):
    points, _ = service
    assert health(spec(), points)["status"] == "ok"
    server = http(spec(), points, 0, "127.0.0.1")
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(f"{base}/snapshot.jpg", timeout=5) as reply:
            assert reply.headers["Content-Type"] == "image/jpeg" and reply.read(2) == b"\xff\xd8"
        with urllib.request.urlopen(f"{base}/health", timeout=5) as reply:
            assert json.loads(reply.read())["cameras"]["SideCamera"]["points"]["Ready"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_an_eye_that_fails_does_not_pass_the_vial():
    class Broken:
        trouble = ""

        def start(self, now):
            return lambda now: Look(False)
    camera = Camera("SideCamera", spec().equipment["SideCamera"], Broken())
    camera.write("Trigger", True)
    camera.tick(0.0)
    camera.tick(1.0)
    assert camera.read("Done") and not camera.read("Passed") and not camera.read("Forced")


def test_a_usb_camera_takes_a_new_frame_and_passes_every_vial_it_has_an_image_of(monkeypatch):
    """OpenCV replaced by a camera of the test's: it shows ``shown`` and can be unplugged."""
    import sys
    import types
    import numpy as np
    shown, asked = {"vial": vial(seed=1), "plugged": True}, []

    class Capture:
        def __init__(self, source):
            assert source == 0

        def isOpened(self):
            return shown["plugged"]

        def read(self):
            time.sleep(0.01)
            return shown["plugged"], np.asarray(shown["vial"])[:, :, ::-1].copy()

        def set(self, prop, value):
            asked.append((prop, value))

        def release(self):
            pass
    monkeypatch.setitem(sys.modules, "cv2", types.SimpleNamespace(VideoCapture=Capture, CAP_PROP_FRAME_WIDTH=3, CAP_PROP_FRAME_HEIGHT=4,
                                                              CAP_PROP_FOURCC=6, VideoWriter=types.SimpleNamespace(fourcc=lambda *c: "".join(c))))
    monkeypatch.setattr(UsbEye, "STALE", 0.3)
    eye = UsbEye({"source": 0, "width": 960, "wait": 0.05}, retry=0.05)

    def look():
        there = eye.start(0.0)
        soon(lambda: there(0.0) is not None)
        return there(0.0)
    try:
        soon(lambda: eye.newest() is not None)
        assert eye.trouble == ""
        assert asked == [(6, "MJPG"), (3, 960)]                             # the format first: the size counts for it
        eye.turns = 1                                                       # rotate: 90, clockwise: what was at the left is at the top
        assert eye.newest().transpose(2).tobytes() == shown["vial"].tobytes() and eye.newest().size == shown["vial"].size[::-1]
        eye.turns = 0
        shown["vial"] = vial(seed=5, cap=False)
        time.sleep(0.05)
        seen = look()
        assert seen.passed and seen.image.tobytes() == shown["vial"].tobytes()    # the vial there now, its image not judged
        shown["plugged"] = False
        soon(lambda: "no image" in eye.trouble)
        assert look() == Look(False)                                       # no image: it does not pass
        shown.update(plugged=True, vial=vial(seed=6))
        soon(lambda: eye.trouble == "")                                     # plugged in again
    finally:
        eye.close()


def test_the_modules_aas_says_where_an_image_is_read():
    """An HTTP interface beside the OPC UA one, whose address takes the ImageNo a capture reported, and is where the
    camera service puts the image; without a store there is none."""
    from modreg import model, profile
    found = spec(targets={"pc": {"images": "http://store:8333/inspection"}, "bare": {}})

    def interfaces(target):
        env = model.build(profile.describe(found, target))
        aid = next(s for s in env["submodels"] if s["idShort"] == "AssetInterfacesDescription")
        return {e["idShort"]: e for e in aid["submodelElements"]}

    def at(element, *path):
        for name in path:
            element = next(e for e in element["value"] if e["idShort"] == name)
        return element["value"]
    assert set(interfaces("bare")) == {"interface_opcua"}
    http = interfaces("pc")["interface_http"]
    assert at(http, "EndpointMetadata", "base") == "http://store:8333/inspection"
    href = at(http, "InteractionMetadata", "properties", "SideCamera_Image", "forms", "href")
    assert href.replace("{ImageNo}", "7") == "/Inspection/SideCamera/7.jpg"


def test_the_camera_command_runs_without_opc_ua():
    """The camera's image on the Pi has no asyncua: only `modpy serve` needs it."""
    code = ("import sys; sys.modules['asyncua'] = None; import modpy.__main__, modpy.camera_service, modpy.modbus; "
            "modpy.__main__.main(['camera', '--help'])")
    run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=Path(__file__).parents[1])
    assert run.returncode == 0 and "--simulate" in run.stdout, run.stderr
